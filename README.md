# Sistem Ticketing Konser Serverless (AWS)

Aplikasi pemesanan tiket konser berbasis _cloud-native_ menggunakan arsitektur **Event-Driven Serverless** di **Amazon Web Services (AWS)** (region `ap-southeast-2` / Sydney). Proyek ini dirancang untuk menangani lonjakan trafik ekstrem (_spiky workload_ / _ticket war_) secara otomatis (_auto-scaling_), menjaga konsistensi stok tiket agar tidak terjadi _overselling_, serta mengoptimalkan biaya dengan model _pay-per-use_.

- **Infrastructure as Code:** AWS SAM ([`backend/template.yaml`](backend/template.yaml))
- **Backend:** Python 3.13 (`boto3`, `segno`) pada AWS Lambda
- **Frontend:** React 19 + Vite + TypeScript ([`frontend/`](frontend/))

---

## Diagram Arsitektur

<img width="982" height="592" alt="aws-diag-padding drawio" src="https://github.com/user-attachments/assets/31b8cc5b-c5e9-40ff-ad65-816682958e5e" />

---

## Daftar Layanan AWS yang Digunakan

| Lapisan                     | Layanan AWS                       | Resource / Konfigurasi Utama (`template.yaml`)                                                                                                                                                | Peran dalam Sistem                                                                                                                                       |
| :-------------------------- | :-------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Static Hosting**          | **Amazon S3**                     | `FrontendBucket` (privat penuh dengan `PublicAccessBlockConfiguration` & `FrontendBucketPolicy` khusus CloudFront)                                                                            | Menyimpan aset statis hasil build React + Vite (`dist/`).                                                                                                |
| **CDN & Edge Security**     | **Amazon CloudFront**             | `FrontendDistribution` (`PriceClass_200`, `redirect-to-https`, `FrontendOAC` SigV4, fallback `403/404 -> /index.html`)                                                                        | Mendistribusikan aplikasi frontend secara global via HTTPS dengan latensi rendah dan akses aman ke S3 melalui Origin Access Control (OAC).               |
| **Autentikasi & Otorisasi** | **Amazon Cognito**                | `ConcertUserPool` (login via email, auto-verified email), `ConcertUserPoolClient`, grup `Admin` (`CognitoAdminGroup`)                                                                         | Mengelola registrasi, autentikasi pengguna (`USER_PASSWORD_AUTH`, `USER_SRP_AUTH`, `REFRESH_TOKEN`), serta penerbitan JWT & kontrol akses berbasis grup. |
| **API Gateway**             | **Amazon API Gateway (HTTP API)** | `TicketHttpApi` dengan `CognitoAuthorizer` (JWT) dan konfigurasi CORS (`GET`, `POST`, `PUT`, `OPTIONS`)                                                                                       | Menjadi pintu masuk API backend, memvalidasi token JWT Cognito sebelum meneruskan request ke Lambda.                                                     |
| **Compute**                 | **AWS Lambda**                    | 6 fungsi Python 3.13 (`x86_64`, 256 MB): `EventsHandlerFunction`, `AdminHandlerFunction`, `OrdersHandlerFunction`, `OrderProcessorFunction`, `OrderExpirerFunction`, `PaymentHandlerFunction` | Menjalankan logika bisnis secara terpisah (_single-responsibility_) dengan kebijakan IAM _least-privilege_ per fungsi.                                   |
| **Message Queue**           | **Amazon SQS (+ DLQ)**            | `OrdersQueue` (`VisibilityTimeout: 60s`, `maxReceiveCount: 3`) dan `OrdersDLQ` (retensi 14 hari)                                                                                              | Menampung antrean pesanan saat trafik tinggi (_queue-based load leveling_) dan mengisolasi pesan gagal ke Dead-Letter Queue.                             |
| **Database NoSQL**          | **Amazon DynamoDB**               | Mode `PAY_PER_REQUEST` untuk `EventsTable`, `TicketCategoriesTable`, dan `OrdersTable` (GSI: `UserOrdersIndex` & `StatusExpiresIndex`)                                                        | Menyimpan data konser, kategori & kuota tiket, serta pesanan dengan dukungan transaksi atomik (`TransactWriteItems`) untuk mencegah _overselling_.       |
| **Scheduler**               | **Amazon EventBridge**            | Aturan jadwal `rate(2 minutes)` pada `OrderExpirerFunction`                                                                                                                                   | Memicu pelepasan kuota tiket otomatis untuk pesanan berstatus `CONFIRMED` yang melewati batas waktu pembayaran 15 menit.                                 |
| **Email Service**           | **Amazon SES**                    | `ses:SendEmail` & `ses:SendRawEmail` pada `PaymentHandlerFunction` (opsional via parameter `SesSenderEmail`)                                                                                  | Mengirimkan email e-ticket (HTML, teks, serta QR Code PNG) kepada pembeli setelah pembayaran berhasil atau saat permintaan kirim ulang email.            |

