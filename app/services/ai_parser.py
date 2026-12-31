"""Service ekstraksi teks & foto struk/QRIS via Gemini API (`google-genai`) + Pydantic v2."""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.config import (
    BUCKET_CATEGORIES,
    CATEGORY_ALIASES,
    CATEGORY_TO_BUCKET,
)
from app.db.repository import today_jakarta

logger = logging.getLogger(__name__)

_MULTIPLIER_PATTERN = re.compile(
    r"^\s*([+-]?\d+(?:[.,]\d+)?)\s*(jt|juta|rb|ribu|k|m)\s*$",
    re.IGNORECASE,
)


def normalize_amount(raw: Any) -> int:
    """Normalisasi nominal Rupiah menjadi bilangan bulat positif (0 jika tidak valid)."""
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        value = int(round(raw))
        return value if value > 0 else 0

    text = str(raw).strip().lower()
    if not text:
        return 0

    text = re.sub(r"rp\.?|idr", "", text)
    text = re.sub(r",-\s*$", "", text).strip()
    if text.startswith("-"):
        return 0

    short_match = _MULTIPLIER_PATTERN.match(text)
    if short_match:
        num_str, unit = short_match.groups()
        num = float(num_str.replace(",", "."))
        multipliers = {
            "k": 1_000,
            "rb": 1_000,
            "ribu": 1_000,
            "jt": 1_000_000,
            "juta": 1_000_000,
            "m": 1_000_000,
        }
        value = int(round(num * multipliers[unit]))
        return value if value > 0 else 0

    compact = re.sub(r"\s+", "", text)
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", compact):
        digits_match = re.search(
            r"\d+(?:[.,]\d+)*(?:\s*(?:jt|juta|rb|ribu|k|m))?", text
        )
        if not digits_match:
            return 0
        extracted = digits_match.group(0)
        if extracted != raw:
            return normalize_amount(extracted)
        return 0

    if "," in compact and "." in compact:
        last_comma = compact.rfind(",")
        last_dot = compact.rfind(".")
        if last_comma > last_dot:
            integer_part = compact[:last_comma].replace(".", "")
            decimal_part = compact[last_comma + 1 :]
        else:
            integer_part = compact[:last_dot].replace(",", "")
            decimal_part = compact[last_dot + 1 :]
        if len(decimal_part) <= 2 and integer_part.isdigit():
            value = int(round(float(f"{integer_part}.{decimal_part}")))
            return value if value > 0 else 0
        cleaned = re.sub(r"[.,]", "", compact)
        return int(cleaned) if cleaned.isdigit() and int(cleaned) > 0 else 0

    sep = "," if "," in compact else ("." if "." in compact else "")
    if sep:
        parts = compact.split(sep)
        if len(parts) > 1 and all(len(p) == 3 for p in parts[1:]):
            cleaned = "".join(parts)
            return int(cleaned) if int(cleaned) > 0 else 0
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            value = int(round(float(f"{parts[0]}.{parts[1]}")))
            return value if value > 0 else 0
        cleaned = "".join(parts)
        return int(cleaned) if cleaned.isdigit() and int(cleaned) > 0 else 0

    return int(compact) if int(compact) > 0 else 0


def normalize_bucket_name(bucket: str | None) -> str | None:
    if not bucket:
        return None
    cleaned = bucket.strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "harian": "harian",
        "daily": "harian",
        "bulanan": "bulanan",
        "monthly": "bulanan",
        "tak_terduga": "tak_terduga",
        "takterduga": "tak_terduga",
        "tidak_terduga": "tak_terduga",
        "darurat": "tak_terduga",
        "incidental": "tak_terduga",
    }
    return aliases.get(cleaned)


def map_bucket_and_category(
    category: str | None,
    bucket: str | None = None,
) -> tuple[str, str]:
    explicit_bucket = normalize_bucket_name(bucket)
    raw_cat = (category or "").strip()
    cat_key = raw_cat.lower()

    if cat_key in CATEGORY_TO_BUCKET:
        inferred_bucket = CATEGORY_TO_BUCKET[cat_key]
        canonical_cat = next(
            c for c in BUCKET_CATEGORIES[inferred_bucket] if c.lower() == cat_key
        )
        return explicit_bucket or inferred_bucket, canonical_cat

    if cat_key in CATEGORY_ALIASES:
        inferred_bucket, canonical_cat = CATEGORY_ALIASES[cat_key]
        return explicit_bucket or inferred_bucket, canonical_cat

    if cat_key:
        for alias in sorted(CATEGORY_ALIASES.keys(), key=len, reverse=True):
            if len(alias) >= 3 and alias in cat_key:
                inferred_bucket, canonical_cat = CATEGORY_ALIASES[alias]
                return explicit_bucket or inferred_bucket, canonical_cat

    if explicit_bucket:
        return explicit_bucket, raw_cat or "Lainnya"
    return "tak_terduga", "Lainnya"


