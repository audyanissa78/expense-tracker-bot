"""Service perhitungan periode apple-to-apple (Asia/Jakarta), metrik perbandingan, & formatter."""

from __future__ import annotations

import calendar
import html
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.config import BUCKET_LABELS, format_rupiah
from app.db.repository import ExpenseRepository, today_jakarta
from app.services.budgets import format_quota_lines


@dataclass(frozen=True)
class PeriodRanges:
    """Rentang tanggal periode aktif dan pembanding apple-to-apple."""

    mode: str
    label: str
    curr_start: date
    curr_end: date
    prev_start: date
    prev_end: date
    days_elapsed: int
    prev_days: int


def get_period_ranges(mode: str, today: date | None = None) -> PeriodRanges:
    """Hitung rentang tanggal periode aktif vs periode sebelumnya secara apple-to-apple."""
    ref = today or today_jakarta()
    normalized = (mode or "hari").strip().lower()

    if normalized in ("hari", "harian", "today", "daily"):
        prev_day = ref - timedelta(days=1)
        return PeriodRanges(
            mode="hari",
            label="Hari Ini",
            curr_start=ref,
            curr_end=ref,
            prev_start=prev_day,
            prev_end=prev_day,
            days_elapsed=1,
            prev_days=1,
        )

    if normalized in ("minggu", "mingguan", "week", "weekly"):
        return PeriodRanges(
            mode="minggu",
            label="7 Hari Terakhir",
            curr_start=ref - timedelta(days=6),
            curr_end=ref,
            prev_start=ref - timedelta(days=13),
            prev_end=ref - timedelta(days=7),
            days_elapsed=7,
            prev_days=7,
        )

    if normalized in ("bulan", "bulanan", "month", "monthly", "mtd"):
        curr_start = ref.replace(day=1)
        prev_month_end_full = curr_start - timedelta(days=1)
        prev_start = prev_month_end_full.replace(day=1)
        last_day_prev = calendar.monthrange(prev_start.year, prev_start.month)[1]
        prev_end = prev_start.replace(day=min(ref.day, last_day_prev))
        prev_days = (prev_end - prev_start).days + 1
        return PeriodRanges(
            mode="bulan",
            label="Bulan Ini (MTD)",
            curr_start=curr_start,
            curr_end=ref,
            prev_start=prev_start,
            prev_end=prev_end,
            days_elapsed=ref.day,
            prev_days=prev_days,
        )

    raise ValueError(f"Mode rekap tidak dikenali: {mode}")


def compute_diff_metrics(curr_total: int, prev_total: int) -> dict[str, Any]:
    """Hitung selisih nominal & persentase perubahan (aman dari division by zero)."""
    diff_amount = int(curr_total) - int(prev_total)
    if prev_total == 0:
        return {
            "diff_amount": diff_amount,
            "diff_pct": None,
            "is_new": True,
            "comparison_label": "baru (periode lalu Rp0)",
        }

    diff_pct = round((diff_amount / prev_total) * 100, 1)
    if diff_amount > 0:
        sign, trend = "+", "naik"
    elif diff_amount < 0:
        sign, trend = "", "turun"
    else:
        sign, trend = "", "tetap"

    return {
        "diff_amount": diff_amount,
        "diff_pct": diff_pct,
        "is_new": False,
        "comparison_label": (
            f"{trend} {sign}{diff_pct:.1f}% ({sign}{format_rupiah(diff_amount)})"
            if diff_amount != 0
            else "sama persis (0.0%)"
        ),
    }


def compute_calendar_daily_average(total: int, days_elapsed: int) -> float:
    """Rata-rata harian kalender (hari tanpa transaksi tetap ikut dihitung)."""
    if days_elapsed <= 0:
        return 0.0
    return total / days_elapsed


def get_period_comparison(
    repo: ExpenseRepository,
    curr_start: date,
    curr_end: date,
    prev_start: date,
    prev_end: date,
    chat_id: int | None = None,
    bucket: str | None = None,
) -> dict[str, Any]:
    raw = repo.get_period_comparison_raw(
        curr_start=curr_start,
        curr_end=curr_end,
        prev_start=prev_start,
        prev_end=prev_end,
        chat_id=chat_id,
        bucket=bucket,
    )
    return {**raw, **compute_diff_metrics(raw["total"], raw["prev_total"])}


