"""Shared HTTP API Gateway response and JSON serialization helpers."""

import json
from decimal import Decimal
from typing import Any


class DecimalEncoder(json.JSONEncoder):
    """Encode DynamoDB Decimal values as int or float for JSON responses."""

    def default(self, o: Any) -> Any:
        if isinstance(o, Decimal):
            return int(o) if o % 1 == 0 else float(o)
        return super().default(o)


def json_response(status_code: int, body: Any) -> dict[str, Any]:
    """Build an API Gateway HTTP API v2.0 JSON response."""
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
        },
        "body": json.dumps(body, cls=DecimalEncoder),
    }


def parse_json_body(event: dict[str, Any]) -> dict[str, Any] | None:
    """Parse JSON request body from an API Gateway event, returning None if invalid."""
    raw_body = event.get("body")
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body)
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None