def extract_manual_override(text: str) -> tuple[str, str | None, str | None]:
    bucket_override: str | None = None
    category_override: str | None = None
    cleaned = text

    for match in re.finditer(
        r"\b(bucket|kategori)\s*:\s*([^\s,]+)", cleaned, re.IGNORECASE
    ):
        key, val = match.group(1).lower(), match.group(2).strip()
        if key == "bucket":
            maybe_bucket = normalize_bucket_name(val)
            if maybe_bucket:
                bucket_override = maybe_bucket
        else:
            category_override = val
    cleaned = re.sub(
        r"\b(?:bucket|kategori)\s*:\s*[^\s,]+", "", cleaned, flags=re.IGNORECASE
    )

    tokens_to_remove: list[str] = []
    for match in re.finditer(r"(?<!\w)#([A-Za-z0-9_/-]+)", cleaned):
        raw_tag = match.group(1)
        maybe_bucket = normalize_bucket_name(raw_tag)
        if maybe_bucket:
            bucket_override = maybe_bucket
            tokens_to_remove.append(match.group(0))
            continue

        tag_lower = raw_tag.lower()
        if tag_lower in CATEGORY_TO_BUCKET or tag_lower in CATEGORY_ALIASES:
            category_override = raw_tag
            tokens_to_remove.append(match.group(0))

    for token in tokens_to_remove:
        cleaned = cleaned.replace(token, "")

    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned, bucket_override, category_override


def _validate_iso_date(raw_date: str | None, fallback: date) -> str:
    if not raw_date:
        return fallback.isoformat()
    try:
        return date.fromisoformat(str(raw_date).strip()).isoformat()
    except ValueError:
        return fallback.isoformat()


class ParsedExpense(BaseModel):
    """Skema structured output hasil ekstraksi Gemini API."""

    is_valid: bool = Field(
        description=(
            "True jika teks/gambar merupakan transaksi pengeluaran yang jelas "
            "dengan nominal > 0. False jika buram, tidak terbaca, atau bukan pengeluaran."
        )
    )
    bucket: Literal["harian", "bulanan", "tak_terduga"] = Field(
        default="tak_terduga",
        description="Kelompok siklus anggaran: harian, bulanan, atau tak_terduga.",
    )
    category: str = Field(
        default="Lainnya",
        description="Kategori spesifik di dalam bucket.",
    )
    item: str = Field(default="", description="Ringkasan item atau kebutuhan.")
    merchant: str | None = Field(default=None, description="Nama toko/merchant jika ada.")
    tx_date: str | None = Field(
        default=None, description="Tanggal transaksi YYYY-MM-DD (Asia/Jakarta)."
    )
    amount: int = Field(
        default=0,
        description="Total nominal pembayaran dalam Rupiah (bilangan bulat).",
    )
    payment_method: str | None = Field(
        default=None, description="Metode bayar jika tercantum."
    )
    reason: str | None = Field(
        default=None, description="Alasan singkat jika is_valid bernilai false."
    )

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce_amount(cls, value: Any) -> int:
        return normalize_amount(value)

    @field_validator("bucket", mode="before")
    @classmethod
    def _coerce_bucket(cls, value: Any) -> str:
        normalized = normalize_bucket_name(str(value) if value is not None else None)
        return normalized or "tak_terduga"

    def finalize(
        self,
        *,
        today: date | None = None,
        bucket_override: str | None = None,
        category_override: str | None = None,
    ) -> "ParsedExpense":
        ref_today = today or today_jakarta()
        final_amount = normalize_amount(self.amount)
        chosen_cat = category_override or self.category
        chosen_bucket = bucket_override or self.bucket

        if bucket_override:
            mapped_bucket, mapped_category = map_bucket_and_category(
                chosen_cat, bucket=bucket_override
            )
        elif category_override:
            mapped_bucket, mapped_category = map_bucket_and_category(chosen_cat)
        else:
            cat_key = (chosen_cat or "").strip().lower()
            if cat_key in CATEGORY_TO_BUCKET or cat_key in CATEGORY_ALIASES:
                mapped_bucket, mapped_category = map_bucket_and_category(chosen_cat)
            else:
                mapped_bucket, mapped_category = map_bucket_and_category(
                    chosen_cat, bucket=chosen_bucket
                )

        is_valid = bool(self.is_valid and final_amount > 0)
        item_clean = (self.item or "").strip() or (mapped_category if is_valid else "")
        reason_clean = self.reason
        if not is_valid and not reason_clean:
            reason_clean = (
                "Nominal transaksi tidak ditemukan atau bernilai 0."
                if final_amount <= 0
                else "Informasi pengeluaran belum cukup jelas."
            )

        return self.model_copy(
            update={
                "is_valid": is_valid,
                "bucket": mapped_bucket,
                "category": mapped_category,
                "item": item_clean,
                "amount": final_amount,
                "tx_date": _validate_iso_date(self.tx_date, ref_today),
                "reason": reason_clean,
            }
        )


