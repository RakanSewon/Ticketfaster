# Spesifikasi Proyek: Sistem Ticketing Konser Serverless (AWS)

## 1. Deskripsi Proyek
Proyek ini adalah aplikasi pemesanan tiket konser berbasis *cloud* yang dirancang menggunakan arsitektur **Event-Driven Serverless** di Amazon Web Services (AWS). Tujuan utama proyek ini adalah mempelajari implementasi komputasi awan modern yang mampu menangani lonjakan trafik ekstrem (*spiky traffic* / *war* tiket) secara otomatis (*auto-scaling*), efisien dari segi biaya, serta mencegah terjadinya *overselling* (penjualan melebihi kapasitas tiket) melalui pemrosesan asinkron, transaksi atomik database, dan manajemen batas waktu pembayaran.

---

## 2. Tech Stack & Target Teknis
* **Target Region:** `ap-southeast-2` (Sydney)
* **Infrastructure as Code (IaC):** **AWS SAM** (`template.yaml`)
* **Backend Runtime:** **Python 3.12** dengan `boto3` (AWS Lambda)
* **Frontend:** **React + Vite** (SPA), di-hosting di **Amazon S3** + **Amazon CloudFront** (OAC)
* **API Layer:** **Amazon API Gateway (HTTP API)** dengan *native* **JWT Authorizer** dari **Amazon Cognito**
* **Queueing & Resilience:** **Amazon SQS** (Standard Queue + **Dead-Letter Queue / DLQ**)
* **Database:** **Amazon DynamoDB** (*On-Demand* capacity, `TransactWriteItems`, GSI, & TTL/Streams)
* **Notifikasi E-Ticket:** **Amazon SES** (mode Sandbox dengan email terverifikasi) + generasi QR Code di *frontend*

---

## 3. Arsitektur Sistem

```text
[Client Browser (React + Vite)]
       │
       ├──► (Static Assets: HTML/JS/CSS) ──► [Amazon CloudFront (OAC)] ──► [Amazon S3 (Private)]
       │
       └──► (API Requests + JWT) ──► [API Gateway HTTP API] ──► [Amazon Cognito (JWT Authorizer)]
                                            │
                                            ├──► (GET /events*) ──────► [Lambda: EventsHandler] ──► [DynamoDB]
                                            ├──► (POST /admin/*) ─────► [Lambda: AdminHandler]  ──► [DynamoDB]
                                            │
                                            ├──► (POST /orders) ──────► [Lambda: OrderProducer] ──► [Amazon SQS] ──► [DLQ]
                                            │                                                             │
                                            │                                                             ▼
[Amazon SES (E-Ticket)] ◄── [Lambda: PaymentHandler] ◄── (POST /orders/{id}/pay)         [Lambda: OrderProcessor]
                                            │                                                             │
                                            ▼                                                             ▼
[EventBridge / DDB Stream] ──► [Lambda: OrderExpirer] ──────────────────────────────────────────► [Amazon DynamoDB]
```

### Komponen Layanan AWS
| Layanan AWS | Peran & Tanggung Jawab |
| :--- | :--- |
| **Amazon S3** | Menyimpan hasil *build* statis React + Vite (`dist/`) dalam *bucket* privat. |
| **Amazon CloudFront** | Mendistribusikan aset *frontend* via HTTPS dengan *Origin Access Control* (OAC) dan *error page fallback* (`403/404 -> /index.html`) untuk SPA routing. |
| **Amazon Cognito** | Menangani registrasi, login, grup pengguna (`User` vs `Admin`), dan penerbitan JWT. |
| **Amazon API Gateway (HTTP API)** | Pintu gerbang API berbiaya rendah dengan validasi JWT Cognito bawaan dan konfigurasi CORS. |
| **AWS Lambda (Python 3.12)** | Menjalankan logika bisnis terpisah per fungsi (*Events*, *Admin*, *OrderProducer*, *OrderProcessor*, *Payment/Cancel*, *OrderExpirer*). |
| **Amazon SQS (+ DLQ)** | Menampung antrean pemesanan tiket saat trafik tinggi; pesan yang gagal diproses 3x masuk ke *Dead-Letter Queue* (DLQ). |
| **Amazon DynamoDB** | Menyimpan data konser, kategori tiket, kuota, dan status pesanan dengan mode *On-Demand*. |
| **Amazon EventBridge / DDB Streams** | Memicu pelepasan stok otomatis (*auto-release*) jika pesanan `CONFIRMED` melewati batas waktu bayar 15 menit. |
| **Amazon SES** | Mengirimkan email konfirmasi dan kode e-ticket kepada pembeli (menggunakan email terverifikasi di mode Sandbox). |

