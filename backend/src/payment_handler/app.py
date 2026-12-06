"""Lambda handler for simulated payment (POST /orders/{orderId}/pay) and Amazon SES e-ticket."""

import html
import os
import secrets
from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import ClientError

from common.auth import get_jwt_claims, get_user_id
from common.db import get_events_table, get_orders_table, get_ses_client
from common.responses import json_response


def _generate_ticket_code(order_id: str) -> str:
    """Generate a unique human-readable e-ticket code."""
    suffix = order_id.replace("ORD-", "")[-6:].upper()
    token = secrets.token_hex(4).upper()
    return f"TIX-{suffix}-{token}"


def _send_eticket_email(
    recipient_email: str,
    order: dict[str, Any],
    concert: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    """Send e-ticket email via Amazon SES. Returns (sent, warning_message)."""
    sender = os.environ.get("SES_SENDER_EMAIL", "").strip()
    if not sender:
        return False, "SES_SENDER_EMAIL is not configured; skipped email delivery"
    if not recipient_email:
        return False, "Recipient email is missing; skipped email delivery"

    title = str((concert or {}).get("title") or order.get("eventId", "Concert"))
    artist = str((concert or {}).get("artist") or "-")
    venue = str((concert or {}).get("venue") or "-")
    event_date = str((concert or {}).get("eventDate") or "-")

    order_id = str(order["orderId"])
    category_id = str(order["categoryId"])
    quantity = int(order["quantity"])
    total_amount = order["totalAmount"]
    ticket_code = str(order["ticketCode"])

    subject = f"E-Ticket Konser Anda: {title} ({order_id})"
    text_body = (
        f"Pembayaran berhasil!\n\n"
        f"Konser      : {title}\n"
        f"Artis       : {artist}\n"
        f"Lokasi      : {venue}\n"
        f"Tanggal     : {event_date}\n"
        f"Order ID    : {order_id}\n"
        f"Kategori    : {category_id}\n"
        f"Jumlah      : {quantity} tiket\n"
        f"Total Bayar : Rp {total_amount}\n"
        f"Kode Tiket  : {ticket_code}\n\n"
        f"Tunjukkan QR Code pada halaman 'Tiket Saya' atau kode tiket di atas saat masuk venue."
    )

    html_body = (
        "<html><body style='font-family: sans-serif; color: #0f172a;'>"
        f"<h2>Pembayaran Berhasil - E-Ticket Konser</h2>"
        f"<p><strong>{html.escape(title)}</strong> ({html.escape(artist)})</p>"
        "<ul>"
        f"<li><strong>Lokasi:</strong> {html.escape(venue)}</li>"
        f"<li><strong>Tanggal:</strong> {html.escape(event_date)}</li>"
        f"<li><strong>Order ID:</strong> {html.escape(order_id)}</li>"
        f"<li><strong>Kategori:</strong> {html.escape(category_id)} ({quantity} tiket)</li>"
        f"<li><strong>Total Bayar:</strong> Rp {html.escape(str(total_amount))}</li>"
        "</ul>"
        f"<p style='font-size: 18px;'><strong>Kode E-Ticket:</strong> "
        f"<code style='padding:4px 8px;background:#e2e8f0;'>{html.escape(ticket_code)}</code></p>"
        "<p>Tunjukkan QR Code di halaman <strong>Tiket Saya</strong> saat penukaran tiket.</p>"
        "</body></html>"
    )

    try:
        get_ses_client().send_email(
            Source=sender,
            Destination={"ToAddresses": [recipient_email]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": text_body, "Charset": "UTF-8"},
                    "Html": {"Data": html_body, "Charset": "UTF-8"},
                },
            },
        )
        return True, None
    except ClientError as exc:
        return False, f"SES delivery failed (check Sandbox verified identities): {exc.response['Error'].get('Message', str(exc))}"


def pay_order(order_id: str, user_id: str, claims_email: str) -> dict[str, Any]:
    """Simulate payment for a CONFIRMED order, generate ticketCode, and send SES email."""
    orders_table = get_orders_table()
    order = orders_table.get_item(Key={"orderId": order_id}).get("Item")
    if not order:
        return json_response(404, {"message": f"Order '{order_id}' not found"})
    if order.get("userId") != user_id:
        return json_response(403, {"message": "Forbidden: You do not own this order"})

    status = order.get("status")
    if status == "PAID":
        return json_response(
            200,
            {"order": order, "emailSent": False, "message": "Order is already paid"},
        )
    if status != "CONFIRMED":
        return json_response(
            400,
            {"message": f"Only CONFIRMED orders can be paid (current status: {status})"},
        )

    now_utc = datetime.now(timezone.utc)
    now_epoch = int(now_utc.timestamp())
    expires_at = order.get("expiresAt")
    if expires_at is not None and now_epoch > int(expires_at):
        return json_response(409, {"message": "Payment window (15 minutes) has expired"})

    ticket_code = _generate_ticket_code(order_id)
    paid_at = now_utc.isoformat()

    try:
        resp = orders_table.update_item(
            Key={"orderId": order_id},
            UpdateExpression="SET #s = :paid, ticketCode = :code, paidAt = :paidAt",
            ConditionExpression="#s = :confirmed AND userId = :uid AND expiresAt >= :now",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":paid": "PAID",
                ":confirmed": "CONFIRMED",
                ":uid": user_id,
                ":now": now_epoch,
                ":code": ticket_code,
                ":paidAt": paid_at,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return json_response(
                409,
                {"message": "Order could not be paid because it expired or its status changed"},
            )
        raise

    updated_order = resp.get("Attributes") or {
        **order,
        "status": "PAID",
        "ticketCode": ticket_code,
        "paidAt": paid_at,
    }

    concert = get_events_table().get_item(Key={"eventId": updated_order["eventId"]}).get("Item")
    recipient_email = str(updated_order.get("userEmail") or claims_email or "").strip()
    email_sent, email_warning = _send_eticket_email(recipient_email, updated_order, concert)

    payload: dict[str, Any] = {
        "order": updated_order,
        "emailSent": email_sent,
    }
    if email_warning:
        payload["emailWarning"] = email_warning

    return json_response(200, payload)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route HTTP API requests for POST /orders/{orderId}/pay."""
    claims = get_jwt_claims(event)
    user_id = get_user_id(claims)
    if not user_id:
        return json_response(401, {"message": "Unauthorized"})

    route_key = event.get("routeKey", "")
    path_params = event.get("pathParameters") or {}

    if route_key == "POST /orders/{orderId}/pay":
        order_id = path_params.get("orderId")
        if not order_id:
            return json_response(400, {"message": "Missing orderId path parameter"})
        return pay_order(order_id, user_id, str(claims.get("email", "")))

    return json_response(404, {"message": "Route not found"})
