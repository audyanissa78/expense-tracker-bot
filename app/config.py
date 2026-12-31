"""Konfigurasi aplikasi serverless, environment variables, dan taksonomi 3 bucket."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TIMEZONE_NAME = "Asia/Jakarta"
TZ = ZoneInfo(TIMEZONE_NAME)

BUCKETS: tuple[str, ...] = ("harian", "bulanan", "tak_terduga")

BUCKET_LABELS: dict[str, str] = {
    "harian": "Harian",
    "bulanan": "Bulanan",
    "tak_terduga": "Tak Terduga",
}

BUCKET_DESCRIPTIONS: dict[str, str] = {
    "harian": "Kebutuhan rutin harian (makan, kopi/jajan, transport).",
    "bulanan": "Pengeluaran rutin berulang bulanan (listrik, kos, kuota, suplemen, tagihan).",
    "tak_terduga": "Pengeluaran insidental/darurat agar tidak merusak rata-rata harian.",
}

BUCKET_CATEGORIES: dict[str, tuple[str, ...]] = {
    "harian": ("Makan", "Kopi/Jajan", "Transport"),
    "bulanan": (
        "Listrik/Token",
        "Air/Kos",
        "Kuota",
        "Vitamin/Suplemen",
        "Tagihan",
    ),
    "tak_terduga": ("Obat/Klinik", "Perbaikan", "Kado/Kondangan", "Lainnya"),
}

PERIOD_TYPES: tuple[str, ...] = ("daily", "monthly")

CATEGORY_ALIASES: dict[str, tuple[str, str]] = {
    # harian - Makan
    "makan": ("harian", "Makan"),
    "makanan": ("harian", "Makan"),
    "sarapan": ("harian", "Makan"),
    "makan siang": ("harian", "Makan"),
    "makan malam": ("harian", "Makan"),
    "nasi": ("harian", "Makan"),
    "ayam": ("harian", "Makan"),
    "mie": ("harian", "Makan"),
    "bakso": ("harian", "Makan"),
    "soto": ("harian", "Makan"),
    "warteg": ("harian", "Makan"),
    "lauk": ("harian", "Makan"),
    "sembako": ("harian", "Makan"),
    # harian - Kopi/Jajan
    "kopi/jajan": ("harian", "Kopi/Jajan"),
    "kopi": ("harian", "Kopi/Jajan"),
    "jajan": ("harian", "Kopi/Jajan"),
    "snack": ("harian", "Kopi/Jajan"),
    "cemilan": ("harian", "Kopi/Jajan"),
    "minuman": ("harian", "Kopi/Jajan"),
    "teh": ("harian", "Kopi/Jajan"),
    "boba": ("harian", "Kopi/Jajan"),
    "roti": ("harian", "Kopi/Jajan"),
    "es": ("harian", "Kopi/Jajan"),
    "kafe": ("harian", "Kopi/Jajan"),
    "cafe": ("harian", "Kopi/Jajan"),
    # harian - Transport
    "transport": ("harian", "Transport"),
    "transportasi": ("harian", "Transport"),
    "ojol": ("harian", "Transport"),
    "gojek": ("harian", "Transport"),
    "goride": ("harian", "Transport"),
    "gocar": ("harian", "Transport"),
    "grab": ("harian", "Transport"),
    "maxim": ("harian", "Transport"),
    "bensin": ("harian", "Transport"),
    "pertalite": ("harian", "Transport"),
    "pertamax": ("harian", "Transport"),
    "parkir": ("harian", "Transport"),
    "tol": ("harian", "Transport"),
    "krl": ("harian", "Transport"),
    "mrt": ("harian", "Transport"),
    "transjakarta": ("harian", "Transport"),
    "tj": ("harian", "Transport"),
    "bus": ("harian", "Transport"),
    "angkot": ("harian", "Transport"),
    # bulanan - Listrik/Token
    "listrik/token": ("bulanan", "Listrik/Token"),
    "listrik": ("bulanan", "Listrik/Token"),
    "token": ("bulanan", "Listrik/Token"),
    "pln": ("bulanan", "Listrik/Token"),
    # bulanan - Air/Kos
    "air/kos": ("bulanan", "Air/Kos"),
    "air": ("bulanan", "Air/Kos"),
    "pdam": ("bulanan", "Air/Kos"),
    "galon": ("bulanan", "Air/Kos"),
    "kos": ("bulanan", "Air/Kos"),
    "kost": ("bulanan", "Air/Kos"),
    "sewa": ("bulanan", "Air/Kos"),
    "kontrakan": ("bulanan", "Air/Kos"),
    # bulanan - Kuota
    "kuota": ("bulanan", "Kuota"),
    "pulsa": ("bulanan", "Kuota"),
    "paket data": ("bulanan", "Kuota"),
    "data": ("bulanan", "Kuota"),
    "internet": ("bulanan", "Kuota"),
    # bulanan - Vitamin/Suplemen
    "vitamin/suplemen": ("bulanan", "Vitamin/Suplemen"),
    "vitamin": ("bulanan", "Vitamin/Suplemen"),
    "suplemen": ("bulanan", "Vitamin/Suplemen"),
    "multivitamin": ("bulanan", "Vitamin/Suplemen"),
    # bulanan - Tagihan
    "tagihan": ("bulanan", "Tagihan"),
    "wifi": ("bulanan", "Tagihan"),
    "bpjs": ("bulanan", "Tagihan"),
    "cicilan": ("bulanan", "Tagihan"),
    "langganan": ("bulanan", "Tagihan"),
    "subscription": ("bulanan", "Tagihan"),
    "netflix": ("bulanan", "Tagihan"),
    "spotify": ("bulanan", "Tagihan"),
    "icloud": ("bulanan", "Tagihan"),
    "laundry": ("bulanan", "Tagihan"),
    # tak_terduga - Obat/Klinik
    "obat/klinik": ("tak_terduga", "Obat/Klinik"),
    "obat": ("tak_terduga", "Obat/Klinik"),
    "klinik": ("tak_terduga", "Obat/Klinik"),
    "dokter": ("tak_terduga", "Obat/Klinik"),
    "apotek": ("tak_terduga", "Obat/Klinik"),
    "rumah sakit": ("tak_terduga", "Obat/Klinik"),
    "rs": ("tak_terduga", "Obat/Klinik"),
    "kesehatan": ("tak_terduga", "Obat/Klinik"),
    # tak_terduga - Perbaikan
    "perbaikan": ("tak_terduga", "Perbaikan"),
    "servis": ("tak_terduga", "Perbaikan"),
    "service": ("tak_terduga", "Perbaikan"),
    "bengkel": ("tak_terduga", "Perbaikan"),
    "tambal ban": ("tak_terduga", "Perbaikan"),
    "oli": ("tak_terduga", "Perbaikan"),
    "reparasi": ("tak_terduga", "Perbaikan"),
    # tak_terduga - Kado/Kondangan
    "kado/kondangan": ("tak_terduga", "Kado/Kondangan"),
    "kado": ("tak_terduga", "Kado/Kondangan"),
    "hadiah": ("tak_terduga", "Kado/Kondangan"),
    "kondangan": ("tak_terduga", "Kado/Kondangan"),
    "sumbangan": ("tak_terduga", "Kado/Kondangan"),
    "donasi": ("tak_terduga", "Kado/Kondangan"),
    "angpao": ("tak_terduga", "Kado/Kondangan"),
    "ultah": ("tak_terduga", "Kado/Kondangan"),
    # tak_terduga - Lainnya
    "lainnya": ("tak_terduga", "Lainnya"),
    "lain-lain": ("tak_terduga", "Lainnya"),
    "darurat": ("tak_terduga", "Lainnya"),
}

CATEGORY_TO_BUCKET: dict[str, str] = {
    category.lower(): bucket
    for bucket, categories in BUCKET_CATEGORIES.items()
    for category in categories
}


def build_default_budgets(daily_budget: int) -> list[tuple[str, str, str, int]]:
    """Seed batas anggaran awal: (bucket, category, period_type, limit_amount)."""
    return [
        ("harian", "", "daily", max(daily_budget, 1)),
        ("bulanan", "", "monthly", 1_500_000),
        ("tak_terduga", "", "monthly", 500_000),
        ("harian", "Makan", "daily", 30_000),
        ("harian", "Kopi/Jajan", "daily", 15_000),
        ("harian", "Transport", "daily", 25_000),
        ("bulanan", "Listrik/Token", "monthly", 300_000),
        ("bulanan", "Kuota", "monthly", 150_000),
        ("bulanan", "Vitamin/Suplemen", "monthly", 150_000),
    ]


def format_rupiah(amount: int) -> str:
    """Format bilangan bulat menjadi format mata uang Rupiah, contoh Rp25.000."""
    sign = "-" if amount < 0 else ""
    formatted = f"{abs(int(amount)):,}".replace(",", ".")
    return f"{sign}Rp{formatted}"


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_optional_int_env(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_allowed_user_ids() -> frozenset[int]:
    """Muat ALLOWED_USER_ID (tunggal) dan/atau ALLOWED_USER_IDS (koma)."""
    result: set[int] = set()
    for env_name in ("ALLOWED_USER_ID", "ALLOWED_USER_IDS"):
        raw = os.getenv(env_name, "").strip()
        if not raw:
            continue
        for part in raw.split(","):
            token = part.strip()
            if not token:
                continue
            try:
                result.add(int(token))
            except ValueError:
                continue
    return frozenset(result)


@dataclass(frozen=True)
class Config:
    telegram_token: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    database_url: str = ""
    allowed_user_id: int | None = None
    allowed_user_ids: frozenset[int] = field(default_factory=frozenset)
    webhook_secret: str = ""
    cron_secret: str = ""
    digest_chat_id: int | None = None
    timezone_name: str = TIMEZONE_NAME
    daily_budget: int = 100_000
    digest_hour: int = 21
    digest_minute: int = 0

    def is_user_allowed(self, user_id: int | None) -> bool:
        """Periksa whitelist user Telegram secara fail-closed."""
        whitelist = set(self.allowed_user_ids)
        if self.allowed_user_id is not None:
            whitelist.add(self.allowed_user_id)
        if not whitelist or user_id is None:
            return False
        return int(user_id) in whitelist


def load_config() -> Config:
    """Muat konfigurasi dari environment variables (.env / Vercel Dashboard)."""
    load_dotenv()

    daily_budget = _parse_int_env("DAILY_BUDGET", 100_000)
    if daily_budget <= 0:
        daily_budget = 100_000

    digest_hour = min(max(_parse_int_env("DIGEST_HOUR", 21), 0), 23)
    digest_minute = min(max(_parse_int_env("DIGEST_MINUTE", 0), 0), 59)

    allowed_user_id = _parse_optional_int_env("ALLOWED_USER_ID")
    allowed_user_ids = _parse_allowed_user_ids()
    if allowed_user_id is None and len(allowed_user_ids) == 1:
        allowed_user_id = next(iter(allowed_user_ids))

    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        legacy_path = os.getenv("DB_PATH", "").strip()
        database_url = f"sqlite:///{legacy_path}" if legacy_path else "sqlite:///expenses.db"

    digest_chat_id = _parse_optional_int_env("DIGEST_CHAT_ID")
    if digest_chat_id is None and allowed_user_id is not None:
        digest_chat_id = allowed_user_id

    return Config(
        telegram_token=os.getenv("TELEGRAM_TOKEN", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
        or "gemini-2.5-flash",
        database_url=database_url,
        allowed_user_id=allowed_user_id,
        allowed_user_ids=allowed_user_ids,
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
        cron_secret=os.getenv("CRON_SECRET", "").strip(),
        digest_chat_id=digest_chat_id,
        daily_budget=daily_budget,
        digest_hour=digest_hour,
        digest_minute=digest_minute,
    )
