# expense-tracker-bot (v2 — Serverless Webhook + PostgreSQL)

Asisten pencatat pengeluaran harian 24/7 berbasis **Telegram Bot Webhook**, **FastAPI** (siap deploy gratis di **Vercel**), **PostgreSQL (Supabase)**, **Gemini API** (`google-genai`, `gemini-2.5-flash` + **Pydantic v2**), dan digest malam otomatis pukul **21.00 WIB** via cron eksternal.

Tanpa koneksi API bank/e-wallet, dengan klasifikasi 3 kelompok anggaran (`harian`, `bulanan`, `tak_terduga`), pelacakan sisa kuota real-time (`✅` / `⚠️` / `🚨`), rekap apple-to-apple `Asia/Jakarta`, ekspor CSV, serta fitur **split bill** & pelacakan talangan (`reimbursements`) yang terisolasi penuh dari pengeluaran pribadi.

---

## Arsitektur Serverless 24/7

```mermaid
flowchart TD
    U[Pengguna di Telegram] -->|Pesan / Foto Struk & QRIS / Klik Tombol| TG[Telegram Bot API]
    TG -->|"POST /api/webhook + X-Telegram-Bot-Api-Secret-Token"| API[Vercel Serverless - FastAPI api/index.py]

    CRON[GitHub Actions / cron-job.org\n14:00 UTC = 21:00 WIB] -->|"POST /api/digest + Bearer CRON_SECRET"| API
    MON[Health Check] -->|"GET /api/health"| API

    API -->|"Validasi secret_token, ALLOWED_USER_ID,\n& idempotency processed_updates"| H[TelegramBotService - app/handlers/]
    H --> SVC[Business Services - app/services/\nai_parser · split_bill · reports · budgets]
    SVC -->|Structured Output JSON| GEM[Gemini 2.5 Flash API]
    H --> REPO[ExpenseRepository - app/db/\nPostgreSQL psycopg v3 / SQLite test]
    SVC --> REPO
    REPO --> DB[(Supabase PostgreSQL\n6 tabel relasional)]
    H -->|Balasan / Preview Inline / Copy-Paste / Digest| TG
```

---

## Trade-off: Serverless v2 vs `v1-sqlite-polling`

| Aspek | `v1-sqlite-polling` | `v2-serverless-webhook` |
| :--- | :--- | :--- |
| Ketersediaan | Laptop/PC harus menyala terus | **24/7 gratis** di Vercel + Supabase |
| Database | SQLite lokal (`expenses.db`) | **PostgreSQL cloud** (`DATABASE_URL`, tetap mendukung SQLite untuk `pytest`) |
| Transport Telegram | `run_polling()` | **Webhook** (`POST /api/webhook` + `X-Telegram-Bot-Api-Secret-Token`) |
| Anti-duplikasi retry | Tidak ada | **Idempotency** via tabel `processed_updates` (`update_id`) |
| Draft konfirmasi split bill | In-memory dict | **Persisten di DB** (`split_drafts` dengan TTL 30 menit) |
| Digest 21.00 WIB | APScheduler `JobQueue` | **Cron eksternal** (`POST /api/digest`, GitHub Actions / `cron-job.org`) |
| Cold start | Tidak ada | ~0.5–2 detik pada invocation pertama setelah idle |
| Keamanan akses | Opsional `ALLOWED_USER_IDS` | **Fail-closed** `WEBHOOK_SECRET`, `CRON_SECRET`, & `ALLOWED_USER_ID` |

---

## Skema Database Cloud (ERD)

Seluruh query menggunakan parameter binding (`%s` untuk PostgreSQL, `?` untuk SQLite) dan tanggal eksplisit `YYYY-MM-DD` berbasis zona waktu `Asia/Jakarta` (tanpa mengandalkan `date('now')` mentah).

