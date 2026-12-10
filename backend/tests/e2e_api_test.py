"""Skrip pengujian otomatis End-to-End (E2E) untuk API Ticketfaster (AWS Serverless).

Menguji:
1. Public API (GET /events, GET /events/{eventId})
2. Keamanan (401 tanpa token, 403 non-admin di endpoint admin, 403 IDOR opsional)
3. Admin API (POST /admin/events, PUT /admin/events/{eventId})
4. Validasi input (quantity > 4 ditolak 400)
5. Alur Order + SQS Polling + Idempotency-Key
6. Persistensi data & pembatalan (cancel -> kuota pulih)
7. Konkurensi / Anti-Overselling (5 request paralel untuk sisa kuota 3)
8. Simulasi pembayaran (POST /orders/{orderId}/pay -> PAID + ticketCode)

Cara menjalankan:
  python tests/e2e_api_test.py `
    --api-endpoint https://<api-id>.execute-api.ap-southeast-2.amazonaws.com `
    --admin-token <ADMIN_JWT> `
    --user-token <USER_JWT>
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any


class TestFailure(AssertionError):
    """Raised when an automated E2E assertion fails."""


def http_request(
    method: str,
    url: str,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> tuple[int, dict[str, Any]]:
    """Send an HTTP JSON request using Python stdlib and return (status_code, json_body)."""
    headers: dict[str, str] = {"Accept": "application/json"}
    data: bytes | None = None

    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    if token:
        headers["Authorization"] = f"Bearer {token}"

    if extra_headers:
        headers.update(extra_headers)

    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            return resp.status, parsed
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return err.code, parsed


def assert_status(actual: int, expected: int | tuple[int, ...], context: str, body: Any) -> None:
    """Assert HTTP status code matches expected value(s)."""
    allowed = (expected,) if isinstance(expected, int) else expected
    if actual not in allowed:
        raise TestFailure(f"{context}: expected HTTP {allowed}, got {actual} -> {body}")


def poll_order_status(
    api_endpoint: str,
    order_id: str,
    token: str,
    terminal_statuses: set[str] = frozenset({"CONFIRMED", "FAILED"}),
    timeout_sec: int = 30,
    interval_sec: float = 1.5,
) -> dict[str, Any]:
    """Poll GET /orders/{orderId} until order leaves PENDING state."""
    deadline = time.time() + timeout_sec
    last_order: dict[str, Any] = {}
    while time.time() < deadline:
        status, body = http_request("GET", f"{api_endpoint}/orders/{order_id}", token=token)
        assert_status(status, 200, f"GET /orders/{order_id}", body)
        last_order = body.get("order", {})
        if last_order.get("status") in terminal_statuses:
            return last_order
        time.sleep(interval_sec)
    raise TestFailure(
        f"Timeout polling order {order_id} after {timeout_sec}s; last state: {last_order}"
    )


def get_category_quota(api_endpoint: str, event_id: str, category_id: str) -> int:
    """Fetch current availableQuota for a specific event category."""
    status, body = http_request("GET", f"{api_endpoint}/events/{event_id}")
    assert_status(status, 200, f"GET /events/{event_id}", body)
    for cat in body.get("categories", []):
        if cat.get("categoryId") == category_id:
            return int(cat["availableQuota"])
    raise TestFailure(f"Category {category_id} not found on event {event_id}")


def run_tests(
    api_endpoint: str,
    admin_token: str,
    user_token: str,
    user2_token: str | None = None,
) -> None:
    """Execute the full E2E API test suite."""
    base = api_endpoint.rstrip("/")
    passed = 0
    created_event_id: str | None = None

    def step(name: str, fn: Any) -> Any:
        nonlocal passed
        print(f"[RUN ] {name}")
        result = fn()
        passed += 1
        print(f"[PASS] {name}")
        return result

    try:
        # 1. Public endpoint
        def test_public_list() -> None:
            status, body = http_request("GET", f"{base}/events")
            assert_status(status, 200, "GET /events", body)
            if "events" not in body or not isinstance(body["events"], list):
                raise TestFailure(f"Invalid /events payload: {body}")

        step("1. Public GET /events", test_public_list)

        # 2. Security: unauthenticated & non-admin RBAC
        def test_security_auth_rbac() -> None:
            s1, b1 = http_request("GET", f"{base}/users/me/orders")
            assert_status(s1, 401, "GET /users/me/orders tanpa token", b1)

            s2, b2 = http_request(
                "POST",
                f"{base}/admin/events",
                token=user_token,
                body={"title": "Unauthorized Test"},
            )
            assert_status(s2, 403, "POST /admin/events oleh user non-admin", b2)

        step("2. Keamanan Auth (401) & RBAC Admin (403)", test_security_auth_rbac)

        # 3. Admin creates an isolated test event (quota = 3)
        def test_admin_create_event() -> tuple[str, str]:
            nonlocal created_event_id
            now = datetime.now(timezone.utc)
            payload = {
                "title": f"E2E Test Concert {uuid.uuid4().hex[:6]}",
                "artist": "Automated Tester",
                "venue": "Test Arena",
                "eventDate": (now + timedelta(days=30)).isoformat(),
                "saleStartTime": (now - timedelta(minutes=5)).isoformat(),
                "status": "ON_SALE",
                "categories": [
                    {"name": "VIP Test", "price": 500000, "totalQuota": 3},
                ],
            }
            status, body = http_request("POST", f"{base}/admin/events", token=admin_token, body=payload)
            assert_status(status, (200, 201), "POST /admin/events", body)
            event_id = body["event"]["eventId"]
            category_id = body["categories"][0]["categoryId"]
            created_event_id = event_id

            quota = get_category_quota(base, event_id, category_id)
            if quota != 3:
                raise TestFailure(f"Expected initial availableQuota=3, got {quota}")
            return event_id, category_id

        event_id, category_id = step("3. Admin POST /admin/events & verifikasi kuota awal", test_admin_create_event)

        # 4. Input validation
        def test_invalid_quantity() -> None:
            status, body = http_request(
                "POST",
                f"{base}/orders",
                token=user_token,
                body={"eventId": event_id, "categoryId": category_id, "quantity": 5},
            )
            assert_status(status, 400, "POST /orders quantity=5", body)

        step("4. Validasi batas maksimal tiket (quantity > 4 -> 400)", test_invalid_quantity)

        # 5. Order creation, Idempotency-Key, SQS polling, and user order history
        def test_order_and_idempotency() -> str:
            idem_key = f"e2e-{uuid.uuid4()}"
            order_payload = {"eventId": event_id, "categoryId": category_id, "quantity": 1}

            s1, b1 = http_request(
                "POST",
                f"{base}/orders",
                token=user_token,
                body=order_payload,
                extra_headers={"Idempotency-Key": idem_key},
            )
            assert_status(s1, 202, "POST /orders pertama", b1)
            order_id = b1["order"]["orderId"]

            # Duplicate request with same Idempotency-Key
            s2, b2 = http_request(
                "POST",
                f"{base}/orders",
                token=user_token,
                body=order_payload,
                extra_headers={"Idempotency-Key": idem_key},
            )
            assert_status(s2, 200, "POST /orders duplikat Idempotency-Key", b2)
            if b2["order"]["orderId"] != order_id:
                raise TestFailure("Idempotency-Key menghasilkan orderId berbeda!")

            final_order = poll_order_status(base, order_id, user_token)
            if final_order.get("status") != "CONFIRMED":
                raise TestFailure(f"Expected CONFIRMED, got {final_order}")

            s3, b3 = http_request("GET", f"{base}/users/me/orders", token=user_token)
            assert_status(s3, 200, "GET /users/me/orders", b3)
            ids = {o.get("orderId") for o in b3.get("orders", [])}
            if order_id not in ids:
                raise TestFailure(f"Order {order_id} tidak ditemukan di /users/me/orders")

            quota = get_category_quota(base, event_id, category_id)
            if quota != 2:
                raise TestFailure(f"Expected availableQuota=2 setelah 1 order CONFIRMED, got {quota}")
            return order_id

        first_order_id = step("5. Order + Idempotency-Key + SQS Polling + Cek Kuota", test_order_and_idempotency)

        # 6. Optional IDOR test if USER2_TOKEN is provided
        if user2_token:
            def test_idor() -> None:
                s, b = http_request("GET", f"{base}/orders/{first_order_id}", token=user2_token)
                assert_status(s, 403, "GET /orders/{orderId} oleh user lain (IDOR)", b)

            step("6. Keamanan IDOR (User lain ditolak 403)", test_idor)
        else:
            print("[SKIP] 6. Keamanan IDOR (set --user2-token / E2E_USER2_TOKEN untuk menguji)")

        # 7. Cancel order & verify quota restored
        def test_cancel_restore_quota() -> None:
            s, b = http_request("POST", f"{base}/orders/{first_order_id}/cancel", token=user_token)
            assert_status(s, 200, f"POST /orders/{first_order_id}/cancel", b)
            if b.get("order", {}).get("status") != "CANCELLED":
                raise TestFailure(f"Expected CANCELLED, got {b}")

            quota = get_category_quota(base, event_id, category_id)
            if quota != 3:
                raise TestFailure(f"Expected availableQuota kembali ke 3, got {quota}")

        step("7. Pembatalan Order & Pemulihan Kuota Atomik", test_cancel_restore_quota)

        # 8. Concurrency / Anti-Overselling test: 5 parallel requests for 3 remaining tickets
        def test_concurrency_anti_overselling() -> list[str]:
            def place_one(idx: int) -> str:
                s, b = http_request(
                    "POST",
                    f"{base}/orders",
                    token=user_token,
                    body={"eventId": event_id, "categoryId": category_id, "quantity": 1},
                    extra_headers={"Idempotency-Key": f"race-{idx}-{uuid.uuid4()}"},
                )
                assert_status(s, 202, f"Parallel POST /orders #{idx}", b)
                return b["order"]["orderId"]

            order_ids: list[str] = []
            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = [pool.submit(place_one, i) for i in range(5)]
                for fut in as_completed(futures):
                    order_ids.append(fut.result())

            confirmed_ids: list[str] = []
            failed_ids: list[str] = []
            for oid in order_ids:
                res = poll_order_status(base, oid, user_token)
                if res["status"] == "CONFIRMED":
                    confirmed_ids.append(oid)
                elif res["status"] == "FAILED":
                    failed_ids.append(oid)

            if len(confirmed_ids) != 3 or len(failed_ids) != 2:
                raise TestFailure(
                    f"Anti-overselling gagal! CONFIRMED={len(confirmed_ids)}, FAILED={len(failed_ids)}"
                )

            quota = get_category_quota(base, event_id, category_id)
            if quota != 0:
                raise TestFailure(f"Expected availableQuota=0, got {quota}")
            return confirmed_ids

        confirmed_ids = step(
            "8. Konkurensi / Anti-Overselling (5 paralel vs kuota 3)",
            test_concurrency_anti_overselling,
        )

        # 9. Payment simulation & double-pay prevention
        def test_payment_flow() -> None:
            target_order = confirmed_ids[0]
            s1, b1 = http_request("POST", f"{base}/orders/{target_order}/pay", token=user_token)
            assert_status(s1, 200, f"POST /orders/{target_order}/pay", b1)
            paid_order = b1.get("order", {})
            if paid_order.get("status") != "PAID" or not str(paid_order.get("ticketCode", "")).startswith("TIX-"):
                raise TestFailure(f"Invalid PAID response: {b1}")

            # Double pay should be rejected
            s2, b2 = http_request("POST", f"{base}/orders/{target_order}/pay", token=user_token)
            assert_status(s2, (400, 409), "Double payment harus ditolak", b2)

        step("9. Simulasi Pembayaran (PAID + ticketCode) & Cegah Double Pay", test_payment_flow)

        print(f"\nSEMUA PENGUJIAN SELESAI: {passed} langkah berhasil!")

    finally:
        # Cleanup: mark test event as ENDED so it doesn't stay ON_SALE
        if created_event_id:
            try:
                http_request(
                    "PUT",
                    f"{base}/admin/events/{created_event_id}",
                    token=admin_token,
                    body={"status": "ENDED"},
                )
                print(f"[CLEANUP] Event uji {created_event_id} diubah ke status ENDED.")
            except Exception as exc:
                print(f"[WARN] Gagal cleanup event {created_event_id}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="E2E Automated API Test for Ticketfaster")
    parser.add_argument(
        "--api-endpoint",
        default=os.environ.get("E2E_API_ENDPOINT", ""),
        help="Base URL API Gateway (atau env E2E_API_ENDPOINT)",
    )
    parser.add_argument(
        "--admin-token",
        default=os.environ.get("E2E_ADMIN_TOKEN", ""),
        help="Cognito IdToken untuk user grup Admin (atau env E2E_ADMIN_TOKEN)",
    )
    parser.add_argument(
        "--user-token",
        default=os.environ.get("E2E_USER_TOKEN", ""),
        help="Cognito IdToken untuk user biasa (atau env E2E_USER_TOKEN)",
    )
    parser.add_argument(
        "--user2-token",
        default=os.environ.get("E2E_USER2_TOKEN", ""),
        help="Opsional: Cognito IdToken user kedua untuk uji IDOR (atau env E2E_USER2_TOKEN)",
    )
    args = parser.parse_args()

    if not args.api_endpoint or not args.admin_token or not args.user_token:
        print(
            "Error: --api-endpoint, --admin-token, dan --user-token wajib diisi "
            "(via argumen CLI atau environment variable E2E_*).",
            file=sys.stderr,
        )
        return 2

    try:
        run_tests(
            api_endpoint=args.api_endpoint,
            admin_token=args.admin_token,
            user_token=args.user_token,
            user2_token=args.user2_token or None,
        )
        return 0
    except TestFailure as exc:
        print(f"\n[FAIL] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
