"""Tools for reps and managers, on top of the same store data."""

import time
from collections import Counter

from .repo import get_repo


def _ago(timestamp: float) -> int:
    return max(0, round((time.time() - timestamp) / 60))


async def list_help_requests(include_accepted: bool = False) -> dict:
    """Shoppers waiting for a sales rep, newest first, with a brief for each.

    Args:
        include_accepted: Also show requests a rep has already taken.
    """
    tasks = [
        {
            "id": t["id"],
            "display": t.get("display_id"),
            "reason": t["reason"],
            "brief": t["brief"],
            "status": t["status"],
            "rep": t.get("rep", ""),
            "minutes_ago": _ago(t["created_at"]),
        }
        for t in await get_repo().list_tasks()
        if include_accepted or t["status"] == "open"
    ]
    return {"status": "ok", "retryable": False, "requests": tasks[:20]}


async def accept_help_request(task_id: str, rep_name: str) -> dict:
    """Mark that a rep is on the way to a shopper.

    Args:
        task_id: The id from list_help_requests.
        rep_name: The rep who is going.
    """
    task = await get_repo().accept_task(task_id, rep_name[:60])
    if not task:
        return {
            "status": "not_found",
            "retryable": False,
            "message": "No such request.",
        }
    return {
        "status": "ok",
        "retryable": False,
        "rep": task.get("rep"),
        "state": task["status"],
    }


async def get_store_activity(display_id: str = "", hours: int = 24) -> dict:
    """What shoppers did: conversations, reservations, rep calls and why some did not buy.

    Args:
        display_id: Only this display, for example "28". Empty means the whole store.
        hours: How far back to look.
    """
    repo = get_repo()
    since = time.time() - max(1, hours) * 3600

    def wanted(item: dict, key: str) -> bool:
        return item.get(key, 0) >= since and (
            not display_id or item.get("display_id") == display_id
        )

    events = [e for e in await repo.list_events() if wanted(e, "at")]
    conversations = [e for e in events if e["type"] == "conversation"]
    outcomes = [e for e in events if e["type"] == "outcome"]
    # A shopper can change their mind, so only the latest outcome per session counts.
    latest: dict = {}
    for item in sorted(outcomes, key=lambda e: e["at"]):
        latest[item["session_id"]] = item
    reservations = [
        r for r in await repo.list_reservations() if wanted(r, "created_at")
    ]
    requests = [t for t in await repo.list_tasks() if wanted(t, "created_at")]
    cost = sum(c.get("cost_inr", 0) for c in conversations)
    shoppers = {c["session_id"] for c in conversations}
    return {
        "status": "ok",
        "retryable": False,
        "hours": hours,
        "shoppers": len(shoppers),
        "conversations": len(conversations),
        "conversations_by_display": dict(
            Counter(c["display_id"] for c in conversations)
        ),
        "estimated_ai_cost_inr": round(cost, 2),
        "reservations": len(reservations),
        "rep_requests": len(requests),
        "rep_requests_waiting": sum(t["status"] == "open" for t in requests),
        "outcomes": dict(Counter(o["outcome"] for o in latest.values())),
        "visits": [
            {
                "display": o["display_id"],
                "outcome": o["outcome"],
                "wanted": o["wanted"],
                "reason": o["reason"],
            }
            for o in sorted(latest.values(), key=lambda e: e["at"], reverse=True)[:30]
        ],
    }
