"""Turns real money habits into farm coins/XP. Everything here is derived from Supabase data,
so the game can't be farmed by editing numbers on the phone."""

import calendar
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from services.budgets import get_budget_period, month_start
from services.supabase_client import scoped

STARTING_COINS = 100
WELCOME_BONUS = 50

EXPENSE_COINS, EXPENSE_XP, EXPENSE_DAILY_CAP = 5, 3, 10
UNDER_BUDGET_COINS, UNDER_BUDGET_XP = 20, 10
MAX_BUDGET_DAYS_BACK = 31
GROWTH_DOLLARS_PER_COIN, GROWTH_DOLLARS_PER_XP = 20, 50
GROWTH_COIN_CAP = 300  # per source per claim, so one big first entry doesn't break the economy


def _daily_allowance(day: date) -> float | None:
    """The month's budget spread evenly over its days; None when no budget is set."""
    period = get_budget_period(month_start(day))
    if not period or period["mode"] == "none":
        return None
    if period.get("overall_amount"):
        total = float(period["overall_amount"])
    else:
        total = sum(float(r["amount"]) for r in period.get("budget_category_amounts", []))
    if total <= 0:
        return None
    return total / calendar.monthrange(day.year, day.month)[1]


def _expense_rewards(since: datetime) -> dict | None:
    rows = scoped("transactions").select("created_at").gt("created_at", since.isoformat()).execute().data
    per_day = Counter(r["created_at"][:10] for r in rows)
    count = sum(min(n, EXPENSE_DAILY_CAP) for n in per_day.values())
    if not count:
        return None
    return {"label": f"Logged {count} expense{'s' if count != 1 else ''}", "coins": count * EXPENSE_COINS, "xp": count * EXPENSE_XP}


def _under_budget_rewards(last_day: date | None, today: date) -> tuple[dict | None, date]:
    """Each fully-past day with at least one logged expense and spend within that day's allowance.
    Days with nothing logged don't count, so forgetting to log isn't rewarded."""
    yesterday = today - timedelta(days=1)
    start = max(last_day + timedelta(days=1) if last_day else yesterday, today - timedelta(days=MAX_BUDGET_DAYS_BACK))
    if start > yesterday:
        return None, last_day or yesterday

    rows = (
        scoped("transactions")
        .select("amount, transaction_date")
        .gte("transaction_date", start.isoformat())
        .lte("transaction_date", yesterday.isoformat())
        .execute()
        .data
    )
    spend: dict[str, float] = {}
    for r in rows:
        spend[r["transaction_date"]] = spend.get(r["transaction_date"], 0) + float(r["amount"])

    days = 0
    d = start
    while d <= yesterday:
        allowance = _daily_allowance(d)
        if allowance is not None and d.isoformat() in spend and spend[d.isoformat()] <= allowance:
            days += 1
        d += timedelta(days=1)

    if not days:
        return None, yesterday
    reward = {"label": f"{days} day{'s' if days != 1 else ''} under budget", "coins": days * UNDER_BUDGET_COINS, "xp": days * UNDER_BUDGET_XP}
    return reward, yesterday


def _growth_reward(label: str, current: float, high: float | None) -> tuple[dict | None, float]:
    if high is None:  # first visit: set the baseline, reward only growth from here
        return None, current
    if current <= high:
        return None, high
    gain = current - high
    coins = min(GROWTH_COIN_CAP, int(gain // GROWTH_DOLLARS_PER_COIN))
    xp = int(gain // GROWTH_DOLLARS_PER_XP)
    if not coins and not xp:
        return None, high  # keep the old high so small top-ups accumulate
    return {"label": f"{label} up ${gain:,.0f}", "coins": coins, "xp": xp}, current


def claim() -> dict:
    """Apply all rewards earned since the last claim to the saved game, and return {state, rewards}."""
    row = scoped("farm_state").select("*").execute().data[0]
    state = row["state"] or {}
    state.setdefault("coins", STARTING_COINS)
    state.setdefault("xp", 0)

    now = datetime.now(timezone.utc)
    today = date.today()
    rewards: list[dict] = []
    updates: dict = {}

    if row["last_claim_at"] is None:
        rewards.append({"label": "Welcome to your farm!", "coins": WELCOME_BONUS, "xp": 0})
    else:
        expense = _expense_rewards(datetime.fromisoformat(row["last_claim_at"]))
        if expense:
            rewards.append(expense)

    last_budget_day = date.fromisoformat(row["last_budget_day"]) if row["last_budget_day"] else None
    budget_reward, updates["last_budget_day"] = _under_budget_rewards(last_budget_day, today)
    if budget_reward:
        rewards.append(budget_reward)
    updates["last_budget_day"] = updates["last_budget_day"].isoformat()

    net = scoped("net_worth").select("emergency_fund, invested").execute().data
    if net:
        for key, label, col in (("emergency_fund", "Emergency fund", "emergency_fund_high"), ("invested", "Investments", "invested_high")):
            high = float(row[col]) if row[col] is not None else None
            reward, updates[col] = _growth_reward(label, float(net[0][key]), high)
            if reward:
                rewards.append(reward)

    state["coins"] += sum(r["coins"] for r in rewards)
    state["xp"] += sum(r["xp"] for r in rewards)
    updates |= {"state": state, "last_claim_at": now.isoformat(), "updated_at": now.isoformat()}
    scoped("farm_state").update(updates).execute()
    return {"state": state, "rewards": rewards}
