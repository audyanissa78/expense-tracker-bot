"""Unit test pytest untuk normalisasi nominal, periode MTD, CTE zero-division, dan bucket."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.db.repository import ExpenseRepository
from app.services.ai_parser import (
    ParsedExpense,
    extract_manual_override,
    map_bucket_and_category,
    normalize_amount,
)
from app.services.budgets import evaluate_quota_status
from app.services.reports import (
    build_period_report,
    compute_calendar_daily_average,
    compute_diff_metrics,
    get_period_comparison,
    get_period_ranges,
)


def _make_repo(tmp_path: Path, name: str = "test.db") -> ExpenseRepository:
    repo = ExpenseRepository(
        database_url=f"sqlite:///{tmp_path / name}",
        default_daily_budget=100_000,
    )
    repo.init_db()
    return repo


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("25k", 25_000),
        ("25K", 25_000),
        ("25rb", 25_000),
        ("25 ribu", 25_000),
        ("1.5jt", 1_500_000),
        ("1,5 jt", 1_500_000),
        ("2 juta", 2_000_000),
        ("1.5k", 1_500),
        ("Rp 1.250.000", 1_250_000),
        ("Rp25.000,-", 25_000),
        ("25.000,00", 25_000),
        ("1,250,000", 1_250_000),
        ("1,250,000.00", 1_250_000),
        ("45000", 45_000),
        (30_000, 30_000),
        (15_000.0, 15_000),
        ("0", 0),
        ("-5000", 0),
        ("Rp -10.000", 0),
        ("tidak terbaca", 0),
        ("", 0),
        (None, 0),
        (True, 0),
    ],
)
def test_normalize_amount(raw, expected):
    assert normalize_amount(raw) == expected


def test_compute_diff_metrics_zero_previous():
    metrics = compute_diff_metrics(curr_total=75_000, prev_total=0)
    assert metrics["diff_amount"] == 75_000
    assert metrics["diff_pct"] is None
    assert metrics["is_new"] is True
    assert metrics["comparison_label"] == "baru (periode lalu Rp0)"


def test_compute_diff_metrics_normal_increase_and_decrease():
    up = compute_diff_metrics(curr_total=150_000, prev_total=100_000)
    assert up["diff_amount"] == 50_000
    assert up["diff_pct"] == 50.0
    assert up["is_new"] is False
    assert "+50.0%" in str(up["comparison_label"])

    down = compute_diff_metrics(curr_total=75_000, prev_total=100_000)
    assert down["diff_amount"] == -25_000
    assert down["diff_pct"] == -25.0
    assert "-25.0%" in str(down["comparison_label"])


def test_cte_period_comparison_zero_prev(tmp_path: Path):
    repo = _make_repo(tmp_path)
    repo.add_transaction(
        chat_id=1,
        tx_date=date(2026, 12, 31),
        item="Nasi goreng",
        bucket="harian",
        category="Makan",
        amount=25_000,
    )

    comp = get_period_comparison(
        repo,
        curr_start=date(2026, 12, 31),
        curr_end=date(2026, 12, 31),
        prev_start=date(2026, 12, 30),
        prev_end=date(2026, 12, 30),
        chat_id=1,
    )
    assert comp["total"] == 25_000
    assert comp["tx_count"] == 1
    assert comp["prev_total"] == 0
    assert comp["prev_tx_count"] == 0
    assert comp["diff_pct"] is None
    assert comp["is_new"] is True
    assert comp["comparison_label"] == "baru (periode lalu Rp0)"


def test_period_ranges_daily_and_rolling_week():
    today = date(2026, 12, 31)
    daily = get_period_ranges("hari", today=today)
    assert daily.curr_start == date(2026, 12, 31)
    assert daily.prev_start == date(2026, 12, 30)
    assert daily.days_elapsed == 1

    weekly = get_period_ranges("minggu", today=today)
    assert weekly.curr_start == date(2026, 12, 25)
    assert weekly.curr_end == date(2026, 12, 31)
    assert weekly.prev_start == date(2026, 12, 18)
    assert weekly.prev_end == date(2026, 12, 24)
    assert weekly.days_elapsed == 7


def test_period_ranges_mtd_edge_cases():
    dec_mtd = get_period_ranges("bulan", today=date(2026, 12, 31))
    assert dec_mtd.prev_start == date(2026, 11, 1)
    assert dec_mtd.prev_end == date(2026, 11, 30)
    assert dec_mtd.days_elapsed == 31
    assert dec_mtd.prev_days == 30

    assert get_period_ranges("bulan", today=date(2025, 3, 31)).prev_end == date(2025, 2, 28)
    assert get_period_ranges("bulan", today=date(2024, 3, 31)).prev_end == date(2024, 2, 29)
    assert get_period_ranges("bulan", today=date(2026, 1, 15)).prev_end == date(2025, 12, 15)


def test_period_ranges_invalid_mode():
    with pytest.raises(ValueError):
        get_period_ranges("tahunan", today=date(2026, 12, 31))


@pytest.mark.parametrize(
    ("raw_category", "raw_bucket", "expected_bucket", "expected_category"),
    [
        ("Makan", None, "harian", "Makan"),
        ("kopi susu", None, "harian", "Kopi/Jajan"),
        ("ojol gojek", None, "harian", "Transport"),
        ("token pln", None, "bulanan", "Listrik/Token"),
        ("kuota internet", None, "bulanan", "Kuota"),
        ("vitamin c", None, "bulanan", "Vitamin/Suplemen"),
        ("obat flu apotek", None, "tak_terduga", "Obat/Klinik"),
        ("servis motor", None, "tak_terduga", "Perbaikan"),
        ("kondangan teman", None, "tak_terduga", "Kado/Kondangan"),
        ("sesuatu yang aneh", None, "tak_terduga", "Lainnya"),
        ("Makan", "tak_terduga", "tak_terduga", "Makan"),
        ("Lainnya", "bulanan", "bulanan", "Lainnya"),
    ],
)
def test_map_bucket_and_category(raw_category, raw_bucket, expected_bucket, expected_category):
    assert map_bucket_and_category(raw_category, raw_bucket) == (
        expected_bucket,
        expected_category,
    )


def test_extract_manual_override():
    cleaned, bucket, category = extract_manual_override(
        "beli vitamin c 50k #bulanan #Vitamin/Suplemen"
    )
    assert cleaned == "beli vitamin c 50k"
    assert bucket == "bulanan"
    assert category == "Vitamin/Suplemen"

    cleaned2, bucket2, category2 = extract_manual_override(
        "makan siang 25k bucket:tak_terduga kategori:Kado/Kondangan"
    )
    assert cleaned2 == "makan siang 25k"
    assert bucket2 == "tak_terduga"
    assert category2 == "Kado/Kondangan"


def test_parsed_expense_finalize_realigns_and_rejects_zero():
    valid = ParsedExpense(
        is_valid=True,
        bucket="harian",
        category="Obat/Klinik",
        item="Obat batuk",
        amount="35k",  # type: ignore[arg-type]
    ).finalize(today=date(2026, 12, 31))
    assert valid.is_valid is True
    assert valid.bucket == "tak_terduga"
    assert valid.category == "Obat/Klinik"
    assert valid.amount == 35_000

    invalid = ParsedExpense(
        is_valid=True,
        bucket="harian",
        category="Makan",
        item="Struk buram",
        amount=0,
    ).finalize(today=date(2026, 12, 31))
    assert invalid.is_valid is False
    assert invalid.reason is not None


def test_evaluate_quota_status():
    assert evaluate_quota_status(15_000, 30_000) == (15_000, "✅", "aman")
    assert evaluate_quota_status(25_000, 30_000) == (5_000, "⚠️", "hampir habis")
    assert evaluate_quota_status(30_000, 30_000) == (0, "⚠️", "hampir habis")
    assert evaluate_quota_status(45_000, 30_000) == (-15_000, "🚨", "melewati batas")


def test_report_metrics_breakdown_and_csv(tmp_path: Path):
    repo = _make_repo(tmp_path, "reports.db")
    repo.add_transaction(
        chat_id=42,
        tx_date=date(2026, 12, 26),
        item="Nasi padang",
        bucket="harian",
        category="Makan",
        amount=35_000,
    )
    tx_obat = repo.add_transaction(
        chat_id=42,
        tx_date=date(2026, 12, 31),
        item="Klinik & obat",
        bucket="tak_terduga",
        category="Obat/Klinik",
        amount=175_000,
    )
    repo.add_transaction(
        chat_id=42,
        tx_date=date(2026, 12, 31),
        item="Token listrik",
        bucket="bulanan",
        category="Listrik/Token",
        amount=140_000,
    )

    report = build_period_report(repo, "minggu", today=date(2026, 12, 31), chat_id=42)
    assert report["overall"]["total"] == 350_000
    assert report["overall"]["is_new"] is True
    assert report["harian_only"]["total"] == 35_000
    assert report["overall_daily_avg"] == pytest.approx(50_000.0)
    assert report["harian_daily_avg"] == pytest.approx(5_000.0)
    assert compute_calendar_daily_average(350_000, 7) == pytest.approx(50_000.0)
    assert report["max_daily"] == {"tx_date": "2026-12-31", "daily_total": 315_000}
    assert report["max_daily_harian"] == {"tx_date": "2026-12-26", "daily_total": 35_000}
    assert [c["category"] for c in report["categories"]] == [
        "Obat/Klinik",
        "Listrik/Token",
        "Makan",
    ]
    assert {b["bucket"]: b["total"] for b in report["buckets"]} == {
        "harian": 35_000,
        "bulanan": 140_000,
        "tak_terduga": 175_000,
    }

    updated = repo.update_transaction_classification(
        tx_obat, bucket="bulanan", category="Vitamin/Suplemen", chat_id=42
    )
    assert updated is not None and updated["bucket"] == "bulanan"
    assert repo.delete_transaction(tx_obat, chat_id=42) is not None
    assert repo.get_transaction(tx_obat, chat_id=42) is None

    csv_bytes, row_count = repo.export_transactions_csv(
        start_date=date(2026, 12, 1), end_date=date(2026, 12, 31), chat_id=42
    )
    assert row_count == 2
    decoded = csv_bytes.decode("utf-8-sig")
    assert "Nasi padang" in decoded
    assert "Token listrik" in decoded
    assert "Klinik & obat" not in decoded