---

## Daftar Endpoint API

Seluruh endpoint dilayani melalui `TicketHttpApi` (`https://{apiId}.execute-api.ap-southeast-2.amazonaws.com`).

### 1. Public Endpoints (Tanpa Autentikasi)

| Method | Path                | Fungsi Lambda           | Deskripsi                                                                                |
| :----- | :------------------ | :---------------------- | :--------------------------------------------------------------------------------------- |
| `GET`  | `/events`           | `EventsHandlerFunction` | Mengambil daftar seluruh konser yang tersedia (diurutkan berdasarkan `eventDate`).       |
| `GET`  | `/events/{eventId}` | `EventsHandlerFunction` | Mengambil detail satu konser beserta daftar kategori tiket dan `availableQuota` terkini. |

### 2. Authenticated User Endpoints (Wajib Bearer JWT Cognito)

| Method | Path                             | Fungsi Lambda            | Deskripsi                                                                                                                                                                                                                |
| :----- | :------------------------------- | :----------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `POST` | `/orders`                        | `OrdersHandlerFunction`  | Mengajukan pemesanan tiket (1–4 tiket; mendukung header `Idempotency-Key`). Memvalidasi `status == ON_SALE` & `now >= saleStartTime`, mencatat order `PENDING`, mengirim pesan ke SQS, dan mengembalikan `202 Accepted`. |
| `GET`  | `/orders/{orderId}`              | `OrdersHandlerFunction`  | Mengambil detail dan status pesanan (digunakan untuk _polling_ hasil pemrosesan antrean SQS). Hanya dapat diakses oleh pemilik order (`order.userId == jwt.sub`).                                                        |
| `GET`  | `/users/me/orders`               | `OrdersHandlerFunction`  | Mengambil seluruh riwayat pesanan milik pengguna yang sedang login melalui GSI `UserOrdersIndex`.                                                                                                                        |
| `POST` | `/orders/{orderId}/cancel`       | `OrdersHandlerFunction`  | Membatalkan pesanan berstatus `CONFIRMED` secara manual milik pengguna dan mengembalikan `availableQuota` secara atomik via `TransactWriteItems`.                                                                        |
| `POST` | `/orders/{orderId}/pay`          | `PaymentHandlerFunction` | Memproses simulasi pembayaran untuk pesanan `CONFIRMED` sebelum `expiresAt`, menghasilkan `ticketCode` (`TIX-...`), mengubah status ke `PAID`, serta mengirim e-ticket via Amazon SES.                                   |
| `POST` | `/orders/{orderId}/resend-email` | `PaymentHandlerFunction` | Mengirim ulang email e-ticket beserta QR Code via Amazon SES untuk pesanan yang sudah berstatus `PAID`.                                                                                                                  |

### 3. Admin Endpoints (Wajib Bearer JWT Cognito + Grup `Admin`)

| Method | Path                      | Fungsi Lambda          | Deskripsi                                                                                     |
| :----- | :------------------------ | :--------------------- | :-------------------------------------------------------------------------------------------- |
| `POST` | `/admin/events`           | `AdminHandlerFunction` | Membuat konser baru beserta kategori tiketnya secara atomik menggunakan `TransactWriteItems`. |
| `PUT`  | `/admin/events/{eventId}` | `AdminHandlerFunction` | Memperbarui metadata atau status konser (`UPCOMING`, `ON_SALE`, `ENDED`).                     |

---

## Langkah-Langkah Deployment

### Prasyarat

Pastikan perangkat Anda sudah terpasang dan terkonfigurasi:

- **Git**
- **AWS CLI v2** (sudah login/terkonfigurasi dengan kredensial AWS yang memiliki izin deploy CloudFormation/SAM, S3, CloudFront, dan Cognito)
- **AWS SAM CLI**
- **Python 3.13** (atau Docker jika menggunakan `sam build --use-container`)
- **Node.js & npm**

