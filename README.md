# Sistem Ticketing Konser Serverless (AWS)

Aplikasi pemesanan tiket konser berbasis *cloud-native* menggunakan arsitektur **Event-Driven Serverless** di **Amazon Web Services (AWS)** (region `ap-southeast-2` / Sydney). Proyek ini dirancang untuk menangani lonjakan trafik ekstrem (*spiky workload* / *ticket war*) secara otomatis (*auto-scaling*), menjaga konsistensi stok tiket agar tidak terjadi *overselling*, serta mengoptimalkan biaya dengan model *pay-per-use*.

- **Infrastructure as Code:** AWS SAM ([`backend/template.yaml`](backend/template.yaml))
- **Backend:** Python 3.13 (`boto3`, `segno`) pada AWS Lambda
- **Frontend:** React 19 + Vite + TypeScript ([`frontend/`](frontend/))

---

## Diagram Arsitektur

<img width="982" height="592" alt="aws-diag-padding drawio" src="https://github.com/user-attachments/assets/31b8cc5b-c5e9-40ff-ad65-816682958e5e" />

---

## Daftar Layanan AWS yang Digunakan

| Lapisan | Layanan AWS | Resource / Konfigurasi Utama (`template.yaml`) | Peran dalam Sistem |
| :--- | :--- | :--- | :--- |
| **Static Hosting** | **Amazon S3** | `FrontendBucket` (privat penuh dengan `PublicAccessBlockConfiguration` & `FrontendBucketPolicy` khusus CloudFront) | Menyimpan aset statis hasil build React + Vite (`dist/`). |
| **CDN & Edge Security** | **Amazon CloudFront** | `FrontendDistribution` (`PriceClass_200`, `redirect-to-https`, `FrontendOAC` SigV4, fallback `403/404 -> /index.html`) | Mendistribusikan aplikasi frontend secara global via HTTPS dengan latensi rendah dan akses aman ke S3 melalui Origin Access Control (OAC). |
| **Autentikasi & Otorisasi** | **Amazon Cognito** | `ConcertUserPool` (login via email, auto-verified email), `ConcertUserPoolClient`, grup `Admin` (`CognitoAdminGroup`) | Mengelola registrasi, autentikasi pengguna (`USER_PASSWORD_AUTH`, `USER_SRP_AUTH`, `REFRESH_TOKEN`), serta penerbitan JWT & kontrol akses berbasis grup. |
| **API Gateway** | **Amazon API Gateway (HTTP API)** | `TicketHttpApi` dengan `CognitoAuthorizer` (JWT) dan konfigurasi CORS (`GET`, `POST`, `PUT`, `OPTIONS`) | Menjadi pintu masuk API backend, memvalidasi token JWT Cognito sebelum meneruskan request ke Lambda. |
| **Compute** | **AWS Lambda** | 6 fungsi Python 3.13 (`x86_64`, 256 MB): `EventsHandlerFunction`, `AdminHandlerFunction`, `OrdersHandlerFunction`, `OrderProcessorFunction`, `OrderExpirerFunction`, `PaymentHandlerFunction` | Menjalankan logika bisnis secara terpisah (*single-responsibility*) dengan kebijakan IAM *least-privilege* per fungsi. |
| **Message Queue** | **Amazon SQS (+ DLQ)** | `OrdersQueue` (`VisibilityTimeout: 60s`, `maxReceiveCount: 3`) dan `OrdersDLQ` (retensi 14 hari) | Menampung antrean pesanan saat trafik tinggi (*queue-based load leveling*) dan mengisolasi pesan gagal ke Dead-Letter Queue. |
| **Database NoSQL** | **Amazon DynamoDB** | Mode `PAY_PER_REQUEST` untuk `EventsTable`, `TicketCategoriesTable`, dan `OrdersTable` (GSI: `UserOrdersIndex` & `StatusExpiresIndex`) | Menyimpan data konser, kategori & kuota tiket, serta pesanan dengan dukungan transaksi atomik (`TransactWriteItems`) untuk mencegah *overselling*. |
| **Scheduler** | **Amazon EventBridge** | Aturan jadwal `rate(2 minutes)` pada `OrderExpirerFunction` | Memicu pelepasan kuota tiket otomatis untuk pesanan berstatus `CONFIRMED` yang melewati batas waktu pembayaran 15 menit. |
| **Email Service** | **Amazon SES** | `ses:SendEmail` & `ses:SendRawEmail` pada `PaymentHandlerFunction` (opsional via parameter `SesSenderEmail`) | Mengirimkan email e-ticket (HTML, teks, serta QR Code PNG) kepada pembeli setelah pembayaran berhasil atau saat permintaan kirim ulang email. |

