"""Test FastAPI webhook security, idempotency (processed_updates), digest cron, dan health."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api.index import create_app
from app.config import Config
from app.db.repository import ExpenseRepository
from app.services.ai_parser import ParsedExpense


class FakeBot:
    """Mock async Telegram Bot agar pengujian tidak menyentuh jaringan Telegram."""

    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self.answered_callbacks: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> dict[str, Any]:
        self.sent_messages.append(kwargs)
        return {"message_id": len(self.sent_messages)}

    async def edit_message_text(self, **kwargs: Any) -> dict[str, Any]:
        self.edited_messages.append(kwargs)
        return {"message_id": kwargs.get("message_id", 1)}

    async def answer_callback_query(self, **kwargs: Any) -> bool:
        self.answered_callbacks.append(kwargs)
        return True

    async def send_document(self, **kwargs: Any) -> dict[str, Any]:
        self.sent_messages.append(kwargs)
        return {"message_id": len(self.sent_messages)}


class FakeAIParser:
    """Mock Gemini parser agar test tidak pernah memanggil API Gemini sungguhan."""

    def __init__(self) -> None:
        self.text_calls = 0

    def parse_text(self, text: str, today: date | None = None) -> ParsedExpense:
        self.text_calls += 1
        return ParsedExpense(
            is_valid=True,
            bucket="harian",
            category="Makan",
            item="Nasi goreng",
            amount=25_000,
            tx_date=(today or date(2026, 12, 31)).isoformat(),
        ).finalize(today=today)

    def parse_receipt_image(self, *args: Any, **kwargs: Any) -> ParsedExpense:
        return ParsedExpense(is_valid=False, reason="mock")

    def parse_split_bill_text(self, *args: Any, **kwargs: Any) -> Any:
        from app.services.split_bill import ParsedSplitBill, SplitParticipantInput

        return ParsedSplitBill(
            is_valid=True,
            merchant="Warung Sate",
            tx_date="2026-12-31",
            subtotal=120_000,
            split_mode="equal",
            paid_by_user=False,
            has_reimbursement=False,
            participants=[
                SplitParticipantInput(name="Aku", is_user=True),
                SplitParticipantInput(name="Dina"),
            ],
        ).finalize(today=date(2026, 12, 31))


def _build_test_client(tmp_path: Path):
    cfg = Config(
        telegram_token="fake-token",
        gemini_api_key="fake-gemini",
        database_url=f"sqlite:///{tmp_path / 'webhook.db'}",
        allowed_user_id=12345,
        webhook_secret="super-webhook-secret",
        cron_secret="super-cron-secret",
        digest_chat_id=12345,
        daily_budget=100_000,
    )
    repo = ExpenseRepository(cfg.database_url, default_daily_budget=cfg.daily_budget)
    fake_parser = FakeAIParser()
    fake_bot = FakeBot()
    app = create_app(
        config=cfg,
        repo=repo,
        ai_parser=fake_parser,  # type: ignore[arg-type]
        bot_override=fake_bot,
    )
    return TestClient(app), repo, fake_parser, fake_bot


def _text_update(update_id: int, user_id: int, text: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 1767142800,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "text": text,
        },
    }


def test_health_endpoint(tmp_path: Path):
    client, *_ = _build_test_client(tmp_path)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["backend"] == "sqlite"
    assert body["timezone"] == "Asia/Jakarta"


def test_webhook_rejects_invalid_secret_and_unauthorized_user(tmp_path: Path):
    client, repo, fake_parser, fake_bot = _build_test_client(tmp_path)

    # Secret token salah -> 403, AI tidak dipanggil
    bad_secret = client.post(
        "/api/webhook",
        json=_text_update(100, 12345, "nasi goreng 25k"),
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
    )
    assert bad_secret.status_code == 403
    assert fake_parser.text_calls == 0
    assert len(fake_bot.sent_messages) == 0

    # User bukan ALLOWED_USER_ID -> 403, AI tidak dipanggil
    bad_user = client.post(
        "/api/webhook",
        json=_text_update(101, 99999, "nasi goreng 25k"),
        headers={"X-Telegram-Bot-Api-Secret-Token": "super-webhook-secret"},
    )
    assert bad_user.status_code == 403
    assert fake_parser.text_calls == 0
    assert len(fake_bot.sent_messages) == 0
    assert repo.has_processed_update(101) is False


def test_webhook_idempotency_prevents_duplicate_transactions(tmp_path: Path):
    client, repo, fake_parser, fake_bot = _build_test_client(tmp_path)
    payload = _text_update(200, 12345, "nasi goreng 25k")
    headers = {"X-Telegram-Bot-Api-Secret-Token": "super-webhook-secret"}

    first = client.post("/api/webhook", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["ok"] is True
    assert first.json().get("duplicate") is None
    assert fake_parser.text_calls == 1
    assert len(fake_bot.sent_messages) == 1

    # Retry dengan update_id yang sama -> skipped, tidak memanggil Gemini / tidak double insert
    retry = client.post("/api/webhook", json=payload, headers=headers)
    assert retry.status_code == 200
    assert retry.json()["duplicate"] is True
    assert fake_parser.text_calls == 1
    assert len(fake_bot.sent_messages) == 1

    rows = repo.get_transactions_in_range(
        date(2020, 1, 1), date(2030, 12, 31), chat_id=12345
    )
    assert len(rows) == 1
    assert rows[0]["amount"] == 25_000


def test_webhook_split_draft_persisted_and_confirmed_via_callback(tmp_path: Path):
    client, repo, _, fake_bot = _build_test_client(tmp_path)
    headers = {"X-Telegram-Bot-Api-Secret-Token": "super-webhook-secret"}

    # Step 1: kirim split bill -> simpan draft di DB, BELUM ada transaksi pribadi / piutang
    resp1 = client.post(
        "/api/webhook",
        json=_text_update(301, 12345, "/split patungan sate 120k bagi 2 sama Dina"),
        headers=headers,
    )
    assert resp1.status_code == 200
    assert repo.get_transactions_in_range(
        date(2020, 1, 1), date(2030, 12, 31), chat_id=12345
    ) == []
    assert repo.list_reimbursements(status="pending", chat_id=12345) == []

    # Ambil callback_data dari tombol inline pertama (default non-talangan -> save_only)
    markup = fake_bot.sent_messages[-1]["reply_markup"]
    save_only_btn = markup.inline_keyboard[0][0]
    assert save_only_btn.callback_data.startswith("split:save_only:")

    # Step 2: konfirmasi tombol inline di invocation baru -> hanya porsi user (60k) tersimpan
    callback_payload = {
        "update_id": 302,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": 12345, "is_bot": False, "first_name": "Tester"},
            "message": {
                "message_id": 1,
                "date": 1767142805,
                "chat": {"id": 12345, "type": "private"},
                "text": "preview",
            },
            "data": save_only_btn.callback_data,
        },
    }
    resp2 = client.post("/api/webhook", json=callback_payload, headers=headers)
    assert resp2.status_code == 200

    txs = repo.get_transactions_in_range(
        date(2020, 1, 1), date(2030, 12, 31), chat_id=12345
    )
    assert len(txs) == 1
    assert txs[0]["amount"] == 60_000
    # Mode non-talangan default tidak mencatat piutang
    assert repo.list_reimbursements(status="pending", chat_id=12345) == []


def test_digest_endpoint_auth_and_reimbursement_separation(tmp_path: Path):
    client, repo, _, fake_bot = _build_test_client(tmp_path)

    # Tanpa secret -> 401
    unauth = client.post("/api/digest")
    assert unauth.status_code == 401

    # Secret salah -> 401
    wrong = client.post(
        "/api/digest", headers={"Authorization": "Bearer wrong-secret"}
    )
    assert wrong.status_code == 401

    # Seed 1 transaksi pribadi & 1 piutang aktif
    today = date.today()
    repo.add_transaction(
        chat_id=12345,
        tx_date=today,
        item="Kopi",
        bucket="harian",
        category="Kopi/Jajan",
        amount=20_000,
    )
    repo.add_reimbursement(
        chat_id=12345,
        tx_date=today,
        merchant="Resto",
        person_name="Rara",
        amount=50_000,
    )

    # Valid Authorization: Bearer <CRON_SECRET>
    ok = client.post(
        "/api/digest", headers={"Authorization": "Bearer super-cron-secret"}
    )
    assert ok.status_code == 200
    assert ok.json()["sent"] == 1
    digest_text = fake_bot.sent_messages[-1]["text"]
    assert "Digest Pengeluaran Malam" in digest_text
    assert "Piutang talangan aktif" in digest_text
    assert "Rp50.000" in digest_text

    # Valid X-Cron-Secret header juga didukung
    ok2 = client.post("/api/digest", headers={"X-Cron-Secret": "super-cron-secret"})
    assert ok2.status_code == 200
    assert ok2.json()["sent"] == 1


def test_webhook_and_digest_fail_closed_when_secrets_missing(tmp_path: Path):
    cfg = Config(
        telegram_token="fake-token",
        gemini_api_key="fake-gemini",
        database_url=f"sqlite:///{tmp_path / 'failclosed.db'}",
        allowed_user_id=12345,
        webhook_secret="",
        cron_secret="",
    )
    repo = ExpenseRepository(cfg.database_url)
    app = create_app(
        config=cfg,
        repo=repo,
        ai_parser=FakeAIParser(),  # type: ignore[arg-type]
        bot_override=FakeBot(),
    )
    client = TestClient(app)

    assert client.post("/api/webhook", json=_text_update(1, 12345, "hi")).status_code == 503
    assert client.post("/api/digest").status_code == 503
