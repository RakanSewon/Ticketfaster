"""Lambda handler for admin event management (POST /admin/events, PUT /admin/events/{eventId})."""

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from common.auth import get_jwt_claims, is_admin
from common.db import get_dynamodb_client, get_events_table, serialize_item
from common.responses import json_response, parse_json_body

VALID_STATUSES = {"UPCOMING", "ON_SALE", "ENDED"}
UPDATABLE_FIELDS = ("title", "artist", "venue", "eventDate", "saleStartTime", "status")


def _validate_categories(raw_categories: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Validate and normalize ticket category payloads."""
    if not isinstance(raw_categories, list) or not raw_categories:
        return None, "'categories' must be a non-empty list"

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, cat in enumerate(raw_categories):
        if not isinstance(cat, dict):
            return None, f"categories[{idx}] must be an object"

        cat_id = str(cat.get("categoryId") or f"CAT-{uuid.uuid4().hex[:6].upper()}").strip()
        if cat_id in seen_ids:
            return None, f"Duplicate categoryId '{cat_id}'"
        seen_ids.add(cat_id)

        name = str(cat.get("name", "")).strip()
        if not name:
            return None, f"categories[{idx}].name is required"

        try:
            price = Decimal(str(cat["price"]))
            total_quota = int(cat["totalQuota"])
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return None, f"categories[{idx}] requires numeric 'price' and integer 'totalQuota'"

        if price < 0 or total_quota <= 0:
            return None, f"categories[{idx}] must have price >= 0 and totalQuota > 0"

        normalized.append(
            {
                "categoryId": cat_id,
                "name": name,
                "price": price,
                "totalQuota": total_quota,
                "availableQuota": total_quota,
            }
        )

    return normalized, None


def create_event(body: dict[str, Any]) -> dict[str, Any]:
    """Create a new concert event and its ticket categories atomically."""
    required = ("title", "artist", "venue", "eventDate", "saleStartTime")
    for field in required:
        if not str(body.get(field, "")).strip():
            return json_response(400, {"message": f"Field '{field}' is required"})

    status = str(body.get("status", "UPCOMING")).upper()
    if status not in VALID_STATUSES:
        return json_response(
            400,
            {"message": f"Invalid status '{status}'. Must be one of {sorted(VALID_STATUSES)}"},
        )

    categories, err = _validate_categories(body.get("categories"))
    if err or categories is None:
        return json_response(400, {"message": err})

    event_id = str(body.get("eventId") or f"EVT-{uuid.uuid4().hex[:8].upper()}").strip()
    now_iso = datetime.now(timezone.utc).isoformat()

    event_item = {
        "eventId": event_id,
        "title": str(body["title"]).strip(),
        "artist": str(body["artist"]).strip(),
        "venue": str(body["venue"]).strip(),
        "eventDate": str(body["eventDate"]).strip(),
        "saleStartTime": str(body["saleStartTime"]).strip(),
        "status": status,
        "createdAt": now_iso,
    }

    events_table_name = os.environ["EVENTS_TABLE"]
    categories_table_name = os.environ["TICKET_CATEGORIES_TABLE"]

    transact_items = [
        {
            "Put": {
                "TableName": events_table_name,
                "Item": serialize_item(event_item),
                "ConditionExpression": "attribute_not_exists(eventId)",
            }
        }
    ]
    category_items = []
    for cat in categories:
        cat_item = {"eventId": event_id, **cat}
        category_items.append(cat_item)
        transact_items.append(
            {
                "Put": {
                    "TableName": categories_table_name,
                    "Item": serialize_item(cat_item),
                    "ConditionExpression": "attribute_not_exists(eventId) AND attribute_not_exists(categoryId)",
                }
            }
        )

    client = get_dynamodb_client()
    try:
        client.transact_write_items(TransactItems=transact_items)
    except client.exceptions.TransactionCanceledException:
        return json_response(409, {"message": f"Event '{event_id}' already exists"})

    return json_response(201, {"event": event_item, "categories": category_items})


def update_event(event_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Update allowed attributes of an existing concert event."""
    updates: dict[str, Any] = {}
    for field in UPDATABLE_FIELDS:
        if field in body and body[field] is not None:
            value = str(body[field]).strip()
            if field == "status":
                value = value.upper()
                if value not in VALID_STATUSES:
                    return json_response(
                        400,
                        {"message": f"Invalid status '{value}'. Must be one of {sorted(VALID_STATUSES)}"},
                    )
            if not value:
                return json_response(400, {"message": f"Field '{field}' cannot be empty"})
            updates[field] = value

    if not updates:
        return json_response(400, {"message": "No valid fields provided for update"})

    expr_names: dict[str, str] = {}
    expr_values: dict[str, Any] = {}
    set_clauses: list[str] = []

    for idx, (key, val) in enumerate(updates.items()):
        name_placeholder = f"#f{idx}"
        val_placeholder = f":v{idx}"
        expr_names[name_placeholder] = key
        expr_values[val_placeholder] = val
        set_clauses.append(f"{name_placeholder} = {val_placeholder}")

    table = get_events_table()
    try:
        resp = table.update_item(
            Key={"eventId": event_id},
            UpdateExpression="SET " + ", ".join(set_clauses),
            ConditionExpression="attribute_exists(eventId)",
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return json_response(404, {"message": f"Event '{event_id}' not found"})
        raise

    return json_response(200, {"event": resp.get("Attributes", {})})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route HTTP API requests for /admin/events endpoints."""
    claims = get_jwt_claims(event)
    if not is_admin(claims):
        return json_response(403, {"message": "Forbidden: Admin group membership required"})

    route_key = event.get("routeKey", "")
    path_params = event.get("pathParameters") or {}

    body = parse_json_body(event)
    if body is None:
        return json_response(400, {"message": "Request body must be valid JSON"})

    if route_key == "POST /admin/events":
        return create_event(body)

    if route_key == "PUT /admin/events/{eventId}":
        event_id = path_params.get("eventId")
        if not event_id:
            return json_response(400, {"message": "Missing eventId path parameter"})
        return update_event(event_id, body)

    return json_response(404, {"message": "Route not found"})