def build_period_report(
    repo: ExpenseRepository,
    mode: str,
    today: date | None = None,
    chat_id: int | None = None,
) -> dict[str, Any]:
    """Susun laporan lengkap dari tabel transactions + ringkasan terpisah reimbursements."""
    ranges = get_period_ranges(mode, today=today)
    overall = get_period_comparison(
        repo,
        ranges.curr_start,
        ranges.curr_end,
        ranges.prev_start,
        ranges.prev_end,
        chat_id=chat_id,
    )
    harian_only = get_period_comparison(
        repo,
        ranges.curr_start,
        ranges.curr_end,
        ranges.prev_start,
        ranges.prev_end,
        chat_id=chat_id,
        bucket="harian",
    )
    categories = repo.get_category_breakdown(
        ranges.curr_start, ranges.curr_end, chat_id=chat_id
    )
    buckets = repo.get_bucket_breakdown(
        ranges.curr_start, ranges.curr_end, chat_id=chat_id
    )
    max_daily = repo.get_max_daily_spend(
        ranges.curr_start, ranges.curr_end, chat_id=chat_id
    )
    max_daily_harian = repo.get_max_daily_spend(
        ranges.curr_start, ranges.curr_end, chat_id=chat_id, bucket="harian"
    )
    return {
        "ranges": ranges,
        "overall": overall,
        "harian_only": harian_only,
        "overall_daily_avg": compute_calendar_daily_average(
            int(overall["total"]), ranges.days_elapsed
        ),
        "harian_daily_avg": compute_calendar_daily_average(
            int(harian_only["total"]), ranges.days_elapsed
        ),
        "max_daily": max_daily,
        "max_daily_harian": max_daily_harian,
        "buckets": buckets,
        "categories": categories,
        "pending_reimbursements": repo.get_pending_reimbursement_summary(
            chat_id=chat_id
        ),
    }


def _esc(value: object) -> str:
    return html.escape(str(value or ""))


def format_period_report_text(report: dict[str, Any]) -> str:
    ranges: PeriodRanges = report["ranges"]
    overall = report["overall"]
    harian_only = report["harian_only"]
    buckets: list[dict[str, Any]] = report["buckets"]
    categories: list[dict[str, Any]] = report["categories"]
    max_daily = report["max_daily"]
    max_daily_harian = report["max_daily_harian"]
    overall_avg = float(report["overall_daily_avg"])
    harian_avg = float(report["harian_daily_avg"])
    pending_reimb = report.get("pending_reimbursements")

    curr_range = (
        ranges.curr_start.isoformat()
        if ranges.curr_start == ranges.curr_end
        else f"{ranges.curr_start.isoformat()} s.d. {ranges.curr_end.isoformat()}"
    )
    prev_range = (
        ranges.prev_start.isoformat()
        if ranges.prev_start == ranges.prev_end
        else f"{ranges.prev_start.isoformat()} s.d. {ranges.prev_end.isoformat()}"
    )

    if int(overall["tx_count"]) == 0:
        lines = [
            f"📊 <b>Rekap {_esc(ranges.label)}</b> ({curr_range})",
            "",
            "Belum ada transaksi tercatat pada periode ini.",
            f"Periode pembanding ({prev_range}): {format_rupiah(int(overall['prev_total']))} "
            f"({int(overall['prev_tx_count'])} transaksi).",
        ]
        if isinstance(pending_reimb, dict) and int(pending_reimb.get("count", 0)) > 0:
            lines.extend(
                [
                    "",
                    f"💸 <i>Piutang talangan aktif (di luar pengeluaran pribadi):</i> "
                    f"<b>{format_rupiah(int(pending_reimb['total_amount']))}</b> "
                    f"({int(pending_reimb['count'])} item) — cek /piutang",
                ]
            )
        lines.extend(
            [
                "",
                "<i>Kirim pesan seperti \"nasi goreng 25k\" atau foto struk/QRIS untuk mulai mencatat.</i>",
            ]
        )
        return "\n".join(lines)

    lines = [
        f"📊 <b>Rekap {_esc(ranges.label)}</b>",
        f"Periode aktif: {curr_range} ({ranges.days_elapsed} hari)",
        f"Pembanding: {prev_range} ({ranges.prev_days} hari)",
        "",
        f"• Total keseluruhan: <b>{format_rupiah(int(overall['total']))}</b> ({int(overall['tx_count'])} trx)",
        f"• vs periode lalu ({format_rupiah(int(overall['prev_total']))}): "
        f"<b>{_esc(overall['comparison_label'])}</b>",
    ]

    if ranges.days_elapsed > 1:
        lines.extend(
            [
                f"• Rata-rata/hari (semua): {format_rupiah(round(overall_avg))}",
                f"• Rata-rata/hari (khusus <code>harian</code>): {format_rupiah(round(harian_avg))}",
            ]
        )
    else:
        lines.append(
            f"• Khusus <code>harian</code>: {format_rupiah(int(harian_only['total']))} "
            f"({int(harian_only['tx_count'])} trx)"
        )

    if max_daily:
        peak_line = (
            f"• Hari terboros (semua): <b>{format_rupiah(int(max_daily['daily_total']))}</b> "
            f"({_esc(max_daily['tx_date'])})"
        )
        if max_daily_harian and max_daily_harian != max_daily:
            peak_line += (
                f"\n• Hari terboros (<code>harian</code>): "
                f"{format_rupiah(int(max_daily_harian['daily_total']))} "
                f"({_esc(max_daily_harian['tx_date'])})"
            )
        lines.append(peak_line)

    lines.extend(["", "<b>Ringkasan per Bucket:</b>"])
    for b in buckets:
        label = BUCKET_LABELS.get(b["bucket"], b["bucket"])
        lines.append(
            f"• <code>{_esc(b['bucket'])}</code> ({_esc(label)}): "
            f"<b>{format_rupiah(int(b['total']))}</b> ({int(b['tx_count'])} trx)"
        )

    lines.extend(["", "<b>Breakdown Kategori (terbesar dulu):</b>"])
    for idx, cat in enumerate(categories[:12], start=1):
        lines.append(
            f"{idx}. {_esc(cat['category'])} [<code>{_esc(cat['bucket'])}</code>]: "
            f"<b>{format_rupiah(int(cat['total']))}</b> ({int(cat['tx_count'])} trx)"
        )
    if len(categories) > 12:
        lines.append(f"<i>... dan {len(categories) - 12} kategori lainnya.</i>")

    if isinstance(pending_reimb, dict) and int(pending_reimb.get("count", 0)) > 0:
        lines.extend(
            [
                "",
                f"💸 <i>Piutang talangan aktif (di luar pengeluaran pribadi):</i> "
                f"<b>{format_rupiah(int(pending_reimb['total_amount']))}</b> "
                f"({int(pending_reimb['count'])} item) — cek /piutang",
            ]
        )

    return "\n".join(lines)


