"""Service kalkulasi split bill proporsional, deteksi talangan aman, & formatter."""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.config import (
    BUCKET_LABELS,
    CATEGORY_ALIASES,
    CATEGORY_TO_BUCKET,
    format_rupiah,
)
from app.db.repository import today_jakarta
from app.services.ai_parser import (
    map_bucket_and_category,
    normalize_amount,
    normalize_bucket_name,
)

_SPLIT_KEYWORD_PATTERN = re.compile(
    r"(?:"
    r"\bsplit\s*bill\b"
    r"|\bsplit\b"
    r"|\bpatungan\b"
    r"|\btalangin\b"
    r"|\bditalangin\b"
    r"|\bnalangin\b"
    r"|\bbagi\s+rata\b"
    r"|\bbagi\s+\d+\b"
    r"|\btagihan\s+teman\b"
    r"|\breimburse\b"
    r"|\bproporsional\b"
    r"|\bsisanya\b"
    r"|\bpunyaku\b"
    r")",
    re.IGNORECASE,
)


def looks_like_split_bill(text: str | None) -> bool:
    if not text:
        return False
    return bool(_SPLIT_KEYWORD_PATTERN.search(text))


def round_rupiah(amount: float | int | Decimal, step: int = 500) -> int:
    """Bulatkan nominal Rupiah ke kelipatan `step` terdekat dengan ROUND_HALF_UP."""
    if step <= 1:
        val = int(Decimal(str(amount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return max(val, 0)
    d_amount = Decimal(str(amount))
    d_step = Decimal(int(step))
    units = (d_amount / d_step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(int(units * d_step), 0)


def _allocate_exact_integers(raw_values: list[float], target_total: int) -> list[int]:
    """Alokasi integer exact menggunakan metode largest-remainder agar total selalu pas."""
    if not raw_values:
        return []
    rounded = [
        int(Decimal(str(max(v, 0))).to_integral_value(rounding=ROUND_HALF_UP))
        for v in raw_values
    ]
    floors = [int(max(v, 0) // 1) for v in raw_values]
    diff = int(target_total) - sum(floors)
    if diff == 0:
        return floors
    if abs(diff) > len(raw_values):
        return [max(v, 0) for v in rounded]

    if diff > 0:
        order = sorted(
            range(len(raw_values)),
            key=lambda i: (max(raw_values[i], 0) - floors[i]),
            reverse=True,
        )
        for i in order[:diff]:
            floors[i] += 1
    else:
        order = sorted(
            range(len(raw_values)),
            key=lambda i: (max(raw_values[i], 0) - floors[i]),
        )
        remaining = -diff
        for i in order:
            if remaining == 0:
                break
            if floors[i] > 0:
                floors[i] -= 1
                remaining -= 1
    return floors


def _validate_iso_date(raw_date: str | None, fallback: date) -> str:
    if not raw_date:
        return fallback.isoformat()
    try:
        return date.fromisoformat(str(raw_date).strip()).isoformat()
    except ValueError:
        return fallback.isoformat()


class SplitParticipantInput(BaseModel):
    name: str = Field(description="Nama peserta, mis. 'Aku', 'Rara', 'Cipa'.")
    is_user: bool = Field(
        default=False, description="True jika merujuk pada pengguna Telegram."
    )
    items_summary: str = Field(default="", description="Ringkasan item peserta.")
    base_amount: int = Field(
        default=0,
        description="Nominal porsi sebelum pajak/service/diskon (0 jika bagi rata / sisa).",
    )
    final_amount: int = Field(
        default=0,
        description="Nominal final eksplisit bila sudah tercantum tanpa ekstra lagi.",
    )

    @field_validator("base_amount", "final_amount", mode="before")
    @classmethod
    def _coerce_amount(cls, value: Any) -> int:
        return normalize_amount(value)


class ParsedSplitBill(BaseModel):
    """Structured output Gemini API untuk split bill.

    Default `paid_by_user=False` & `has_reimbursement=False` (non-talangan bila ambigu).
    """

    is_valid: bool = Field(
        description="True jika informasi split bill valid dan bisa dihitung."
    )
    is_ambiguous: bool = Field(
        default=False,
        description="True jika struk buram, diskon gabungan ambigu, atau ada asumsi pembagian.",
    )
    merchant: str | None = Field(default=None)
    tx_date: str | None = Field(default=None)
    subtotal: int = Field(default=0)
    tax_amount: int = Field(default=0)
    service_amount: int = Field(default=0)
    discount_amount: int = Field(default=0)
    split_mode: Literal["equal", "proportional", "custom"] = Field(
        default="proportional"
    )
    paid_by_user: bool = Field(
        default=False,
        description="True HANYA jika user jelas membayar/menalangi tagihan penuh.",
    )
    has_reimbursement: bool = Field(
        default=False,
        description="True HANYA jika ada piutang talangan yang harus diganti teman.",
    )
    user_share_bucket: Literal["harian", "bulanan", "tak_terduga"] = Field(
        default="harian"
    )
    user_share_category: str = Field(default="Makan")
    participants: list[SplitParticipantInput] = Field(default_factory=list)
    notes: str | None = Field(default=None)
    reason: str | None = Field(default=None)

    @field_validator(
        "subtotal", "tax_amount", "service_amount", "discount_amount", mode="before"
    )
    @classmethod
    def _coerce_amounts(cls, value: Any) -> int:
        return normalize_amount(value)

    @field_validator("user_share_bucket", mode="before")
    @classmethod
    def _coerce_bucket(cls, value: Any) -> str:
        normalized = normalize_bucket_name(str(value) if value is not None else None)
        return normalized or "harian"

    def finalize(self, *, today: date | None = None) -> "ParsedSplitBill":
        ref_today = today or today_jakarta()
        cat_key = (self.user_share_category or "").strip().lower()
        if cat_key in CATEGORY_TO_BUCKET or cat_key in CATEGORY_ALIASES:
            mapped_bucket, mapped_cat = map_bucket_and_category(self.user_share_category)
        else:
            mapped_bucket, mapped_cat = map_bucket_and_category(
                self.user_share_category, bucket=self.user_share_bucket
            )

        has_money = (
            self.subtotal > 0
            or self.tax_amount > 0
            or self.service_amount > 0
            or any(p.base_amount > 0 or p.final_amount > 0 for p in self.participants)
        )
        is_valid = bool(self.is_valid and has_money and len(self.participants) > 0)

        # Jaminan konsistensi: non-talangan bila paid_by_user False
        paid_by_user = bool(self.paid_by_user)
        has_reimbursement = bool(self.has_reimbursement and paid_by_user)

        reason = self.reason
        if not is_valid and not reason:
            reason = (
                "Daftar peserta split bill belum terdeteksi."
                if not self.participants
                else "Nominal tagihan belum cukup jelas untuk dihitung."
            )

        return self.model_copy(
            update={
                "is_valid": is_valid,
                "paid_by_user": paid_by_user,
                "has_reimbursement": has_reimbursement,
                "user_share_bucket": mapped_bucket,
                "user_share_category": mapped_cat,
                "tx_date": _validate_iso_date(self.tx_date, ref_today),
                "reason": reason,
            }
        )


@dataclass(frozen=True)
class CalculatedParticipant:
    name: str
    is_user: bool
    items_summary: str
    base_amount: float
    tax_share: float
    service_share: float
    discount_share: float
    raw_final: float
    rounded_final: int


@dataclass(frozen=True)
class SplitBillResult:
    merchant: str | None
    tx_date: str
    subtotal: int
    tax_amount: int
    service_amount: int
    discount_amount: int
    grand_total: int
    rounding_step: int
    rounding_diff: int
    paid_by_user: bool
    has_reimbursement: bool
    user_share_bucket: str
    user_share_category: str
    user_final_amount: int
    participants: tuple[CalculatedParticipant, ...]
    friends: tuple[CalculatedParticipant, ...]
    notes: str | None
    is_ambiguous: bool
    ambiguity_note: str | None

    def to_json(self) -> str:
        """Serialisasi JSON untuk penyimpanan draft sementara di tabel `split_drafts`."""
        data = asdict(self)
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> "SplitBillResult":
        data = json.loads(raw)
        return cls(
            merchant=data.get("merchant"),
            tx_date=data["tx_date"],
            subtotal=int(data["subtotal"]),
            tax_amount=int(data["tax_amount"]),
            service_amount=int(data["service_amount"]),
            discount_amount=int(data["discount_amount"]),
            grand_total=int(data["grand_total"]),
            rounding_step=int(data["rounding_step"]),
            rounding_diff=int(data["rounding_diff"]),
            paid_by_user=bool(data["paid_by_user"]),
            has_reimbursement=bool(data["has_reimbursement"]),
            user_share_bucket=data["user_share_bucket"],
            user_share_category=data["user_share_category"],
            user_final_amount=int(data["user_final_amount"]),
            participants=tuple(
                CalculatedParticipant(**p) for p in data["participants"]
            ),
            friends=tuple(CalculatedParticipant(**f) for f in data["friends"]),
            notes=data.get("notes"),
            is_ambiguous=bool(data["is_ambiguous"]),
            ambiguity_note=data.get("ambiguity_note"),
        )


def calculate_split_bill(
    parsed: ParsedSplitBill,
    rounding_step: int = 500,
) -> SplitBillResult:
    """Hitung pembagian pajak, service, dan diskon secara proporsional di Python."""
    finalized = parsed.finalize()
    if not finalized.is_valid:
        raise ValueError(finalized.reason or "Data split bill tidak valid.")

    participants = finalized.participants
    n = len(participants)
    tax = max(int(finalized.tax_amount), 0)
    service = max(int(finalized.service_amount), 0)
    discount = max(int(finalized.discount_amount), 0)
    has_extras = (tax + service + discount) > 0

    ambiguity_reasons: list[str] = []
    if finalized.is_ambiguous and finalized.reason:
        ambiguity_reasons.append(finalized.reason)
    elif finalized.is_ambiguous:
        ambiguity_reasons.append(
            "Ada bagian struk/instruksi yang perlu dicek ulang sebelum disimpan."
        )

    all_have_final = all(p.final_amount > 0 for p in participants)
    if finalized.split_mode == "custom" and all_have_final and not has_extras:
        subtotal = sum(p.final_amount for p in participants)
        grand_total = subtotal
        raw_bases = [float(p.final_amount) for p in participants]
        tax_shares = [0.0] * n
        service_shares = [0.0] * n
        discount_shares = [0.0] * n
        raw_finals = raw_bases[:]
    else:
        known_bases = [float(p.base_amount) for p in participants]
        sum_known = sum(known_bases)

        if finalized.split_mode == "equal":
            base_subtotal = (
                finalized.subtotal
                if finalized.subtotal > 0
                else int(round(sum_known or sum(p.final_amount for p in participants)))
            )
            raw_bases = [base_subtotal / n] * n
        else:
            if sum_known == 0 and any(p.final_amount > 0 for p in participants):
                known_bases = [float(p.final_amount) for p in participants]
                sum_known = sum(known_bases)

            zero_indices = [i for i, b in enumerate(known_bases) if b == 0]
            if finalized.subtotal > 0:
                base_subtotal = finalized.subtotal
                if zero_indices and sum_known < base_subtotal:
                    remainder = base_subtotal - sum_known
                    each_rem = remainder / len(zero_indices)
                    raw_bases = known_bases[:]
                    for i in zero_indices:
                        raw_bases[i] = each_rem
                    if len(zero_indices) > 1 and not finalized.notes:
                        ambiguity_reasons.append(
                            f"Sisa {format_rupiah(round(remainder))} dibagi rata ke "
                            f"{len(zero_indices)} peserta tanpa rincian item."
                        )
                elif sum_known == 0:
                    raw_bases = [base_subtotal / n] * n
                    ambiguity_reasons.append(
                        "Porsi per orang tidak tercantum, diasumsikan bagi rata."
                    )
                elif abs(sum_known - base_subtotal) > 1:
                    ambiguity_reasons.append(
                        f"Jumlah item peserta ({format_rupiah(round(sum_known))}) berbeda "
                        f"dari subtotal ({format_rupiah(base_subtotal)}); pajak/diskon "
                        "dihitung proporsional terhadap porsi peserta."
                    )
                    raw_bases = known_bases[:]
                    base_subtotal = int(round(sum_known))
                else:
                    raw_bases = known_bases[:]
            else:
                raw_bases = known_bases[:]
                base_subtotal = int(round(sum_known))

        subtotal = max(int(base_subtotal), 0)
        grand_total = max(subtotal + tax + service - discount, 0)
        total_weight = sum(raw_bases)
        if total_weight <= 0:
            raise ValueError("Total porsi peserta bernilai 0, tidak dapat membagi tagihan.")

        weights = [b / total_weight for b in raw_bases]
        tax_shares = [tax * w for w in weights]
        service_shares = [service * w for w in weights]
        discount_shares = [discount * w for w in weights]
        raw_finals = [
            max(raw_bases[i] + tax_shares[i] + service_shares[i] - discount_shares[i], 0.0)
            for i in range(n)
        ]

    if rounding_step <= 1:
        rounded_finals = _allocate_exact_integers(raw_finals, grand_total)
    else:
        rounded_finals = [round_rupiah(val, step=rounding_step) for val in raw_finals]

    rounding_diff = sum(rounded_finals) - grand_total

    calculated_all: list[CalculatedParticipant] = []
    for i, p in enumerate(participants):
        calculated_all.append(
            CalculatedParticipant(
                name=p.name.strip() or ("Aku" if p.is_user else f"Teman {i + 1}"),
                is_user=bool(p.is_user),
                items_summary=p.items_summary.strip(),
                base_amount=raw_bases[i],
                tax_share=tax_shares[i],
                service_share=service_shares[i],
                discount_share=discount_shares[i],
                raw_final=raw_finals[i],
                rounded_final=rounded_finals[i],
            )
        )

    user_entries = [c for c in calculated_all if c.is_user]
    user_final_amount = sum(c.rounded_final for c in user_entries)
    if not user_entries:
        ambiguity_reasons.append(
            "Bagian kamu belum teridentifikasi; pastikan apakah tagihan ini memuat porsimu."
        )

    friends = tuple(c for c in calculated_all if not c.is_user and c.rounded_final > 0)
    # Aman: default non-talangan jika status talangan ambigu / tidak ditandai tegas
    effective_has_reimb = bool(
        finalized.paid_by_user and finalized.has_reimbursement and len(friends) > 0
    )

    is_ambiguous = bool(ambiguity_reasons)
    ambiguity_note = " ".join(ambiguity_reasons) if ambiguity_reasons else None

    return SplitBillResult(
        merchant=finalized.merchant.strip() if finalized.merchant else None,
        tx_date=finalized.tx_date or today_jakarta().isoformat(),
        subtotal=subtotal,
        tax_amount=tax,
        service_amount=service,
        discount_amount=discount,
        grand_total=grand_total,
        rounding_step=rounding_step,
        rounding_diff=rounding_diff,
        paid_by_user=bool(finalized.paid_by_user),
        has_reimbursement=effective_has_reimb,
        user_share_bucket=finalized.user_share_bucket,
        user_share_category=finalized.user_share_category,
        user_final_amount=user_final_amount,
        participants=tuple(calculated_all),
        friends=friends,
        notes=finalized.notes.strip() if finalized.notes else None,
        is_ambiguous=is_ambiguous,
        ambiguity_note=ambiguity_note,
    )


def _format_rounding_note(result: SplitBillResult) -> str:
    step_label = format_rupiah(result.rounding_step)
    if result.rounding_step <= 1:
        return "Total tepat sesuai tagihan (tanpa pembulatan)."
    if result.rounding_diff == 0:
        return f"Dibulatkan ke {step_label} terdekat (selisih Rp0 / pas)."
    sign = "+" if result.rounding_diff > 0 else ""
    return (
        f"Dibulatkan ke {step_label} terdekat "
        f"(selisih pembulatan: {sign}{format_rupiah(result.rounding_diff)} vs total struk)."
    )


def _esc(value: object) -> str:
    return html.escape(str(value or ""))


def format_split_preview(result: SplitBillResult) -> str:
    title = result.merchant or "Split Bill"
    bucket_label = BUCKET_LABELS.get(result.user_share_bucket, result.user_share_bucket)
    payer_label = "Kamu (talangan)" if result.has_reimbursement else "Non-talangan / masing-masing"

    lines = [
        f"🧮 <b>Preview Split Bill — {_esc(title)}</b>",
        f"Tanggal: {_esc(result.tx_date)} | Status: <b>{_esc(payer_label)}</b>",
        "",
        f"• Subtotal: {format_rupiah(result.subtotal)}",
    ]
    if result.tax_amount > 0:
        lines.append(f"• Pajak (proporsional): {format_rupiah(result.tax_amount)}")
    if result.service_amount > 0:
        lines.append(f"• Service (proporsional): {format_rupiah(result.service_amount)}")
    if result.discount_amount > 0:
        lines.append(f"• Diskon (proporsional): -{format_rupiah(result.discount_amount)}")
    lines.append(f"• <b>Total tagihan: {format_rupiah(result.grand_total)}</b>")

    lines.extend(["", "<b>Rincian per Peserta:</b>"])
    for p in result.participants:
        role = " (kamu)" if p.is_user else ""
        item_info = f" — {_esc(p.items_summary)}" if p.items_summary else ""
        lines.append(
            f"• <b>{_esc(p.name)}{role}</b>: <b>{format_rupiah(p.rounded_final)}</b>{item_info}"
        )

    lines.extend(["", f"<i>{_esc(_format_rounding_note(result))}</i>", "", "<b>Konfirmasi Simpan:</b>"])
    if result.user_final_amount > 0:
        lines.append(
            f"• Pengeluaran pribadi (<code>transactions</code>): "
            f"<b>{format_rupiah(result.user_final_amount)}</b> "
            f"[<code>{_esc(result.user_share_bucket)}</code> / {_esc(result.user_share_category)} — {_esc(bucket_label)}]"
        )
    else:
        lines.append("• Pengeluaran pribadi: Rp0 (tidak masuk ke budget pribadimu)")

    if result.has_reimbursement and result.friends:
        total_piutang = sum(f.rounded_final for f in result.friends)
        lines.append(
            f"• Piutang talangan (<code>reimbursements</code>, <b>tidak masuk budget</b>): "
            f"<b>{format_rupiah(total_piutang)}</b> dari {len(result.friends)} teman"
        )
    elif result.friends:
        lines.append(
            "• Piutang talangan: <b>tidak dicatat</b> (default non-talangan). "
            "Jika kamu menalangi, tekan tombol <i>Simpan + Catat Talangan</i>."
        )

    if result.is_ambiguous and result.ambiguity_note:
        lines.extend(["", f"⚠️ <i>Catatan cek ulang: {_esc(result.ambiguity_note)}</i>"])
    if result.notes:
        lines.extend(["", f"📝 <i>{_esc(result.notes)}</i>"])

    return "\n".join(lines)


def format_copy_paste_bill(result: SplitBillResult) -> str:
    title = result.merchant or "Patungan"
    lines = [f"Ringkasan Split Bill — {title} ({result.tx_date})"]
    if result.subtotal > 0:
        lines.append(f"Subtotal: {format_rupiah(result.subtotal)}")
    if result.tax_amount > 0:
        lines.append(f"Pajak: {format_rupiah(result.tax_amount)}")
    if result.service_amount > 0:
        lines.append(f"Service: {format_rupiah(result.service_amount)}")
    if result.discount_amount > 0:
        lines.append(f"Diskon: -{format_rupiah(result.discount_amount)}")
    lines.append(f"Total: {format_rupiah(result.grand_total)}")
    lines.append("")
    lines.append("Bagian masing-masing:")

    for p in result.participants:
        tag = " (aku)" if p.is_user else ""
        item_note = f" [{p.items_summary}]" if p.items_summary else ""
        lines.append(f"- {p.name}{tag}: {format_rupiah(p.rounded_final)}{item_note}")

    if result.rounding_step > 1 and result.rounding_diff != 0:
        sign = "+" if result.rounding_diff > 0 else ""
        lines.append(
            f"Catatan: pembulatan ke {format_rupiah(result.rounding_step)} terdekat "
            f"(selisih {sign}{format_rupiah(result.rounding_diff)})."
        )

    if result.has_reimbursement and result.friends:
        lines.append("")
        lines.append("Yang belum transfer bisa langsung kirim ke aku ya, terima kasih!")

    return "\n".join(lines)
