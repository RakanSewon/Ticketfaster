"""Unit tests for Phase 4 simulated payment, MIME QR e-ticket delivery, and resend endpoint."""

import email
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
from payment_handler.app import (  # noqa: E402
    QR_CONTENT_ID,
    _build_qr_payload,
    lambda_handler as payment_handler,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _user_ctx(user_id: str = "user-123", email_addr: str = "buyer@example.com") -> dict:
    return {"authorizer": {"jwt": {"claims": {"sub": user_id, "email": email_addr}}}}


class TestPaymentHandler(unittest.TestCase):
    """Tests for POST /orders/{orderId}/pay, POST /orders/{orderId}/resend-email, and SES QR MIME."""

    @patch("payment_handler.app.get_ses_client")
    @patch("payment_handler.app.get_categories_table")
    @patch("payment_handler.app.get_events_table")
    @patch("payment_handler.app.get_orders_table")
    def test_pay_confirmed_order_sends_ses_raw_email_with_qr(
        self, mock_orders_tbl_fn, mock_events_tbl_fn, mock_cats_tbl_fn, mock_ses_fn
    ):
        os.environ["SES_SENDER_EMAIL"] = "tickets@example.com"
        future_exp = int(datetime.now(timezone.utc).timestamp()) + 600

        base_order = {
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
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {"Item": base_order}

        def fake_update(**kwargs):
            values = kwargs["ExpressionAttributeValues"]
            if ":code" in values:
                return {
                    "Attributes": {
                        **base_order,
                        "status": "PAID",
                        "ticketCode": values[":code"],
                        "paidAt": values[":paidAt"],
                    }
                }
            return {}

        orders_tbl.update_item.side_effect = fake_update

        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {
            "Item": {
                "eventId": "EVT-1",
                "title": "Coldplay Live",
                "artist": "Coldplay",
                "venue": "GBK",
                "eventDate": "2026-11-15T19:00:00Z",
            }
        }
        cats_tbl = MagicMock()
        cats_tbl.get_item.return_value = {
            "Item": {"eventId": "EVT-1", "categoryId": "CAT-VIP", "name": "VIP Standing"}
        }
        ses_client = MagicMock()

        mock_orders_tbl_fn.return_value = orders_tbl
        mock_events_tbl_fn.return_value = events_tbl
        mock_cats_tbl_fn.return_value = cats_tbl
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
        ticket_code = body["order"]["ticketCode"]
        self.assertEqual(body["order"]["status"], "PAID")
        self.assertTrue(ticket_code.startswith("TIX-"))
        self.assertTrue(body["emailSent"])
        self.assertIn("emailSentAt", body["order"])
        self.assertEqual(orders_tbl.update_item.call_count, 2)

        ses_client.send_raw_email.assert_called_once()
        call_kwargs = ses_client.send_raw_email.call_args.kwargs
        self.assertEqual(call_kwargs["Source"], "tickets@example.com")
        self.assertEqual(call_kwargs["Destinations"], ["buyer@example.com"])

        raw_bytes = call_kwargs["RawMessage"]["Data"]
        parsed = email.message_from_bytes(raw_bytes)
        self.assertIn(ticket_code, parsed["Subject"])

        html_part = None
        text_part = None
        inline_qr_bytes = None
        attachment_qr_bytes = None
        attachment_filename = None

        for part in parsed.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/html":
                html_part = part.get_payload(decode=True).decode("utf-8")
            elif ctype == "text/plain":
                text_part = part.get_payload(decode=True).decode("utf-8")
            elif ctype == "image/png":
                if "inline" in disp:
                    self.assertEqual(part.get("Content-ID"), f"<{QR_CONTENT_ID}>")
                    inline_qr_bytes = part.get_payload(decode=True)
                elif "attachment" in disp:
                    attachment_filename = part.get_filename()
                    attachment_qr_bytes = part.get_payload(decode=True)

        self.assertIsNotNone(html_part)
        self.assertIsNotNone(text_part)
        self.assertIn(f"cid:{QR_CONTENT_ID}", html_part)
        self.assertIn("VIP Standing", html_part)
        self.assertIn("Rp 5.000.000", html_part)
        self.assertIn(ticket_code, html_part)
        self.assertIn(ticket_code, text_part)
        self.assertIsNotNone(inline_qr_bytes)
        self.assertTrue(inline_qr_bytes.startswith(PNG_MAGIC))
        self.assertIsNotNone(attachment_qr_bytes)
        self.assertTrue(attachment_qr_bytes.startswith(PNG_MAGIC))
        self.assertEqual(attachment_filename, f"e-ticket-{ticket_code}.png")

    @patch("payment_handler.app.get_ses_client")
    @patch("payment_handler.app.get_categories_table")
    @patch("payment_handler.app.get_events_table")
    @patch("payment_handler.app.get_orders_table")
    def test_pay_succeeds_gracefully_when_ses_sandbox_rejects(
        self, mock_orders_tbl_fn, mock_events_tbl_fn, mock_cats_tbl_fn, mock_ses_fn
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
        cats_tbl = MagicMock()
        cats_tbl.get_item.return_value = {}

        ses_client = MagicMock()
        ses_client.send_raw_email.side_effect = ClientError(
            {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified."}},
            "SendRawEmail",
        )

        mock_orders_tbl_fn.return_value = orders_tbl
        mock_events_tbl_fn.return_value = events_tbl
        mock_cats_tbl_fn.return_value = cats_tbl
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
        self.assertNotIn("emailSentAt", body["order"])
        self.assertEqual(orders_tbl.update_item.call_count, 1)

    @patch("payment_handler.app.get_ses_client")
    @patch("payment_handler.app.get_categories_table")
    @patch("payment_handler.app.get_events_table")
    @patch("payment_handler.app.get_orders_table")
    def test_resend_ticket_email_for_paid_order(
        self, mock_orders_tbl_fn, mock_events_tbl_fn, mock_cats_tbl_fn, mock_ses_fn
    ):
        os.environ["SES_SENDER_EMAIL"] = "tickets@example.com"

        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-PAID1",
                "userId": "user-123",
                "userEmail": "buyer@example.com",
                "eventId": "EVT-1",
                "categoryId": "CAT-REG",
                "quantity": 1,
                "totalAmount": Decimal("1000000"),
                "status": "PAID",
                "ticketCode": "TIX-PAID1-AABBCCDD",
            }
        }
        events_tbl = MagicMock()
        events_tbl.get_item.return_value = {"Item": {"eventId": "EVT-1", "title": "Jazz Night"}}
        cats_tbl = MagicMock()
        cats_tbl.get_item.return_value = {"Item": {"name": "Regular"}}
        ses_client = MagicMock()

        mock_orders_tbl_fn.return_value = orders_tbl
        mock_events_tbl_fn.return_value = events_tbl
        mock_cats_tbl_fn.return_value = cats_tbl
        mock_ses_fn.return_value = ses_client

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/resend-email",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-PAID1"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertTrue(body["emailSent"])
        self.assertIn("emailSentAt", body["order"])
        ses_client.send_raw_email.assert_called_once()
        orders_tbl.update_item.assert_called_once()

    @patch("payment_handler.app.get_orders_table")
    def test_resend_rejects_unpaid_order(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {"orderId": "ORD-2", "userId": "user-123", "status": "CONFIRMED"}
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/resend-email",
                "requestContext": _user_ctx(),
                "pathParameters": {"orderId": "ORD-2"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 400)

    @patch("payment_handler.app.get_orders_table")
    def test_resend_rejects_other_user(self, mock_orders_tbl_fn):
        orders_tbl = MagicMock()
        orders_tbl.get_item.return_value = {
            "Item": {
                "orderId": "ORD-2",
                "userId": "other-user",
                "status": "PAID",
                "ticketCode": "TIX-2-1234",
            }
        }
        mock_orders_tbl_fn.return_value = orders_tbl

        resp = payment_handler(
            {
                "routeKey": "POST /orders/{orderId}/resend-email",
                "requestContext": _user_ctx("user-123"),
                "pathParameters": {"orderId": "ORD-2"},
            },
            None,
        )
        self.assertEqual(resp["statusCode"], 403)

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

    def test_qr_payload_matches_frontend_json_format(self):
        payload = _build_qr_payload(
            {"ticketCode": "TIX-123456-AABBCCDD", "orderId": "ORD-123456", "eventId": "EVT-1"}
        )
        self.assertEqual(
            payload,
            '{"ticketCode":"TIX-123456-AABBCCDD","orderId":"ORD-123456","eventId":"EVT-1"}',
        )


if __name__ == "__main__":
    unittest.main()
