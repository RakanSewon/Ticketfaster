"""Unit tests for Phase 4 simulated payment and Amazon SES e-ticket delivery."""

import json
import os
import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import test_fase1  # noqa: F401, E402

from botocore.exceptions import ClientError  # noqa: E402
from payment_handler.app import lambda_handler as payment_handler  # noqa: E402


def _user_ctx(user_id: str = "user-123", email: str = "buyer@example.com") -> dict:
    return {"authorizer": {"jwt": {"claims": {"sub": user_id, "email": email}}}}


class TestPaymentHandler(unittest.TestCase):
    """Tests for POST /orders/{orderId}/pay and Amazon SES integration."""

    @patch("payment_handler.app.get_ses_client")
    @patch("payment_handler.app.get_events_table")
    @patch("payment_handler.app.get_orders_table")
    def test_pay_confirmed_order_sends_ses_email(
        self, mock_orders_tbl_fn, mock_events_tbl_fn, mock_ses_fn
    ):
        os.environ["SES_SENDER_EMAIL"] = "tickets@example.com"
        future_exp = int(datetime.now(timezone.utc).timestamp()) + 600

        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-123456",
                "userId": "user-123",
                "userEmail": "buyer@example.com",
                "eventId": "EVT-1",
                "categoryId": "CAT-VIP",
                "quantity": 2,
                "totalAmount": Decimal("5000000"),
                "status": "CONFIRMED",
                "expiresAt": future_exp,
            }
        }
        orders_tbl.update_item.side_effect = lambda **kwargs: {
            "Attributes": {
                **orders_tbl.get_item.return_value["Item"],
                "status": "PAID",
                "ticketCode": kwargs["ExpressionAttributeValues"][":code"],
                "paidAt": kwargs["ExpressionAttributeValues"][":paidAt"],
            }
        }
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {"eventId": "EVT-1", "title": "Coldplay Live", "artist": "Coldplay", "venue": "GBK"}
        }
        ses_client = MagicMock()

        mock_orders_tbl_fn.return_value = orders_tbl
        mock_events_tbl_fn.return_value = events_tbl
        mock_ses_fn.return_value = ses_client

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/pay",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-123456"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["order"]["status"], "PAID")
        self.assertTrue(body["order"]["ticketCode"].startswith("TIX-"))
        self.assertTrue(body["emailSent"])
        ses_client.send_email.assert_called_once()

    @patch("payment_handler.app.get_ses_client")
    @patch("payment_handler.app.get_events_table")
    @patch("payment_handler.app.get_orders_table")
    def test_pay_succeeds_gracefully_when_ses_sandbox_rejects(
        self, mock_orders_tbl_fn, mock_events_tbl_fn, mock_ses_fn
    ):
        os.environ["SES_SENDER_EMAIL"] = "tickets@example.com"
        future_exp = int(datetime.now(timezone.utc).timestamp()) + 600

        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-999",
                "userId": "user-123",
                "userEmail": "unverified@example.com",
                "eventId": "EVT-1",
                "categoryId": "CAT-VIP",
                "quantity": 1,
                "totalAmount": Decimal("2500000"),
                "status": "CONFIRMED",
                "expiresAt": future_exp,
            }
        }
        orders_tbl.update_item.return_value = {}
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {"Item": {"eventId": "EVT-1", "title": "Rock Fest"}}

        ses_client = MagicMock()
        ses_client.send_email.side_effect = ClientError(
            {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified."}},
            "SendEmail",
        )

        mock_orders_tbl_fn.return_value = orders_tbl
        mock_events_tbl_fn.return_value = events_tbl
        mock_ses_fn.return_value = ses_client

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/pay",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-999"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["order"]["status"], "PAID")
        self.assertFalse(body["emailSent"])
        self.assertIn("Sandbox", body["emailWarning"])

    @patch("payment_handler.app.get_orders_table")
    def test_pay_rejects_expired_order(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-OLD",
                "userId": "user-123",
                "status": "CONFIRMED",
                "expiresAt": 1000,
            }
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/pay",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-OLD"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 409)

    @patch("payment_handler.app.get_orders_table")
    def test_pay_idempotent_when_already_paid(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-PAID",
                "userId": "user-123",
                "status": "PAID",
                "ticketCode": "TIX-PAID-ABCD1234",
            }
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/pay",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-PAID"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(json.loads(resp["body"])["order"]["ticketCode"], "TIX-PAID-ABCD1234")

    @patch("payment_handler.app.get_orders_table")
    def test_pay_rejects_other_user(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {"orderId": "ORD-1", "userId": "someone-else", "status": "CONFIRMED"}
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/pay",
                "requestContext": _user_ctx("user-123"),
                "pathParameters": {"orderId": "ORD-1"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 403)


if __name__ == "__main__":
    unittest.main()
