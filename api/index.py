"""FastAPI entrypoint untuk Vercel Serverless (`POST /api/webhook`, `POST /api/digest`, `GET /api/health`)."""

from __future__ import annotations

import hmac
import logging
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.config import Config, TIMEZONE_NAME, load_config
from app.db.repository import ExpenseRepository
from app.handlers.telegram_bot import TelegramBotService, extract_update_identity
from app.services.ai_parser import ExpenseAIParser

logger = logging.getLogger(__name__)


def _setup_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            level=logging.INFO,
        )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _extract_cron_token(
    authorization: str | None,
    x_cron_secret: str | None,
) -> str:
    if x_cron_secret and x_cron_secret.strip():
        return x_cron_secret.strip()
    if authorization and authorization.strip().lower().startswith("bearer "):
        return authorization.strip()[7:].strip()
    return ""


def _constant_time_eq(expected: str, actual: str) -> bool:
    if not expected or not actual:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), actual.encode("utf-8"))


def create_app(
    *,
    config: Config | None = None,
    repo: ExpenseRepository | None = None,
    ai_parser: ExpenseAIParser | None = None,
    bot_override: Any = None,
    auto_init_db: bool = True,
) -> FastAPI:
    """Bangun instance FastAPI dengan dependency injection untuk kemudahan unit testing."""
    _setup_logging()
    cfg = config or load_config()
    repository = repo or ExpenseRepository(
        database_url=cfg.database_url,
        default_daily_budget=cfg.daily_budget,
    )
    parser = ai_parser or ExpenseAIParser(
        api_key=cfg.gemini_api_key,
        model=cfg.gemini_model,
    )
    bot_service = TelegramBotService(config=cfg, repo=repository, ai_parser=parser)

    fastapi_app = FastAPI(
        title="expense-tracker-bot API",
        version="2.0.0",
        description="Serverless Telegram Webhook & Cron Digest API (Vercel + PostgreSQL)",
    )
    state = {"schema_ready": False}

    def ensure_schema() -> None:
        if auto_init_db and not state["schema_ready"]:
            repository.init_db(seed_defaults=True)
            state["schema_ready"] = True

    @fastapi_app.get("/")
    async def root() -> dict[str, str]:
        return {
            "service": "expense-tracker-bot",
            "mode": "serverless-webhook",
            "health": "/api/health",
        }

    @fastapi_app.get("/api/health")
    async def health() -> JSONResponse:
        try:
            db_ok = repository.ping()
        except Exception as exc:
            logger.exception("Health check database gagal")
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "database": "unreachable",
                    "backend": repository.backend,
                    "detail": str(exc),
                },
            )
        if not db_ok:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "database": "down",
                    "backend": repository.backend,
                },
            )
        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "database": "ok",
                "backend": repository.backend,
                "timezone": TIMEZONE_NAME,
            },
        )

    @fastapi_app.post("/api/webhook")
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> JSONResponse:
        # 1. Fail-closed: wajib ada WEBHOOK_SECRET & header secret token cocok
        if not cfg.webhook_secret:
            logger.error("WEBHOOK_SECRET belum dikonfigurasi — menolak webhook.")
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": "webhook_secret_not_configured"},
            )
        if not _constant_time_eq(
            cfg.webhook_secret, (x_telegram_bot_api_secret_token or "").strip()
        ):
            logger.warning("Webhook ditolak: secret token tidak valid.")
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "invalid_secret_token"},
            )

        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "invalid_json"},
            )
        if not isinstance(payload, dict):
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "invalid_payload"},
            )

        update_id, user_id, chat_id = extract_update_identity(payload)

        # 2. Batasi hanya ALLOWED_USER_ID / ALLOWED_USER_IDS (cegah penyalahgunaan kuota Gemini)
        if not cfg.is_user_allowed(user_id):
            logger.warning(
                "Webhook ditolak: user_id=%s tidak termasuk ALLOWED_USER_ID.", user_id
            )
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "unauthorized_user"},
            )

        # 3. Pastikan skema siap & klaim update_id untuk idempotency webhook retry
        ensure_schema()
        if update_id is not None:
            claimed = repository.claim_update(
                update_id=update_id, user_id=user_id, chat_id=chat_id
            )
            if not claimed:
                logger.info("Webhook duplikat dilewati: update_id=%s", update_id)
                return JSONResponse(
                    status_code=200,
                    content={"ok": True, "duplicate": True, "update_id": update_id},
                )

        try:
            result = await bot_service.process_update_payload(
                payload, bot=bot_override
            )
            if update_id is not None:
                repository.mark_update_status(update_id, "done")
            return JSONResponse(
                status_code=200,
                content={"ok": True, "update_id": update_id, **result},
            )
        except Exception as exc:
            logger.exception("Gagal memproses webhook update_id=%s", update_id)
            if update_id is not None:
                repository.mark_update_status(update_id, "failed")
            return JSONResponse(
                status_code=500,
                content={"ok": False, "error": str(exc)},
            )

    @fastapi_app.post("/api/digest")
    async def trigger_digest(
        authorization: str | None = Header(default=None),
        x_cron_secret: str | None = Header(default=None),
    ) -> JSONResponse:
        # 1. Fail-closed: wajib ada CRON_SECRET & token cocok
        if not cfg.cron_secret:
            logger.error("CRON_SECRET belum dikonfigurasi — menolak trigger digest.")
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": "cron_secret_not_configured"},
            )
        supplied_token = _extract_cron_token(authorization, x_cron_secret)
        if not _constant_time_eq(cfg.cron_secret, supplied_token):
            logger.warning("Trigger digest ditolak: CRON_SECRET tidak valid.")
            return JSONResponse(
                status_code=401,
                content={"ok": False, "error": "invalid_cron_secret"},
            )

        ensure_schema()
        try:
            summary = await bot_service.send_daily_digest(bot=bot_override)
            return JSONResponse(
                status_code=200,
                content={"ok": True, **summary},
            )
        except Exception as exc:
            logger.exception("Gagal menjalankan digest malam")
            return JSONResponse(
                status_code=500,
                content={"ok": False, "error": str(exc)},
            )

    return fastapi_app


# Instance default yang dideteksi otomatis oleh Vercel Python runtime
app = create_app()
