"""Lambda handler for simulated payment (POST /orders/{orderId}/pay), e-ticket resend, and Amazon SES QR delivery."""

import html
import io
import json
import os
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import segno
from botocore.exceptions import ClientError

from common.auth import get_jwt_claims, get_user_id
from common.db import (
    get_categories_table,
    get_events_table,
    get_orders_table,
    get_ses_client,
)
from common.responses import json_response

QR_CONTENT_ID = "eticket-qr"


def _generate_ticket_code(order_id: str) -> str:
    """Generate a unique human-readable e-ticket code."""
    suffix = order_id.replace("ORD-", "")[-6:].upper()
    token = secrets.token_hex(4).upper()
    return f"TIX-{suffix}-{token}"


def _build_qr_payload(order: dict[str, Any]) -> str:
    """Build compact JSON payload matching the frontend QR code format."""
    return json.dumps(
        {
            "ticketCode": str(order["ticketCode"]),
            "orderId": str(order["orderId"]),
            "eventId": str(order["eventId"]),
        },
        separators=(",", ":"),
    )


def _generate_qr_png(payload: str) -> bytes:
    """Render a PNG QR code in memory using pure-Python segno."""
    qr = segno.make(payload, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=6, border=2, dark="#0f172a", light="#ffffff")
    return buf.getvalue()


def _format_idr(amount: Any) -> str:
    """Format numeric amount into Indonesian Rupiah string (e.g. Rp 5.000.000)."""
    try:
        numeric = int(Decimal(str(amount)))
    except Exception:
        return f"Rp {amount}"
    return f"Rp {numeric:,}".replace(",", ".")