```mermaid
erDiagram
    SUBSCRIBERS {
        BIGINT chat_id PK
        TEXT username
        INTEGER digest_enabled "0 atau 1"
        TEXT updated_at
    }

    TRANSACTIONS {
        BIGSERIAL id PK
        BIGINT chat_id
        BIGINT user_id
        TEXT tx_date "YYYY-MM-DD (Asia/Jakarta)"
        TEXT item
        TEXT merchant
        TEXT bucket "harian | bulanan | tak_terduga"
        TEXT category
        BIGINT amount "CHECK > 0"
        TEXT payment_method
        TEXT source_type "text | image"
        TEXT raw_input
        TEXT created_at
    }

    CATEGORY_BUDGETS {
        BIGSERIAL id PK
        TEXT bucket "harian | bulanan | tak_terduga"
        TEXT category "Kosong = level bucket"
        TEXT period_type "daily | monthly"
        BIGINT limit_amount "CHECK > 0"
        TEXT updated_at
    }

    REIMBURSEMENTS {
        BIGSERIAL id PK
        BIGINT chat_id
        BIGINT user_id
        TEXT tx_date "YYYY-MM-DD (Asia/Jakarta)"
        TEXT merchant
        TEXT person_name
        BIGINT amount "CHECK > 0"
        TEXT status "pending | settled"
        TEXT notes
        TEXT created_at
        TEXT settled_at
    }

    PROCESSED_UPDATES {
        BIGINT update_id PK
        BIGINT user_id
        BIGINT chat_id
        TEXT status "processing | done | failed"
        TEXT processed_at
    }

    SPLIT_DRAFTS {
        TEXT draft_id PK
        BIGINT owner_user_id
        BIGINT chat_id
        TEXT payload_json
        TEXT source_type "text | image"
        TEXT raw_input
        TEXT created_at
        TEXT expires_at
    }

    SUBSCRIBERS ||--o{ TRANSACTIONS : "mencatat"
    SUBSCRIBERS ||--o{ REIMBURSEMENTS : "melacak talangan"
    CATEGORY_BUDGETS ||--o{ TRANSACTIONS : "membatasi bucket/kategori"
```

---

## Struktur Proyek Modular

```text
expense-tracker-bot/
├── api/
│   ├── __init__.py
│   └── index.py               # FastAPI Vercel entrypoint (/api/webhook, /api/digest, /api/health)
├── app/
│   ├── __init__.py
│   ├── config.py              # Load env, zona waktu Asia/Jakarta, taksonomi 3 bucket
│   ├── db/
│   │   ├── connection.py      # Dual-backend PostgreSQL (psycopg v3, %s) & SQLite (?)
│   │   ├── schema.py          # DDL 6 tabel relasional (Postgres & SQLite)
│   │   └── repository.py      # CRUD, CTE, idempotency, split_drafts, CSV export
│   ├── services/
│   │   ├── ai_parser.py       # Gemini 2.5 Flash + Pydantic v2 + normalisasi Rupiah
│   │   ├── split_bill.py      # Kalkulasi proporsional, pembulatan, default non-talangan
│   │   ├── budgets.py         # Evaluasi kuota & indikator ✅/⚠️/🚨
│   │   └── reports.py         # Periode apple-to-apple, diff zero-division safe, formatter
│   └── handlers/
│       └── telegram_bot.py    # Handler webhook async (tanpa run_polling / JobQueue)
├── scripts/
│   └── migrate_sqlite_to_postgres.py  # Migrasi idempoten expenses.db -> PostgreSQL
├── .github/
│   └── workflows/
│       └── digest.yml         # Cron GitHub Actions 14:00 UTC (21:00 WIB)
├── tests/
│   ├── test_reports.py        # Unit test normalisasi, MTD, CTE zero-division, bucket
│   ├── test_split_bill.py     # Unit test split proporsional, non-talangan, reimbursements
│   └── test_webhook.py        # Unit test FastAPI security, idempotency, & /api/digest
├── main.py                    # Entry point lokal uvicorn (re-export api.index:app)
├── vercel.json                # Konfigurasi routing Vercel Python
├── pyproject.toml             # Konfigurasi pytest (pythonpath = ["."])
├── requirements.txt
├── .env.example
└── .gitignore
```

---

## Alur Split Bill & Deteksi Talangan Aman

1. Kirim `/split total 240k bagi 4 rata`, `/split talangin 240k, punyaku 70k, sisanya Rara & Cipa`, atau foto struk dengan caption berisi *split* / *patungan* / *talangin*.
2. Pajak, service, dan diskon dihitung **proporsional per porsi peserta** di Python dengan pembulatan ke **Rp500 terdekat** (`ROUND_HALF_UP`) + catatan selisih pembulatan transparan.
3. **Default non-talangan jika ambigu:** `paid_by_user` dan `has_reimbursement` hanya bernilai `true` bila ada sinyal tegas user membayar/menalangi lebih dulu.
4. Draft disimpan di tabel `split_drafts` (aman lintas container serverless) dengan tombol inline:
   - Jika jelas talangan: `✅ Simpan Bagianku + Talangan` | `❌ Batal`
   - Jika non-talangan/ambigu: `✅ Simpan Bagianku Saja` | `💸 Simpan + Catat Talangan` | `❌ Batal`
5. Saat dikonfirmasi: hanya porsi pribadi masuk ke `transactions`, piutang teman (bila dipilih) masuk ke `reimbursements`, dan bot mengirim blok `<pre>` siap salin untuk grup chat.

---

## Panduan Setup & Deployment (Vercel + Supabase)

### 1. Buat Database PostgreSQL (Supabase)
1. Buat project baru di Supabase (region `ap-southeast-1` / Singapore agar latensi dari Indonesia rendah).
2. Salin connection string **Transaction Pooler** (port `6543`, tambahkan `?sslmode=require`), contoh:
   ```text
   postgresql://postgres.<project-ref>:<password>@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres?sslmode=require
   ```
   *(Driver `psycopg` di `app/db/connection.py` sudah memakai `prepare_threshold=None` sehingga aman untuk PgBouncer/Transaction Pooler.)*

