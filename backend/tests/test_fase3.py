"""Unit tests for Phase 3 SQS OrderProcessor, manual cancel, and OrderExpirer."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import test_fase1  # noqa: F401, E402

from order_expirer.app import lambda_handler as expirer_handler  # noqa: E402
from order_processor.app import lambda_handler as processor_handler  # noqa: E402
from orders_handler.app import lambda_handler as orders_handler  # noqa: E402


class _FakeTransactionCanceledException(Exception):
    pass


def _user_ctx(user_id: str = "user-123") -> dict:
    return {"authorizer": {"jwt": {"claims": {"sub": user_id, "email": "buyer@example.com"}}}}


class TestOrderProcessor(unittest.TestCase):
    """Tests for SQS consumer OrderProcessorFunction."""

    @patch("order_processor.app.get_dynamodb_client")
    def test_process_order_confirms_atomically(self, mock_client_fn):
        client = MagicMock()
        client.exceptions.TransactionCanceledException = _FakeTransactionCanceledException
        mock_client_fn.return_value = client

        sqs_event = {
            "Records": [
                {
                    "messageId": "msg-1",
                    "body": json.dumps(
                        {
                            "orderId": "ORD-1",
                            "eventId": "EVT-1",
                            "categoryId": "CAT-VIP",
                            "quantity": 2,
                        }
                    ),
                }
            ]
        }
        result = processor_handler(sqs_event, None)
        self.assertEqual(result, {"batchItemFailures": []})
        client.transact_write_items.assert_called_once()

    @patch("order_processor.app.get_orders_table")
    @patch("order_processor.app.get_dynamodb_client")
    def test_process_order_marks_sold_out_when_pending(self, mock_client_fn, mock_orders_tbl_fn):
        client = MagicMock()
        client.exceptions.TransactionCanceledException = _FakeTransactionCanceledException
        client.transact_write_items.side_effect = _FakeTransactionCanceledException("sold out")
        mock_client_fn.return_value = client

        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {"Item": {"orderId": "ORD-1", "status": "PENDING"}}
        mock_orders_tbl_fn.return_value = orders_tbl

        sqs_event = {
            "Records": [
                {
                    "messageId": "msg-2",
                    "body": json.dumps(
                        {
                            "orderId": "ORD-1",
                            "eventId": "EVT-1",
                            "categoryId": "CAT-VIP",
                            "quantity": 2,
                        }
                    ),
                }
            ]
        }
        result = processor_handler(sqs_event, None)
        self.assertEqual(result, {"batchItemFailures": []})
        orders_tbl.update_item.assert_called_once()

    @patch("order_processor.app.get_orders_table")
    @patch("order_processor.app.get_dynamodb_client")
    def test_process_order_ignores_duplicate_delivery(self, mock_client_fn, mock_orders_tbl_fn):
        client = MagicMock()
        client.exceptions.TransactionCanceledException = _FakeTransactionCanceledException
        client.transact_write_items.side_effect = _FakeTransactionCanceledException("already confirmed")
        mock_client_fn.return_value = client

        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {"Item": {"orderId": "ORD-1", "status": "CONFIRMED"}}
        mock_orders_tbl_fn.return_value = orders_tbl

        sqs_event = {
            "Records": [
                {
                    "messageId": "msg-dup",
                    "body": json.dumps(
                        {
                            "orderId": "ORD-1",
                            "eventId": "EVT-1",
                            "categoryId": "CAT-VIP",
                            "quantity": 2,
                        }
                    ),
                }
            ]
        }
        result = processor_handler(sqs_event, None)
        self.assertEqual(result, {"batchItemFailures": []})
        orders_tbl.update_item.assert_not_called()

    def test_malformed_record_reported_as_batch_failure(self):
        result = processor_handler(
            {"Records": [{"messageId": "msg-bad", "body": "not-json"}]}, None
        )
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "msg-bad"}]})


class TestCancelAndExpirer(unittest.TestCase):
    """Tests for POST /orders/{orderId}/cancel and scheduled OrderExpirerFunction."""

    @patch("orders_handler.app.get_dynamodb_client")
    @patch("orders_handler.app.get_orders_table")
    def test_cancel_confirmed_order_restores_quota(self, mock_orders_tbl_fn, mock_client_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-1",
                "userId": "user-123",
                "eventId": "EVT-1",
                "categoryId": "CAT-VIP",
                "quantity": 2,
                "status": "CONFIRMED",
            }
        }
        client = MagicMock()
        client.exceptions.TransactionCanceledException = _FakeTransactionCanceledException
        mock_orders_tbl_fn.return_value = orders_tbl
        mock_client_fn.return_value = client

        resp = orders_handler(
            {
                "routeKey": "POST /orders/{orderId}/cancel",
                "requestContext": _user_ctx("user-123"),
                "pathParameters": {"orderId": "ORD-1"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(json.loads(resp["body"])["order"]["status"], "CANCELLED")
        client.transact_write_items.assert_called_once()

    @patch("orders_handler.app.get_orders_table")
    def test_cancel_rejects_paid_order(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {"orderId": "ORD-1", "userId": "user-123", "status": "PAID"}
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = orders_handler(
            {
                "routeKey": "POST /orders/{orderId}/cancel",
                "requestContext": _user_ctx("user-123"),
                "pathParameters": {"orderId": "ORD-1"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 400)

    @patch("order_expirer.app.get_dynamodb_client")
    @patch("order_expirer.app.get_orders_table")
    def test_expirer_releases_overdue_orders(self, mock_orders_tbl_fn, mock_client_fn):
        orders_tbl = MagicMock()
        orders_tbl.query.return_value = {
            "Items": [
                {
                    "orderId": "ORD-OLD",
                    "eventId": "EVT-1",
                    "categoryId": "CAT-VIP",
                    "quantity": 3,
                    "status": "CONFIRMED",
                    "expiresAt": 1000,
                }
            ]
        }
        client = MagicMock()
        client.exceptions.TransactionCanceledException = _FakeTransactionCanceledException
        mock_orders_tbl_fn.return_value = orders_tbl
        mock_client_fn.return_value = client

        result = expirer_handler({}, None)
        self.assertEqual(result, {"expiredCount": 1})
        client.transact_write_items.assert_called_once()


if __name__ == "__main__":
    unittest.main()