def _build_eticket_mime_message(
    sender: str,
    recipient_email: str,
    order: dict[str, Any],
    concert: dict[str, Any] | None,
    category: dict[str, Any] | None = None,
) -> bytes:
    """Construct a MIME multipart message with HTML, plain text, inline CID QR, and PNG attachment."""
    title = str((concert or {}).get("title") or order.get("eventId", "Concert"))
    artist = str((concert or {}).get("artist") or "-")
    venue = str((concert or {}).get("venue") or "-")
    event_date = str((concert or {}).get("eventDate") or "-")

    order_id = str(order["orderId"])
    category_id = str(order["categoryId"])
    category_name = str((category or {}).get("name") or category_id)
    quantity = int(order["quantity"])
    formatted_total = _format_idr(order["totalAmount"])
    ticket_code = str(order["ticketCode"])

    qr_payload = _build_qr_payload(order)
    qr_png_bytes = _generate_qr_png(qr_payload)

    subject = f"E-Ticket Konser Anda: {title} ({ticket_code})"

    text_body = (
        f"Pembayaran berhasil! Berikut E-Ticket konser Anda:\n\n"
        f"Konser      : {title}\n"
        f"Artis       : {artist}\n"
        f"Lokasi      : {venue}\n"
        f"Tanggal     : {event_date}\n"
        f"Order ID    : {order_id}\n"
        f"Kategori    : {category_name}\n"
        f"Jumlah      : {quantity} tiket\n"
        f"Total Bayar : {formatted_total}\n"
        f"Kode Tiket  : {ticket_code}\n\n"
        f"QR Code E-Ticket terlampir pada email ini (e-ticket-{ticket_code}.png).\n"
        f"Tunjukkan QR Code atau kode tiket di atas saat penukaran tiket di venue."
    )

    html_body = (
        "<!DOCTYPE html>"
        "<html><body style='margin:0;padding:24px;background-color:#f1f5f9;"
        "font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
        "color:#0f172a;'>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0' "
        "style='max-width:560px;margin:0 auto;background-color:#ffffff;border-radius:12px;"
        "border:1px solid #e2e8f0;overflow:hidden;'>"
        "<tr><td style='background-color:#0f172a;color:#ffffff;padding:24px;'>"
        "<div style='font-size:12px;letter-spacing:1px;text-transform:uppercase;color:#94a3b8;'>"
        "E-Ticket Konser Resmi</div>"
        f"<h1 style='margin:6px 0 4px 0;font-size:22px;line-height:1.3;'>{html.escape(title)}</h1>"
        f"<div style='font-size:14px;color:#cbd5e1;'>{html.escape(artist)}</div>"
        "</td></tr>"
        "<tr><td style='padding:24px;'>"
        "<p style='margin:0 0 16px 0;font-size:14px;color:#334155;'>"
        "Pembayaran Anda telah dikonfirmasi. Simpan email ini dan tunjukkan QR Code di bawah saat masuk venue."
        "</p>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0' "
        "style='border-collapse:collapse;font-size:14px;margin-bottom:20px;'>"
        "<tr>"
        "<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;color:#64748b;width:36%;'>Lokasi</td>"
        f"<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;font-weight:600;'>{html.escape(venue)}</td>"
        "</tr>"
        "<tr>"
        "<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;color:#64748b;'>Tanggal</td>"
        f"<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;font-weight:600;'>{html.escape(event_date)}</td>"
        "</tr>"
        "<tr>"
        "<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;color:#64748b;'>Order ID</td>"
        f"<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;font-weight:600;'>{html.escape(order_id)}</td>"
        "</tr>"
        "<tr>"
        "<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;color:#64748b;'>Kategori</td>"
        f"<td style='padding:8px 0;border-bottom:1px solid #e2e8f0;font-weight:600;'>"
        f"{html.escape(category_name)} ({quantity} tiket)</td>"
        "</tr>"
        "<tr>"
        "<td style='padding:8px 0;color:#64748b;'>Total Bayar</td>"
        f"<td style='padding:8px 0;font-weight:700;color:#0f172a;'>{html.escape(formatted_total)}</td>"
        "</tr>"
        "</table>"
        "<div style='text-align:center;padding:20px;background-color:#f8fafc;"
        "border:1px dashed #cbd5e1;border-radius:10px;'>"
        "<div style='font-size:12px;text-transform:uppercase;letter-spacing:1px;color:#64748b;margin-bottom:6px;'>"
        "Kode E-Ticket</div>"
        f"<div style='font-family:Consolas,Menlo,monospace;font-size:20px;font-weight:700;"
        f"letter-spacing:1px;color:#0f172a;margin-bottom:16px;'>{html.escape(ticket_code)}</div>"
        f"<img src='cid:{QR_CONTENT_ID}' alt='QR Code E-Ticket {html.escape(ticket_code)}' "
        "width='200' height='200' style='display:block;margin:0 auto;border-radius:8px;"
        "border:1px solid #e2e8f0;background:#ffffff;padding:8px;' />"
        "<div style='font-size:12px;color:#64748b;margin-top:12px;'>"
        "QR Code juga terlampir sebagai file PNG yang dapat diunduh."
        "</div>"
        "</div>"
        "</td></tr>"
        "<tr><td style='padding:14px 24px;background-color:#f8fafc;border-top:1px solid #e2e8f0;"
        "font-size:12px;color:#64748b;text-align:center;'>"
        "Anda juga dapat melihat E-Ticket ini kapan saja pada halaman Tiket Saya."
        "</td></tr>"
        "</table>"
        "</body></html>"
    )

    msg_root = MIMEMultipart("mixed")
    msg_root["Subject"] = subject
    msg_root["From"] = sender
    msg_root["To"] = recipient_email

    msg_related = MIMEMultipart("related")
    msg_alternative = MIMEMultipart("alternative")
    msg_alternative.attach(MIMEText(text_body, "plain", "utf-8"))
    msg_alternative.attach(MIMEText(html_body, "html", "utf-8"))
    msg_related.attach(msg_alternative)

    inline_qr = MIMEImage(qr_png_bytes, _subtype="png")
    inline_qr.add_header("Content-ID", f"<{QR_CONTENT_ID}>")
    inline_qr.add_header("Content-Disposition", "inline", filename="eticket-qr.png")
    msg_related.attach(inline_qr)

    msg_root.attach(msg_related)

    attachment_qr = MIMEImage(qr_png_bytes, _subtype="png")
    attachment_qr.add_header(
        "Content-Disposition",
        "attachment",
        filename=f"e-ticket-{ticket_code}.png",
    )
    msg_root.attach(attachment_qr)

    return msg_root.as_bytes()


