"""Handler async Telegram berbasis webhook (tanpa run_polling / JobQueue)."""

from __future__ import annotations

import asyncio
import html
import io
import logging
import secrets
from datetime import date
from typing import Any

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
    Update,
)
from telegram.constants import ParseMode

from app.config import BUCKET_CATEGORIES, BUCKET_LABELS, Config, format_rupiah
from app.db.repository import ExpenseRepository, today_jakarta
from app.services.ai_parser import (
    ExpenseAIParser,
    ParsedExpense,
    map_bucket_and_category,
    normalize_amount,
    normalize_bucket_name,
)
from app.services.budgets import (
    PERIOD_ALIASES,
    format_quota_lines,
    get_all_quota_snapshots,
    get_quota_snapshot,
    period_label,
)
from app.services.reports import (
    build_period_report,
    format_digest_text,
    format_period_report_text,
)
from app.services.split_bill import (
    SplitBillResult,
    calculate_split_bill,
    format_copy_paste_bill,
    format_split_preview,
    looks_like_split_bill,
)

logger = logging.getLogger(__name__)


def _esc(value: object) -> str:
    return html.escape(str(value or ""))


def extract_update_identity(payload: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    """Ekstrak `(update_id, user_id, chat_id)` dari JSON raw Telegram `Update`."""
    update_id = payload.get("update_id")
    user_id: int | None = None
    chat_id: int | None = None

    callback = payload.get("callback_query")
    if isinstance(callback, dict):
        sender = callback.get("from")
        if isinstance(sender, dict) and sender.get("id") is not None:
            user_id = int(sender["id"])
        msg = callback.get("message")
        if isinstance(msg, dict):
            chat = msg.get("chat")
            if isinstance(chat, dict) and chat.get("id") is not None:
                chat_id = int(chat["id"])
        return (int(update_id) if update_id is not None else None, user_id, chat_id)

    for key in ("message", "edited_message", "channel_post", "edited_channel_post"):
        msg = payload.get(key)
        if isinstance(msg, dict):
            sender = msg.get("from")
            if isinstance(sender, dict) and sender.get("id") is not None:
                user_id = int(sender["id"])
            chat = msg.get("chat")
            if isinstance(chat, dict) and chat.get("id") is not None:
                chat_id = int(chat["id"])
            break

    return (int(update_id) if update_id is not None else None, user_id, chat_id)


def _format_saved_transaction_reply(
    tx_id: int,
    parsed: ParsedExpense,
    today_total: int,
    today_harian_total: int,
    quota_snapshots: list[dict[str, Any]],
) -> str:
    bucket_label = BUCKET_LABELS.get(parsed.bucket, parsed.bucket)
    lines = [
        f"✅ <b>Pengeluaran tersimpan</b> (#{tx_id})",
        f"• Item: <b>{_esc(parsed.item)}</b>",
    ]
    if parsed.merchant:
        lines.append(f"• Merchant: {_esc(parsed.merchant)}")
    lines.extend(
        [
            f"• Kelompok: <code>{_esc(parsed.bucket)}</code> ({_esc(bucket_label)})",
            f"• Kategori: <b>{_esc(parsed.category)}</b>",
            f"• Nominal: <b>{format_rupiah(parsed.amount)}</b>",
            f"• Tanggal: {_esc(parsed.tx_date)}",
        ]
    )
    if parsed.payment_method:
        lines.append(f"• Metode: {_esc(parsed.payment_method)}")

    lines.extend(
        [
            "",
            f"Total keluar hari ini: <b>{format_rupiah(today_total)}</b> "
            f"(khusus harian: {format_rupiah(today_harian_total)})",
            "",
            "<b>Status Kuota:</b>",
            *format_quota_lines(quota_snapshots),
            "",
            f"<i>Koreksi cepat: /ubah {tx_id} &lt;bucket&gt; &lt;kategori&gt; atau /hapus {tx_id}</i>",
        ]
    )
    return "\n".join(lines)


class TelegramBotService:
    """Dispatcher perintah, pesan teks/foto, callback inline, dan digest malam."""

    def __init__(
        self,
        config: Config,
        repo: ExpenseRepository,
        ai_parser: ExpenseAIParser,
    ) -> None:
        self.config = config
        self.repo = repo
        self.ai_parser = ai_parser

    def _build_bot(self) -> Bot:
        if not self.config.telegram_token:
            raise RuntimeError("TELEGRAM_TOKEN belum dikonfigurasi.")
        return Bot(token=self.config.telegram_token)

    async def process_update_payload(
        self,
        payload: dict[str, Any],
        bot: Bot | None = None,
    ) -> dict[str, Any]:
        """Proses satu payload JSON Telegram `Update` secara aman."""
        if bot is not None:
            return await self._dispatch_with_bot(payload, bot)

        telegram_bot = self._build_bot()
        async with telegram_bot:
            return await self._dispatch_with_bot(payload, telegram_bot)

    async def _dispatch_with_bot(
        self, payload: dict[str, Any], bot: Any
    ) -> dict[str, Any]:
        update = Update.de_json(payload, bot)
        if not update:
            return {"handled": False, "reason": "empty_update"}

        if update.callback_query:
            await self._handle_callback(bot, update.callback_query)
            return {"handled": True, "type": "callback_query"}

        message = update.effective_message
        if not message:
            return {"handled": False, "reason": "no_message"}

        chat_id = message.chat_id
        user = message.from_user
        user_id = user.id if user else None
        username = user.username if user else None

        # Simpan subscriber otomatis untuk digest malam
        self.repo.upsert_subscriber(chat_id=chat_id, username=username, digest_enabled=True)

        if message.photo:
            await self._handle_photo(bot, chat_id, user_id, message)
            return {"handled": True, "type": "photo"}

        if (
            message.document
            and message.document.mime_type
            and message.document.mime_type.startswith("image/")
        ):
            await self._handle_photo(bot, chat_id, user_id, message, is_document=True)
            return {"handled": True, "type": "image_document"}

        text = (message.text or "").strip()
        if not text:
            return {"handled": False, "reason": "unsupported_message"}

        if text.startswith("/"):
            await self._handle_command(bot, chat_id, user_id, text)
            return {"handled": True, "type": "command"}

        await self._handle_text(bot, chat_id, user_id, text)
        return {"handled": True, "type": "text"}

    # ------------------------------------------------------------------
    # Command Router
    # ------------------------------------------------------------------

    async def _handle_command(
        self, bot: Any, chat_id: int, user_id: int | None, text: str
    ) -> None:
        parts = text.split()
        raw_cmd = parts[0].split("@", 1)[0].lower()
        args = parts[1:]

        if raw_cmd == "/start":
            await self._cmd_start(bot, chat_id)
        elif raw_cmd == "/help":
            await self._cmd_help(bot, chat_id)
        elif raw_cmd == "/rekap":
            await self._cmd_rekap(bot, chat_id, args)
        elif raw_cmd == "/budget":
            await self._cmd_budget(bot, chat_id, args)
        elif raw_cmd == "/hapus":
            await self._cmd_hapus(bot, chat_id, args)
        elif raw_cmd == "/ubah":
            await self._cmd_ubah(bot, chat_id, args)
        elif raw_cmd == "/export":
            await self._cmd_export(bot, chat_id)
        elif raw_cmd == "/split":
            await self._cmd_split(bot, chat_id, user_id, args)
        elif raw_cmd == "/piutang":
            await self._cmd_piutang(bot, chat_id)
        elif raw_cmd == "/lunas":
            await self._cmd_lunas(bot, chat_id, args)
        else:
            await bot.send_message(
                chat_id=chat_id,
                text="Perintah tidak dikenali. Ketik /help untuk melihat daftar perintah.",
            )

    async def _cmd_start(self, bot: Any, chat_id: int) -> None:
        text = "\n".join(
            [
                "👋 <b>Selamat datang di Expense Tracker Bot (Serverless v2)!</b>",
                "Catat pengeluaran harian cukup dengan chat natural atau kirim foto struk/QRIS — tanpa koneksi API bank/e-wallet.",
                "",
                "<b>Contoh input:</b>",
                "• <code>nasi padang 25k</code>",
                "• <code>token listrik 200rb</code>",
                "• <code>beli obat flu 45000</code>",
                "• Kirim foto struk belanja atau screenshot QRIS",
                "• Override inline: <code>kopi susu 22k #harian #Kopi/Jajan</code>",
                "",
                "<b>Perintah tersedia:</b>",
                "• /rekap — hari ini vs kemarin",
                "• /rekap minggu — rolling 7 hari vs 7 hari sebelumnya",
                "• /rekap bulan — MTD vs bulan lalu (apple-to-apple)",
                "• /split — split bill, tagihan teman &amp; talangan",
                "• /piutang — daftar talangan belum lunas",
                "• /lunas &lt;id&gt; — tandai piutang sudah dibayar",
                "• /budget — lihat &amp; ubah kuota bucket/kategori",
                "• /ubah &lt;id&gt; &lt;bucket&gt; &lt;kategori&gt; — koreksi klasifikasi",
                "• /hapus &lt;id&gt; — hapus transaksi salah catat",
                "• /export — unduh CSV transaksi bulan berjalan",
                "• /help — panduan lengkap &amp; daftar kategori",
                "",
                f"<i>Digest malam dijadwalkan setiap {self.config.digest_hour:02d}:{self.config.digest_minute:02d} WIB via cron.</i>",
            ]
        )
        await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)

    async def _cmd_help(self, bot: Any, chat_id: int) -> None:
        taxonomy = [
            f"• <code>{_esc(bucket)}</code>: {', '.join(cats)}"
            for bucket, cats in BUCKET_CATEGORIES.items()
        ]
        text = "\n".join(
            [
                "📖 <b>Panduan Expense Tracker Bot</b>",
                "",
                "<b>3 Kelompok Anggaran (Bucket) &amp; Kategori:</b>",
                *taxonomy,
                "",
                "<b>Atur Kuota:</b>",
                "• <code>/budget</code>",
                "• <code>/budget set harian daily 100k</code>",
                "• <code>/budget set harian Makan daily 35k</code>",
                "• <code>/budget set bulanan Listrik/Token monthly 300rb</code>",
                "",
                "<b>Split Bill &amp; Talangan (terpisah dari budget pribadi):</b>",
                "• <code>/split total 240k bagi 4 rata</code>",
                "• <code>/split talangin 240k, punyaku 70k, sisanya Rara &amp; Cipa</code>",
                "• <code>/piutang</code> | <code>/lunas 5</code>",
                "",
                "<b>Koreksi &amp; Laporan:</b>",
                "• <code>/ubah 12 tak_terduga Obat/Klinik</code> | <code>/hapus 12</code>",
                "• <code>/rekap</code> | <code>/rekap minggu</code> | <code>/rekap bulan</code> | <code>/export</code>",
            ]
        )
        await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)

    async def _cmd_rekap(self, bot: Any, chat_id: int, args: list[str]) -> None:
        if len(args) > 1:
            await bot.send_message(
                chat_id=chat_id,
                text="Format: /rekap [hari|minggu|bulan]",
            )
            return
        mode = args[0].lower() if args else "hari"
        try:
            report = build_period_report(
                self.repo, mode=mode, today=today_jakarta(), chat_id=chat_id
            )
        except ValueError:
            await bot.send_message(
                chat_id=chat_id,
                text=f"Argumen '{mode}' tidak dikenali. Pilihan: hari, minggu, bulan.",
            )
            return
        await bot.send_message(
            chat_id=chat_id,
            text=format_period_report_text(report),
            parse_mode=ParseMode.HTML,
        )

    async def _cmd_budget(self, bot: Any, chat_id: int, args: list[str]) -> None:
        if not args:
            snapshots = get_all_quota_snapshots(
                self.repo, today_jakarta(), chat_id=chat_id
            )
            await bot.send_message(
                chat_id=chat_id,
                text="\n".join(
                    [
                        "💰 <b>Daftar Kuota &amp; Status Anggaran</b>",
                        "",
                        *format_quota_lines(snapshots),
                        "",
                        "<i>Ubah batas:</i>",
                        "<code>/budget set &lt;bucket&gt; &lt;daily|monthly&gt; &lt;nominal&gt;</code>",
                        "<code>/budget set &lt;bucket&gt; &lt;kategori&gt; &lt;daily|monthly&gt; &lt;nominal&gt;</code>",
                    ]
                ),
                parse_mode=ParseMode.HTML,
            )
            return

        if args[0].lower() != "set" or len(args) not in (4, 5):
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    "Format tidak valid. Contoh:\n"
                    "• /budget set harian daily 100k\n"
                    "• /budget set harian Makan daily 35k"
                ),
            )
            return

        bucket = normalize_bucket_name(args[1])
        if not bucket:
            await bot.send_message(
                chat_id=chat_id,
                text="Bucket tidak valid. Pilih: harian, bulanan, tak_terduga.",
            )
            return

        if len(args) == 4:
            category, raw_period, raw_amount = "", args[2].lower(), args[3]
        else:
            _, category = map_bucket_and_category(args[2], bucket=bucket)
            raw_period, raw_amount = args[3].lower(), args[4]

        period_type = PERIOD_ALIASES.get(raw_period)
        if not period_type:
            await bot.send_message(
                chat_id=chat_id,
                text="Tipe periode tidak valid. Gunakan daily (harian) atau monthly (bulanan).",
            )
            return

        limit_amount = normalize_amount(raw_amount)
        if limit_amount <= 0:
            await bot.send_message(
                chat_id=chat_id,
                text="Nominal batas kuota tidak valid atau <= 0.",
            )
            return

        self.repo.set_budget(
            bucket=bucket,
            category=category,
            period_type=period_type,
            limit_amount=limit_amount,
        )
        target_label = f"{bucket} / {category}" if category else f"bucket {bucket}"
        snapshots = get_quota_snapshot(
            self.repo, bucket, category, today_jakarta(), chat_id=chat_id
        )
        await bot.send_message(
            chat_id=chat_id,
            text="\n".join(
                [
                    f"✅ Batas kuota <b>{_esc(target_label)}</b> ({period_label(period_type)}) "
                    f"diperbarui ke <b>{format_rupiah(limit_amount)}</b>.",
                    "",
                    *format_quota_lines(snapshots),
                ]
            ),
            parse_mode=ParseMode.HTML,
        )

    async def _cmd_hapus(self, bot: Any, chat_id: int, args: list[str]) -> None:
        if len(args) != 1 or not args[0].isdigit():
            await bot.send_message(
                chat_id=chat_id, text="Format: /hapus <id_transaksi>\nContoh: /hapus 12"
            )
            return
        tx_id = int(args[0])
        deleted = self.repo.delete_transaction(tx_id, chat_id=chat_id)
        if not deleted:
            await bot.send_message(
                chat_id=chat_id, text=f"Transaksi #{tx_id} tidak ditemukan."
            )
            return
        ref_date = date.fromisoformat(deleted["tx_date"])
        today_total = self.repo.get_daily_total(today_jakarta(), chat_id=chat_id)
        snapshots = get_quota_snapshot(
            self.repo, deleted["bucket"], deleted["category"], ref_date, chat_id=chat_id
        )
        await bot.send_message(
            chat_id=chat_id,
            text="\n".join(
                [
                    f"🗑️ <b>Transaksi #{tx_id} dihapus</b>",
                    f"• {_esc(deleted['item'])} — {format_rupiah(int(deleted['amount']))} "
                    f"({_esc(deleted['bucket'])} / {_esc(deleted['category'])})",
                    f"• Total keluar hari ini: <b>{format_rupiah(today_total)}</b>",
                    "",
                    "<b>Kuota Terbaru:</b>",
                    *format_quota_lines(snapshots),
                ]
            ),
            parse_mode=ParseMode.HTML,
        )

    async def _cmd_ubah(self, bot: Any, chat_id: int, args: list[str]) -> None:
        if len(args) < 3 or not args[0].isdigit():
            await bot.send_message(
                chat_id=chat_id,
                text="Format: /ubah <id> <bucket> <kategori>\nContoh: /ubah 12 tak_terduga Obat/Klinik",
            )
            return
        tx_id = int(args[0])
        bucket = normalize_bucket_name(args[1])
        if not bucket:
            await bot.send_message(
                chat_id=chat_id,
                text="Bucket tidak valid. Pilih: harian, bulanan, tak_terduga.",
            )
            return
        mapped_bucket, mapped_cat = map_bucket_and_category(
            " ".join(args[2:]), bucket=bucket
        )
        updated = self.repo.update_transaction_classification(
            tx_id=tx_id, bucket=mapped_bucket, category=mapped_cat, chat_id=chat_id
        )
        if not updated:
            await bot.send_message(
                chat_id=chat_id, text=f"Transaksi #{tx_id} tidak ditemukan."
            )
            return
        ref_date = date.fromisoformat(updated["tx_date"])
        snapshots = get_quota_snapshot(
            self.repo, updated["bucket"], updated["category"], ref_date, chat_id=chat_id
        )
        await bot.send_message(
            chat_id=chat_id,
            text="\n".join(
                [
                    f"✏️ <b>Transaksi #{tx_id} diperbarui</b>",
                    f"• {_esc(updated['item'])} — {format_rupiah(int(updated['amount']))}",
                    f"• Klasifikasi baru: <code>{_esc(updated['bucket'])}</code> / "
                    f"<b>{_esc(updated['category'])}</b>",
                    "",
                    "<b>Kuota Terkait:</b>",
                    *format_quota_lines(snapshots),
                ]
            ),
            parse_mode=ParseMode.HTML,
        )

    async def _cmd_export(self, bot: Any, chat_id: int) -> None:
        today = today_jakarta()
        month_start = today.replace(day=1)
        csv_bytes, row_count = self.repo.export_transactions_csv(
            start_date=month_start, end_date=today, chat_id=chat_id
        )
        if row_count == 0:
            await bot.send_message(
                chat_id=chat_id,
                text=f"Belum ada transaksi pada bulan {today.strftime('%Y-%m')} untuk diekspor.",
            )
            return
        filename = f"pengeluaran_{today.strftime('%Y-%m')}.csv"
        await bot.send_document(
            chat_id=chat_id,
            document=InputFile(io.BytesIO(csv_bytes), filename=filename),
            caption=(
                f"📁 Ekspor CSV bulan {today.strftime('%Y-%m')} "
                f"({row_count} transaksi, {month_start.isoformat()} s.d. {today.isoformat()})."
            ),
        )

    async def _cmd_split(
        self, bot: Any, chat_id: int, user_id: int | None, args: list[str]
    ) -> None:
        raw_instruction = " ".join(args).strip()
        if not raw_instruction:
            await bot.send_message(
                chat_id=chat_id,
                text="\n".join(
                    [
                        "🧮 <b>Cara Pakai /split</b>",
                        "• <code>/split total 240k bagi 4 rata</code>",
                        "• <code>/split aku makan ramen 55k + es teh 10k, Budi 80k, pajak 10% proporsional</code>",
                        "• <code>/split talangin 240k, punyaku 70k, sisanya Rara &amp; Cipa</code>",
                        "• Atau kirim foto struk dengan caption berisi <i>split</i> / <i>patungan</i> / <i>talangin</i>.",
                        "",
                        "<i>Default non-talangan bila ambigu; gunakan tombol konfirmasi sebelum disimpan.</i>",
                    ]
                ),
                parse_mode=ParseMode.HTML,
            )
            return
        parsed = await asyncio.to_thread(
            self.ai_parser.parse_split_bill_text, raw_instruction, today_jakarta()
        )
        await self._send_split_preview(
            bot=bot,
            chat_id=chat_id,
            owner_user_id=user_id or chat_id,
            parsed=parsed,
            source_type="text",
            raw_input=raw_instruction,
        )

    async def _cmd_piutang(self, bot: Any, chat_id: int) -> None:
        pending = self.repo.list_reimbursements(status="pending", chat_id=chat_id)
        if not pending:
            await bot.send_message(
                chat_id=chat_id,
                text="🎉 Tidak ada piutang talangan yang belum lunas.",
            )
            return
        summary = self.repo.get_pending_reimbursement_summary(chat_id=chat_id)
        lines = [
            "💸 <b>Daftar Piutang Talangan (Belum Lunas)</b>",
            f"Total aktif: <b>{format_rupiah(int(summary['total_amount']))}</b> "
            f"({int(summary['count'])} item) — <i>di luar pengeluaran pribadi</i>",
            "",
            "<b>Rekap per Teman:</b>",
        ]
        for row in summary["by_person"]:
            lines.append(
                f"• <b>{_esc(row['person_name'])}</b>: "
                f"{format_rupiah(int(row['total']))} ({int(row['count'])} item)"
            )
        lines.extend(["", "<b>Rincian Item:</b>"])
        for item in pending[:20]:
            merchant_text = f" ({_esc(item['merchant'])})" if item["merchant"] else ""
            note_text = f" — <i>{_esc(item['notes'])}</i>" if item["notes"] else ""
            lines.append(
                f"• #{item['id']} [{_esc(item['tx_date'])}] "
                f"<b>{_esc(item['person_name'])}</b>: "
                f"<b>{format_rupiah(int(item['amount']))}</b>{merchant_text}{note_text}"
            )
        lines.extend(["", "<i>Tandai lunas dengan:</i> <code>/lunas &lt;id&gt;</code>"])
        await bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode=ParseMode.HTML
        )

    async def _cmd_lunas(self, bot: Any, chat_id: int, args: list[str]) -> None:
        if len(args) != 1 or not args[0].isdigit():
            await bot.send_message(
                chat_id=chat_id, text="Format: /lunas <id_piutang>\nContoh: /lunas 5"
            )
            return
        reimb_id = int(args[0])
        row, newly_settled = self.repo.settle_reimbursement(reimb_id, chat_id=chat_id)
        if not row:
            await bot.send_message(
                chat_id=chat_id, text=f"Piutang talangan #{reimb_id} tidak ditemukan."
            )
            return
        if not newly_settled:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"Piutang #{reimb_id} ({row['person_name']} — "
                    f"{format_rupiah(int(row['amount']))}) sudah lunas sebelumnya."
                ),
            )
            return
        remaining = self.repo.get_pending_reimbursement_summary(chat_id=chat_id)
        await bot.send_message(
            chat_id=chat_id,
            text="\n".join(
                [
                    f"✅ <b>Piutang #{reimb_id} ditandai lunas!</b>",
                    f"• {_esc(row['person_name'])} — {format_rupiah(int(row['amount']))}"
                    + (f" ({_esc(row['merchant'])})" if row["merchant"] else ""),
                    f"• Sisa piutang aktif: <b>{format_rupiah(int(remaining['total_amount']))}</b> "
                    f"({int(remaining['count'])} item)",
                ]
            ),
            parse_mode=ParseMode.HTML,
        )

    # ------------------------------------------------------------------
    # Message & Callback Handlers
    # ------------------------------------------------------------------

    async def _persist_and_reply(
        self,
        bot: Any,
        chat_id: int,
        user_id: int | None,
        parsed: ParsedExpense,
        source_type: str,
        raw_input: str | None = None,
    ) -> None:
        if not parsed.is_valid or parsed.amount <= 0:
            reason = parsed.reason or "Informasi pengeluaran kurang jelas atau nominal tidak terbaca."
            hint = (
                "Silakan kirim ulang foto struk/QRIS yang lebih jelas &amp; terang."
                if source_type == "image"
                else "Contoh: <code>nasi goreng 25k</code>, <code>token listrik 200rb</code>."
            )
            await bot.send_message(
                chat_id=chat_id,
                text=f"🤔 <b>Transaksi belum disimpan</b>\nAlasan: {_esc(reason)}\n\n{hint}",
                parse_mode=ParseMode.HTML,
            )
            return

        tx_date = date.fromisoformat(parsed.tx_date or today_jakarta().isoformat())
        tx_id = self.repo.add_transaction(
            chat_id=chat_id,
            user_id=user_id,
            tx_date=tx_date,
            item=parsed.item,
            merchant=parsed.merchant,
            bucket=parsed.bucket,
            category=parsed.category,
            amount=parsed.amount,
            payment_method=parsed.payment_method,
            source_type=source_type,
            raw_input=raw_input,
        )
        today = today_jakarta()
        today_total = self.repo.get_daily_total(today, chat_id=chat_id)
        today_harian_total = self.repo.get_daily_total(
            today, chat_id=chat_id, bucket="harian"
        )
        snapshots = get_quota_snapshot(
            self.repo, parsed.bucket, parsed.category, tx_date, chat_id=chat_id
        )
        await bot.send_message(
            chat_id=chat_id,
            text=_format_saved_transaction_reply(
                tx_id, parsed, today_total, today_harian_total, snapshots
            ),
            parse_mode=ParseMode.HTML,
        )

    async def _send_split_preview(
        self,
        *,
        bot: Any,
        chat_id: int,
        owner_user_id: int,
        parsed: Any,
        source_type: str,
        raw_input: str | None,
    ) -> None:
        if not getattr(parsed, "is_valid", False):
            reason = getattr(parsed, "reason", None) or "Rincian split bill belum cukup jelas."
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"🤔 <b>Split bill belum dapat dihitung</b>\n"
                    f"Alasan: {_esc(reason)}\n\n"
                    "Contoh: <code>/split total 240k bagi 4 rata</code>"
                ),
                parse_mode=ParseMode.HTML,
            )
            return
        try:
            result = calculate_split_bill(parsed, rounding_step=500)
        except ValueError as exc:
            await bot.send_message(
                chat_id=chat_id,
                text=f"🤔 <b>Split bill belum dapat dihitung</b>\nAlasan: {_esc(exc)}",
                parse_mode=ParseMode.HTML,
            )
            return

        draft_id = secrets.token_hex(4)
        self.repo.save_split_draft(
            draft_id=draft_id,
            owner_user_id=owner_user_id,
            chat_id=chat_id,
            payload_json=result.to_json(),
            source_type=source_type,
            raw_input=raw_input,
        )

        if result.has_reimbursement and result.friends:
            buttons = [
                [
                    InlineKeyboardButton(
                        "✅ Simpan Bagianku + Talangan",
                        callback_data=f"split:save_reimb:{draft_id}",
                    ),
                    InlineKeyboardButton(
                        "❌ Batal", callback_data=f"split:cancel:{draft_id}"
                    ),
                ]
            ]
        elif result.friends:
            buttons = [
                [
                    InlineKeyboardButton(
                        "✅ Simpan Bagianku Saja",
                        callback_data=f"split:save_only:{draft_id}",
                    ),
                    InlineKeyboardButton(
                        "💸 Simpan + Catat Talangan",
                        callback_data=f"split:save_reimb:{draft_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        "❌ Batal", callback_data=f"split:cancel:{draft_id}"
                    )
                ],
            ]
        else:
            buttons = [
                [
                    InlineKeyboardButton(
                        "✅ Simpan Bagianku",
                        callback_data=f"split:save_only:{draft_id}",
                    ),
                    InlineKeyboardButton(
                        "❌ Batal", callback_data=f"split:cancel:{draft_id}"
                    ),
                ]
            ]

        await bot.send_message(
            chat_id=chat_id,
            text=format_split_preview(result),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def _handle_text(
        self, bot: Any, chat_id: int, user_id: int | None, text: str
    ) -> None:
        if looks_like_split_bill(text):
            parsed_split = await asyncio.to_thread(
                self.ai_parser.parse_split_bill_text, text, today_jakarta()
            )
            await self._send_split_preview(
                bot=bot,
                chat_id=chat_id,
                owner_user_id=user_id or chat_id,
                parsed=parsed_split,
                source_type="text",
                raw_input=text,
            )
            return

        parsed = await asyncio.to_thread(
            self.ai_parser.parse_text, text, today_jakarta()
        )
        await self._persist_and_reply(
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            parsed=parsed,
            source_type="text",
            raw_input=text,
        )

    async def _handle_photo(
        self,
        bot: Any,
        chat_id: int,
        user_id: int | None,
        message: Any,
        is_document: bool = False,
    ) -> None:
        try:
            if is_document:
                file_id = message.document.file_id
                mime_type = message.document.mime_type or "image/jpeg"
            else:
                file_id = message.photo[-1].file_id
                mime_type = "image/jpeg"
            tg_file = await bot.get_file(file_id)
            buf = io.BytesIO()
            await tg_file.download_to_memory(out=buf)
            image_bytes = buf.getvalue()
        except Exception as exc:
            logger.exception("Gagal mengunduh foto dari Telegram")
            await bot.send_message(
                chat_id=chat_id, text=f"Gagal mengunduh gambar: {exc}"
            )
            return

        caption = message.caption.strip() if message.caption else None
        if looks_like_split_bill(caption):
            parsed_split = await asyncio.to_thread(
                self.ai_parser.parse_split_bill_image,
                image_bytes,
                mime_type,
                caption,
                today_jakarta(),
            )
            await self._send_split_preview(
                bot=bot,
                chat_id=chat_id,
                owner_user_id=user_id or chat_id,
                parsed=parsed_split,
                source_type="image",
                raw_input=caption,
            )
            return

        parsed = await asyncio.to_thread(
            self.ai_parser.parse_receipt_image,
            image_bytes,
            mime_type,
            caption,
            today_jakarta(),
        )
        await self._persist_and_reply(
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            parsed=parsed,
            source_type="image",
            raw_input=caption,
        )

    async def _handle_callback(self, bot: Any, query: Any) -> None:
        data = query.data or ""
        parts = data.split(":")
        if len(parts) != 3 or parts[0] != "split":
            await bot.answer_callback_query(callback_query_id=query.id)
            return

        _, action, draft_id = parts
        draft = self.repo.get_split_draft(draft_id)
        if not draft:
            await bot.answer_callback_query(
                callback_query_id=query.id,
                text="Draft sudah kedaluwarsa atau sudah diproses.",
                show_alert=True,
            )
            return

        clicker_id = query.from_user.id if query.from_user else None
        if clicker_id is not None and int(clicker_id) != int(draft["owner_user_id"]):
            await bot.answer_callback_query(
                callback_query_id=query.id,
                text="Hanya pembuat split bill yang dapat mengonfirmasi.",
                show_alert=True,
            )
            return

        # Hapus draft atomik agar tidak double-submit
        if not self.repo.delete_split_draft(draft_id):
            await bot.answer_callback_query(
                callback_query_id=query.id,
                text="Draft sudah diproses.",
                show_alert=True,
            )
            return

        chat_id = int(draft["chat_id"])
        msg_id = query.message.message_id if query.message else None

        if action == "cancel":
            await bot.answer_callback_query(
                callback_query_id=query.id, text="Draft dibatalkan."
            )
            if msg_id is not None:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg_id,
                    text="❌ Draft split bill dibatalkan. Tidak ada data yang disimpan.",
                    parse_mode=ParseMode.HTML,
                )
            return

        if action not in ("save_only", "save_reimb"):
            await bot.answer_callback_query(callback_query_id=query.id)
            return

        record_reimb = action == "save_reimb"
        result = SplitBillResult.from_json(draft["payload_json"])
        tx_date = date.fromisoformat(result.tx_date)
        item_label = f"Split bill {result.merchant}" if result.merchant else "Split bill"

        await bot.answer_callback_query(callback_query_id=query.id, text="Menyimpan...")

        tx_id: int | None = None
        if result.user_final_amount > 0:
            tx_id = self.repo.add_transaction(
                chat_id=chat_id,
                user_id=int(draft["owner_user_id"]),
                tx_date=tx_date,
                item=item_label,
                merchant=result.merchant,
                bucket=result.user_share_bucket,
                category=result.user_share_category,
                amount=result.user_final_amount,
                source_type=draft["source_type"],
                raw_input=draft.get("raw_input"),
            )

        reimb_entries: list[tuple[int, str, int]] = []
        if record_reimb and result.friends:
            for friend in result.friends:
                note = friend.items_summary or result.notes or "Split bill"
                r_id = self.repo.add_reimbursement(
                    chat_id=chat_id,
                    user_id=int(draft["owner_user_id"]),
                    tx_date=tx_date,
                    merchant=result.merchant,
                    person_name=friend.name,
                    amount=friend.rounded_final,
                    notes=note,
                )
                reimb_entries.append((r_id, friend.name, friend.rounded_final))

        lines = [
            f"✅ <b>Split bill dikonfirmasi — {_esc(result.merchant or 'Patungan')}</b>"
        ]
        if tx_id is not None:
            today = today_jakarta()
            today_total = self.repo.get_daily_total(today, chat_id=chat_id)
            today_harian = self.repo.get_daily_total(
                today, chat_id=chat_id, bucket="harian"
            )
            snapshots = get_quota_snapshot(
                self.repo,
                result.user_share_bucket,
                result.user_share_category,
                tx_date,
                chat_id=chat_id,
            )
            lines.extend(
                [
                    f"• Bagian pribadimu tersimpan (#{tx_id}): "
                    f"<b>{format_rupiah(result.user_final_amount)}</b> "
                    f"[<code>{_esc(result.user_share_bucket)}</code> / {_esc(result.user_share_category)}]",
                    f"• Total keluar hari ini: <b>{format_rupiah(today_total)}</b> "
                    f"(khusus harian: {format_rupiah(today_harian)})",
                    "",
                    "<b>Status Kuota:</b>",
                    *format_quota_lines(snapshots),
                ]
            )
        else:
            lines.append("• Bagian pribadimu Rp0 (tidak masuk ke transaksi pribadi).")

        if reimb_entries:
            lines.extend(
                ["", "<b>Piutang talangan tercatat (terpisah dari budget):</b>"]
            )
            for r_id, name, amt in reimb_entries:
                lines.append(
                    f"• #{r_id} — <b>{_esc(name)}</b>: {format_rupiah(amt)} (<code>/lunas {r_id}</code>)"
                )
        elif result.friends:
            lines.append("• Piutang talangan tidak dicatat (mode non-talangan).")

        if msg_id is not None:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text="\n".join(lines),
                parse_mode=ParseMode.HTML,
            )

        if result.friends:
            effective_result = SplitBillResult(
                **{**result.__dict__, "has_reimbursement": record_reimb}
            )
            copy_block = format_copy_paste_bill(effective_result)
            await bot.send_message(
                chat_id=chat_id,
                text=f"📋 <b>Ringkasan siap salin untuk grup chat:</b>\n<pre>{_esc(copy_block)}</pre>",
                parse_mode=ParseMode.HTML,
            )

    # ------------------------------------------------------------------
    # Scheduled Digest (dipanggil oleh endpoint POST /api/digest)
    # ------------------------------------------------------------------

    async def send_daily_digest(self, bot: Any | None = None) -> dict[str, Any]:
        """Kirim digest harian (21.00 WIB) ke semua subscriber aktif / DIGEST_CHAT_ID."""
        chat_ids = set(self.repo.get_digest_subscribers())
        if self.config.digest_chat_id is not None:
            chat_ids.add(self.config.digest_chat_id)

        if not chat_ids:
            return {"sent": 0, "failed": 0, "recipients": []}

        today = today_jakarta()

        async def _send_all(active_bot: Any) -> dict[str, Any]:
            sent = 0
            failed = 0
            recipients: list[int] = []
            for chat_id in sorted(chat_ids):
                try:
                    report = build_period_report(
                        self.repo, mode="hari", today=today, chat_id=chat_id
                    )
                    quotas = get_all_quota_snapshots(
                        self.repo, today, chat_id=chat_id
                    )
                    text = format_digest_text(report, quotas)
                    await active_bot.send_message(
                        chat_id=chat_id, text=text, parse_mode=ParseMode.HTML
                    )
                    sent += 1
                    recipients.append(chat_id)
                except Exception:
                    failed += 1
                    logger.exception("Gagal mengirim digest malam ke chat_id=%s", chat_id)
            return {"sent": sent, "failed": failed, "recipients": recipients}

        if bot is not None:
            return await _send_all(bot)

        telegram_bot = self._build_bot()
        async with telegram_bot:
            return await _send_all(telegram_bot)