def _build_system_instruction(today: date) -> str:
    categories_text = "\n".join(
        f"- {bucket}: {', '.join(cats)}" for bucket, cats in BUCKET_CATEGORIES.items()
    )
    yesterday = date.fromordinal(today.toordinal() - 1).isoformat()
    return f"""Kamu adalah asisten pencatat pengeluaran pribadi berbahasa Indonesia.
Ekstrak SATU transaksi pengeluaran menjadi JSON terstruktur.
Tanggal hari ini (Asia/Jakarta / WIB): {today.isoformat()}.

Aturan klasifikasi 3 bucket & kategori:
{categories_text}

Panduan:
- Normalisasi slang Rupiah: `25k`/`25rb` -> 25000, `1.5jt`/`1,5 juta` -> 1500000.
- Untuk struk/QRIS, ambil TOTAL BAYAR akhir (abaikan kembalian/saldo/nomor referensi).
- Jika tertulis "kemarin", gunakan tanggal {yesterday}.
- Set `is_valid=false` jika buram, bukan pengeluaran, atau nominal tidak terbaca pasti.
"""


def _build_split_bill_instruction(today: date) -> str:
    categories_text = "\n".join(
        f"- {bucket}: {', '.join(cats)}" for bucket, cats in BUCKET_CATEGORIES.items()
    )
    return f"""Kamu adalah asisten split bill & pencatat pengeluaran pribadi berbahasa Indonesia.
Ekstrak struktur pembagian tagihan menjadi JSON terstruktur (kalkulasi proporsional dilakukan di Python).
Tanggal hari ini (Asia/Jakarta / WIB): {today.isoformat()}.

Taksonomi bucket & kategori untuk bagian pribadi user (`user_share_bucket`, `user_share_category`):
{categories_text}

Aturan ekstraksi:
- Normalisasi nominal slang Rupiah (`240k` -> 240000, `55k` -> 55000, `1.5jt` -> 1500000).
- Jika pajak/service/diskon ditulis dalam persen, konversi ke nominal Rupiah terhadap `subtotal`.
- Tandai `is_user=true` untuk peserta yang merujuk ke pengguna ("aku", "saya", "punyaku").
- `split_mode`: `equal` (bagi rata), `proportional` (porsi berbeda / ada sisa dibagi teman), `custom` (nominal final eksplisit).
- **Aturan talangan (default non-talangan jika ambigu)**:
  * Set `paid_by_user=true` DAN `has_reimbursement=true` HANYA jika ada sinyal tegas bahwa user menalangi/membayar penuh lebih dulu (mis. "talangin", "aku bayar dulu", "nalangin", "nanti mereka ganti", "reimburse").
  * Jika tidak jelas siapa yang membayar atau masing-masing bayar sendiri, set `paid_by_user=false` dan `has_reimbursement=false`.
- Set `is_ambiguous=true` jika struk agak buram, diskon gabungan tidak jelas, atau porsi sebagian peserta diasumsikan.
- Set `is_valid=false` jika benar-benar tidak terbaca atau bukan transaksi.
"""


