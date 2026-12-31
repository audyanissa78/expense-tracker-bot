"""Repository layer untuk seluruh operasi database (PostgreSQL & SQLite)."""

from __future__ import annotations

import calendar
import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

from app.config import BUCKETS, PERIOD_TYPES, TZ, build_default_budgets
from app.db.connection import DatabaseConnection
from app.db.schema import get_ddl_statements


def now_jakarta() -> datetime:
    """Waktu saat ini dalam zona waktu Asia/Jakarta (WIB)."""
    return datetime.now(TZ)


def today_jakarta() -> date:
    """Tanggal hari ini dalam zona waktu Asia/Jakarta (WIB)."""
    return now_jakarta().date()


class ExpenseRepository:
    """Repository SQL parameter-bound untuk transaksi, anggaran, piutang, dan webhook state."""

    def __init__(self, database_url: str, default_daily_budget: int = 100_000) -> None:
        self.db = DatabaseConnection(database_url)
        self.default_daily_budget = max(int(default_daily_budget), 1)

    @property
    def backend(self) -> str:
        return self.db.backend

    @property
    def _p(self) -> str:
        return self.db.placeholder

    def ping(self) -> bool:
        return self.db.ping()

    def init_db(self, seed_defaults: bool = True) -> None:
        """Buat skema tabel relasional & index jika belum ada, lalu seed anggaran default."""
        statements = get_ddl_statements(self.db.backend)
        with self.db.connect() as conn:
            for stmt in statements:
                conn.execute(stmt)

            if seed_defaults:
                p = self._p
                timestamp = now_jakarta().isoformat()
                sql = (
                    f"INSERT INTO category_budgets "
                    f"(bucket, category, period_type, limit_amount, updated_at) "
                    f"VALUES ({p}, {p}, {p}, {p}, {p}) "
                    f"ON CONFLICT (bucket, category, period_type) DO NOTHING"
                )
                for bucket, category, period_type, limit_amount in build_default_budgets(
                    self.default_daily_budget
                ):
                    conn.execute(
                        sql, (bucket, category, period_type, limit_amount, timestamp)
                    )

    # ------------------------------------------------------------------
    # Idempotency Webhook (processed_updates)
    # ------------------------------------------------------------------

    def claim_update(
        self,
        update_id: int,
        user_id: int | None = None,
        chat_id: int | None = None,
    ) -> bool:
        """Klaim `update_id` secara atomik. Mengembalikan True bila baru, False bila duplikat."""
        p = self._p
        now_iso = now_jakarta().isoformat()
        sql = (
            f"INSERT INTO processed_updates (update_id, user_id, chat_id, status, processed_at) "
            f"VALUES ({p}, {p}, {p}, 'processing', {p}) "
            f"ON CONFLICT (update_id) DO NOTHING"
        )
        with self.db.connect() as conn:
            cur = conn.execute(sql, (int(update_id), user_id, chat_id, now_iso))
            return bool(cur.rowcount and cur.rowcount > 0)

    def mark_update_status(self, update_id: int, status: str) -> None:
        if status not in ("processing", "done", "failed"):
            raise ValueError(f"Status update tidak valid: {status}")
        p = self._p
        now_iso = now_jakarta().isoformat()
        with self.db.connect() as conn:
            conn.execute(
                f"UPDATE processed_updates SET status = {p}, processed_at = {p} "
                f"WHERE update_id = {p}",
                (status, now_iso, int(update_id)),
            )

    def has_processed_update(self, update_id: int) -> bool:
        p = self._p
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT 1 FROM processed_updates WHERE update_id = {p}",
                (int(update_id),),
            ).fetchone()
            return row is not None

    # ------------------------------------------------------------------
    # Persistent Split Bill Drafts (aman untuk serverless multi-instance)
    # ------------------------------------------------------------------

    def save_split_draft(
        self,
        *,
        draft_id: str,
        owner_user_id: int,
        chat_id: int,
        payload_json: str,
        source_type: str = "text",
        raw_input: str | None = None,
        ttl_minutes: int = 30,
    ) -> None:
        p = self._p
        now = now_jakarta()
        expires = now + timedelta(minutes=max(ttl_minutes, 1))
        with self.db.connect() as conn:
            conn.execute(
                f"DELETE FROM split_drafts WHERE expires_at < {p}",
                (now.isoformat(),),
            )
            conn.execute(
                f"""
                INSERT INTO split_drafts (
                    draft_id, owner_user_id, chat_id, payload_json,
                    source_type, raw_input, created_at, expires_at
                )
                VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})
                ON CONFLICT (draft_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    expires_at = excluded.expires_at
                """,
                (
                    draft_id,
                    int(owner_user_id),
                    int(chat_id),
                    payload_json,
                    source_type if source_type in ("text", "image") else "text",
                    raw_input,
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )

    def get_split_draft(self, draft_id: str) -> dict[str, Any] | None:
        p = self._p
        now_iso = now_jakarta().isoformat()
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT * FROM split_drafts WHERE draft_id = {p}",
                (draft_id,),
            ).fetchone()
            if not row:
                return None
            data = dict(row)
            if str(data["expires_at"]) < now_iso:
                conn.execute(
                    f"DELETE FROM split_drafts WHERE draft_id = {p}",
                    (draft_id,),
                )
                return None
            return data

    def delete_split_draft(self, draft_id: str) -> bool:
        p = self._p
        with self.db.connect() as conn:
            cur = conn.execute(
                f"DELETE FROM split_drafts WHERE draft_id = {p}",
                (draft_id,),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    # ------------------------------------------------------------------
    # Subscribers (digest malam 21.00 WIB)
    # ------------------------------------------------------------------

    def upsert_subscriber(
        self,
        chat_id: int,
        username: str | None = None,
        digest_enabled: bool = True,
    ) -> None:
        p = self._p
        timestamp = now_jakarta().isoformat()
        with self.db.connect() as conn:
            conn.execute(
                f"""
                INSERT INTO subscribers (chat_id, username, digest_enabled, updated_at)
                VALUES ({p}, {p}, {p}, {p})
                ON CONFLICT (chat_id) DO UPDATE SET
                    username = COALESCE(excluded.username, subscribers.username),
                    digest_enabled = excluded.digest_enabled,
                    updated_at = excluded.updated_at
                """,
                (int(chat_id), username, 1 if digest_enabled else 0, timestamp),
            )

    def get_digest_subscribers(self) -> list[int]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT chat_id FROM subscribers WHERE digest_enabled = 1 ORDER BY chat_id ASC"
            ).fetchall()
            return [int(row["chat_id"]) for row in rows]

    # ------------------------------------------------------------------
    # Transactions CRUD
    # ------------------------------------------------------------------

    def add_transaction(
        self,
        *,
        chat_id: int,
        tx_date: str | date,
        item: str,
        bucket: str,
        category: str,
        amount: int,
        user_id: int | None = None,
        merchant: str | None = None,
        payment_method: str | None = None,
        source_type: str = "text",
        raw_input: str | None = None,
    ) -> int:
        if bucket not in BUCKETS:
            raise ValueError(f"Bucket tidak valid: {bucket}")
        if amount <= 0:
            raise ValueError("Nominal transaksi harus lebih dari 0")
        if source_type not in ("text", "image"):
            source_type = "text"

        date_str = tx_date.isoformat() if isinstance(tx_date, date) else str(tx_date)
        created_at = now_jakarta().isoformat()
        p = self._p
        params = (
            int(chat_id),
            int(user_id) if user_id is not None else None,
            date_str,
            item.strip(),
            merchant.strip() if merchant else None,
            bucket,
            category.strip(),
            int(amount),
            payment_method.strip() if payment_method else None,
            source_type,
            raw_input,
            created_at,
        )

        sql = (
            f"INSERT INTO transactions ("
            f"chat_id, user_id, tx_date, item, merchant, bucket, category, "
            f"amount, payment_method, source_type, raw_input, created_at"
            f") VALUES ({', '.join([p] * 12)})"
        )
        with self.db.connect() as conn:
            if self.db.backend == "postgresql":
                row = conn.execute(sql + " RETURNING id", params).fetchone()
                return int(row["id"])
            cursor = conn.execute(sql, params)
            return int(cursor.lastrowid)

    def get_transaction(
        self, tx_id: int, chat_id: int | None = None
    ) -> dict[str, Any] | None:
        p = self._p
        query = f"SELECT * FROM transactions WHERE id = {p}"
        params: list[object] = [int(tx_id)]
        if chat_id is not None:
            query += f" AND chat_id = {p}"
            params.append(int(chat_id))

        with self.db.connect() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row else None

    def update_transaction_classification(
        self,
        tx_id: int,
        bucket: str,
        category: str,
        chat_id: int | None = None,
    ) -> dict[str, Any] | None:
        if bucket not in BUCKETS:
            raise ValueError(f"Bucket tidak valid: {bucket}")
        existing = self.get_transaction(tx_id, chat_id=chat_id)
        if not existing:
            return None

        p = self._p
        query = f"UPDATE transactions SET bucket = {p}, category = {p} WHERE id = {p}"
        params: list[object] = [bucket, category.strip(), int(tx_id)]
        if chat_id is not None:
            query += f" AND chat_id = {p}"
            params.append(int(chat_id))

        with self.db.connect() as conn:
            conn.execute(query, params)
            updated = conn.execute(
                f"SELECT * FROM transactions WHERE id = {p}", (int(tx_id),)
            ).fetchone()
            return dict(updated) if updated else None

    def delete_transaction(
        self, tx_id: int, chat_id: int | None = None
    ) -> dict[str, Any] | None:
        existing = self.get_transaction(tx_id, chat_id=chat_id)
        if not existing:
            return None

        p = self._p
        query = f"DELETE FROM transactions WHERE id = {p}"
        params: list[object] = [int(tx_id)]
        if chat_id is not None:
            query += f" AND chat_id = {p}"
            params.append(int(chat_id))

        with self.db.connect() as conn:
            conn.execute(query, params)
        return existing

    # ------------------------------------------------------------------
    # Reimbursements / Piutang Talangan (terpisah dari transactions)
    # ------------------------------------------------------------------

    def add_reimbursement(
        self,
        *,
        chat_id: int,
        tx_date: str | date,
        person_name: str,
        amount: int,
        merchant: str | None = None,
        notes: str | None = None,
        user_id: int | None = None,
        status: str = "pending",
    ) -> int:
        if amount <= 0:
            raise ValueError("Nominal piutang talangan harus lebih dari 0")
        if status not in ("pending", "settled"):
            raise ValueError(f"Status reimbursement tidak valid: {status}")

        person_clean = person_name.strip()
        if not person_clean:
            raise ValueError("Nama teman tidak boleh kosong")

        date_str = tx_date.isoformat() if isinstance(tx_date, date) else str(tx_date)
        now_iso = now_jakarta().isoformat()
        settled_at = now_iso if status == "settled" else None
        p = self._p
        params = (
            int(chat_id),
            int(user_id) if user_id is not None else None,
            date_str,
            merchant.strip() if merchant else None,
            person_clean,
            int(amount),
            status,
            notes.strip() if notes else None,
            now_iso,
            settled_at,
        )
        sql = (
            f"INSERT INTO reimbursements ("
            f"chat_id, user_id, tx_date, merchant, person_name, "
            f"amount, status, notes, created_at, settled_at"
            f") VALUES ({', '.join([p] * 10)})"
        )
        with self.db.connect() as conn:
            if self.db.backend == "postgresql":
                row = conn.execute(sql + " RETURNING id", params).fetchone()
                return int(row["id"])
            cursor = conn.execute(sql, params)
            return int(cursor.lastrowid)

    def get_reimbursement(
        self, reimb_id: int, chat_id: int | None = None
    ) -> dict[str, Any] | None:
        p = self._p
        query = f"SELECT * FROM reimbursements WHERE id = {p}"
        params: list[object] = [int(reimb_id)]
        if chat_id is not None:
            query += f" AND chat_id = {p}"
            params.append(int(chat_id))

        with self.db.connect() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row else None

    def list_reimbursements(
        self,
        *,
        status: str | None = "pending",
        chat_id: int | None = None,
    ) -> list[dict[str, Any]]:
        p = self._p
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            if status not in ("pending", "settled"):
                raise ValueError(f"Status reimbursement tidak valid: {status}")
            clauses.append(f"status = {p}")
            params.append(status)
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT
                id, chat_id, user_id, tx_date, merchant, person_name,
                amount, status, notes, created_at, settled_at
            FROM reimbursements
            {where_sql}
            ORDER BY tx_date DESC, id DESC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_pending_reimbursement_summary(
        self, chat_id: int | None = None
    ) -> dict[str, Any]:
        """Ringkasan piutang talangan aktif (pending) terpisah dari pengeluaran pribadi."""
        p = self._p
        clauses = ["status = 'pending'"]
        params: list[object] = []
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))

        where_sql = " AND ".join(clauses)
        with self.db.connect() as conn:
            totals_row = conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(amount), 0) AS total_amount,
                    COUNT(*) AS count
                FROM reimbursements
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
            # MIN(person_name) menjaga kompatibilitas strict GROUP BY di PostgreSQL
            by_person_rows = conn.execute(
                f"""
                SELECT
                    MIN(person_name) AS person_name,
                    COALESCE(SUM(amount), 0) AS total,
                    COUNT(*) AS count
                FROM reimbursements
                WHERE {where_sql}
                GROUP BY LOWER(person_name)
                ORDER BY total DESC, person_name ASC
                """,
                params,
            ).fetchall()

        return {
            "total_amount": int(totals_row["total_amount"]) if totals_row else 0,
            "count": int(totals_row["count"]) if totals_row else 0,
            "by_person": [
                {
                    "person_name": row["person_name"],
                    "total": int(row["total"]),
                    "count": int(row["count"]),
                }
                for row in by_person_rows
            ],
        }

    def settle_reimbursement(
        self, reimb_id: int, chat_id: int | None = None
    ) -> tuple[dict[str, Any] | None, bool]:
        """Tandai piutang talangan sebagai lunas (settled)."""
        existing = self.get_reimbursement(reimb_id, chat_id=chat_id)
        if not existing:
            return None, False
        if existing["status"] == "settled":
            return existing, False

        p = self._p
        settled_at = now_jakarta().isoformat()
        query = (
            f"UPDATE reimbursements SET status = 'settled', settled_at = {p} "
            f"WHERE id = {p}"
        )
        params: list[object] = [settled_at, int(reimb_id)]
        if chat_id is not None:
            query += f" AND chat_id = {p}"
            params.append(int(chat_id))

        with self.db.connect() as conn:
            conn.execute(query, params)
            updated = conn.execute(
                f"SELECT * FROM reimbursements WHERE id = {p}", (int(reimb_id),)
            ).fetchone()
            return (dict(updated), True) if updated else (None, False)

    # ------------------------------------------------------------------
    # Budgets / Quotas
    # ------------------------------------------------------------------

    def set_budget(
        self,
        bucket: str,
        category: str,
        period_type: str,
        limit_amount: int,
    ) -> None:
        if bucket not in BUCKETS:
            raise ValueError(f"Bucket tidak valid: {bucket}")
        if period_type not in PERIOD_TYPES:
            raise ValueError(f"Tipe periode tidak valid: {period_type}")
        if limit_amount <= 0:
            raise ValueError("Batas anggaran harus lebih dari 0")

        p = self._p
        timestamp = now_jakarta().isoformat()
        normalized_cat = category.strip()

        with self.db.connect() as conn:
            conn.execute(
                f"""
                INSERT INTO category_budgets
                    (bucket, category, period_type, limit_amount, updated_at)
                VALUES ({p}, {p}, {p}, {p}, {p})
                ON CONFLICT (bucket, category, period_type) DO UPDATE SET
                    limit_amount = excluded.limit_amount,
                    updated_at = excluded.updated_at
                """,
                (bucket, normalized_cat, period_type, int(limit_amount), timestamp),
            )

    def list_budgets(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT bucket, category, period_type, limit_amount, updated_at
                FROM category_budgets
                ORDER BY
                    CASE bucket
                        WHEN 'harian' THEN 1
                        WHEN 'bulanan' THEN 2
                        ELSE 3
                    END,
                    CASE WHEN category = '' THEN 0 ELSE 1 END,
                    category ASC,
                    period_type ASC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def get_applicable_budgets(self, bucket: str, category: str) -> list[dict[str, Any]]:
        p = self._p
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT bucket, category, period_type, limit_amount
                FROM category_budgets
                WHERE bucket = {p} AND (LOWER(category) = LOWER({p}) OR category = '')
                ORDER BY CASE WHEN category = '' THEN 1 ELSE 0 END, period_type ASC
                """,
                (bucket, category.strip()),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_spent_for_quota(
        self,
        bucket: str,
        category: str,
        period_type: str,
        target_date: date,
        chat_id: int | None = None,
    ) -> int:
        if period_type == "daily":
            start_str = target_date.isoformat()
            end_str = start_str
        else:
            start_str = target_date.replace(day=1).isoformat()
            last_day = calendar.monthrange(target_date.year, target_date.month)[1]
            end_str = target_date.replace(day=last_day).isoformat()

        p = self._p
        clauses = [f"tx_date BETWEEN {p} AND {p}", f"bucket = {p}"]
        params: list[object] = [start_str, end_str, bucket]

        if category:
            clauses.append(f"LOWER(category) = LOWER({p})")
            params.append(category.strip())
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))

        sql = (
            f"SELECT COALESCE(SUM(amount), 0) AS total "
            f"FROM transactions WHERE {' AND '.join(clauses)}"
        )
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
            return int(row["total"]) if row else 0

    # ------------------------------------------------------------------
    # Analytical Queries (CTE + Parameter Binding)
    # ------------------------------------------------------------------

    def get_daily_total(
        self,
        target_date: date,
        chat_id: int | None = None,
        bucket: str | None = None,
    ) -> int:
        p = self._p
        clauses = [f"tx_date = {p}"]
        params: list[object] = [target_date.isoformat()]
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))
        if bucket is not None:
            clauses.append(f"bucket = {p}")
            params.append(bucket)

        sql = (
            f"SELECT COALESCE(SUM(amount), 0) AS total "
            f"FROM transactions WHERE {' AND '.join(clauses)}"
        )
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
            return int(row["total"]) if row else 0

    def get_period_comparison_raw(
        self,
        curr_start: date,
        curr_end: date,
        prev_start: date,
        prev_end: date,
        chat_id: int | None = None,
        bucket: str | None = None,
    ) -> dict[str, int]:
        """Query perbandingan periode aktif vs sebelumnya menggunakan CTE SQL."""
        p = self._p
        extra_clauses: list[str] = []
        extra_params: list[object] = []
        if chat_id is not None:
            extra_clauses.append(f"chat_id = {p}")
            extra_params.append(int(chat_id))
        if bucket is not None:
            extra_clauses.append(f"bucket = {p}")
            extra_params.append(bucket)

        extra_sql = (" AND " + " AND ".join(extra_clauses)) if extra_clauses else ""

        sql = f"""
            WITH current_period AS (
                SELECT
                    COALESCE(SUM(amount), 0) AS total,
                    COUNT(*) AS tx_count
                FROM transactions
                WHERE tx_date BETWEEN {p} AND {p}{extra_sql}
            ),
            prev_period AS (
                SELECT
                    COALESCE(SUM(amount), 0) AS total,
                    COUNT(*) AS tx_count
                FROM transactions
                WHERE tx_date BETWEEN {p} AND {p}{extra_sql}
            )
            SELECT
                c.total AS total,
                c.tx_count AS tx_count,
                p.total AS prev_total,
                p.tx_count AS prev_tx_count
            FROM current_period c
            CROSS JOIN prev_period p
        """
        params: list[object] = [
            curr_start.isoformat(),
            curr_end.isoformat(),
            *extra_params,
            prev_start.isoformat(),
            prev_end.isoformat(),
            *extra_params,
        ]
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()

        return {
            "total": int(row["total"]) if row else 0,
            "tx_count": int(row["tx_count"]) if row else 0,
            "prev_total": int(row["prev_total"]) if row else 0,
            "prev_tx_count": int(row["prev_tx_count"]) if row else 0,
        }

    def get_category_breakdown(
        self,
        start_date: date,
        end_date: date,
        chat_id: int | None = None,
        bucket: str | None = None,
    ) -> list[dict[str, Any]]:
        p = self._p
        clauses = [f"tx_date BETWEEN {p} AND {p}"]
        params: list[object] = [start_date.isoformat(), end_date.isoformat()]
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))
        if bucket is not None:
            clauses.append(f"bucket = {p}")
            params.append(bucket)

        sql = f"""
            SELECT
                bucket,
                category,
                COALESCE(SUM(amount), 0) AS total,
                COUNT(*) AS tx_count
            FROM transactions
            WHERE {' AND '.join(clauses)}
            GROUP BY bucket, category
            ORDER BY total DESC, category ASC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [
                {
                    "bucket": row["bucket"],
                    "category": row["category"],
                    "total": int(row["total"]),
                    "tx_count": int(row["tx_count"]),
                }
                for row in rows
            ]

    def get_bucket_breakdown(
        self,
        start_date: date,
        end_date: date,
        chat_id: int | None = None,
    ) -> list[dict[str, Any]]:
        p = self._p
        clauses = [f"tx_date BETWEEN {p} AND {p}"]
        params: list[object] = [start_date.isoformat(), end_date.isoformat()]
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))

        sql = f"""
            SELECT
                bucket,
                COALESCE(SUM(amount), 0) AS total,
                COUNT(*) AS tx_count
            FROM transactions
            WHERE {' AND '.join(clauses)}
            GROUP BY bucket
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        bucket_map = {
            row["bucket"]: {
                "total": int(row["total"]),
                "tx_count": int(row["tx_count"]),
            }
            for row in rows
        }
        return [
            {
                "bucket": b,
                "total": bucket_map.get(b, {}).get("total", 0),
                "tx_count": bucket_map.get(b, {}).get("tx_count", 0),
            }
            for b in BUCKETS
        ]

    def get_max_daily_spend(
        self,
        start_date: date,
        end_date: date,
        chat_id: int | None = None,
        bucket: str | None = None,
    ) -> dict[str, Any] | None:
        p = self._p
        clauses = [f"tx_date BETWEEN {p} AND {p}"]
        params: list[object] = [start_date.isoformat(), end_date.isoformat()]
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))
        if bucket is not None:
            clauses.append(f"bucket = {p}")
            params.append(bucket)

        sql = f"""
            WITH daily_totals AS (
                SELECT tx_date, SUM(amount) AS daily_total
                FROM transactions
                WHERE {' AND '.join(clauses)}
                GROUP BY tx_date
            )
            SELECT tx_date, daily_total
            FROM daily_totals
            WHERE daily_total = (SELECT MAX(daily_total) FROM daily_totals)
            ORDER BY tx_date DESC
            LIMIT 1
        """
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
            if not row or row["daily_total"] is None:
                return None
            return {
                "tx_date": row["tx_date"],
                "daily_total": int(row["daily_total"]),
            }

    # ------------------------------------------------------------------
    # CSV Export
    # ------------------------------------------------------------------

    def get_transactions_in_range(
        self,
        start_date: date,
        end_date: date,
        chat_id: int | None = None,
    ) -> list[dict[str, Any]]:
        p = self._p
        clauses = [f"tx_date BETWEEN {p} AND {p}"]
        params: list[object] = [start_date.isoformat(), end_date.isoformat()]
        if chat_id is not None:
            clauses.append(f"chat_id = {p}")
            params.append(int(chat_id))

        sql = f"""
            SELECT
                id, tx_date, item, merchant, bucket, category,
                amount, payment_method, source_type, created_at
            FROM transactions
            WHERE {' AND '.join(clauses)}
            ORDER BY tx_date ASC, id ASC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def export_transactions_csv(
        self,
        start_date: date,
        end_date: date,
        chat_id: int | None = None,
    ) -> tuple[bytes, int]:
        rows = self.get_transactions_in_range(start_date, end_date, chat_id=chat_id)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "id",
                "tx_date",
                "item",
                "merchant",
                "bucket",
                "category",
                "amount",
                "payment_method",
                "source_type",
                "created_at",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["id"],
                    row["tx_date"],
                    row["item"],
                    row["merchant"] or "",
                    row["bucket"],
                    row["category"],
                    row["amount"],
                    row["payment_method"] or "",
                    row["source_type"],
                    row["created_at"],
                ]
            )
        return buffer.getvalue().encode("utf-8-sig"), len(rows)
