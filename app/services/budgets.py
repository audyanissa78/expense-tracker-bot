"""Service evaluasi kuota anggaran & indikator peringatan (✅ / ⚠️ / 🚨)."""

from __future__ import annotations

import html
from datetime import date
from typing import Any

from app.config import BUCKET_LABELS, format_rupiah
from app.db.repository import ExpenseRepository

PERIOD_ALIASES: dict[str, str] = {
    "daily": "daily",
    "harian": "daily",
    "hari": "daily",
    "monthly": "monthly",
    "bulanan": "monthly",
    "bulan": "monthly",
}


def evaluate_quota_status(spent: int, limit_amount: int) -> tuple[int, str, str]:
    """Evaluasi sisa kuota dan indikator peringatan (✅ / ⚠️ / 🚨)."""
    remaining = int(limit_amount) - int(spent)
    if limit_amount <= 0:
        return remaining, "⚠️", "batas belum valid"
    ratio = spent / limit_amount
    if ratio > 1.0:
        return remaining, "🚨", "melewati batas"
    if ratio >= 0.8:
        return remaining, "⚠️", "hampir habis"
    return remaining, "✅", "aman"


def get_quota_snapshot(
    repo: ExpenseRepository,
    bucket: str,
    category: str,
    target_date: date,
    chat_id: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluasi kuota kategori (jika ada) dan bucket terkait."""
    budgets = repo.get_applicable_budgets(bucket, category)
    has_harian_daily_bucket = any(
        b["bucket"] == "harian" and b["category"] == "" and b["period_type"] == "daily"
        for b in budgets
    )
    if bucket == "harian" and not has_harian_daily_bucket:
        budgets.append(
            {
                "bucket": "harian",
                "category": "",
                "period_type": "daily",
                "limit_amount": repo.default_daily_budget,
            }
        )

    snapshots: list[dict[str, Any]] = []
    for b in budgets:
        spent = repo.get_spent_for_quota(
            bucket=b["bucket"],
            category=b["category"],
            period_type=b["period_type"],
            target_date=target_date,
            chat_id=chat_id,
        )
        limit_amount = int(b["limit_amount"])
        remaining, indicator, status_text = evaluate_quota_status(spent, limit_amount)
        snapshots.append(
            {
                "scope": "category" if b["category"] else "bucket",
                "bucket": b["bucket"],
                "category": b["category"],
                "period_type": b["period_type"],
                "limit_amount": limit_amount,
                "spent": spent,
                "remaining": remaining,
                "indicator": indicator,
                "status_text": status_text,
            }
        )
    return snapshots


def get_all_quota_snapshots(
    repo: ExpenseRepository,
    target_date: date,
    chat_id: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluasi seluruh batas kuota yang terdaftar di database."""
    snapshots: list[dict[str, Any]] = []
    for b in repo.list_budgets():
        spent = repo.get_spent_for_quota(
            bucket=b["bucket"],
            category=b["category"],
            period_type=b["period_type"],
            target_date=target_date,
            chat_id=chat_id,
        )
        limit_amount = int(b["limit_amount"])
        remaining, indicator, status_text = evaluate_quota_status(spent, limit_amount)
        snapshots.append(
            {
                "scope": "category" if b["category"] else "bucket",
                "bucket": b["bucket"],
                "category": b["category"],
                "period_type": b["period_type"],
                "limit_amount": limit_amount,
                "spent": spent,
                "remaining": remaining,
                "indicator": indicator,
                "status_text": status_text,
            }
        )
    return snapshots


def period_label(period_type: str) -> str:
    return "harian" if period_type == "daily" else "bulanan"


def format_quota_lines(snapshots: list[dict[str, Any]]) -> list[str]:
    if not snapshots:
        return ["• Belum ada batas kuota untuk kategori/bucket ini."]
    lines: list[str] = []
    for snap in snapshots:
        label = (
            f"Kategori {snap['category']}"
            if snap["scope"] == "category"
            else f"Bucket {BUCKET_LABELS.get(snap['bucket'], snap['bucket'])}"
        )
        period = period_label(snap["period_type"])
        remaining = int(snap["remaining"])
        rem_text = (
            f"sisa {format_rupiah(remaining)}"
            if remaining >= 0
            else f"lewat {format_rupiah(abs(remaining))}"
        )
        lines.append(
            f"{snap['indicator']} <b>{html.escape(label)}</b> ({period}): "
            f"{format_rupiah(int(snap['spent']))} / {format_rupiah(int(snap['limit_amount']))} "
            f"— {rem_text} ({html.escape(str(snap['status_text']))})"
        )
    return lines
