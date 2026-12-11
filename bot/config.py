import os

from dotenv import load_dotenv

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_TRANSCRIBE_MODEL = os.getenv("GROQ_TRANSCRIBE_MODEL") or "whisper-large-v3-turbo"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_ALLOWED_USER_ID = os.getenv("TELEGRAM_ALLOWED_USER_ID")
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
# Supabase Auth user the Telegram bot and local dashboard act as (the bot owner's account id).
BOT_SUPABASE_USER_ID = os.getenv("BOT_SUPABASE_USER_ID")
# Rows created before accounts existed are handed to this email's account on its first sign-in.
LEGACY_OWNER_EMAIL = os.getenv("LEGACY_OWNER_EMAIL")

# Hosted (webhook) mode — see bot/web.py. Render sets RENDER_EXTERNAL_URL automatically.
PUBLIC_URL = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
# Telegram echoes this in a header on every update, proving the request really came from Telegram.
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
# The external scheduler sends this to trigger the daily check / weekly insights.
CRON_SECRET = os.getenv("CRON_SECRET")

REQUIRED_VARS = {
    "GEMINI_API_KEY": GEMINI_API_KEY,
    "GROQ_API_KEY": GROQ_API_KEY,
    "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN,
    "SUPABASE_URL": SUPABASE_URL,
    "SUPABASE_SERVICE_ROLE_KEY": SUPABASE_SERVICE_ROLE_KEY,
}


def check_env() -> dict[str, bool]:
    """Report which required env vars are set, without raising.

    Not every var is needed at every build stage (e.g. SUPABASE_* isn't
    read until stage 4), so callers decide what to do with a missing one.
    """
    return {name: bool(value) for name, value in REQUIRED_VARS.items()}