---

## Daftar Endpoint API

Seluruh endpoint dilayani melalui `TicketHttpApi` (`https://{apiId}.execute-api.ap-southeast-2.amazonaws.com`).

### 1. Public Endpoints (Tanpa Autentikasi)

| Method | Path | Fungsi Lambda | Deskripsi |
| :--- | :--- | :--- | :--- |
| `GET` | `/events` | `EventsHandlerFunction` | Mengambil daftar seluruh konser yang tersedia (diurutkan berdasarkan `eventDate`). |
| `GET` | `/events/{eventId}` | `EventsHandlerFunction` | Mengambil detail satu konser beserta daftar kategori tiket dan `availableQuota` terkini. |

### 2. Authenticated User Endpoints (Wajib Bearer JWT Cognito)

| Method | Path | Fungsi Lambda | Deskripsi |
| :--- | :--- | :--- | :--- |
| `POST` | `/orders` | `OrdersHandlerFunction` | Mengajukan pemesanan tiket (1–4 tiket; mendukung header `Idempotency-Key`). Memvalidasi `status == ON_SALE` & `now >= saleStartTime`, mencatat order `PENDING`, mengirim pesan ke SQS, dan mengembalikan `202 Accepted`. |
| `GET` | `/orders/{orderId}` | `OrdersHandlerFunction` | Mengambil detail dan status pesanan (digunakan untuk *polling* hasil pemrosesan antrean SQS). Hanya dapat diakses oleh pemilik order (`order.userId == jwt.sub`). |
| `GET` | `/users/me/orders` | `OrdersHandlerFunction` | Mengambil seluruh riwayat pesanan milik pengguna yang sedang login melalui GSI `UserOrdersIndex`. |
| `POST` | `/orders/{orderId}/cancel` | `OrdersHandlerFunction` | Membatalkan pesanan berstatus `CONFIRMED` secara manual milik pengguna dan mengembalikan `availableQuota` secara atomik via `TransactWriteItems`. |
| `POST` | `/orders/{orderId}/pay` | `PaymentHandlerFunction` | Memproses simulasi pembayaran untuk pesanan `CONFIRMED` sebelum `expiresAt`, menghasilkan `ticketCode` (`TIX-...`), mengubah status ke `PAID`, serta mengirim e-ticket via Amazon SES. |
| `POST` | `/orders/{orderId}/resend-email` | `PaymentHandlerFunction` | Mengirim ulang email e-ticket beserta QR Code via Amazon SES untuk pesanan yang sudah berstatus `PAID`. |

### 3. Admin Endpoints (Wajib Bearer JWT Cognito + Grup `Admin`)

| Method | Path | Fungsi Lambda | Deskripsi |
| :--- | :--- | :--- | :--- |
| `POST` | `/admin/events` | `AdminHandlerFunction` | Membuat konser baru beserta kategori tiketnya secara atomik menggunakan `TransactWriteItems`. |
| `PUT` | `/admin/events/{eventId}` | `AdminHandlerFunction` | Memperbarui metadata atau status konser (`UPCOMING`, `ON_SALE`, `ENDED`). |
