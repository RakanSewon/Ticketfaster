# Dokumentasi Arsitektur Cloud: Sistem Ticketing Konser Serverless (AWS)

Dokumen ini menjelaskan arsitektur *cloud-native* aktual dari aplikasi **Sistem Ticketing Konser Serverless** yang dibangun di atas **Amazon Web Services (AWS)**. Dokumentasi disusun berdasarkan implementasi Infrastructure as Code (IaC) pada [template.yaml](file:///D:/kuliah/cloud/backend/template.yaml), konfigurasi deployment pada [samconfig.toml](file:///D:/kuliah/cloud/backend/samconfig.toml), kode *backend* Python (`backend/src/`), serta aplikasi *frontend* React + Vite (`frontend/src/`).

---

## 1. Ringkasan Eksekutif & Tujuan Arsitektur

Aplikasi pemesanan tiket konser memiliki karakteristik beban kerja yang sangat fluktuatif (*spiky workload*): trafik dapat melonjak drastis dalam hitungan detik saat periode penjualan dibuka (*ticket war*), lalu turun mendekati nol di luar jadwal penjualan. Untuk menjawab tantangan tersebut, sistem ini dirancang dengan arsitektur **Event-Driven Serverless** di region **`ap-southeast-2` (Sydney)** dengan fokus pada empat tujuan utama:

1. **Elastisitas & Auto-Scaling Otomatis:** Seluruh lapisan komputasi (Lambda, API Gateway), antrean (SQS), dan penyimpanan (DynamoDB On-Demand, S3/CloudFront) menskalakan kapasitas secara otomatis tanpa perlu *provisioning* server manual.
2. **Pencegahan *Overselling* (Konsistensi Kuota):** Menggunakan antrean asinkron (**Amazon SQS**) yang dikombinasikan dengan transaksi atomik multi-tabel (**DynamoDB `TransactWriteItems`**) dan kondisi stok (`availableQuota >= :qty`) sehingga jumlah tiket terjual tidak pernah melebihi kapasitas.
3. **Resiliensi & Idempotensi:** Permintaan pemesanan dilindungi kunci idempotensi (`Idempotency-Key`), mekanisme *partial batch failure* pada SQS, serta *Dead-Letter Queue* (**DLQ**) untuk menampung pesan yang gagal diproses setelah 3 kali percobaan.
4. **Efisiensi Biaya (*Pay-Per-Use*):** Tidak ada biaya *idle* saat sistem tidak menerima trafik karena seluruh layanan menggunakan model penagihan berbasis pemakaian (*serverless*).

---

## 2. Diagram Arsitektur Sistem (End-to-End)

```mermaid
flowchart TB
    Client["Client Browser (React 19 + Vite SPA)"]

    subgraph Edge["Edge & Static Hosting"]
        CF["Amazon CloudFront (PriceClass_200, HTTPS Redirect, OAC)"]
        S3["Amazon S3 Bucket (Private, PublicAccessBlock)"]
    end

    subgraph Auth["Identity & Access"]
        Cognito["Amazon Cognito User Pool (Email Login + Admin Group)"]
    end

    subgraph API["API Layer"]
        APIGW["Amazon API Gateway HTTP API (CORS + JWT Authorizer)"]
    end

    subgraph Compute["Compute Layer (AWS Lambda - Python 3.13, x86_64, 256 MB)"]
        L_Events["EventsHandlerFunction (GET /events*)"]
        L_Admin["AdminHandlerFunction (POST/PUT /admin/events*)"]
        L_Orders["OrdersHandlerFunction (POST /orders, GET, Cancel)"]
        L_Proc["OrderProcessorFunction (SQS Consumer, MaxConcurrency=10)"]
        L_Exp["OrderExpirerFunction (Scheduled rate 2 mins)"]
        L_Pay["PaymentHandlerFunction (POST /orders/id/pay)"]
    end

    subgraph Async["Queueing & Scheduling"]
        SQS["Amazon SQS OrdersQueue (VisibilityTimeout=60s)"]
        DLQ["Amazon SQS OrdersDLQ (Retention=14 days, maxReceiveCount=3)"]
        EB["Amazon EventBridge Schedule (rate 2 minutes)"]
    end

    subgraph Data["Database Layer (DynamoDB PAY_PER_REQUEST)"]
        DDB_Events["Events Table (PK: eventId)"]
        DDB_Cats["TicketCategories Table (PK: eventId, SK: categoryId)"]
        DDB_Orders["Orders Table (PK: orderId + 2 GSIs)"]
    end

    subgraph Messaging["Email Notification"]
        SES["Amazon SES (E-Ticket Email Delivery)"]
    end

    Client -->|"Static Assets (HTML/JS/CSS)"| CF
    CF -->|"Signed Request via OAC (SigV4)"| S3
    Client -->|"Sign Up / Sign In (USER_PASSWORD_AUTH / SRP)"| Cognito
    Client -->|"REST/JSON + Bearer JWT"| APIGW

    APIGW -.->|"Validate JWT (Issuer & Audience)"| Cognito
    APIGW -->|"Public Routes"| L_Events
    APIGW -->|"Admin Routes (Group: Admin)"| L_Admin
    APIGW -->|"Order Routes"| L_Orders
    APIGW -->|"Payment Route"| L_Pay

    L_Events --> DDB_Events
    L_Events --> DDB_Cats
    L_Admin -->|"TransactWriteItems"| DDB_Events
    L_Admin -->|"TransactWriteItems"| DDB_Cats

    L_Orders --> DDB_Events
    L_Orders --> DDB_Cats
    L_Orders -->|"PutItem PENDING / Cancel Transact"| DDB_Orders
    L_Orders -->|"SendMessage"| SQS

    SQS -->|"BatchSize=5, ReportBatchItemFailures"| L_Proc
    SQS -->|"After 3 failed receives"| DLQ
    L_Proc -->|"TransactWriteItems (Quota - Qty & CONFIRMED)"| DDB_Cats
    L_Proc -->|"TransactWriteItems"| DDB_Orders

    EB -->|"Trigger"| L_Exp
    L_Exp -->|"Query StatusExpiresIndex & Release Quota"| DDB_Orders
    L_Exp -->|"TransactWriteItems (Quota + Qty)"| DDB_Cats

    L_Pay -->|"Conditional Update (CONFIRMED -> PAID)"| DDB_Orders
    L_Pay --> DDB_Events
    L_Pay -->|"SendEmail (jika SES_SENDER_EMAIL aktif)"| SES
```

---

## 3. Komponen Layanan AWS & Alasan Pemilihan

| Lapisan | Layanan AWS | Konfigurasi Aktual (`template.yaml`) | Peran & Alasan Pemilihan |
| :--- | :--- | :--- | :--- |
| **Frontend Hosting & CDN** | **Amazon S3 + Amazon CloudFront** | Bucket privat (`BlockPublicAcls`, `BlockPublicPolicy`, `IgnorePublicAcls`, `RestrictPublicBuckets = true`), CloudFront OAC (`sigv4`), `PriceClass_200`, `redirect-to-https`, *error fallback* `403/404 -> /index.html` (HTTP 200). | Memisahkan aset statis SPA dari *backend* API. CloudFront mendistribusikan konten melalui *edge location* dengan latensi rendah, sementara OAC memastikan S3 tidak pernah terekspos langsung ke internet publik. |
| **Autentikasi & Otorisasi** | **Amazon Cognito** | `ConcertUserPool` (login via `email`, *auto-verified email*, kebijakan password min. 8 karakter dengan huruf besar, kecil, dan angka), `ConcertUserPoolClient` (`ALLOW_USER_PASSWORD_AUTH`, `ALLOW_USER_SRP_AUTH`, `ALLOW_REFRESH_TOKEN_AUTH`), serta grup `Admin`. | Mengelola identitas pengguna secara terkelola (*managed service*) termasuk penerbitan token JWT dan RBAC sederhana melalui klaim `cognito:groups`. |
| **API Layer** | **Amazon API Gateway (HTTP API)** | `TicketHttpApi` dengan `CognitoAuthorizer` (`$request.header.Authorization`) dan CORS untuk `GET`, `POST`, `PUT`, `OPTIONS` serta header `Content-Type`, `Authorization`, `Idempotency-Key`. | HTTP API dipilih dibanding REST API karena memiliki latensi lebih rendah, biaya lebih hemat (~70% lebih murah), dan validasi JWT *native* sebelum permintaan menyentuh Lambda. |
| **Compute** | **AWS Lambda** | Runtime **Python 3.13**, arsitektur `x86_64`, memori `256 MB`, timeout `10s` (default), `15s` (`PaymentHandlerFunction`), `30s` (`OrderProcessorFunction` & `OrderExpirerFunction`). | Menjalankan logika bisnis secara terisolasi (*single-responsibility functions*) dengan hak akses IAM *least-privilege* per fungsi. |
| **Queueing & Resilience** | **Amazon SQS (+ DLQ)** | `OrdersQueue` (`VisibilityTimeout: 60s`, `maxReceiveCount: 3`) terhubung ke `OrdersDLQ` (`MessageRetentionPeriod: 1209600` detik / 14 hari). | Bertindak sebagai *buffer* (*queue-based load leveling*) saat terjadi lonjakan `POST /orders`, mencegah *database throttling* dengan membatasi konkurensi pemrosesan. |
| **Database** | **Amazon DynamoDB** | Mode kapasitas **`PAY_PER_REQUEST` (On-Demand)** untuk tabel `Events`, `TicketCategories`, dan `Orders` (beserta 2 GSI). | Memberikan latensi baca/tulis satu digit milidetik dan mendukung transaksi ACID (`TransactWriteItems`) tanpa perlu mengelola *shard* atau kapasitas awal. |
| **Scheduler** | **Amazon EventBridge** | Aturan jadwal `rate(2 minutes)` yang memicu `OrderExpirerFunction`. | Menjalankan pembersihan berkala untuk pesanan `CONFIRMED` yang melewati batas waktu pembayaran 15 menit agar stok tiket segera kembali ke pasar. |
| **Notifikasi Email** | **Amazon SES** | Dipanggil oleh `PaymentHandlerFunction` menggunakan `ses:SendEmail` apabila parameter `SesSenderEmail` diisi. | Mengirimkan konfirmasi pembayaran dan kode e-ticket (`TIX-...`) dalam format teks dan HTML ke email pembeli. |

---

## 4. Rancangan Skema Database (Amazon DynamoDB)

Seluruh tabel menggunakan mode penagihan **`PAY_PER_REQUEST`** sehingga dapat menyesuaikan lonjakan *read/write* secara instan.

```mermaid
erDiagram
    EVENTS {
        string eventId PK "Hash Key (mis. EVT-XXXXXXXX)"
        string title "Judul konser"
        string artist "Nama penampil"
        string venue "Lokasi acara"
        string eventDate "Tanggal acara (ISO-8601)"
        string saleStartTime "Waktu mulai jual (ISO-8601 UTC)"
        string status "UPCOMING | ON_SALE | ENDED"
        string createdAt "Timestamp pembuatan"
    }

    TICKET_CATEGORIES {
        string eventId PK "Hash Key"
        string categoryId SK "Range Key (mis. CAT-XXXXXX)"
        string name "Nama kategori"
        number price "Harga tiket"
        number totalQuota "Kapasitas awal"
        number availableQuota "Sisa stok (diubah atomik)"
    }

    ORDERS {
        string orderId PK "Hash Key (ORD-...)"
        string userId "GSI UserOrdersIndex PK (Cognito sub)"
        string createdAt "GSI UserOrdersIndex SK (ISO-8601)"
        string status "GSI StatusExpiresIndex PK"
        number expiresAt "GSI StatusExpiresIndex SK (Epoch seconds)"
        string userEmail "Email pembeli dari JWT"
        string eventId "Referensi eventId"
        string categoryId "Referensi categoryId"
        number quantity "Jumlah tiket (1-4)"
        number totalAmount "Total harga"
        string idempotencyKey "Kunci idempotensi opsional"
        string ticketCode "Kode e-ticket (saat PAID)"
        string paidAt "Timestamp bayar (saat PAID)"
    }

    EVENTS ||--|{ TICKET_CATEGORIES : "has categories"
    EVENTS ||--o{ ORDERS : "booked in"
    TICKET_CATEGORIES ||--o{ ORDERS : "allocated to"
```

### Detail Indeks Sekunder (GSI) pada Tabel `Orders`
1. **`UserOrdersIndex`** (`PK: userId`, `SK: createdAt`, `ProjectionType: ALL`):
   Digunakan oleh `GET /users/me/orders` untuk mengambil riwayat pesanan milik satu pengguna secara terurut (`ScanIndexForward: false` untuk urutan terbaru) tanpa melakukan *table scan*.
2. **`StatusExpiresIndex`** (`PK: status`, `SK: expiresAt`, `ProjectionType: ALL`):
   Digunakan oleh `OrderExpirerFunction` untuk men-*query* pesanan dengan `status = "CONFIRMED"` dan `expiresAt <= now_epoch` secara efisien setiap 2 menit.

---

## 5. Spesifikasi API & Matriks Otorisasi

Seluruh endpoint dilayani melalui `TicketHttpApi` (`https://{apiId}.execute-api.ap-southeast-2.amazonaws.com`):

| Method & Path | Fungsi Lambda | Otorisasi | Deskripsi & Perilaku Utama |
| :--- | :--- | :--- | :--- |
| `GET /events` | `EventsHandlerFunction` | **Public** | Mengambil daftar seluruh konser (diurutkan berdasarkan `eventDate`). |
| `GET /events/{eventId}` | `EventsHandlerFunction` | **Public** | Mengambil detail satu konser beserta daftar kategori tiket dan `availableQuota` terkini. |
| `POST /admin/events` | `AdminHandlerFunction` | **JWT + Grup `Admin`** | Membuat event baru dan seluruh kategorinya secara atomik menggunakan `TransactWriteItems`. |
| `PUT /admin/events/{eventId}` | `AdminHandlerFunction` | **JWT + Grup `Admin`** | Memperbarui metadata atau status konser (`UPCOMING`, `ON_SALE`, `ENDED`). |
| `POST /orders` | `OrdersHandlerFunction` | **JWT User** | Validasi `status == ON_SALE`, `now >= saleStartTime`, `1 <= quantity <= 4`, simpan status `PENDING`, kirim pesan ke SQS, kembalikan `202 Accepted`. |
| `GET /orders/{orderId}` | `OrdersHandlerFunction` | **JWT User (Owner)** | Mengecek status pesanan (untuk *polling* hasil antrean). Memvalidasi `order.userId == sub`. |
| `GET /users/me/orders` | `OrdersHandlerFunction` | **JWT User** | Mengambil seluruh riwayat pesanan pengguna melalui GSI `UserOrdersIndex`. |
| `POST /orders/{orderId}/cancel` | `OrdersHandlerFunction` | **JWT User (Owner)** | Membatalkan pesanan `CONFIRMED` secara manual dan mengembalikan `availableQuota` via `TransactWriteItems`. |
| `POST /orders/{orderId}/pay` | `PaymentHandlerFunction` | **JWT User (Owner)** | Konfirmasi pembayaran simulasi sebelum `expiresAt`, menghasilkan `ticketCode` (`TIX-...`), mengubah status ke `PAID`, dan memicu email SES. |

---

## 6. Alur Pemrosesan Utama (*Core Workflows*)

### 6.1 Alur Pemesanan Asinkron, Idempotensi, & Pencegahan *Overselling*

Alur ini memisahkan fase penerimaan permintaan (*ingestion*) dari fase pengurangan stok (*reservation*) agar API tetap responsif meskipun ribuan pengguna memesan bersamaan.

```mermaid
sequenceDiagram
    autonumber
    actor User as Client Browser
    participant APIGW as API Gateway (JWT Auth)
    participant OrdersFn as OrdersHandlerFunction
    participant DDB as DynamoDB (Events/Cats/Orders)
    participant SQS as Amazon SQS (OrdersQueue)
    participant ProcFn as OrderProcessorFunction

    User->>APIGW: POST /orders (Bearer JWT + Idempotency-Key)
    APIGW->>OrdersFn: Forward request + JWT claims (sub, email)
    OrdersFn->>DDB: GetItem Events & TicketCategories
    Note over OrdersFn: Validasi status=ON_SALE, now >= saleStartTime, 1 <= qty <= 4
    OrdersFn->>OrdersFn: Hitung orderId deterministik (SHA-256 userId:idempotencyKey)
    OrdersFn->>DDB: PutItem Orders (status=PENDING, Condition: attribute_not_exists(orderId))
    alt Order sudah ada (Idempotency hit)
        OrdersFn-->>User: 200 OK (mengembalikan order yang sudah ada)
    else Order baru berhasil dicatat
        OrdersFn->>SQS: SendMessage {orderId, eventId, categoryId, quantity}
        OrdersFn-->>User: 202 Accepted {order: PENDING}
    end

    SQS->>ProcFn: Poll Batch (BatchSize=5, MaxConcurrency=10)
    ProcFn->>DDB: TransactWriteItems (TicketCategories: availableQuota -= qty, Orders: CONFIRMED + expiresAt)
    alt Transaksi Sukses
        Note over ProcFn,DDB: Stok berkurang atomik & order CONFIRMED (hold 15 menit)
    else TransactionCanceledException
        ProcFn->>DDB: Cek status order saat ini
        opt Masih PENDING (berarti stok habis)
            ProcFn->>DDB: UpdateItem status = FAILED_SOLD_OUT
        end
    end
```

### 6.2 Alur Pembayaran, E-Ticket SES, Pembatalan, & Kedaluwarsa Otomatis

```mermaid
sequenceDiagram
    autonumber
    actor User as Client Browser
    participant PayFn as PaymentHandlerFunction
    participant CancelFn as OrdersHandlerFunction
    participant EB as EventBridge (rate 2 mins)
    participant ExpFn as OrderExpirerFunction
    participant DDB as DynamoDB
    participant SES as Amazon SES

    alt Pembayaran sebelum 15 menit
        User->>PayFn: POST /orders/{orderId}/pay
        PayFn->>DDB: UpdateItem Orders (status=PAID, ticketCode, paidAt) jika CONFIRMED, owner=sub, expiresAt >= now
        PayFn->>SES: SendEmail (E-Ticket HTML & Text dengan ticketCode)
        PayFn-->>User: 200 OK {order: PAID, emailSent}
    else Pembatalan manual oleh pengguna
        User->>CancelFn: POST /orders/{orderId}/cancel
        CancelFn->>DDB: TransactWriteItems:<br/>1. Orders: status = CANCELLED (jika CONFIRMED)<br/>2. TicketCategories: availableQuota += qty
        CancelFn-->>User: 200 OK {order: CANCELLED}
    else Melewati batas waktu 15 menit (Auto-Expire)
        EB->>ExpFn: Trigger terjadwal setiap 2 menit
        ExpFn->>DDB: Query StatusExpiresIndex (status=CONFIRMED, expiresAt <= now)
        loop Untuk setiap order kedaluwarsa
            ExpFn->>DDB: TransactWriteItems (Orders: EXPIRED jika lewat batas waktu, TicketCategories: availableQuota += qty)
        end
    end
```

---

## 7. Pola Desain Cloud (*Cloud Design Patterns*)

1. **Queue-Based Load Leveling:** `OrdersHandlerFunction` hanya menulis status `PENDING` dan mengirim pesan ke SQS. `OrderProcessorFunction` mengonsumsi antrean dengan `BatchSize: 5` dan `MaximumConcurrency: 10`, sehingga lonjakan ribuan *request* per detik diratakan (*smoothed*) sebelum menyentuh transaksi tulis DynamoDB.
2. **Idempotent Consumer & Deterministic Keys:** Apabila *frontend* mengirim header `Idempotency-Key`, backend menghasilkan `orderId` deterministik (`ORD-` + 16 karakter awal SHA-256 dari `{userId}:{idempotencyKey}`). Dengan `ConditionExpression="attribute_not_exists(orderId)"`, klik ganda atau *network retry* tidak akan menciptakan pesanan ganda.
3. **Optimistic Concurrency & Multi-Item ACID Transaction:** Pengurangan stok (`TicketCategories`) dan perubahan status pesanan (`Orders`) dilakukan dalam satu panggilan `TransactWriteItems`. Pola yang sama diterapkan saat pembatalan manual maupun kedaluwarsa otomatis (*auto-expiry*), menjamin tidak pernah terjadi kondisi stok berkurang tanpa pesanan yang sah atau sebaliknya.
4. **Partial Batch Failure Reporting:** `OrderProcessorFunction` mengaktifkan `ReportBatchItemFailures`. Jika dalam satu *batch* (maks. 5 pesan) terdapat 1 pesan yang gagal karena error tak terduga, hanya `messageId` tersebut yang dikembalikan ke SQS untuk dicoba ulang, sementara 4 pesan sukses lainnya tidak diproses ulang.

---

## 8. Analisis AWS Well-Architected Framework

### 8.1 Security (Keamanan)
* **Zero Public S3 Exposure:** Bucket `FrontendBucket` memblokir seluruh akses publik dan hanya dapat dibaca oleh distribusi CloudFront melalui *Origin Access Control* (OAC) dengan kondisi `AWS:SourceArn`.
* **Transport Encryption:** CloudFront memaksa pengalihan HTTP ke HTTPS (`redirect-to-https`), dan seluruh komunikasi API menggunakan endpoint HTTPS API Gateway.
* **Least-Privilege IAM:** Setiap fungsi Lambda hanya diberi izin spesifik sesuai kebutuhannya (contoh: `EventsHandlerFunction` hanya memiliki `DynamoDBReadPolicy`, sedangkan `OrdersHandlerFunction` tidak memiliki izin akses ke SES).
* **Authentication & RBAC:** Validasi JWT dilakukan di *edge* API Gateway oleh `CognitoAuthorizer`, sementara otorisasi kepemilikan (`order.userId == sub`) dan peran admin (`"Admin" in cognito:groups`) divalidasi di lapisan handler.

### 8.2 Reliability (Keandalan)
* **Dead-Letter Queue (DLQ):** Pesan order yang gagal diproses sebanyak 3 kali (`maxReceiveCount: 3`) otomatis dipindahkan ke `OrdersDLQ` dan disimpan selama 14 hari untuk investigasi atau *replay*.
* **Self-Healing Quota:** Jika pengguna gagal menyelesaikan pembayaran dalam 900 detik (15 menit), `OrderExpirerFunction` secara berkala memulihkan kuota tiket sehingga stok tidak terkunci selamanya.

### 8.3 Performance Efficiency (Efisiensi Performa)
* **Single-Digit Millisecond DB & Indexing:** Penggunaan GSI `UserOrdersIndex` dan `StatusExpiresIndex` menghindari operasi `Scan` yang lambat pada tabel `Orders` yang terus bertumbuh.
* **Edge Caching:** Aset statis React + Vite di-cache oleh CloudFront menggunakan kebijakan `CachingOptimized` (`Compress: true`).

### 8.4 Cost Optimization (Optimasi Biaya)
* **Serverless & On-Demand Billing:** API Gateway HTTP API, Lambda (256 MB), SQS, dan DynamoDB `PAY_PER_REQUEST` memastikan biaya berbanding lurus dengan jumlah transaksi aktual (*zero idle cost*).
* **CloudFront `PriceClass_200`:** Membatasi distribusi *edge* ke region berbiaya efisien (termasuk Asia-Pasifik/Australia) dibanding `PriceClass_All`.

---

## 9. Deployment & Pengujian Aktual

### 9.1 Infrastruktur & Backend (AWS SAM)
Konfigurasi deployment tersimpan di [samconfig.toml](file:///D:/kuliah/cloud/backend/samconfig.toml) dengan nama stack `concert-ticketing-app` di region `ap-southeast-2`:

```powershell
# 1. Validasi dan build aplikasi SAM dari direktori backend/
cd D:\kuliah\cloud\backend
sam validate
sam build

# 2. Deploy ke AWS (menggunakan samconfig.toml)
sam deploy
# Atau sertakan email SES terverifikasi:
# sam deploy --parameter-overrides SesSenderEmail=verified@example.com
```

### 9.2 Pengujian Unit Backend
Pengujian unit terorganisasi per fase pengembangan di direktori `backend/tests/` (`test_fase1.py` hingga `test_fase4.py`) menggunakan `pytest` / `unittest`:

```powershell
cd D:\kuliah\cloud\backend
python -m pytest tests/
```

### 9.3 Build & Hosting Frontend
Aplikasi *frontend* ([package.json](file:///D:/kuliah/cloud/frontend/package.json)) dibangun menggunakan TypeScript dan Vite, dengan variabel lingkungan (`VITE_API_ENDPOINT`, `VITE_AWS_REGION`, `VITE_COGNITO_CLIENT_ID`) yang merujuk pada *Outputs* stack CloudFormation:

```powershell
cd D:\kuliah\cloud\frontend
npm install
npm run build

# Unggah hasil build (dist/) ke S3 bucket dari output stack, lalu invalidasi cache CloudFront:
# aws s3 sync dist/ s3://<FrontendBucketName> --delete
# aws cloudfront create-invalidation --distribution-id <CloudFrontDistributionId> --paths "/*"
```
