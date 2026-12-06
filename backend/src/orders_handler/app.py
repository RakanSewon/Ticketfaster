"""Lambda handler for authenticated orders (Fase 3: SQS producer, status read, and manual cancel)."""

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.auth import get_jwt_claims, get_user_id
from common.db import (
    get_categories_table,
    get_dynamodb_client,
    get_events_table,
    get_orders_table,
    get_sqs_client,
    serialize_item,
)
from common.responses import json_response, parse_json_body

MAX_TICKETS_PER_ORDER = 4


def _parse_iso_utc(raw_ts: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not raw_ts:
        return None
    normalized = raw_ts.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_header_case_insensitive(headers: dict[str, Any], target: str) -> str | None:
    """Return header value matching target name case-insensitively."""
    target_lower = target.lower()
    for key, val in headers.items():
        if str(key).lower() == target_lower and val is not None:
            text = str(val).strip()
            if text:
                return text
    return None


def _build_order_id(user_id: str, idempotency_key: str | None) -> str:
    """Build a deterministic orderId when idempotency_key is provided, else random UUID."""
    if idempotency_key:
        digest = hashlib.sha256(f"{user_id}:{idempotency_key}".encode("utf-8")).hexdigest()
        return f"ORD-{digest[:16].upper()}"
    return f"ORD-{uuid.uuid4().hex[:12].upper()}"


def create_order(
    event: dict[str, Any],
    user_id: str,
    user_email: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Validate sale rules, record a PENDING order, and enqueue to SQS."""
    event_id = str(body.get("eventId", "")).strip()
    category_id = str(body.get("categoryId", "")).strip()
    quantity = body.get("quantity")

    if not event_id or not category_id:
        return json_response(400, {"message": "Fields 'eventId' and 'categoryId' are required"})

    if isinstance(quantity, bool) or not isinstance(quantity, int) or not (1 <= quantity <= MAX_TICKETS_PER_ORDER):
        return json_response(
            400,
            {"message": f"Field 'quantity' must be an integer between 1 and {MAX_TICKETS_PER_ORDER}"},
        )

    concert = get_events_table().get_item(Key={"eventId": event_id}).get("Item")
    if not concert:
        return json_response(404, {"message": f"Event '{event_id}' not found"})

    if concert.get("status") != "ON_SALE":
        return json_response(400, {"message": f"Event '{event_id}' is not currently on sale"})

    now_utc = datetime.now(timezone.utc)
    sale_start = _parse_iso_utc(str(concert.get("saleStartTime", "")))
    if sale_start is None or now_utc < sale_start:
        return json_response(400, {"message": "Ticket sale has not started yet"})

    category = get_categories_table().get_item(
        Key={"eventId": event_id, "categoryId": category_id}
    ).get("Item")
    if not category:
        return json_response(404, {"message": f"Category '{category_id}' not found"})

    headers = event.get("headers") or {}
    idem_key = _get_header_case_insensitive(headers, "Idempotency-Key") or (
        str(body["idempotencyKey"]).strip() if body.get("idempotencyKey") else None
    )
    order_id = _build_order_id(user_id, idem_key)
    total_amount = Decimal(str(category["price"])) * quantity

    order_item: dict[str, Any] = {
        "orderId": order_id,
        "userId": user_id,
        "userEmail": user_email,
        "eventId": event_id,
        "categoryId": category_id,
        "quantity": quantity,
        "totalAmount": total_amount,
        "status": "PENDING",
        "createdAt": now_utc.isoformat(),
    }
    if idem_key:
        order_item["idempotencyKey"] = idem_key

    orders_table = get_orders_table()
    try:
        orders_table.put_item(
            Item=order_item,
            ConditionExpression="attribute_not_exists(orderId)",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            if idem_key:
                existing = orders_table.get_item(Key={"orderId": order_id}).get("Item")
                if existing and existing.get("userId") == user_id:
                    return json_response(200, {"order": existing})
            return json_response(409, {"message": f"Order '{order_id}' already exists"})
        raise

    sqs_payload = {
        "orderId": order_id,
        "eventId": event_id,
        "categoryId": category_id,
        "quantity": quantity,
    }
    get_sqs_client().send_message(
        QueueUrl=os.environ["ORDERS_QUEUE_URL"],
        MessageBody=json.dumps(sqs_payload),
    )

    return json_response(202, {"order": order_item})


def cancel_order(order_id: str, user_id: str) -> dict[str, Any]:
    """Cancel a CONFIRMED order owned by the user and restore ticket quota atomically."""
    order = get_orders_table().get_item(Key={"orderId": order_id}).get("Item")
    if not order:
        return json_response(404, {"message": f"Order '{order_id}' not found"})
    if order.get("userId") != user_id:
        return json_response(403, {"message": "Forbidden: You do not own this order"})
    if order.get("status") != "CONFIRMED":
        return json_response(
            400,
            {"message": f"Only CONFIRMED orders can be cancelled (current status: {order.get('status')})"},
        )

    client = get_dynamodb_client()
    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": os.environ["ORDERS_TABLE"],
                        "Key": serialize_item({"orderId": order_id}),
                        "UpdateExpression": "SET #s = :cancelled",
                        "ConditionExpression": "#s = :confirmed AND userId = :uid",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": serialize_item(
                            {
                                ":cancelled": "CANCELLED",
                                ":confirmed": "CONFIRMED",
                                ":uid": user_id,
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
    except client.exceptions.TransactionCanceledException:
        return json_response(409, {"message": "Order status changed before cancellation completed"})

    updated_order = {**order, "status": "CANCELLED"}
    return json_response(200, {"order": updated_order})


def get_order(order_id: str, user_id: str) -> dict[str, Any]:
    """Return a single order if owned by the authenticated user."""
    order = get_orders_table().get_item(Key={"orderId": order_id}).get("Item")
    if not order:
        return json_response(404, {"message": f"Order '{order_id}' not found"})
    if order.get("userId") != user_id:
        return json_response(403, {"message": "Forbidden: You do not own this order"})
    return json_response(200, {"order": order})


def list_my_orders(user_id: str) -> dict[str, Any]:
    """Return all orders belonging to the authenticated user, newest first."""
    table = get_orders_table()
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "IndexName": "UserOrdersIndex",
        "KeyConditionExpression": Key("userId").eq(user_id),
        "ScanIndexForward": False,
    }

    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    return json_response(200, {"orders": items})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route HTTP API requests for authenticated order endpoints."""
    claims = get_jwt_claims(event)
    user_id = get_user_id(claims)
    if not user_id:
        return json_response(401, {"message": "Unauthorized"})

    route_key = event.get("routeKey", "")
    path_params = event.get("pathParameters") or {}

    if route_key == "POST /orders":
        body = parse_json_body(event)
        if body is None:
            return json_response(400, {"message": "Request body must be valid JSON"})
        user_email = str(claims.get("email", ""))
        return create_order(event, user_id, user_email, body)

    if route_key == "GET /orders/{orderId}":
        order_id = path_params.get("orderId")
        if not order_id:
            return json_response(400, {"message": "Missing orderId path parameter"})
        return get_order(order_id, user_id)

    if route_key == "POST /orders/{orderId}/cancel":
        order_id = path_params.get("orderId")
        if not order_id:
            return json_response(400, {"message": "Missing orderId path parameter"})
        return cancel_order(order_id, user_id)

    if route_key == "GET /users/me/orders":
        return list_my_orders(user_id)

    return json_response(404, {"message": "Route not found"})