def format_digest_text(
    report: dict[str, Any],
    quota_snapshots: list[dict[str, Any]],
) -> str:
    """Format ringkasan digest malam pukul 21.00 WIB."""
    ranges: PeriodRanges = report["ranges"]
    overall = report["overall"]
    buckets: list[dict[str, Any]] = report["buckets"]
    categories: list[dict[str, Any]] = report["categories"]
    pending_reimb = report.get("pending_reimbursements")

    lines = [
        f"🌙 <b>Digest Pengeluaran Malam — {_esc(ranges.curr_start.isoformat())} (21.00 WIB)</b>",
        "",
    ]

    if int(overall["tx_count"]) == 0:
        lines.append("Hari ini belum ada pengeluaran tercatat. Mantap, lanjutkan! 🎉")
    else:
        lines.append(
            f"Total hari ini: <b>{format_rupiah(int(overall['total']))}</b> "
            f"({int(overall['tx_count'])} transaksi)"
        )
        lines.append(
            f"vs kemarin ({format_rupiah(int(overall['prev_total']))}): "
            f"{_esc(overall['comparison_label'])}"
        )
        lines.append("")
        lines.append("<b>Per Bucket:</b>")
        for b in buckets:
            lines.append(
                f"• <code>{_esc(b['bucket'])}</code>: {format_rupiah(int(b['total']))} "
                f"({int(b['tx_count'])} trx)"
            )
        top_cat = categories[0]
        lines.extend(
            [
                "",
                f"Kategori terbesar: <b>{_esc(top_cat['category'])}</b> "
                f"({format_rupiah(int(top_cat['total']))})",
            ]
        )

    highlights = [
        s for s in quota_snapshots if s["scope"] == "bucket" or s["period_type"] == "daily"
    ]
    lines.extend(["", "<b>Sisa Kuota:</b>", *format_quota_lines(highlights)])

    if isinstance(pending_reimb, dict) and int(pending_reimb.get("count", 0)) > 0:
        lines.extend(
            [
                "",
                f"💸 <i>Piutang talangan aktif (di luar pengeluaran pribadi):</i> "
                f"<b>{format_rupiah(int(pending_reimb['total_amount']))}</b> "
                f"({int(pending_reimb['count'])} item) — cek /piutang",
            ]
        )
    return "\n".join(lines)
