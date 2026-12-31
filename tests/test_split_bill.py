"""Unit test pytest untuk split bill proporsional, default non-talangan, pembulatan, & reimbursements."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.db.repository import ExpenseRepository
from app.services.budgets import get_quota_snapshot
from app.services.reports import build_period_report
from app.services.split_bill import (
    ParsedSplitBill,
    SplitBillResult,
    SplitParticipantInput,
    calculate_split_bill,
    format_copy_paste_bill,
    format_split_preview,
    looks_like_split_bill,
    round_rupiah,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("total 240k bagi 4 rata", True),
        ("talangin 240k, punyaku 70k, sisanya Rara & Cipa", True),
        ("patungan makan siang sama tim", True),
        ("split bill ramen kemang pajak 10% proporsional", True),
        ("reimburse bensin kantor 100k", True),
        ("nasi goreng 25k", False),
        ("token listrik 200rb", False),
        ("", False),
    ],
)
def test_looks_like_split_bill(text, expected):
    assert looks_like_split_bill(text) is expected


@pytest.mark.parametrize(
    ("amount", "step", "expected"),
    [
        (65_200, 500, 65_000),
        (65_250, 500, 65_500),
        (65_499, 1_000, 65_000),
        (65_500, 1_000, 66_000),
        (65_234.6, 1, 65_235),
        (-500, 500, 0),
    ],
)
def test_round_rupiah(amount, step, expected):
    assert round_rupiah(amount, step=step) == expected


def test_default_non_talangan_when_ambiguous():
    parsed = ParsedSplitBill(
        is_valid=True,
        merchant="Bakmi GM",
        tx_date="2026-12-31",
        subtotal="240k",  # type: ignore[arg-type]
        split_mode="equal",
        participants=[
            SplitParticipantInput(name="Aku", is_user=True),
            SplitParticipantInput(name="Rara"),
            SplitParticipantInput(name="Cipa"),
        ],
    )
    result = calculate_split_bill(parsed)
    assert result.paid_by_user is False
    assert result.has_reimbursement is False
    preview = format_split_preview(result)
    assert "tidak dicatat" in preview
    assert "Simpan + Catat Talangan" in preview
    assert "kirim ke aku" not in format_copy_paste_bill(result)


def test_proportional_tax_service_discount_and_json_roundtrip():
    parsed = ParsedSplitBill(
        is_valid=True,
        merchant="Ramen Seirock",
        tx_date="2026-12-31",
        subtotal=200_000,
        tax_amount=20_000,
        service_amount=10_000,
        discount_amount=20_000,
        split_mode="proportional",
        paid_by_user=True,
        has_reimbursement=True,
        user_share_bucket="harian",
        user_share_category="Makan",
        participants=[
            SplitParticipantInput(
                name="Aku", is_user=True, items_summary="Ramen mini", base_amount=50_000
            ),
            SplitParticipantInput(
                name="Budi", items_summary="Ramen jumbo", base_amount=150_000
            ),
        ],
    )
    result = calculate_split_bill(parsed, rounding_step=500)
    by_name = {p.name: p for p in result.participants}
    assert result.grand_total == 210_000
    assert result.has_reimbursement is True
    assert by_name["Aku"].rounded_final == 52_500
    assert by_name["Budi"].rounded_final == 157_500
    assert result.rounding_diff == 0

    # Round-trip JSON serialization untuk tabel split_drafts di serverless
    restored = SplitBillResult.from_json(result.to_json())
    assert restored == result


def test_proportional_rounding_diff_and_exact_mode():
    parsed = ParsedSplitBill(
        is_valid=True,
        merchant="Warung Kopi",
        tx_date="2026-12-31",
        subtotal=100_000,
        split_mode="equal",
        paid_by_user=True,
        has_reimbursement=True,
        participants=[
            SplitParticipantInput(name="Aku", is_user=True),
            SplitParticipantInput(name="Ayu"),
            SplitParticipantInput(name="Bima"),
        ],
    )
    r500 = calculate_split_bill(parsed, rounding_step=500)
    assert r500.rounding_diff == 500
    assert "selisih +Rp500" in format_copy_paste_bill(r500)

    r1 = calculate_split_bill(parsed, rounding_step=1)
    assert sum(p.rounded_final for p in r1.participants) == 100_000
    assert r1.rounding_diff == 0


def test_remainder_split_for_unlisted_friends():
    parsed = ParsedSplitBill(
        is_valid=True,
        merchant="Sate Khas",
        tx_date="2026-12-31",
        subtotal=240_000,
        split_mode="proportional",
        paid_by_user=True,
        has_reimbursement=True,
        participants=[
            SplitParticipantInput(name="Aku", is_user=True, base_amount=70_000),
            SplitParticipantInput(name="Rara", base_amount=0),
            SplitParticipantInput(name="Cipa", base_amount=0),
        ],
    )
    result = calculate_split_bill(parsed, rounding_step=500)
    by_name = {p.name: p for p in result.participants}
    assert result.user_final_amount == 70_000
    assert by_name["Rara"].rounded_final == 85_000
    assert by_name["Cipa"].rounded_final == 85_000
    assert result.is_ambiguous is True


def test_reimbursements_crud_and_budget_isolation(tmp_path: Path):
    repo = ExpenseRepository(
        database_url=f"sqlite:///{tmp_path / 'split.db'}",
        default_daily_budget=100_000,
    )
    repo.init_db()
    today = date(2026, 12, 31)

    repo.add_transaction(
        chat_id=99,
        tx_date=today,
        item="Split bill Sate Khas",
        merchant="Sate Khas",
        bucket="harian",
        category="Makan",
        amount=70_000,
    )
    r_rara = repo.add_reimbursement(
        chat_id=99,
        tx_date=today,
        merchant="Sate Khas",
        person_name="Rara",
        amount=85_000,
    )
    r_cipa = repo.add_reimbursement(
        chat_id=99,
        tx_date=today,
        merchant="Sate Khas",
        person_name="Cipa",
        amount=85_000,
    )

    assert repo.get_daily_total(today, chat_id=99) == 70_000
    report = build_period_report(repo, "hari", today=today, chat_id=99)
    assert report["overall"]["total"] == 70_000
    assert report["pending_reimbursements"]["total_amount"] == 170_000
    assert report["pending_reimbursements"]["count"] == 2

    bucket_quota = next(
        q
        for q in get_quota_snapshot(repo, "harian", "Makan", today, chat_id=99)
        if q["scope"] == "bucket"
    )
    assert bucket_quota["spent"] == 70_000
    assert bucket_quota["remaining"] == 30_000

    settled_row, newly = repo.settle_reimbursement(r_rara, chat_id=99)
    assert newly is True and settled_row is not None and settled_row["status"] == "settled"
    _, again = repo.settle_reimbursement(r_rara, chat_id=99)
    assert again is False
    assert repo.settle_reimbursement(9999, chat_id=99) == (None, False)
    assert repo.get_pending_reimbursement_summary(chat_id=99)["total_amount"] == 85_000
    assert repo.get_reimbursement(r_cipa, chat_id=99)["status"] == "pending"