---

## 4. Rancangan Skema Database (Amazon DynamoDB)

Menggunakan mode **PAY_PER_REQUEST (On-Demand)** agar aman di Free Tier dan otomatis mengikuti lonjakan trafik.

### A. Tabel `Events` (Informasi Konser)
* **Partition Key (PK):** `eventId` (String) — Contoh: `EVT-2026-001`
* **Atribut Lainnya:**
  * `title` (String): Nama konser
  * `artist` (String): Nama penampil
  * `venue` (String): Lokasi acara
  * `eventDate` (String/ISO-8601): Tanggal dan waktu konser
  * `saleStartTime` (String/ISO-8601): Waktu mulai penjualan tiket (UTC)
  * `status` (String): `UPCOMING`, `ON_SALE`, `ENDED`
  * `createdAt` (String/ISO-8601)

### B. Tabel `TicketCategories` (Kategori & Stok Tiket)
* **Partition Key (PK):** `eventId` (String) — Contoh: `EVT-2026-001`
* **Sort Key (SK):** `categoryId` (String) — Contoh: `CAT-VIP`, `CAT-FESTIVAL`
* **Atribut Lainnya:**
  * `name` (String): Nama kategori (misal: "VIP Seating")
  * `price` (Number): Harga tiket
  * `totalQuota` (Number): Kapasitas awal tiket
  * `availableQuota` (Number): Sisa tiket tersedia (diubah secara atomik lewat transaksi)

### C. Tabel `Orders` (Riwayat & Status Pemesanan)
* **Partition Key (PK):** `orderId` (String/UUID) — Contoh: `ORD-987654321`
* **Global Secondary Index (GSI):** `UserOrdersIndex` (`userId` sebagai PK, `createdAt` sebagai SK) untuk menampilkan halaman **"Tiket Saya"**.
* **Global Secondary Index (GSI) Opsional / Filter:** `StatusExpiresIndex` (`status` sebagai PK, `expiresAt` sebagai SK) untuk memudahkan `OrderExpirer` mencari pesanan `CONFIRMED` yang sudah melewati batas waktu bayar.
* **Atribut Lainnya:**
  * `userId` (String): ID pengguna dari klaim JWT Cognito (`sub`)
  * `userEmail` (String): Email pengguna dari klaim JWT (untuk pengiriman e-ticket SES)
  * `idempotencyKey` (String): Kunci unik dari klien untuk mencegah duplikasi klik
  * `eventId` (String): ID konser
  * `categoryId` (String): ID kategori tiket
  * `quantity` (Number): Jumlah tiket yang dibeli (**maksimal 4 tiket per pesanan**)
  * `totalAmount` (Number): Total harga
  * `status` (String): `PENDING`, `CONFIRMED`, `FAILED_SOLD_OUT`, `PAID`, `CANCELLED`, `EXPIRED`
  * `expiresAt` (Number/Epoch seconds): Batas waktu pembayaran (`confirmedAt + 900` detik / 15 menit)
  * `ticketCode` (String): Kode unik untuk generasi QR Code e-ticket (diisi saat `PAID`)
  * `createdAt` (String/ISO-8601): Waktu pemesanan

