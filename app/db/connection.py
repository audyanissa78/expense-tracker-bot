"""Manajemen koneksi dual-backend: PostgreSQL (psycopg v3) dan SQLite lokal."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Literal

BackendType = Literal["postgresql", "sqlite"]


def detect_backend(database_url: str) -> BackendType:
    """Deteksi driver database berdasarkan skema `DATABASE_URL`."""
    raw = (database_url or "").strip().lower()
    if raw.startswith(("postgres://", "postgresql://")):
        return "postgresql"
    return "sqlite"


def normalize_postgres_url(database_url: str) -> str:
    """Pastikan skema menggunakan `postgresql://` (kompatibel psycopg v3)."""
    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def normalize_sqlite_path(database_url: str) -> str:
    """Konversi URL `sqlite:///path` atau path file biasa menjadi path SQLite."""
    raw = (database_url or "").strip()
    if not raw:
        return "expenses.db"
    if raw == "sqlite:///:memory:" or raw == ":memory:":
        return ":memory:"
    if raw.startswith("sqlite:///"):
        return raw[len("sqlite:///") :]
    if raw.startswith("sqlite://"):
        return raw[len("sqlite://") :]
    return raw


class DatabaseConnection:
    """Abstraksi tipis koneksi & parameter placeholder (`%s` Postgres, `?` SQLite).

    Menghindari SQL string interpolation untuk seluruh nilai parameter.
    """

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url.strip()
        self.backend: BackendType = detect_backend(self.database_url)
        self.placeholder: str = "%s" if self.backend == "postgresql" else "?"

    def ping(self) -> bool:
        """Cek konektivitas database untuk endpoint `/api/health`."""
        with self.connect() as conn:
            cur = conn.execute("SELECT 1 AS ok")
            row = cur.fetchone()
            return bool(row)

    @contextmanager
    def connect(self) -> Iterator[object]:
        if self.backend == "postgresql":
            import psycopg
            from psycopg.rows import dict_row

            dsn = normalize_postgres_url(self.database_url)
            conn = psycopg.connect(
                dsn,
                row_factory=dict_row,
                connect_timeout=10,
                prepare_threshold=None,  # Aman untuk PgBouncer / Supabase Transaction Pooler
            )
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            db_path = normalize_sqlite_path(self.database_url)
            if db_path != ":memory:":
                path_obj = Path(db_path)
                if path_obj.parent and str(path_obj.parent) not in ("", "."):
                    path_obj.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
