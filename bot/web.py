"""Hosted entrypoint (Render): the same bot, driven by HTTP instead of polling.

- Telegram POSTs each update to /telegram (webhook), which also wakes the host if it was asleep.
- An external scheduler (cron-job.org) calls /cron/daily at 08:00 SGT and /cron/weekly on Mondays,
  and pings / every 10 minutes so in-progress conversations (kept in memory) survive between replies.

Run locally with:  uvicorn bot.web:app --port 8000   (needs PUBLIC_URL reachable by Telegram)
"""

import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from telegram import Update
from telegram.ext import CallbackContext

from bot.config import CRON_SECRET, PUBLIC_URL, TELEGRAM_ALLOWED_USER_ID, WEBHOOK_SECRET
from bot.insights_handlers import run_weekly_insights
from bot.main import build_app, run_daily_check

logger = logging.getLogger(__name__)

ptb = build_app(schedule_jobs=False)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not (PUBLIC_URL and WEBHOOK_SECRET and CRON_SECRET):
        raise RuntimeError("Set PUBLIC_URL (or RENDER_EXTERNAL_URL), WEBHOOK_SECRET and CRON_SECRET")
    await ptb.initialize()
    await ptb.bot.set_webhook(
        url=f"{PUBLIC_URL.rstrip('/')}/telegram",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=["message", "callback_query"],
    )
    await ptb.start()  # runs the update queue and short-lived jobs (e.g. the photo-album debounce)
    logger.info("Webhook set to %s/telegram", PUBLIC_URL.rstrip("/"))
    yield
    await ptb.stop()
    await ptb.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
@app.head("/")
def health() -> dict:
    """Health check, and the target of the keep-awake ping."""
    return {"ok": True}


@app.post("/telegram")
async def telegram_update(request: Request, x_telegram_bot_api_secret_token: str = Header(default="")) -> dict:
    if not secrets.compare_digest(x_telegram_bot_api_secret_token, WEBHOOK_SECRET or ""):
        raise HTTPException(status_code=403)
    # Queue it and answer at once, so a slow reply (e.g. reading a statement) never makes Telegram retry.
    await ptb.update_queue.put(Update.de_json(await request.json(), ptb.bot))
    return {"ok": True}


def _check_cron(header_secret: str, key: str | None) -> None:
    supplied = header_secret or key or ""
    if not secrets.compare_digest(supplied, CRON_SECRET or ""):
        raise HTTPException(status_code=403)


def _owner_context() -> CallbackContext:
    """The context a scheduled job would get: bound to the owner's chat, so multi-step flows it starts
    (e.g. the month-end budget questions) remember their state for your replies."""
    uid = int(TELEGRAM_ALLOWED_USER_ID)
    return CallbackContext(ptb, chat_id=uid, user_id=uid)


@app.api_route("/cron/daily", methods=["GET", "POST"])
async def cron_daily(x_cron_secret: str = Header(default=""), key: str | None = None) -> dict:
    _check_cron(x_cron_secret, key)
    if TELEGRAM_ALLOWED_USER_ID:
        await run_daily_check(_owner_context())
    return {"ok": True}


@app.api_route("/cron/weekly", methods=["GET", "POST"])
async def cron_weekly(x_cron_secret: str = Header(default=""), key: str | None = None) -> dict:
    _check_cron(x_cron_secret, key)
    if TELEGRAM_ALLOWED_USER_ID:
        await run_weekly_insights(_owner_context())
    return {"ok": True}
