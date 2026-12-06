"""Lambda handler for public event read endpoints (GET /events, GET /events/{eventId})."""

from typing import Any

from boto3.dynamodb.conditions import Key

from common.db import get_categories_table, get_events_table
from common.responses import json_response


def list_events() -> dict[str, Any]:
    """Return all events from the Events table."""
    table = get_events_table()
    items: list[dict[str, Any]] = []
    scan_kwargs: dict[str, Any] = {}

    while True:
        response = table.scan(**scan_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key

    items.sort(key=lambda item: item.get("eventDate", ""))
    return json_response(200, {"events": items})


def get_event_detail(event_id: str) -> dict[str, Any]:
    """Return a single event and its ticket categories."""
    event_resp = get_events_table().get_item(Key={"eventId": event_id})
    event_item = event_resp.get("Item")
    if not event_item:
        return json_response(404, {"message": f"Event '{event_id}' not found"})

    cat_resp = get_categories_table().query(
        KeyConditionExpression=Key("eventId").eq(event_id)
    )
    categories = cat_resp.get("Items", [])
    return json_response(200, {"event": event_item, "categories": categories})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route HTTP API requests for /events endpoints."""
    route_key = event.get("routeKey", "")
    path_params = event.get("pathParameters") or {}

    if route_key == "GET /events":
        return list_events()

    if route_key == "GET /events/{eventId}":
        event_id = path_params.get("eventId")
        if not event_id:
            return json_response(400, {"message": "Missing eventId path parameter"})
        return get_event_detail(event_id)

    return json_response(404, {"message": "Route not found"})
