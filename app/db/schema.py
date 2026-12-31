"""Definisi DDL skema relasional untuk PostgreSQL (Supabase) dan SQLite."""

from __future__ import annotations

from app.db.connection import BackendType

POSTGRES_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS transactions (
        id BIGSERIAL PRIMARY KEY,
        chat_id BIGINT NOT NULL,
        user_id BIGINT,
        tx_date TEXT NOT NULL,
        item TEXT NOT NULL,
        merchant TEXT,
        bucket TEXT NOT NULL CHECK (bucket IN ('harian', 'bulanan', 'tak_terduga')),
        category TEXT NOT NULL,
        amount BIGINT NOT NULL CHECK (amount > 0),
        payment_method TEXT,
        source_type TEXT NOT NULL DEFAULT 'text' CHECK (source_type IN ('text', 'image')),
        raw_input TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions (tx_date)",
    "CREATE INDEX IF NOT EXISTS idx_tx_chat_date ON transactions (chat_id, tx_date)",
    "CREATE INDEX IF NOT EXISTS idx_tx_bucket_cat_date ON transactions (bucket, category, tx_date)",
    """
    CREATE TABLE IF NOT EXISTS category_budgets (
        id BIGSERIAL PRIMARY KEY,
        bucket TEXT NOT NULL CHECK (bucket IN ('harian', 'bulanan', 'tak_terduga')),
        category TEXT NOT NULL DEFAULT '',
        period_type TEXT NOT NULL CHECK (period_type IN ('daily', 'monthly')),
        limit_amount BIGINT NOT NULL CHECK (limit_amount > 0),
        updated_at TEXT NOT NULL,
        UNIQUE (bucket, category, period_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS subscribers (
        chat_id BIGINT PRIMARY KEY,
        username TEXT,
        digest_enabled INTEGER NOT NULL DEFAULT 1 CHECK (digest_enabled IN (0, 1)),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reimbursements (
        id BIGSERIAL PRIMARY KEY,
        chat_id BIGINT NOT NULL,
        user_id BIGINT,
        tx_date TEXT NOT NULL,
        merchant TEXT,
        person_name TEXT NOT NULL,
        amount BIGINT NOT NULL CHECK (amount > 0),
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'settled')),
        notes TEXT,
        created_at TEXT NOT NULL,
        settled_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_reimb_chat_status ON reimbursements (chat_id, status, tx_date)",
    """
    CREATE TABLE IF NOT EXISTS processed_updates (
        update_id BIGINT PRIMARY KEY,
        user_id BIGINT,
        chat_id BIGINT,
        status TEXT NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'done', 'failed')),
        processed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS split_drafts (
        draft_id TEXT PRIMARY KEY,
        owner_user_id BIGINT NOT NULL,
        chat_id BIGINT NOT NULL,
        payload_json TEXT NOT NULL,
        source_type TEXT NOT NULL DEFAULT 'text' CHECK (source_type IN ('text', 'image')),
        raw_input TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_split_drafts_expires ON split_drafts (expires_at)",
)

SQLITE_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER,
        tx_date TEXT NOT NULL,
        item TEXT NOT NULL,
        merchant TEXT,
        bucket TEXT NOT NULL CHECK (bucket IN ('harian', 'bulanan', 'tak_terduga')),
        category TEXT NOT NULL,
        amount INTEGER NOT NULL CHECK (amount > 0),
        payment_method TEXT,
        source_type TEXT NOT NULL DEFAULT 'text' CHECK (source_type IN ('text', 'image')),
        raw_input TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions (tx_date)",
    "CREATE INDEX IF NOT EXISTS idx_tx_chat_date ON transactions (chat_id, tx_date)",
    "CREATE INDEX IF NOT EXISTS idx_tx_bucket_cat_date ON transactions (bucket, category, tx_date)",
    """
    CREATE TABLE IF NOT EXISTS category_budgets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        bucket TEXT NOT NULL CHECK (bucket IN ('harian', 'bulanan', 'tak_terduga')),
        category TEXT NOT NULL DEFAULT '',
        period_type TEXT NOT NULL CHECK (period_type IN ('daily', 'monthly')),
        limit_amount INTEGER NOT NULL CHECK (limit_amount > 0),
        updated_at TEXT NOT NULL,
        UNIQUE (bucket, category, period_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS subscribers (
        chat_id INTEGER PRIMARY KEY,
        username TEXT,
        digest_enabled INTEGER NOT NULL DEFAULT 1 CHECK (digest_enabled IN (0, 1)),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reimbursements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER,
        tx_date TEXT NOT NULL,
        merchant TEXT,
        person_name TEXT NOT NULL,
        amount INTEGER NOT NULL CHECK (amount > 0),
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'settled')),
        notes TEXT,
        created_at TEXT NOT NULL,
        settled_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_reimb_chat_status ON reimbursements (chat_id, status, tx_date)",
    """
    CREATE TABLE IF NOT EXISTS processed_updates (
        update_id INTEGER PRIMARY KEY,
        user_id INTEGER,
        chat_id INTEGER,
        status TEXT NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'done', 'failed')),
        processed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS split_drafts (
        draft_id TEXT PRIMARY KEY,
        owner_user_id INTEGER NOT NULL,
        chat_id INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        source_type TEXT NOT NULL DEFAULT 'text' CHECK (source_type IN ('text', 'image')),
        raw_input TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_split_drafts_expires ON split_drafts (expires_at)",
)


def get_ddl_statements(backend: BackendType) -> tuple[str, ...]:
    return POSTGRES_DDL_STATEMENTS if backend == "postgresql" else SQLITE_DDL_STATEMENTS