class ExpenseAIParser:
    """Klien Gemini API (`google-genai`) untuk parsing transaksi & split bill."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-2.5-flash"
        self._client: Any = None

    def _get_client(self) -> Any:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY belum diisi.")
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _generate_structured(
        self,
        contents: Any,
        today: date,
        bucket_override: str | None = None,
        category_override: str | None = None,
    ) -> ParsedExpense:
        from google.genai import types

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=_build_system_instruction(today),
            response_mime_type="application/json",
            response_schema=ParsedExpense,
            temperature=0.1,
        )
        response = client.models.generate_content(
            model=self.model, contents=contents, config=config
        )
        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            return ParsedExpense(
                is_valid=False,
                reason="Respons AI kosong. Coba kirim ulang lebih jelas.",
            )
        parsed = ParsedExpense.model_validate_json(raw_text)
        return parsed.finalize(
            today=today,
            bucket_override=bucket_override,
            category_override=category_override,
        )

    def _generate_split_structured(self, contents: Any, today: date) -> Any:
        from google.genai import types
        from app.services.split_bill import ParsedSplitBill

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=_build_split_bill_instruction(today),
            response_mime_type="application/json",
            response_schema=ParsedSplitBill,
            temperature=0.1,
        )
        response = client.models.generate_content(
            model=self.model, contents=contents, config=config
        )
        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            return ParsedSplitBill(
                is_valid=False,
                reason="Respons AI kosong. Coba kirim ulang dengan rincian lebih jelas.",
            )
        return ParsedSplitBill.model_validate_json(raw_text).finalize(today=today)

    def parse_text(self, text: str, today: date | None = None) -> ParsedExpense:
        ref_today = today or today_jakarta()
        cleaned_text, bucket_override, category_override = extract_manual_override(text)
        if not cleaned_text:
            return ParsedExpense(
                is_valid=False,
                reason="Pesan kosong. Contoh: `nasi goreng 25k` atau `token listrik 200rb`.",
            )
        try:
            prompt = f'Ekstrak transaksi pengeluaran dari pesan berikut:\n"{cleaned_text}"'
            return self._generate_structured(
                contents=prompt,
                today=ref_today,
                bucket_override=bucket_override,
                category_override=category_override,
            )
        except Exception as exc:
            logger.exception("Gagal mem-parse teks pengeluaran dengan Gemini API")
            return ParsedExpense(
                is_valid=False, reason=f"Gagal memproses pesan dengan AI: {exc}"
            )

    def parse_receipt_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        caption: str | None = None,
        today: date | None = None,
    ) -> ParsedExpense:
        from google.genai import types

        ref_today = today or today_jakarta()
        if not image_bytes:
            return ParsedExpense(
                is_valid=False, reason="File gambar kosong atau gagal diunduh."
            )
        cleaned_caption = ""
        bucket_override: str | None = None
        category_override: str | None = None
        if caption:
            cleaned_caption, bucket_override, category_override = extract_manual_override(
                caption
            )
        prompt = (
            "Baca foto struk atau screenshot bukti pembayaran/QRIS ini. "
            "Jika buram/terpotong atau nominal total tidak jelas, set is_valid=false."
        )
        if cleaned_caption:
            prompt += f'\nCatatan tambahan pengguna: "{cleaned_caption}"'
        try:
            image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
            return self._generate_structured(
                contents=[image_part, prompt],
                today=ref_today,
                bucket_override=bucket_override,
                category_override=category_override,
            )
        except Exception as exc:
            logger.exception("Gagal mem-parse foto struk dengan Gemini API")
            return ParsedExpense(
                is_valid=False, reason=f"Gagal membaca gambar dengan AI: {exc}"
            )

    def parse_split_bill_text(self, text: str, today: date | None = None) -> Any:
        from app.services.split_bill import ParsedSplitBill

        ref_today = today or today_jakarta()
        cleaned = (text or "").strip()
        if not cleaned:
            return ParsedSplitBill(
                is_valid=False,
                reason="Instruksi split bill kosong. Contoh: `total 240k bagi 4 rata`.",
            )
        try:
            prompt = f'Ekstrak data split bill dari pesan berikut:\n"{cleaned}"'
            return self._generate_split_structured(contents=prompt, today=ref_today)
        except Exception as exc:
            logger.exception("Gagal mem-parse split bill teks dengan Gemini API")
            return ParsedSplitBill(
                is_valid=False, reason=f"Gagal memproses split bill dengan AI: {exc}"
            )

    def parse_split_bill_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        caption: str | None = None,
        today: date | None = None,
    ) -> Any:
        from google.genai import types
        from app.services.split_bill import ParsedSplitBill

        ref_today = today or today_jakarta()
        if not image_bytes:
            return ParsedSplitBill(
                is_valid=False, reason="File gambar kosong atau gagal diunduh."
            )
        prompt = (
            "Baca foto struk/tagihan ini untuk split bill. "
            "Ekstrak subtotal, pajak, service charge, diskon, dan peserta. "
            "Jika siapa yang menalangi tidak jelas, set paid_by_user=false dan has_reimbursement=false."
        )
        if caption and caption.strip():
            prompt += f'\nInstruksi pembagian dari pengguna: "{caption.strip()}"'
        try:
            image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
            return self._generate_split_structured(
                contents=[image_part, prompt], today=ref_today
            )
        except Exception as exc:
            logger.exception("Gagal mem-parse foto split bill dengan Gemini API")
            return ParsedSplitBill(
                is_valid=False, reason=f"Gagal membaca foto split bill dengan AI: {exc}"
            )
