# Diagram Arsitektur Sederhana (Referensi Draw.io)

Dokumen ini berisi diagram arsitektur *high-level* **Sistem Ticketing Konser Serverless (AWS)** dengan tata letak kiri-ke-kanan dan alur bernomor sebagai referensi penyusunan manual di **draw.io**.

## Versi 1: 1 Ikon Lambda (Ringkas)

```mermaid
flowchart LR
    User["User / Browser<br/>(React + Vite SPA)"]

    subgraph AWS["AWS Cloud (ap-southeast-2)"]
        direction LR

        subgraph Auth["Authentication"]
            Cognito["Amazon Cognito<br/>(User Pool + Admin Group)"]
        end

        subgraph Edge["Frontend Hosting"]
            CF["Amazon CloudFront<br/>(HTTPS + OAC)"]
            S3["Amazon S3<br/>(Private Bucket)"]
        end

        subgraph Core["API, Compute & Async"]
            APIGW["Amazon API Gateway<br/>(HTTP API)"]
            Lambda["AWS Lambda<br/>(API Handlers, OrderProcessor,<br/>OrderExpirer, Payment)"]
            SQS["Amazon SQS<br/>(OrdersQueue + DLQ)"]
            EB["Amazon EventBridge<br/>(Schedule: rate 2 mins)"]
        end

        subgraph DataAndMail["Database & Notification"]
            DDB["Amazon DynamoDB<br/>(Events, TicketCategories, Orders)"]
            SES["Amazon SES<br/>(E-Ticket Email + QR)"]
        end
    end

    User -->|"1. Ambil aset statis"| CF
    CF -->|"OAC (SigV4)"| S3

    User -->|"2. Login / Register (JWT)"| Cognito
    User -->|"3. Request API + JWT"| APIGW
    APIGW -.->|"4. Validasi JWT"| Cognito

    APIGW -->|"5. Forward Request"| Lambda
    Lambda -->|"6a. Kirim pesan order"| SQS
    SQS -->|"6b. Trigger consumer"| Lambda
    EB -->|"7. Trigger cek expired (2m)"| Lambda

    Lambda -->|"8a. Baca / Tulis Data"| DDB
    Lambda -->|"8b. Kirim E-Ticket"| SES
```

---

## Versi 2: Ikon Lambda Dipisah per Fungsi (Rancangan Awal)

Pada versi ini, **AWS Lambda** dipisah menjadi 6 fungsi sesuai tanggung jawabnya di `template.yaml` (`EventsHandler`, `AdminHandler`, `OrdersHandler`, `OrderProcessor`, `OrderExpirer`, dan `PaymentHandler`):

```mermaid
flowchart LR
    User["User / Browser<br/>(React + Vite SPA)"]

    subgraph AWS["AWS Cloud (ap-southeast-2)"]
        direction LR

        subgraph Auth["Authentication"]
            Cognito["Amazon Cognito<br/>(User Pool + Admin Group)"]
        end

        subgraph Edge["Frontend Hosting"]
            CF["Amazon CloudFront<br/>(HTTPS + OAC)"]
            S3["Amazon S3<br/>(Private Bucket)"]
        end

        subgraph API["API Layer"]
            APIGW["Amazon API Gateway<br/>(HTTP API)"]
        end

        subgraph Compute["AWS Lambda (6 Functions)"]
            L_Events["EventsHandler<br/>(GET /events*)"]
            L_Admin["AdminHandler<br/>(POST/PUT /admin/events*)"]
            L_Orders["OrdersHandler<br/>(POST /orders, GET, Cancel)"]
            L_Pay["PaymentHandler<br/>(POST /pay & resend-email)"]
            L_Proc["OrderProcessor<br/>(SQS Consumer)"]
            L_Exp["OrderExpirer<br/>(Scheduled)"]
        end

        subgraph Async["Queue & Schedule"]
            SQS["Amazon SQS<br/>(OrdersQueue + DLQ)"]
            EB["Amazon EventBridge<br/>(rate 2 minutes)"]
        end

        subgraph DataAndMail["Database & Notification"]
            DDB["Amazon DynamoDB<br/>(Events, TicketCategories, Orders)"]
            SES["Amazon SES<br/>(E-Ticket Email + QR)"]
        end
    end

    User -->|"1. Ambil aset statis"| CF
    CF -->|"OAC (SigV4)"| S3

    User -->|"2. Login / Register (JWT)"| Cognito
    User -->|"3. Request API + JWT"| APIGW
    APIGW -.->|"4. Validasi JWT"| Cognito

    APIGW -->|"5a. Public"| L_Events
    APIGW -->|"5b. Admin"| L_Admin
    APIGW -->|"5c. Orders"| L_Orders
    APIGW -->|"5d. Payment"| L_Pay

    L_Events -->|"Baca konser"| DDB
    L_Admin -->|"Kelola konser"| DDB
    L_Orders -->|"6a. Catat PENDING / Cancel"| DDB
    L_Orders -->|"6b. Enqueue order"| SQS

    SQS -->|"6c. Trigger batch"| L_Proc
    L_Proc -->|"6d. Potong kuota & CONFIRMED"| DDB

    EB -->|"7a. Trigger tiap 2m"| L_Exp
    L_Exp -->|"7b. Rilis kuota expired"| DDB

    L_Pay -->|"8a. Update PAID"| DDB
    L_Pay -->|"8b. Kirim E-Ticket"| SES
```

---

## Ringkasan Alur Bernomor untuk Draw.io

| No. | Dari | Ke | Keterangan |
| :---: | :--- | :--- | :--- |
| **1** | `User (Browser)` | `Amazon CloudFront` $\rightarrow$ `Amazon S3` | Mengakses frontend SPA secara aman melalui HTTPS & OAC. |
| **2** | `User (Browser)` | `Amazon Cognito` | Registrasi, login, dan memperoleh token **JWT**. |
| **3** | `User (Browser)` | `Amazon API Gateway` | Mengirim permintaan API (`/events`, `/orders`, `/admin/events`, `/pay`) dengan Bearer JWT. |
| **4** | `Amazon API Gateway` | `Amazon Cognito` *(putus-putus)* | Validasi JWT secara native sebelum request diteruskan ke Lambda. |
| **5** | `Amazon API Gateway` | `AWS Lambda` | Menjalankan handler API sesuai route yang diminta. |
| **6a / 6b** | `AWS Lambda` $\leftrightarrow$ `Amazon SQS (+ DLQ)` | `AWS Lambda` | Memasukkan pesanan ke antrean `OrdersQueue` (`POST /orders`), lalu memicu Lambda untuk memproses pengurangan kuota secara atomik. |
| **7** | `Amazon EventBridge` | `AWS Lambda` | Menjalankan pengecekan berkala setiap 2 menit untuk merilis kuota pesanan `CONFIRMED` yang melewati batas bayar 15 menit. |
| **8a** | `AWS Lambda` | `Amazon DynamoDB` | Operasi baca/tulis serta transaksi atomik (`TransactWriteItems`) pada tabel `Events`, `TicketCategories`, dan `Orders`. |
| **8b** | `AWS Lambda` | `Amazon SES` | Mengirim email e-ticket beserta QR Code setelah pembayaran berhasil (`PAID`) atau saat kirim ulang email. |
