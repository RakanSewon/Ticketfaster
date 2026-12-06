"""Unit tests for Phase 1 Lambda handlers (events_handler and admin_handler)."""

import json
import os
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _install_boto3_stubs_if_missing() -> None:
    """Provide minimal boto3/botocore stubs when running tests without boto3 installed."""
    try:
        import boto3  # noqa: F401
        import botocore  # noqa: F401
        return
    except ImportError:
        pass

    boto3_mod = types.ModuleType("boto3")
    boto3_mod.resource = MagicMock()
    boto3_mod.client = MagicMock()

    dynamodb_mod = types.ModuleType("boto3.dynamodb")
    conditions_mod = types.ModuleType("boto3.dynamodb.conditions")

    class _KeyExpr:
        def __init__(self, expr):
            self.expr = expr

        def __and__(self, other):
            return _KeyExpr(("and", self.expr, other.expr))

    class _Key:
        def __init__(self, name: str):
            self.name = name

        def eq(self, value):
            return _KeyExpr(("eq", self.name, value))

        def lte(self, value):
            return _KeyExpr(("lte", self.name, value))

    conditions_mod.Key = _Key

    types_mod = types.ModuleType("boto3.dynamodb.types")

    class _TypeSerializer:
        def serialize(self, value):
            if isinstance(value, (int, Decimal)):
                return {"N": str(value)}
            return {"S": str(value)}

    types_mod.TypeSerializer = _TypeSerializer

    botocore_mod = types.ModuleType("botocore")
    botocore_exc = types.ModuleType("botocore.exceptions")

    class _ClientError(Exception):
        def __init__(self, error_response, operation_name):
            super().__init__(str(error_response))
            self.response = error_response
            self.operation_name = operation_name

    botocore_exc.ClientError = _ClientError

    sys.modules["boto3"] = boto3_mod
    sys.modules["boto3.dynamodb"] = dynamodb_mod
    sys.modules["boto3.dynamodb.conditions"] = conditions_mod
    sys.modules["boto3.dynamodb.types"] = types_mod
    sys.modules["botocore"] = botocore_mod
    sys.modules["botocore.exceptions"] = botocore_exc


_install_boto3_stubs_if_missing()

os.environ.setdefault("EVENTS_TABLE", "test-events")
os.environ.setdefault("TICKET_CATEGORIES_TABLE", "test-categories")
os.environ.setdefault("ORDERS_TABLE", "test-orders")

from admin_handler.app import lambda_handler as admin_handler  # noqa: E402
from events_handler.app import lambda_handler as events_handler  # noqa: E402


class TestEventsHandler(unittest.TestCase):
    """Tests for GET /events and GET /events/{eventId}."""

    @patch("events_handler.app.get_events_table")
    def test_list_events_sorted_and_decimal_serialized(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.scan.return_value = {
            "Items": [
                {"eventId": "EVT-2", "title": "Late Concert", "eventDate": "2026-12-20T19:00:00Z"},
                {"eventId": "EVT-1", "title": "Early Concert", "eventDate": "2026-11-10T19:00:00Z"},
            ]
        }
        mock_get_table.return_value = mock_table

        resp = events_handler({"routeKey": "GET /events"}, None)
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual([e["eventId"] for e in body["events"]], ["EVT-1", "EVT-2"])

    @patch("events_handler.app.get_categories_table")
    @patch("events_handler.app.get_events_table")
    def test_get_event_detail_found(self, mock_events_table, mock_cats_table):
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {"eventId": "EVT-1", "title": "Rock Night"}
        }
        cats_tbl = MagicMock()
        cats_tbl.query.return_value = {
            "Items": [
                {
                    "eventId": "EVT-1",
                    "categoryId": "CAT-VIP",
                    "name": "VIP",
                    "price": Decimal("1500000"),
                    "totalQuota": Decimal("100"),
                    "availableQuota": Decimal("100"),
                }
            ]
        }
        mock_events_table.return_value = events_tbl
        mock_cats_table.return_value = cats_tbl

        resp = events_handler(
            {"routeKey": "GET /events/{eventId}", "pathParameters": {"eventId": "EVT-1"}},
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["event"]["eventId"], "EVT-1")
        self.assertEqual(body["categories"][0]["price"], 1500000)

    @patch("events_handler.app.get_events_table")
    def test_get_event_detail_not_found(self, mock_events_table):
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {}
        mock_events_table.return_value = events_tbl

        resp = events_handler(
            {"routeKey": "GET /events/{eventId}", "pathParameters": {"eventId": "MISSING"}},
            None,
        )
        self.assertEqual(resp["statusCode"], 404)


class TestAdminHandler(unittest.TestCase):
    """Tests for POST /admin/events and PUT /admin/events/{eventId}."""

    ADMIN_CTX = {
        "authorizer": {
            "jwt": {
                "claims": {
                    "sub": "admin-123",
                    "cognito:groups": ["Admin"],
                }
            }
        }
    }

    @patch("admin_handler.app.get_dynamodb_client")
    def test_create_event_success(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        payload = {
            "eventId": "EVT-2026-001",
            "title": "Coldplay Live",
            "artist": "Coldplay",
            "venue": "GBK Jakarta",
            "eventDate": "2026-12-15T19:00:00Z",
            "saleStartTime": "2026-12-01T10:00:00Z",
            "status": "ON_SALE",
            "categories": [
                {"categoryId": "CAT-VIP", "name": "VIP", "price": 2500000, "totalQuota": 50}
            ],
        }
        resp = admin_handler(
            {
                "routeKey": "POST /admin/events",
                "requestContext": self.ADMIN_CTX,
                "body": json.dumps(payload),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 201)
        mock_client.transact_write_items.assert_called_once()
        body = json.loads(resp["body"])
        self.assertEqual(body["event"]["eventId"], "EVT-2026-001")
        self.assertEqual(body["categories"][0]["availableQuota"], 50)

    def test_create_event_invalid_category(self):
        payload = {
            "title": "Test",
            "artist": "Artist",
            "venue": "Venue",
            "eventDate": "2026-12-15T19:00:00Z",
            "saleStartTime": "2026-12-01T10:00:00Z",
            "categories": [{"name": "VIP", "price": -10, "totalQuota": 0}],
        }
        resp = admin_handler(
            {
                "routeKey": "POST /admin/events",
                "requestContext": self.ADMIN_CTX,
                "body": json.dumps(payload),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 400)

    @patch("admin_handler.app.get_events_table")
    def test_update_event_success(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.update_item.return_value = {
            "Attributes": {"eventId": "EVT-1", "status": "ON_SALE"}
        }
        mock_get_table.return_value = mock_table

        resp = admin_handler(
            {
                "routeKey": "PUT /admin/events/{eventId}",
                "requestContext": self.ADMIN_CTX,
                "pathParameters": {"eventId": "EVT-1"},
                "body": json.dumps({"status": "ON_SALE"}),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["event"]["status"], "ON_SALE")


if __name__ == "__main__":
    unittest.main()
