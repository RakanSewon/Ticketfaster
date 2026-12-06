"""Scheduled Lambda that expires unpaid CONFIRMED orders and restores ticket quota."""

import os
from datetime import datetime, timezone
from typing import Any

from boto3.dynamodb.conditions import Key

from common.db import get_dynamodb_client, get_orders_table, serialize_item


def _expire_single_order(order: dict[str, Any], now_epoch: int) -> bool:
    """Atomically mark an expired CONFIRMED order as EXPIRED and restore its quota."""
    client = get_dynamodb_client()
    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": os.environ["ORDERS_TABLE"],
                        "Key": serialize_item({"orderId": order["orderId"]}),
                        "UpdateExpression": "SET #s = :expired",
                        "ConditionExpression": "#s = :confirmed AND expiresAt <= :now",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": serialize_item(
                            {
                                ":expired": "EXPIRED",
                                ":confirmed": "CONFIRMED",
                                ":now": now_epoch,
                            }
                        ),
                    }
                },
                {
                    "Update": {
                        "TableName": os.environ["TICKET_CATEGORIES_TABLE"],
                        "Key": serialize_item(
                            {
                                "eventId": order["eventId"],
                                "categoryId": order["categoryId"],
                            }
                        ),
                        "UpdateExpression": "SET availableQuota = availableQuota + :qty",
                        "ExpressionAttributeValues": serialize_item(
                            {":qty": int(order["quantity"])}
                        ),
                    }
                },
            ]
        )
        return True
    except client.exceptions.TransactionCanceledException:
        return False


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Query StatusExpiresIndex for overdue CONFIRMED orders and release their stock."""
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    orders_table = get_orders_table()

    query_kwargs: dict[str, Any] = {
        "IndexName": "StatusExpiresIndex",
        "KeyConditionExpression": Key("status").eq("CONFIRMED") & Key("expiresAt").lte(now_epoch),
    }

    expired_count = 0
    while True:
        resp = orders_table.query(**query_kwargs)
        for order in resp.get("Items", []):
            if _expire_single_order(order, now_epoch):
                expired_count += 1

        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    return {"expiredCount": expired_count}
