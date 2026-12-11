"""HTTP API for the Cense mobile app. Reuses the same services (and Supabase data) as the Telegram bot.

Every route except /health needs a Supabase Auth access token (Authorization: Bearer ...). The verified
user id is put in context, and all data access goes through services.supabase_client.scoped(), which
limits reads and writes to that user's rows.
"""

import logging
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from services import accounts
from services.llm_client import (
    answer_query,
    classify_photo,
    extract_receipt,
    extract_voice_transaction,
    transcribe_voice,
)
from services.budgets import month_start, save_budget_period, validate_category_sum
from services import farm_rewards
from services.safe_to_spend import compute_safe_to_spend
from services.supabase_client import (
    current_user,
    get_categories,
    get_client,
    get_payment_methods,
    insert_transaction,
    scoped,
    set_current_user,
)

logger = logging.getLogger(__name__)

TRANSACTION_COLUMNS = (
    "id, merchant, amount, currency, transaction_date, source_type, raw_input, created_at, "
    "category_id, payment_method_id, categories(name), payment_methods(label)"
)


async def require_user(authorization: str = Header(default="")) -> str:
    """Verify the Supabase access token and act as that user for the rest of the request.
    Async on purpose: the context var set here must live in the request task's own context."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Please sign in")
    try:
        res = await run_in_threadpool(get_client().auth.get_user, authorization.removeprefix("Bearer "))
    except Exception:
        raise HTTPException(status_code=401, detail="Your session expired — please sign in again")
    if not res or not res.user:
        raise HTTPException(status_code=401, detail="Please sign in")
    set_current_user(res.user.id)
    await run_in_threadpool(accounts.ensure_account, res.user.id, res.user.email)
    return res.user.id


app = FastAPI(title="Cense API")
router = APIRouter(dependencies=[Depends(require_user)])


def _flatten(row: dict) -> dict:
    """Turn Supabase's nested join shape into flat fields the app can render directly."""
    row = dict(row)
    row["category"] = (row.pop("categories", None) or {}).get("name")
    row["payment_method"] = (row.pop("payment_methods", None) or {}).get("label")
    return row