---

## 5. Spesifikasi Endpoint API (API Gateway HTTP API)

### Public Endpoints (Tanpa Login)
* `GET /events` — Mengambil daftar seluruh konser yang tersedia.
* `GET /events/{eventId}` — Mengambil detail konser beserta daftar kategori tiket dan `availableQuota` terbaru.

### Authenticated User Endpoints (Wajib JWT Cognito)
* `POST /orders` — Mengajukan pemesanan tiket (maks. 4 tiket). Memvalidasi `status == ON_SALE` dan waktu sekarang `>= saleStartTime`, menyimpan status `PENDING`, mengirim pesan ke SQS, dan mengembalikan `202 Accepted` beserta `orderId`.
* `GET /orders/{orderId}` — Mengecek status pemrosesan pesanan (digunakan *frontend* untuk *polling* hasil antrean). Hanya bisa diakses oleh pemilik `orderId`.
* `GET /users/me/orders` — Mengambil daftar seluruh riwayat pesanan dan tiket milik pengguna yang sedang login.
* `POST /orders/{orderId}/pay` — Simulasi konfirmasi pembayaran. Memvalidasi status masih `CONFIRMED` dan belum kedaluwarsa (`now < expiresAt`), mengubah status menjadi `PAID`, menghasilkan `ticketCode`, dan memicu pengiriman email e-ticket via **Amazon SES**.
* `POST /orders/{orderId}/cancel` — Membatalkan pesanan berstatus `CONFIRMED` secara manual dan mengembalikan `availableQuota` secara atomik.

### Admin Endpoints (Wajib JWT Cognito dengan Grup `Admin`)
* `POST /admin/events` — Membuat data konser baru beserta kategori tiketnya.
* `PUT /admin/events/{eventId}` — Memperbarui informasi atau status konser (`UPCOMING` / `ON_SALE` / `ENDED`).

---

## 6. Alur Pemrosesan Utama (*Core Workflows*)

### Alur 1: Menampilkan Ketersediaan Tiket Secara Dinamis
1. Aplikasi React + Vite dari S3/CloudFront dimuat di *browser* pengguna.
2. *Frontend* memanggil `GET /events/{eventId}` secara berkala (*short polling* setiap 3–5 detik saat *war* tiket berlangsung).
3. Lambda membaca nilai `availableQuota` dari tabel `TicketCategories`.
4. Jika `availableQuota > 0` dan `status == ON_SALE`, tombol pesan aktif. Jika `availableQuota == 0`, *frontend* merender status **SOLD OUT**.

### Alur 2: Pemesanan Tiket, Pencegahan *Overselling*, & Idempotensi
1. Pengguna memilih kategori & jumlah (1–4 tiket), lalu menekan tombol beli; *frontend* mengirim `POST /orders` dengan header/field `Idempotency-Key`.
2. **Lambda `OrderProducer`**:
   * Memvalidasi konser berstatus `ON_SALE` dan `now >= saleStartTime`, serta `1 <= quantity <= 4`.
   * Mencatat pesanan ke tabel `Orders` dengan status `PENDING` (menggunakan `ConditionExpression: attribute_not_exists(orderId)`), memasukkan payload ke **Amazon SQS**, dan merespons `202 Accepted`.
3. **Lambda `OrderProcessor`** mengambil pesan dari SQS (dengan `BatchSize` kecil & batas konkurensi terkontrol).
4. Lambda menjalankan **`TransactWriteItems`** (atomik di dua tabel sekaligus untuk mencegah inkonsistensi jika terjadi *crash* atau pengiriman duplikat SQS):
   * **Update `TicketCategories`:** `SET availableQuota = availableQuota - :qty` dengan syarat `availableQuota >= :qty`.
   * **Update `Orders`:** `SET #s = :confirmed, expiresAt = :exp` dengan syarat `#s = :pending`.