### 1. Clone Repositori

```bash
git clone https://github.com/RakanSewon/Ticketfaster.git
cd Ticketfaster
```

### 2. Deploy Backend & Infrastruktur (AWS SAM)

Masuk ke direktori `backend`, lakukan build, lalu deploy menggunakan konfigurasi default pada [`backend/samconfig.toml`](backend/samconfig.toml) (stack `concert-ticketing-app` di region `ap-southeast-2`):

```bash
cd backend
sam build
sam deploy
```

> **Catatan (Opsional — Amazon SES):** Jika ingin mengaktifkan pengiriman email e-ticket, pastikan alamat email pengirim sudah terverifikasi di Amazon SES (`ap-southeast-2`), lalu jalankan:
>
> ```bash
> sam deploy --parameter-overrides SesSenderEmail=email-anda@domain.com
> ```

Setelah deployment selesai, catat nilai **Outputs** yang ditampilkan (atau ambil ulang dengan perintah berikut):

```bash
aws cloudformation describe-stacks \
  --stack-name concert-ticketing-app \
  --region ap-southeast-2 \
  --query "Stacks[0].Outputs"
```

Outputs yang dibutuhkan untuk langkah selanjutnya:

- `ApiEndpoint`
- `UserPoolId`
- `UserPoolClientId`
- `FrontendBucketName`
- `CloudFrontDistributionId`
- `CloudFrontUrl`

### 3. Konfigurasi & Build Frontend

Masuk ke direktori `frontend`, salin [`frontend/.env.example`](frontend/.env.example) menjadi `.env`, lalu isi sesuai nilai outputs SAM:

```bash
cd ../frontend
cp .env.example .env
```

Edit file `frontend/.env`:

```env
VITE_API_ENDPOINT=<nilai-ApiEndpoint>
VITE_AWS_REGION=ap-southeast-2
VITE_COGNITO_CLIENT_ID=<nilai-UserPoolClientId>
```

Install dependensi dan build aplikasi React + Vite ke direktori `dist/`:

```bash
npm install
npm run build
```

### 4. Upload Frontend ke S3 & Invalidasi Cache CloudFront

Unggah hasil build `dist/` ke bucket S3 yang dibuat oleh SAM, lalu buat invalidasi cache CloudFront agar pembaruan langsung tersaji:

```bash
aws s3 sync dist/ s3://<nilai-FrontendBucketName> --delete --region ap-southeast-2
aws cloudfront create-invalidation --distribution-id <nilai-CloudFrontDistributionId> --paths "/*"
```

### 5. Menambahkan User ke Grup Admin (Opsional)

Untuk dapat mengakses endpoint admin (`POST /admin/events` dan `PUT /admin/events/{eventId}`), daftarkan akun terlebih dahulu melalui aplikasi, lalu masukkan user tersebut ke grup `Admin` di Amazon Cognito:

```bash
aws cognito-idp admin-add-user-to-group \
  --user-pool-id <nilai-UserPoolId> \
  --username <email-admin> \
  --group-name Admin \
  --region ap-southeast-2
```

### 6. Menjalankan & Mengakses Aplikasi

- **Produksi (AWS CloudFront):** Buka URL yang tertera pada output `CloudFrontUrl` (`https://<domain>.cloudfront.net`) di browser.
- **Lokal (Development Frontend):** Dari direktori `frontend/`, jalankan:
  ```bash
  npm run dev
  ```
---

## Cleanup

Kosongkan bucket S3 frontend lalu hapus seluruh stack SAM (`S3`, `CloudFront`, `Cognito`, `API Gateway`, `Lambda`, `SQS`, `DynamoDB`, dan `EventBridge`):

```bash
FRONTEND_BUCKET=$(aws cloudformation describe-stacks \
  --stack-name concert-ticketing-app \
  --region ap-southeast-2 \
  --query "Stacks[0].Outputs[?OutputKey=='FrontendBucketName'].OutputValue" \
  --output text)

aws s3 rm "s3://${FRONTEND_BUCKET}" --recursive --region ap-southeast-2
sam delete --stack-name concert-ticketing-app --region ap-southeast-2 --no-prompts
```

> **Opsional:** Jika menggunakan Amazon SES, hapus verifikasi email dengan `aws ses delete-identity --identity <email-anda@domain.com> --region ap-southeast-2`.