def _get_transaction(transaction_id: int) -> dict:
    res = scoped("transactions").select(TRANSACTION_COLUMNS).eq("id", transaction_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return _flatten(res.data[0])


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@router.get("/payment-methods")
def list_payment_methods() -> list[dict]:
    return get_payment_methods()


@router.get("/categories")
def list_categories() -> list[dict]:
    return get_categories()


@router.get("/transactions")
def list_transactions(limit: int = 50) -> list[dict]:
    res = (
        scoped("transactions")
        .select(TRANSACTION_COLUMNS)
        .order("transaction_date", desc=True)
        .order("id", desc=True)
        .limit(min(limit, 200))
        .execute()
    )
    return [_flatten(r) for r in res.data]


@router.post("/transactions/voice")
async def create_voice_transaction(
    audio: UploadFile = File(...),
    default_payment_method_id: int | None = Form(default=None),
) -> dict:
    """The one-tap flow: audio in, saved transaction out. The app offers a 5-second undo afterwards."""
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty recording")

    try:
        transcript = transcribe_voice(audio_bytes, filename=audio.filename or "voice.m4a")
    except Exception:
        logger.exception("Transcription failed")
        raise HTTPException(status_code=502, detail="Couldn't transcribe that recording")

    if not transcript.strip():
        raise HTTPException(status_code=422, detail="Didn't catch anything — try again")

    return _save_described_expense(transcript, default_payment_method_id, source_type="voice")


def _save_described_expense(text: str, default_payment_method_id: int | None, *, source_type: str) -> dict:
    """Shared by the voice and text flows: extract fields (incl. any card the user named) and save."""
    methods = get_payment_methods()
    by_label = {m["label"]: m["id"] for m in methods}
    try:
        data = extract_voice_transaction(text, date.today(), list(by_label))
    except Exception:
        logger.exception("Extraction failed")
        raise HTTPException(status_code=502, detail="Couldn't understand that expense")

    payment_method_id = by_label.get(data["payment_method"])
    card_was_named = payment_method_id is not None
    if payment_method_id is None:
        payment_method_id = _resolve_default(default_payment_method_id, methods)

    saved = insert_transaction(
        merchant=data["merchant"],
        amount=data["amount"],
        currency=data["currency"],
        transaction_date=data["date"],
        category_name=data["category"],
        payment_method_id=payment_method_id,
        source_type=source_type,
        raw_input=text,
    )
    return {"transaction": _get_transaction(saved["id"]), "transcript": text, "card_was_named": card_was_named}


def _resolve_default(default_payment_method_id: int | None, methods: list[dict]) -> int:
    ids = {m["id"] for m in methods}
    return default_payment_method_id if default_payment_method_id in ids else methods[0]["id"]


class TextExpense(BaseModel):
    text: str
    default_payment_method_id: int | None = None


@router.post("/transactions/text")
def create_text_transaction(body: TextExpense) -> dict:
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Type what you spent first")
    return _save_described_expense(body.text.strip(), body.default_payment_method_id, source_type="text")


@router.post("/transactions/photo")
async def create_photo_transaction(
    photo: UploadFile = File(...),
    default_payment_method_id: int | None = Form(default=None),
) -> dict:
    """Receipt photo in, saved transaction out. Statements still go through the Telegram bot."""
    image_bytes = await photo.read()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Empty photo")

    try:
        document_type, _bank = classify_photo(image_bytes)
        if document_type == "statement":
            raise HTTPException(status_code=422, detail="That looks like a card statement — send statements to the Telegram bot for now")
        if document_type != "receipt":
            raise HTTPException(status_code=422, detail="Couldn't find a receipt in that photo")
        data = extract_receipt(image_bytes)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Receipt extraction failed")
        raise HTTPException(status_code=502, detail="Couldn't read that receipt")

    methods = get_payment_methods()
    saved = insert_transaction(
        merchant=data["merchant"],
        amount=data["amount"],
        currency=data["currency"],
        transaction_date=data["date"],
        category_name=data["category"],
        payment_method_id=_resolve_default(default_payment_method_id, methods),
        source_type="photo",
        raw_input=None,
    )
    return {"transaction": _get_transaction(saved["id"]), "transcript": None, "card_was_named": False}


@router.delete("/transactions/{transaction_id}")
def delete_transaction(transaction_id: int) -> dict:
    """Backs the app's undo button."""
    _get_transaction(transaction_id)
    scoped("transactions").delete().eq("id", transaction_id).execute()
    return {"deleted": transaction_id}


class TransactionUpdate(BaseModel):
    merchant: str | None = None
    amount: float | None = None
    transaction_date: date | None = None
    category: str | None = None
    payment_method_id: int | None = None


@router.patch("/transactions/{transaction_id}")
def update_transaction(transaction_id: int, body: TransactionUpdate) -> dict:
    _get_transaction(transaction_id)
    changes = body.model_dump(exclude_none=True)
    if "transaction_date" in changes:
        changes["transaction_date"] = changes["transaction_date"].isoformat()
    if "category" in changes:
        cats = {c["name"]: c["id"] for c in get_categories()}
        if changes["category"] not in cats:
            raise HTTPException(status_code=400, detail=f"Unknown category: {changes['category']}")
        changes["category_id"] = cats[changes.pop("category")]
    if changes:
        scoped("transactions").update(changes).eq("id", transaction_id).execute()
    return _get_transaction(transaction_id)


class CategoryIn(BaseModel):
    name: str


@router.post("/categories")
def create_category(body: CategoryIn) -> dict:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Category name can't be empty")
    if any(c["name"].lower() == name.lower() for c in get_categories()):
        raise HTTPException(status_code=409, detail="That category already exists")
    return scoped("categories").insert({"name": name}).execute().data[0]


@router.delete("/categories/{category_id}")
def delete_category(category_id: int) -> dict:
    used = scoped("transactions").select("id", count="exact").eq("category_id", category_id).limit(1).execute()
    if used.count:
        raise HTTPException(status_code=409, detail=f"{used.count} transaction(s) use this category — change them first")
    scoped("budget_category_amounts").delete().eq("category_id", category_id).execute()
    scoped("recurring_charges").update({"category_id": None}).eq("category_id", category_id).execute()
    scoped("categories").delete().eq("id", category_id).execute()
    return {"deleted": category_id}


class BudgetIn(BaseModel):
    mode: str  # 'overall' | 'per_category' | 'none'
    overall_amount: float | None = None
    category_amounts: dict[int, float] = {}


@router.get("/budget")
def get_budget() -> dict:
    """This month's budget in the shape the app edits: {mode, overall_amount, category_amounts: {category_id: amount}}."""
    from services.budgets import get_budget_period

    period = get_budget_period(month_start(date.today()))
    if not period:
        return {"mode": "none", "overall_amount": None, "category_amounts": {}}
    return {
        "mode": period["mode"],
        "overall_amount": period.get("overall_amount"),
        "category_amounts": {row["category_id"]: row["amount"] for row in period.get("budget_category_amounts", [])},
    }


@router.put("/budget")
def set_budget(body: BudgetIn) -> dict:
    if body.mode not in ("overall", "per_category", "none"):
        raise HTTPException(status_code=400, detail="mode must be overall, per_category or none")
    amounts = {k: v for k, v in body.category_amounts.items() if v > 0} if body.mode == "per_category" else None
    cap = body.overall_amount if body.mode != "none" else None
    if body.mode == "overall" and not cap:
        raise HTTPException(status_code=400, detail="Enter an overall monthly amount")
    if body.mode == "per_category" and not amounts:
        raise HTTPException(status_code=400, detail="Enter an amount for at least one category")
    if amounts and not validate_category_sum(cap, amounts):
        raise HTTPException(status_code=400, detail="Category budgets add up to more than the overall cap")
    save_budget_period(
        effective_month=month_start(date.today()), mode=body.mode, overall_amount=cap, category_amounts=amounts, status="confirmed"
    )
    return get_budget()


NET_WORTH_FIELDS = ("emergency_fund", "invested", "savings", "cash")


class NetWorthIn(BaseModel):
    emergency_fund: float | None = None
    invested: float | None = None
    savings: float | None = None
    cash: float | None = None


def _net_worth_row() -> dict:
    try:
        res = scoped("net_worth").select("*").execute()
    except Exception:
        logger.exception("net_worth table unavailable")
        raise HTTPException(status_code=503, detail="Run db/migrations/2026-11-17_net_worth.sql in Supabase first")
    if not res.data:
        raise HTTPException(status_code=503, detail="net_worth row missing — run db/migrations/2026-11-17_net_worth.sql")
    row = res.data[0]
    return {k: float(row[k]) for k in NET_WORTH_FIELDS} | {"updated_at": row["updated_at"]}


@router.get("/net-worth")
def get_net_worth() -> dict:
    return _net_worth_row()


@router.put("/net-worth")
def set_net_worth(body: NetWorthIn) -> dict:
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    if any(v < 0 for v in changes.values()):
        raise HTTPException(status_code=400, detail="Amounts can't be negative")
    _net_worth_row()  # surfaces the missing-table hint before trying to write
    if changes:
        changes["updated_at"] = datetime.now(timezone.utc).isoformat()
        scoped("net_worth").update(changes).execute()
    return _net_worth_row()


def _farm_row() -> dict:
    try:
        res = scoped("farm_state").select("state").execute()
    except Exception:
        logger.exception("farm_state table unavailable")
        raise HTTPException(status_code=503, detail="Run db/migrations/2026-11-20_farm_state.sql in Supabase first")
    if not res.data:
        raise HTTPException(status_code=503, detail="farm_state row missing — run db/migrations/2026-11-20_farm_state.sql")
    return res.data[0]


@router.post("/farm/claim")
def claim_farm_rewards() -> dict:
    """Called when the farm opens: adds coins/XP earned from money habits, returns the full save."""
    _farm_row()
    return farm_rewards.claim()


class FarmStateIn(BaseModel):
    state: dict


@router.put("/farm")
def save_farm(body: FarmStateIn) -> dict:
    _farm_row()
    scoped("farm_state").update(
        {"state": body.state, "updated_at": datetime.now(timezone.utc).isoformat()}
    ).execute()
    return {"ok": True}


@router.get("/safe-to-spend")
def safe_to_spend() -> dict:
    return compute_safe_to_spend(date.today())


class Question(BaseModel):
    question: str


@router.post("/ask")
def ask(body: Question) -> dict:
    return {"answer": answer_query(body.question, date.today())}


class ProfileIn(BaseModel):
    username: str


@router.get("/me")
def get_me() -> dict:
    profile = accounts.get_profile(current_user())
    return {"id": current_user(), "username": profile["username"] if profile else None}


@router.put("/me")
def set_me(body: ProfileIn) -> dict:
    username = body.username.strip()
    if not (3 <= len(username) <= 20) or not username.replace("_", "").replace(".", "").isalnum():
        raise HTTPException(status_code=400, detail="Usernames are 3–20 letters, numbers, dots or underscores")
    if accounts.username_taken(username, current_user()):
        raise HTTPException(status_code=409, detail="That username is taken")
    accounts.set_username(current_user(), username)
    return get_me()


class PaymentMethodIn(BaseModel):
    label: str


@router.post("/payment-methods")
def create_payment_method(body: PaymentMethodIn) -> dict:
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="Card name can't be empty")
    if any(m["label"].lower() == label.lower() for m in get_payment_methods()):
        raise HTTPException(status_code=409, detail="You already have that card")
    return scoped("payment_methods").insert({"label": label}).execute().data[0]


@router.delete("/payment-methods/{payment_method_id}")
def delete_payment_method(payment_method_id: int) -> dict:
    used = scoped("transactions").select("id", count="exact").eq("payment_method_id", payment_method_id).limit(1).execute()
    if used.count:
        raise HTTPException(status_code=409, detail=f"{used.count} transaction(s) use this card — change them first")
    if len(get_payment_methods()) <= 1:
        raise HTTPException(status_code=409, detail="Keep at least one way to pay")
    scoped("miles_ledger").delete().eq("payment_method_id", payment_method_id).execute()
    scoped("payment_methods").delete().eq("id", payment_method_id).execute()
    return {"deleted": payment_method_id}


app.include_router(router)
