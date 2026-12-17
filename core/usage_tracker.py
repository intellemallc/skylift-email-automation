"""Append-only usage history (usage.csv). Unknown credits/costs stay blank."""
from __future__ import annotations

from datetime import datetime, timezone

from core import csv_storage as store
from core.task_manager import now_iso


def record(provider: str, event: str, task_id: str = "", profile_id: str = "",
           searches: int | str = "", credits_used: str = "", remaining_credits: str = "",
           cost_usd: str = "") -> None:
    store.append_row("usage", {
        "timestamp": now_iso(), "task_id": task_id, "profile_id": profile_id,
        "provider": provider, "event": event, "searches": searches,
        "credits_used": credits_used, "remaining_credits": remaining_credits,
        "cost_usd": cost_usd,
    })


def count_today(provider: str, event: str, profile_id: str) -> int:
    """Events recorded today (UTC) for one provider/event/profile."""
    today = datetime.now(timezone.utc).date().isoformat()
    return sum(1 for r in store.read_rows("usage")
               if r["provider"] == provider and r["event"] == event
               and r["profile_id"] == profile_id and r["timestamp"].startswith(today))


def cost_today(provider: str, profile_id: str) -> float:
    """Sum of known cost_usd today (UTC) for one provider/profile."""
    today = datetime.now(timezone.utc).date().isoformat()
    total = 0.0
    for r in store.read_rows("usage"):
        if r["provider"] == provider and r["profile_id"] == profile_id and r["timestamp"].startswith(today):
            try:
                total += float(r["cost_usd"])
            except ValueError:
                pass
    return total


def summary() -> list[dict]:
    """Totals per provider + event, for the dashboard."""
    totals: dict[tuple[str, str], int] = {}
    for r in store.read_rows("usage"):
        key = (r["provider"], r["event"])
        totals[key] = totals.get(key, 0) + 1
    return [{"provider": p, "event": e, "count": n} for (p, e), n in sorted(totals.items())]