### 2. Migrasi Data dari `expenses.db` (Opsional)
Jika sebelumnya sudah punya data di SQLite lokal:

```powershell
# Simulasi dulu tanpa menulis ke PostgreSQL
python scripts/migrate_sqlite_to_postgres.py --sqlite expenses.db --postgres "$env:DATABASE_URL" --dry-run

# Jalankan migrasi sebenarnya (idempoten, aman dijalankan ulang)
python scripts/migrate_sqlite_to_postgres.py --sqlite expenses.db --postgres "$env:DATABASE_URL"
```

### 3. Deploy ke Vercel
1. Push repositori ke GitHub (pastikan `.env` dan `expenses.db` tidak ikut ter-commit).
2. Import repositori di **Vercel Dashboard**.
3. Isi **Environment Variables** berikut:
   - `TELEGRAM_TOKEN` — Token dari `@BotFather`
   - `GEMINI_API_KEY` — API key Google AI Studio
   - `GEMINI_MODEL` — `gemini-2.5-flash` *(opsional)*
   - `DATABASE_URL` — Connection string PostgreSQL Supabase
   - `ALLOWED_USER_ID` — Telegram user ID Anda (wajib untuk proteksi kuota Gemini)
   - `WEBHOOK_SECRET` — Secret acak untuk `X-Telegram-Bot-Api-Secret-Token`
   - `CRON_SECRET` — Secret acak untuk `POST /api/digest`
   - `DAILY_BUDGET` — Fallback anggaran harian (default `100000`) *(opsional)*
   - `DIGEST_CHAT_ID` — Chat ID penerima digest (default otomatis ke `ALLOWED_USER_ID`) *(opsional)*

   Generate secret acak dengan Python:
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

4. Setelah deploy selesai, verifikasi kesehatan endpoint:
   ```text
   GET https://<nama-project>.vercel.app/api/health
   ```

### 4. Daftarkan Telegram Webhook (`setWebhook`)

Ganti placeholder dengan URL Vercel, token bot, dan `WEBHOOK_SECRET` yang sama persis:

```powershell
curl.exe -X POST "https://api.telegram.org/bot<TELEGRAM_TOKEN>/setWebhook" `
  -H "Content-Type: application/json" `
  -d '{"url":"https://<nama-project>.vercel.app/api/webhook","secret_token":"<WEBHOOK_SECRET>","drop_pending_updates":true}'
```

Cek status webhook:
```text
https://api.telegram.org/bot<TELEGRAM_TOKEN>/getWebhookInfo
```

### 5. Aktifkan Cron Digest Malam 21.00 WIB

**Opsi A — GitHub Actions (sudah disediakan di `.github/workflows/digest.yml`):**
Tambahkan dua **Repository Secrets** di GitHub (`Settings -> Secrets and variables -> Actions`):
- `APP_BASE_URL` = `https://<nama-project>.vercel.app`
- `CRON_SECRET` = nilai yang sama dengan Vercel

Workflow berjalan otomatis setiap `0 14 * * *` (14:00 UTC = **21:00 WIB**).

**Opsi B — cron-job.org (gratis & presisi menit):**
- URL: `https://<nama-project>.vercel.app/api/digest`
- Method: `POST`
- Schedule: setiap hari pukul `21:00` zona waktu `Asia/Jakarta`
- Header: `Authorization: Bearer <CRON_SECRET>`

---

## Catatan Cold Start & Keamanan

- **Cold start Vercel:** Invocation pertama setelah idle membutuhkan ~0.5–2 detik untuk inisialisasi Python + koneksi PostgreSQL + `google-genai` (SDK hanya di-import saat dibutuhkan untuk menekan cold start).
- **Webhook retry:** Telegram akan me-retry jika respons lambat. Tabel `processed_updates` memastikan setiap `update_id` hanya diproses satu kali sehingga transaksi, talangan, dan pemakaian kuota Gemini tidak pernah ganda.
- **GitHub Actions jitter:** Jadwal `cron` GitHub Actions kadang bergeser beberapa menit pada jam sibuk; jika butuh tepat 21:00:00 WIB, gunakan `cron-job.org`.
- **Jangan commit file sensitif:** `.env`, `expenses.db`, `*.csv`, dan `__pycache__/` sudah dikecualikan di `.gitignore`.

---

## Pengembangan Lokal & Pengujian

```powershell
cd D:\Project\expense-bot-tracker
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Jalankan seluruh unit test (terisolasi tanpa DB produksi & tanpa API Gemini)
pytest -v

# Jalankan FastAPI lokal untuk debugging webhook
python main.py
```
