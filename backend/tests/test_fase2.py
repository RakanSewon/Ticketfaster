"""Unit tests for Phase 2 authentication, Admin RBAC, and direct ticket ordering."""

import json
import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import test_fase1  # noqa: F401, E402  -- ensures boto3 stubs are installed if missing

from admin_handler.app import lambda_handler as admin_handler  # noqa: E402
from common.auth import is_admin  # noqa: E402
from orders_handler.app import lambda_handler as orders_handler  # noqa: E402


def _user_ctx(user_id: str = "user-123", email: str = "buyer@example.com") -> dict:
    return {
        "authorizer": {
            "jwt": {
                "claims": {
                    "sub": user_id,
                    "email": email,
                }
            }
        }
    }


class _FakeTransactionCanceledException(Exception):
    pass


class TestAuthHelpers(unittest.TestCase):
    """Tests for Cognito JWT group parsing."""

    def test_admin_group_list_and_string_formats(self):
        self.assertTrue(is_admin({"cognito:groups": ["Admin", "User"]}))
        self.assertTrue(is_admin({"cognito:groups": "[Admin]"}))
        self.assertTrue(is_admin({"cognito:groups": "Admin"}))
        self.assertFalse(is_admin({"cognito:groups": ["User"]}))
        self.assertFalse(is_admin({}))

    def test_admin_endpoint_rejects_non_admin(self):
        resp = admin_handler(
            {
                "routeKey": "POST /admin/events",
                "requestContext": _user_ctx(),
                "body": "{}",
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 403)


class TestOrdersHandler(unittest.TestCase):
    """Tests for POST /orders, GET /orders/{orderId}, and GET /users/me/orders."""

    def test_unauthenticated_rejected(self):
        resp = orders_handler({"routeKey": "GET /users/me/orders"}, None)
        self.assertEqual(resp["statusCode"], 401)

    def test_create_order_rejects_quantity_over_limit(self):
        resp = orders_handler(
            {
                "routeKey": "POST /orders",
                "requestContext": _user_ctx(),
                "body": json.dumps({"eventId": "EVT-1", "categoryId": "CAT-VIP", "quantity": 5}),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 400)

    @patch("orders_handler.app.get_events_table")
    def test_create_order_rejects_future_sale_start(self, mock_events_table):
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "status": "ON_SALE",
                "saleStartTime": "2099-01-01T00:00:00Z",
            }
        }
        mock_events_table.return_value = events_tbl

        resp = orders_handler(
            {
                "routeKey": "POST /orders",
                "requestContext": _user_ctx(),
                "body": json.dumps({"eventId": "EVT-1", "categoryId": "CAT-VIP", "quantity": 2}),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 400)

    @patch("orders_handler.app.get_sqs_client")
    @patch("orders_handler.app.get_orders_table")
    @patch("orders_handler.app.get_categories_table")
    @patch("orders_handler.app.get_events_table")
    def test_create_order_enqueues_pending(
        self, mock_events_table, mock_cats_table, mock_orders_table, mock_sqs_client_fn
    ):
        os.environ["ORDERS_QUEUE_URL"] = "https://sqs.ap-southeast-2.amazonaws.com/123456789012/test-q"
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "status": "ON_SALE",
                "saleStartTime": "2020-01-01T00:00:00Z",
            }
        }
        cats_tbl = MagicMock()
        cats_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "categoryId": "CAT-VIP",
                "price": Decimal("1500000"),
                "availableQuota": Decimal("10"),
            }
        }
        orders_tbl = MagicMock()
        sqs_client = MagicMock()
        mock_events_table.return_value = events_tbl
        mock_cats_table.return_value = cats_tbl
        mock_orders_table.return_value = orders_tbl
        mock_sqs_client_fn.return_value = sqs_client

        resp = orders_handler(
            {
                "routeKey": "POST /orders",
                "requestContext": _user_ctx(),
                "headers": {"Idempotency-Key": "req-abc-1"},
                "body": json.dumps({"eventId": "EVT-1", "categoryId": "CAT-VIP", "quantity": 2}),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 202)
        orders_tbl.put_item.assert_called_once()
        sqs_client.send_message.assert_called_once()
        order = json.loads(resp["body"])["order"]
        self.assertEqual(order["status"], "PENDING")
        self.assertEqual(order["totalAmount"], 3000000)
        self.assertEqual(order["quantity"], 2)

    @patch("orders_handler.app.get_orders_table")
    @patch("orders_handler.app.get_categories_table")
    @patch("orders_handler.app.get_events_table")
    def test_create_order_idempotent_replay(
        self, mock_events_table, mock_cats_table, mock_orders_table
    ):
        from botocore.exceptions import ClientError

        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "status": "ON_SALE",
                "saleStartTime": "2020-01-01T00:00:00Z",
            }
        }
        cats_tbl = MagicMock()
        cats_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "categoryId": "CAT-VIP",
                "price": Decimal("1500000"),
                "availableQuota": Decimal("10"),
            }
        }
        orders_tbl = MagicMock()
        orders_tbl.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"
        )
        orders_tbl.get_item.return_value = {
            "Item": {"orderId": "ORD-EXISTING", "userId": "user-123", "status": "PENDING"}
        }
        mock_events_table.return_value = events_tbl
        mock_cats_table.return_value = cats_tbl
        mock_orders_table.return_value = orders_tbl

        resp = orders_handler(
            {
                "routeKey": "POST /orders",
                "requestContext": _user_ctx(),
                "headers": {"Idempotency-Key": "req-abc-1"},
                "body": json.dumps({"eventId": "EVT-1", "categoryId": "CAT-VIP", "quantity": 1}),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(json.loads(resp["body"])["order"]["orderId"], "ORD-EXISTING")

    @patch("orders_handler.app.get_orders_table")
    def test_get_order_forbidden_for_other_user(self, mock_orders_table):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {"orderId": "ORD-1", "userId": "other-user"}
        }
        mock_orders_table.return_value = orders_tbl

        resp = orders_handler(
            {
                "routeKey": "GET /orders/{orderId}",
                "requestContext": _user_ctx("user-123"),
                "pathParameters": {"orderId": "ORD-1"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 403)

    @patch("orders_handler.app.get_orders_table")
    def test_list_my_orders(self, mock_orders_table):
        orders_tbl = MagicMock()
        orders_tbl.query.return_value = {
            "Items": [{"orderId": "ORD-2", "userId": "user-123"}]
        }
        mock_orders_table.return_value = orders_tbl

        resp = orders_handler(
            {
                "routeKey": "GET /users/me/orders",
                "requestContext": _user_ctx("user-123"),
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(len(json.loads(resp["body"])["orders"]), 1)


if __name__ == "__main__":
    unittest.main()
