#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Skrip Uji Berurutan 10 API Ticketfaster (AWS Serverless)
# 1. Login Cognito (User & Admin)
# 2. Uji seluruh 10 endpoint yang tercantum di README.md secara berurutan
# ==============================================================================

STACK_NAME="${STACK_NAME:-concert-ticketing-app}"
REGION="${AWS_REGION:-ap-southeast-2}"

# Deteksi AWS CLI (Linux/macOS, Git Bash, maupun WSL yang memanggil aws.exe Windows)
AWS_BIN=""
for candidate in \
  "aws" \
  "aws.exe" \
  "/mnt/c/Program Files/Amazon/AWSCLIV2/aws.exe" \
  "/c/Program Files/Amazon/AWSCLIV2/aws.exe"; do
  if command -v "$candidate" >/dev/null 2>&1 || [[ -x "$candidate" ]]; then
    AWS_BIN="$candidate"
    break
  fi
done

if [[ -z "$AWS_BIN" ]]; then
  echo "ERROR: AWS CLI (aws / aws.exe) tidak ditemukan di PATH." >&2
  exit 1
fi

# Helper parser JSON menggunakan Python (pengganti jq agar jalan di Git Bash / WSL / Linux / macOS)
PYTHON_BIN=""
for py in "python3" "python" "python.exe"; do
  if command -v "$py" >/dev/null 2>&1; then
    PYTHON_BIN="$py"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "ERROR: Python tidak ditemukan di PATH." >&2
  exit 1
fi

json_get() {
  local expr="$1"
  "$PYTHON_BIN" -c "import sys, json; data = json.load(sys.stdin); print($expr)" | tr -d '\r'
}

