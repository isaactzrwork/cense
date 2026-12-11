"""Per-user setup: profiles, first-sign-in defaults, and handing pre-accounts data to its owner."""

import logging
import threading

from bot.config import LEGACY_OWNER_EMAIL
from services.supabase_client import get_client, scoped

logger = logging.getLogger(__name__)

DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Groceries",
    "Transport",
    "Shopping",
    "Bills & Subscriptions",
    "Entertainment",
    "Health & Wellness",
    "Travel",
    "Others",
]
DEFAULT_PAYMENT_METHOD = "Cash/PayNow"

# Tables whose rows existed before accounts (user_id is null) and belong to LEGACY_OWNER_EMAIL.
LEGACY_TABLES = [
    "categories",
    "payment_methods",
    "transactions",
    "miles_ledger",
    "budget_periods",
    "budget_category_amounts",
    "recurring_charges",
    "net_worth",
    "farm_state",
]

_lock = threading.Lock()
_ready: set[str] = set()


def ensure_account(user_id: str, email: str | None) -> None:
    """Idempotent; runs once per user per server process. The app fires several requests at once
    on launch, so the lock stops two of them seeding defaults twice."""
    if user_id in _ready:
        return
    with _lock:
        if user_id in _ready:
            return
        if LEGACY_OWNER_EMAIL and email and email.lower() == LEGACY_OWNER_EMAIL.lower():
            _claim_legacy_rows(user_id)
        if not scoped("categories").select("id").limit(1).execute().data:
            scoped("categories").insert([{"name": n} for n in DEFAULT_CATEGORIES]).execute()
        if not scoped("payment_methods").select("id").limit(1).execute().data:
            scoped("payment_methods").insert({"label": DEFAULT_PAYMENT_METHOD}).execute()
        if not scoped("net_worth").select("id").limit(1).execute().data:
            scoped("net_worth").insert({}).execute()
        if not scoped("farm_state").select("id").limit(1).execute().data:
            scoped("farm_state").insert({}).execute()
        _ready.add(user_id)


def _claim_legacy_rows(user_id: str) -> None:
    client = get_client()
    for table in LEGACY_TABLES:
        claimed = client.table(table).update({"user_id": user_id}).is_("user_id", "null").execute().data
        if claimed:
            logger.info("Assigned %d pre-accounts %s rows to %s", len(claimed), table, user_id)


def get_profile(user_id: str) -> dict | None:
    res = get_client().table("profiles").select("id, username").eq("id", user_id).execute()
    return res.data[0] if res.data else None


def username_taken(username: str, user_id: str) -> bool:
    res = get_client().table("profiles").select("id").ilike("username", username).execute()
    return any(r["id"] != user_id for r in res.data)


def set_username(user_id: str, username: str) -> dict:
    return get_client().table("profiles").upsert({"id": user_id, "username": username}).execute().data[0]
