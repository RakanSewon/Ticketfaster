"""SQS consumer Lambda that atomically reserves ticket quota and confirms orders."""

import json
import os
from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import ClientError

from common.db import get_dynamodb_client, get_orders_table, serialize_item

PAYMENT_HOLD_SECONDS = 900  # 15 minutes


def _mark_sold_out_if_pending(order_id: str) -> None:
    """Transition a PENDING order to FAILED_SOLD_OUT if not already updated."""
    try:
        get_orders_table().update_item(
            Key={"orderId": order_id},
            UpdateExpression="SET #s = :failed",
            ConditionExpression="#s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":failed": "FAILED_SOLD_OUT",
                ":pending": "PENDING",
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return
        raise


def process_single_order(payload: dict[str, Any]) -> None:
    """Atomically decrement ticket quota and mark the order CONFIRMED with 15-min timeout."""
    order_id = str(payload["orderId"])
    event_id = str(payload["eventId"])
    category_id = str(payload["categoryId"])
    quantity = int(payload["quantity"])

    expires_at = int(datetime.now(timezone.utc).timestamp()) + PAYMENT_HOLD_SECONDS
    client = get_dynamodb_client()

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": os.environ["TICKET_CATEGORIES_TABLE"],
                        "Key": serialize_item({"eventId": event_id, "categoryId": category_id}),
                        "UpdateExpression": "SET availableQuota = availableQuota - :qty",
                        "ConditionExpression": "availableQuota >= :qty",
                        "ExpressionAttributeValues": serialize_item({":qty": quantity}),
                    }
                },
                {
                    "Update": {
                        "TableName": os.environ["ORDERS_TABLE"],
                        "Key": serialize_item({"orderId": order_id}),
                        "UpdateExpression": "SET #s = :confirmed, expiresAt = :exp",
                        "ConditionExpression": "#s = :pending",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": serialize_item(
                            {
                                ":confirmed": "CONFIRMED",
                                ":pending": "PENDING",
                                ":exp": expires_at,
                            }
                        ),
                    }
                },
            ]
        )
    except client.exceptions.TransactionCanceledException:
        existing = get_orders_table().get_item(Key={"orderId": order_id}).get("Item")
        if not existing or existing.get("status") != "PENDING":
            return  # Duplicate SQS delivery or already processed
        _mark_sold_out_if_pending(order_id)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Process a batch of SQS order messages with partial batch failure reporting."""
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            payload = json.loads(record["body"])
            process_single_order(payload)
        except Exception:
            failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures}