def _send_eticket_email(
    recipient_email: str,
    order: dict[str, Any],
    concert: dict[str, Any] | None,
    category: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Send MIME e-ticket email with inline & attached QR PNG via Amazon SES."""
    sender = os.environ.get("SES_SENDER_EMAIL", "").strip()
    if not sender:
        return False, "SES_SENDER_EMAIL is not configured; skipped email delivery"
    if not recipient_email:
        return False, "Recipient email is missing; skipped email delivery"

    raw_message = _build_eticket_mime_message(
        sender=sender,
        recipient_email=recipient_email,
        order=order,
        concert=concert,
        category=category,
    )

    try:
        get_ses_client().send_raw_email(
            Source=sender,
            Destinations=[recipient_email],
            RawMessage={"Data": raw_message},
        )
        return True, None
    except ClientError as exc:
        error_msg = exc.response.get("Error", {}).get("Message", str(exc))
        return False, f"SES delivery failed (check Sandbox verified identities): {error_msg}"


def _lookup_concert_and_category(
    order: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Fetch concert and ticket category metadata for email rendering."""
    event_id = order.get("eventId")
    category_id = order.get("categoryId")
    concert = None
    category = None

    if event_id:
        concert = get_events_table().get_item(Key={"eventId": event_id}).get("Item")
    if event_id and category_id:
        category = (
            get_categories_table()
            .get_item(Key={"eventId": event_id, "categoryId": category_id})
            .get("Item")
        )
    return concert, category


def _record_email_sent_at(order_id: str, sent_at: str) -> None:
    """Persist emailSentAt timestamp on the order record in DynamoDB."""
    get_orders_table().update_item(
        Key={"orderId": order_id},
        UpdateExpression="SET emailSentAt = :sentAt",
        ExpressionAttributeValues={":sentAt": sent_at},
    )


def pay_order(order_id: str, user_id: str, claims_email: str) -> dict[str, Any]:
    """Simulate payment for a CONFIRMED order, generate ticketCode, and send SES QR e-ticket."""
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

    concert, category = _lookup_concert_and_category(updated_order)
    recipient_email = str(updated_order.get("userEmail") or claims_email or "").strip()
    email_sent, email_warning = _send_eticket_email(
        recipient_email=recipient_email,
        order=updated_order,
        concert=concert,
        category=category,
    )

    if email_sent:
        sent_at = datetime.now(timezone.utc).isoformat()
        _record_email_sent_at(order_id, sent_at)
        updated_order = {**updated_order, "emailSentAt": sent_at}

    payload: dict[str, Any] = {
        "order": updated_order,
        "emailSent": email_sent,
    }
    if email_warning:
        payload["emailWarning"] = email_warning

    return json_response(200, payload)


def resend_ticket_email(order_id: str, user_id: str, claims_email: str) -> dict[str, Any]:
    """Resend the SES e-ticket email (with QR code) for an already PAID order."""
    orders_table = get_orders_table()
    order = orders_table.get_item(Key={"orderId": order_id}).get("Item")
    if not order:
        return json_response(404, {"message": f"Order '{order_id}' not found"})
    if order.get("userId") != user_id:
        return json_response(403, {"message": "Forbidden: You do not own this order"})
    if order.get("status") != "PAID" or not order.get("ticketCode"):
        return json_response(
            400,
            {"message": "Only PAID orders with a ticketCode can resend e-ticket email"},
        )

    concert, category = _lookup_concert_and_category(order)
    recipient_email = str(order.get("userEmail") or claims_email or "").strip()
    email_sent, email_warning = _send_eticket_email(
        recipient_email=recipient_email,
        order=order,
        concert=concert,
        category=category,
    )

    updated_order = dict(order)
    if email_sent:
        sent_at = datetime.now(timezone.utc).isoformat()
        _record_email_sent_at(order_id, sent_at)
        updated_order["emailSentAt"] = sent_at

    payload: dict[str, Any] = {
        "order": updated_order,
        "emailSent": email_sent,
    }
    if email_warning:
        payload["emailWarning"] = email_warning

    return json_response(200, payload)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route HTTP API requests for payment and e-ticket email resend endpoints."""
    claims = get_jwt_claims(event)
    user_id = get_user_id(claims)
    if not user_id:
        return json_response(401, {"message": "Unauthorized"})

    route_key = event.get("routeKey", "")
    path_params = event.get("pathParameters") or {}
    claims_email = str(claims.get("email", ""))

    if route_key == "POST /orders/{orderId}/pay":
        order_id = path_params.get("orderId")
        if not order_id:
            return json_response(400, {"message": "Missing orderId path parameter"})
        return pay_order(order_id, user_id, claims_email)

    if route_key == "POST /orders/{orderId}/resend-email":
        order_id = path_params.get("orderId")
        if not order_id:
            return json_response(400, {"message": "Missing orderId path parameter"})
        return resend_ticket_email(order_id, user_id, claims_email)

    return json_response(404, {"message": "Route not found"})