5. **Jika transaksi berhasil:** Pesanan menjadi `CONFIRMED` dan stok berkurang tepat satu kali.
6. **Jika gagal (`TransactionCanceledException` karena stok habis):** Status di tabel `Orders` diperbarui menjadi `FAILED_SOLD_OUT` (hanya jika status masih `PENDING`).
7. *Frontend* melakukan *polling* ke `GET /orders/{orderId}` dan mengarahkan pengguna ke halaman pembayaran (dengan *countdown* 15 menit) atau menampilkan pesan tiket habis.

### Alur 3: Batas Waktu Pembayaran (15 Menit) & Pembatalan
1. **Pembayaran Sukses:** Pengguna memanggil `POST /orders/{orderId}/pay` sebelum `expiresAt`. Status berubah menjadi `PAID`, `ticketCode` dibuat, QR Code tampil di *frontend*, dan **Amazon SES** mengirim email e-ticket ke email terverifikasi.
2. **Kedaluwarsa / Batal Manual:** Jika pengguna memanggil `POST /orders/{orderId}/cancel` atau **Lambda `OrderExpirer`** (berjalan tiap 1–2 menit via EventBridge) menemukan pesanan `CONFIRMED` dengan `expiresAt < now`:
   * Menjalankan **`TransactWriteItems`** untuk mengubah status `Orders` dari `CONFIRMED` -> `EXPIRED` (atau `CANCELLED`) **DAN** mengembalikan stok `TicketCategories` (`SET availableQuota = availableQuota + :qty`).

---

## 7. Roadmap Pengembangan (4 Fase)

* **Fase 1: Setup & Read Operations**
  * Verifikasi akses AWS CLI non-root (`aws sts get-caller-identity`), aktivasi *AWS Budgets / Billing Alert* (\$5), dan setup proyek **AWS SAM (Python 3.12)**.
  * Definisi tabel DynamoDB (`Events`, `TicketCategories`, `Orders`) di `template.yaml`.
  * Implementasi endpoint `GET /events`, `GET /events/{eventId}`, dan `POST /admin/events`.
* **Fase 2: Autentikasi & Pemesanan Dasar**
  * Integrasi **Amazon Cognito** (User Pool, App Client, grup `Admin`) + JWT Authorizer pada **API Gateway HTTP API**.
  * Validasi `saleStartTime`, batas maks. 4 tiket, dan implementasi pemesanan dengan `TransactWriteItems`.
* **Fase 3: Antrean (SQS + DLQ), Frontend, & Auto-Release**
  * Memisahkan `OrderProducer` dan `OrderProcessor` via **Amazon SQS (+ DLQ)**.
  * Implementasi `OrderExpirer` (timeout 15 menit) & endpoint `POST /orders/{orderId}/cancel`.
  * Membangun *frontend* **React + Vite** (halaman daftar konser, *polling* status pesanan, *countdown* bayar) dan deploy ke **S3 + CloudFront**.
* **Fase 4: Simulasi Pembayaran & E-Ticket**
  * Implementasi `POST /orders/{orderId}/pay` dan generasi `ticketCode` + QR Code di *frontend*.
  * Integrasi **Amazon SES** (verifikasi email Sandbox) untuk pengiriman e-ticket otomatis.

---

## 8. Catatan Keamanan & Manajemen Biaya
* **AWS Free Tier:** Gunakan mode **On-Demand** di DynamoDB, **HTTP API** pada API Gateway, dan batasi *concurrency* Lambda agar aman dari lonjakan biaya tak terduga.
* **Billing Alert:** Buat **AWS Budgets** (Zero-Spend / batas \$5) — catatan: metrik *Billing* di CloudWatch berada di region `us-east-1`, sedangkan *AWS Budgets* berlaku global untuk seluruh akun.
* **Idempotency & Keamanan:** Selalu validasi kepemilikan `orderId` (`order.userId == jwt.sub`) pada endpoint user, serta verifikasi klaim `cognito:groups` untuk endpoint `/admin/*`.
