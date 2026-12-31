"""Skrip migrasi data idempoten dari SQLite lokal (expenses.db) ke PostgreSQL (DATABASE_URL).

Contoh penggunaan:
    python scripts/migrate_sqlite_to_postgres.py --sqlite expenses.db --postgres "$DATABASE_URL"
    python scripts/migrate_sqlite_to_postgres.py --sqlite expenses.db --postgres "$DATABASE_URL" --dry-run
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

# Pastikan root project masuk sys.path saat skrip dijalankan langsung
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.db.connection import normalize_postgres_url  # noqa: E402
from app.db.schema import POSTGRES_DDL_STATEMENTS  # noqa: E402


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _sync_serial_sequence(pg_conn: object, table_name: str) -> None:
    """Sinkronkan sequence BIGSERIAL agar insert baru tidak bentrok dengan ID hasil migrasi."""
    pg_conn.execute(  # type: ignore[attr-defined]
        f"""
        SELECT setval(
            pg_get_serial_sequence('{table_name}', 'id'),
            COALESCE((SELECT MAX(id) FROM {table_name}), 1),
            (SELECT COUNT(*) > 0 FROM {table_name})
        )
        """
    )


def migrate(sqlite_path: str, postgres_url: str, dry_run: bool = False) -> None:
    src_path = Path(sqlite_path)
    if not src_path.exists():
        raise FileNotFoundError(f"File SQLite tidak ditemukan: {src_path}")

    sqlite_conn = sqlite3.connect(str(src_path))
    sqlite_conn.row_factory = sqlite3.Row

    try:
        counts: dict[str, int] = {}
        for tbl in ("subscribers", "category_budgets", "transactions", "reimbursements"):
            if _table_exists(sqlite_conn, tbl):
                row = sqlite_conn.execute(f"SELECT COUNT(*) AS cnt FROM {tbl}").fetchone()
                counts[tbl] = int(row["cnt"])
            else:
                counts[tbl] = 0

        print("Ringkasan data sumber (SQLite):")
        for tbl, cnt in counts.items():
            print(f"  - {tbl}: {cnt} baris")

        if dry_run:
            print("Dry run selesai. Tidak ada perubahan yang ditulis ke PostgreSQL.")
            return

        import psycopg

        dsn = normalize_postgres_url(postgres_url)
        with psycopg.connect(dsn, connect_timeout=15) as pg_conn:
            for ddl in POSTGRES_DDL_STATEMENTS:
                pg_conn.execute(ddl)

            # 1. subscribers
            if counts["subscribers"] > 0:
                rows = sqlite_conn.execute(
                    "SELECT chat_id, username, digest_enabled, updated_at FROM subscribers"
                ).fetchall()
                for r in rows:
                    pg_conn.execute(
                        """
                        INSERT INTO subscribers (chat_id, username, digest_enabled, updated_at)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (chat_id) DO UPDATE SET
                            username = COALESCE(EXCLUDED.username, subscribers.username),
                            digest_enabled = EXCLUDED.digest_enabled,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (r["chat_id"], r["username"], r["digest_enabled"], r["updated_at"]),
                    )

            # 2. category_budgets
            if counts["category_budgets"] > 0:
                rows = sqlite_conn.execute(
                    "SELECT bucket, category, period_type, limit_amount, updated_at FROM category_budgets"
                ).fetchall()
                for r in rows:
                    pg_conn.execute(
                        """
                        INSERT INTO category_budgets
                            (bucket, category, period_type, limit_amount, updated_at)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (bucket, category, period_type) DO UPDATE SET
                            limit_amount = EXCLUDED.limit_amount,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            r["bucket"],
                            r["category"],
                            r["period_type"],
                            r["limit_amount"],
                            r["updated_at"],
                        ),
                    )

            # 3. transactions (pertahankan ID asli + ON CONFLICT DO NOTHING)
            if counts["transactions"] > 0:
                rows = sqlite_conn.execute(
                    """
                    SELECT id, chat_id, user_id, tx_date, item, merchant, bucket,
                           category, amount, payment_method, source_type, raw_input, created_at
                    FROM transactions
                    ORDER BY id ASC
                    """
                ).fetchall()
                for r in rows:
                    pg_conn.execute(
                        """
                        INSERT INTO transactions (
                            id, chat_id, user_id, tx_date, item, merchant, bucket,
                            category, amount, payment_method, source_type, raw_input, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (
                            r["id"],
                            r["chat_id"],
                            r["user_id"],
                            r["tx_date"],
                            r["item"],
                            r["merchant"],
                            r["bucket"],
                            r["category"],
                            r["amount"],
                            r["payment_method"],
                            r["source_type"],
                            r["raw_input"],
                            r["created_at"],
                        ),
                    )
                _sync_serial_sequence(pg_conn, "transactions")

            # 4. reimbursements (pertahankan ID asli + ON CONFLICT DO NOTHING)
            if counts["reimbursements"] > 0:
                rows = sqlite_conn.execute(
                    """
                    SELECT id, chat_id, user_id, tx_date, merchant, person_name,
                           amount, status, notes, created_at, settled_at
                    FROM reimbursements
                    ORDER BY id ASC
                    """
                ).fetchall()
                for r in rows:
                    pg_conn.execute(
                        """
                        INSERT INTO reimbursements (
                            id, chat_id, user_id, tx_date, merchant, person_name,
                            amount, status, notes, created_at, settled_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (
                            r["id"],
                            r["chat_id"],
                            r["user_id"],
                            r["tx_date"],
                            r["merchant"],
                            r["person_name"],
                            r["amount"],
                            r["status"],
                            r["notes"],
                            r["created_at"],
                            r["settled_at"],
                        ),
                    )
                _sync_serial_sequence(pg_conn, "reimbursements")

            pg_conn.commit()
        print("Migrasi ke PostgreSQL selesai dengan sukses!")
    finally:
        sqlite_conn.close()


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Migrasi data SQLite lokal (expenses.db) ke PostgreSQL (Supabase)."
    )
    parser.add_argument(
        "--sqlite",
        default=os.getenv("DB_PATH", "expenses.db"),
        help="Path file SQLite sumber (default: expenses.db)",
    )
    parser.add_argument(
        "--postgres",
        default=os.getenv("DATABASE_URL", ""),
        help="URL koneksi PostgreSQL tujuan (default: env DATABASE_URL)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Hanya tampilkan jumlah baris tanpa menulis ke PostgreSQL",
    )
    args = parser.parse_args()

    if not args.dry_run and not args.postgres.startswith(("postgres://", "postgresql://")):
        print(
            "Error: --postgres / DATABASE_URL harus diawali postgresql:// atau postgres://",
            file=sys.stderr,
        )
        sys.exit(1)

    migrate(sqlite_path=args.sqlite, postgres_url=args.postgres, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