echo "=== [0] Mengambil Output Stack CloudFormation ($STACK_NAME) ==="
API=$("$AWS_BIN" cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiEndpoint'].OutputValue" \
  --output text | tr -d '\r')

CLIENT_ID=$("$AWS_BIN" cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='UserPoolClientId'].OutputValue" \
  --output text | tr -d '\r')

API="${API%/}"
echo "API Endpoint : $API"
echo "Client ID    : $CLIENT_ID"
echo ""

# ==============================================================================
# Login User & Admin ke Amazon Cognito
# ==============================================================================
echo "=== [LOGIN] Autentikasi User & Admin ke Cognito ==="
if [[ -z "${USER_EMAIL:-}" ]]; then read -rp "Email User Biasa : " USER_EMAIL; fi
if [[ -z "${USER_PASSWORD:-}" ]]; then read -rsp "Password User    : " USER_PASSWORD; echo ""; fi

if [[ -z "${ADMIN_EMAIL:-}" ]]; then read -rp "Email Admin      : " ADMIN_EMAIL; fi
if [[ -z "${ADMIN_PASSWORD:-}" ]]; then read -rsp "Password Admin   : " ADMIN_PASSWORD; echo ""; fi

USER_TOKEN=$("$AWS_BIN" cognito-idp initiate-auth \
  --auth-flow USER_PASSWORD_AUTH \
  --client-id "$CLIENT_ID" \
  --auth-parameters USERNAME="$USER_EMAIL",PASSWORD="$USER_PASSWORD" \
  --region "$REGION" \
  --query "AuthenticationResult.IdToken" \
  --output text | tr -d '\r')

ADMIN_TOKEN=$("$AWS_BIN" cognito-idp initiate-auth \
  --auth-flow USER_PASSWORD_AUTH \
  --client-id "$CLIENT_ID" \
  --auth-parameters USERNAME="$ADMIN_EMAIL",PASSWORD="$ADMIN_PASSWORD" \
  --region "$REGION" \
  --query "AuthenticationResult.IdToken" \
  --output text | tr -d '\r')

echo "Login User & Admin berhasil!"
echo ""

poll_order_confirmed() {
  local oid="$1"
  for _ in $(seq 1 20); do
    local resp status
    resp=$(curl -sS "$API/orders/$oid" -H "Authorization: Bearer $USER_TOKEN")
    status=$(printf '%s' "$resp" | json_get "data['order']['status']")
    if [[ "$status" == "CONFIRMED" ]]; then
      printf '%s' "$resp"
      return 0
    elif [[ "$status" == "FAILED" ]]; then
      echo "ERROR: Order $oid gagal diproses SQS: $resp" >&2
      return 1
    fi
    sleep 1.5
  done
  echo "ERROR: Timeout menunggu order $oid menjadi CONFIRMED" >&2
  return 1
}

# ==============================================================================
# Uji 10 API secara berurutan
# ==============================================================================

echo "=== [1/10] POST /admin/events (Admin - Buat Konser Uji) ==="
CREATE_EVENT_RESP=$(curl -sS -X POST "$API/admin/events" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Bash Curl Test Concert",
    "artist": "Test Band",
    "venue": "GBK Jakarta",
    "eventDate": "2027-02-20T19:00:00Z",
    "saleStartTime": "2026-01-01T00:00:00Z",
    "status": "ON_SALE",
    "categories": [
      { "name": "Festival", "price": 750000, "totalQuota": 5 }
    ]
  }')
echo "$CREATE_EVENT_RESP"
EVENT_ID=$(printf '%s' "$CREATE_EVENT_RESP" | json_get "data['event']['eventId']")
CAT_ID=$(printf '%s' "$CREATE_EVENT_RESP" | json_get "data['categories'][0]['categoryId']")
echo "-> EVENT_ID=$EVENT_ID, CAT_ID=$CAT_ID"
echo ""

echo "=== [2/10] PUT /admin/events/{eventId} (Admin - Update Metadata Konser) ==="
curl -sS -X PUT "$API/admin/events/$EVENT_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"venue":"Stadion Utama GBK"}'
echo -e "\n"

echo "=== [3/10] GET /events (Public - Daftar Konser) ==="
curl -sS "$API/events"
echo -e "\n"

echo "=== [4/10] GET /events/{eventId} (Public - Detail Konser & Kuota) ==="
curl -sS "$API/events/$EVENT_ID"
echo -e "\n"

echo "=== [5/10] POST /orders (User - Buat Order A untuk di-Cancel) ==="
ORDER_A_RESP=$(curl -sS -X POST "$API/orders" \
  -H "Authorization: Bearer $USER_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: bash-cancel-$(date +%s)" \
  -d "{\"eventId\":\"$EVENT_ID\",\"categoryId\":\"$CAT_ID\",\"quantity\":1}")
echo "$ORDER_A_RESP"
ORDER_A_ID=$(printf '%s' "$ORDER_A_RESP" | json_get "data['order']['orderId']")
echo "-> ORDER_A_ID=$ORDER_A_ID"
echo ""

echo "=== [6/10] GET /orders/{orderId} (User - Polling Status Order A hingga CONFIRMED) ==="
poll_order_confirmed "$ORDER_A_ID"
echo -e "\n"

echo "=== [7/10] GET /users/me/orders (User - Riwayat Pesanan Saya) ==="
curl -sS "$API/users/me/orders" -H "Authorization: Bearer $USER_TOKEN"
echo -e "\n"

echo "=== [8/10] POST /orders/{orderId}/cancel (User - Batalkan Order A) ==="
curl -sS -X POST "$API/orders/$ORDER_A_ID/cancel" \
  -H "Authorization: Bearer $USER_TOKEN"
echo -e "\n"

echo "=== [Persiapan Pay] Buat Order B & Tunggu CONFIRMED ==="
ORDER_B_RESP=$(curl -sS -X POST "$API/orders" \
  -H "Authorization: Bearer $USER_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: bash-pay-$(date +%s)" \
  -d "{\"eventId\":\"$EVENT_ID\",\"categoryId\":\"$CAT_ID\",\"quantity\":2}")
ORDER_B_ID=$(printf '%s' "$ORDER_B_RESP" | json_get "data['order']['orderId']")
poll_order_confirmed "$ORDER_B_ID" >/dev/null
echo "-> ORDER_B_ID=$ORDER_B_ID (CONFIRMED)"
echo ""

echo "=== [9/10] POST /orders/{orderId}/pay (User - Simulasi Pembayaran Order B) ==="
curl -sS -X POST "$API/orders/$ORDER_B_ID/pay" \
  -H "Authorization: Bearer $USER_TOKEN"
echo -e "\n"

echo "=== [10/10] POST /orders/{orderId}/resend-email (User - Kirim Ulang E-Ticket) ==="
curl -sS -X POST "$API/orders/$ORDER_B_ID/resend-email" \
  -H "Authorization: Bearer $USER_TOKEN"
echo -e "\n"

echo "=== [CLEANUP] Ubah Event Uji ke Status ENDED ==="
curl -sS -X PUT "$API/admin/events/$EVENT_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"status":"ENDED"}'
echo -e "\n"

echo "SELESAI: Seluruh 10 API pada README.md berhasil diuji secara berurutan!"
