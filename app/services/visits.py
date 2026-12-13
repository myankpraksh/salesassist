"""Shopper visits, stored by the server with no model involved.

`visits/{session_id}` holds one visit: `session_id, uid, first_seen, last_seen,
total_seconds, conversations, cost_inr` and `stints` (newest 50): one stint is one
WebSocket connection on one display `{display_id, started_at, ended_at, seconds,
user_turns, agent_turns, tools:{name:count}, skus:[...], cost_inr}`.

VisitTracker watches the live events of one connection and writes its stint when the
connection ends. Tracking or saving can never break the voice session: every error is
caught and logged, and the save has a time limit.

This module also reads visits back (by time range, never a newest-N cap) and joins them
with outcomes (`events`), help requests and orders by session id.
"""

import asyncio
import logging
import os
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.store.docstore import get_docstore

from . import audit, help_requests
from .common import Actor, ServiceError, now, require_role

log = logging.getLogger("salesassist")

COLLECTION = "visits"
MAX_STINTS = 50
MAX_SKUS = 50
MAX_TOOLS = 40
SAVE_TIMEOUT_SECONDS = 5
SKU = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$")


# ---- store time zone ---------------------------------------------------------------


def store_tz() -> ZoneInfo:
    name = os.getenv("STORE_TZ", "").strip() or "Asia/Kolkata"
    try:
        return ZoneInfo(name)
    except Exception:
        log.warning("Unknown STORE_TZ %r, using Asia/Kolkata", name)
        return ZoneInfo("Asia/Kolkata")


def day_of(timestamp: float) -> date:
    return datetime.fromtimestamp(timestamp, store_tz()).date()


def midnight(day: date) -> float:
    return datetime.combine(day, datetime.min.time(), tzinfo=store_tz()).timestamp()


# ---- the tracker -----------------------------------------------------------------------


def _collect_skus(value, found: list[str], depth: int = 0) -> None:
    if depth > 6 or len(found) >= MAX_SKUS:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "sku" and isinstance(item, str):
                if SKU.match(item) and item not in found:
                    found.append(item)
            elif key == "skus" and isinstance(item, list):
                for sku in item:
                    if isinstance(sku, str) and SKU.match(sku) and sku not in found:
                        found.append(sku)
            else:
                _collect_skus(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value[:MAX_SKUS]:
            _collect_skus(item, found, depth + 1)


class VisitTracker:
    """One per WebSocket connection. observe(event) for every live event, then await save()."""

    def __init__(self, session_id: str, uid: str, display_id: str, started: float | None = None):
        self.session_id = session_id
        self.uid = uid
        self.display_id = display_id
        self.started = started if started is not None else now()
        self.user_turns = 0
        self.agent_turns = 0
        self.tools: dict[str, int] = {}
        self.skus: list[str] = []

    def observe(self, event) -> None:
        """Never raises."""
        try:
            if event.input_transcription and event.input_transcription.text and not event.partial:
                self.user_turns += 1
            if event.output_transcription and event.output_transcription.text and not event.partial:
                self.agent_turns += 1
            for call in event.get_function_calls() or []:
                name = call.name or "unknown"
                if name in self.tools or len(self.tools) < MAX_TOOLS:
                    self.tools[name] = self.tools.get(name, 0) + 1
                _collect_skus(call.args or {}, self.skus)
            for response in event.get_function_responses() or []:
                _collect_skus(response.response or {}, self.skus)
        except Exception:
            log.warning("Visit tracking skipped an event", exc_info=True)

    def stint(self, cost_inr: float = 0.0, ended: float | None = None) -> dict:
        ended = ended if ended is not None else now()
        return {
            "display_id": self.display_id,
            "started_at": self.started,
            "ended_at": ended,
            "seconds": max(0, round(ended - self.started)),
            "user_turns": self.user_turns,
            "agent_turns": self.agent_turns,
            "tools": dict(self.tools),
            "skus": list(self.skus),
            "cost_inr": round(float(cost_inr or 0), 2),
        }

    async def save(self, cost_inr: float = 0.0) -> bool:
        """Add this connection's stint to the visit. Returns False (and logs) on any failure."""
        try:
            stint = self.stint(cost_inr)
            await asyncio.wait_for(
                get_docstore().modify(COLLECTION, self.session_id, lambda doc: merge_stint(doc, self, stint)),
                SAVE_TIMEOUT_SECONDS,
            )
            return True
        except Exception:
            log.warning("Could not save the visit", exc_info=True)
            return False


def merge_stint(doc: dict | None, tracker: "VisitTracker", stint: dict) -> tuple[dict, None]:
    visit = doc or {
        "session_id": tracker.session_id,
        "uid": tracker.uid,
        "first_seen": stint["started_at"],
        "last_seen": stint["ended_at"],
        "total_seconds": 0,
        "conversations": 0,
        "cost_inr": 0.0,
        "stints": [],
    }
    visit["first_seen"] = min(visit.get("first_seen", stint["started_at"]), stint["started_at"])
    visit["last_seen"] = max(visit.get("last_seen", 0), stint["ended_at"])
    visit["total_seconds"] = visit.get("total_seconds", 0) + stint["seconds"]
    visit["conversations"] = visit.get("conversations", 0) + 1
    visit["cost_inr"] = round(visit.get("cost_inr", 0.0) + stint["cost_inr"], 2)
    visit["stints"] = [*visit.get("stints", []), stint][-MAX_STINTS:]
    return visit, None


# ---- reading --------------------------------------------------------------------------


def _systems():
    from app.systems import get_systems

    return get_systems()


async def stints_in_range(since: float | None, until: float | None, display: str = "") -> list[dict]:
    """Visits with a stint that started in [since, until) (and on `display` when given).
    Returns [{"visit": doc, "stints": [only those stints, oldest first]}]."""
    filters = [("last_seen", ">=", since)] if since is not None else []
    found = []
    for doc in await get_docstore().list(COLLECTION, filters):
        stints = [
            s
            for s in doc.get("stints", [])
            if (since is None or s["started_at"] >= since)
            and (until is None or s["started_at"] < until)
            and (not display or s.get("display_id") == display)
        ]
        if stints:
            found.append({"visit": doc, "stints": sorted(stints, key=lambda s: s["started_at"])})
    return found


async def fetch_orders(since: float | None = None, until: float | None = None) -> list[dict]:
    """Every order created in [since, until), paged through (no cap). [] if the system is down."""
    try:
        orders = _systems().orders
        found: list[dict] = []
        while True:
            page = await orders.list_orders(
                since=since,
                until=until - 0.001 if until is not None else None,
                limit=500,
                offset=len(found),
            )
            found += page["orders"]
            if not page["orders"] or len(found) >= page["total"]:
                return found
    except Exception:
        log.warning("Could not read orders", exc_info=True)
        return []


async def latest_outcomes(since: float | None) -> dict[str, dict]:
    """The newest outcome event of each session."""
    filters = [("at", ">=", since)] if since is not None else []
    filters.append(("type", "==", "outcome"))
    latest: dict[str, dict] = {}
    for event in sorted(await get_docstore().list("events", filters), key=lambda e: e.get("at", 0)):
        if event.get("session_id"):
            latest[event["session_id"]] = event
    return latest


async def display_products() -> dict[str, str]:
    """{display id: product name}, from the planogram and the catalogue. {} when not available."""
    try:
        from app.services import planogram

        displays = await planogram.list_displays(include_retired=True)
        catalog = _systems().catalog
        names: dict[str, str] = {}
        for display in displays:
            product = await catalog.get_product(display["sku"]) if display.get("sku") else None
            names[str(display["id"])] = product["name"] if product else ""
        return names
    except Exception:
        log.info("No display names available", exc_info=True)
        return {}


def effective_outcome(found: dict | None, reserved: bool, rep_requested: bool) -> str | None:
    """How a visit ended. A checkout is a fact, so it wins; then what the agent recorded;
    otherwise a rep call means handed to a rep. None when nothing says."""
    if reserved:
        return "bought_or_reserved"
    if found and found.get("outcome"):
        return found["outcome"]
    return "handed_to_rep" if rep_requested else None


def shopper_label(uid: str) -> str:
    return (uid or "")[:14]


async def list_visits(
    since: float | None = None,
    until: float | None = None,
    display: str = "",
    outcome: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Visits with a stint in the range, newest first, joined with outcome, requests and orders.
    outcome may be a value or "none". Returns {"total": n, "visits": [...]}."""
    rows = await stints_in_range(since, until, display)
    outcomes = await latest_outcomes(since)
    requested = {r.get("session_id") for r in await help_requests.list_requests(since=since, limit=1_000_000)}
    ordered = {o.get("session_id") for o in await fetch_orders(since) if o.get("session_id")}
    names = await display_products()
    visits = []
    for row in rows:
        doc, stints = row["visit"], row["stints"]
        found = outcomes.get(doc["session_id"])
        tools: dict[str, int] = {}
        skus: list[str] = []
        for stint in stints:
            for name, count in stint.get("tools", {}).items():
                tools[name] = tools.get(name, 0) + count
            skus += [s for s in stint.get("skus", []) if s not in skus]
        visits.append(
            {
                "session_id": doc["session_id"],
                "shopper": shopper_label(doc.get("uid", "")),
                "started_at": stints[0]["started_at"],
                "last_seen_at": doc.get("last_seen", 0),
                "seconds": sum(s.get("seconds", 0) for s in stints),
                "displays": [
                    {
                        "display": s.get("display_id", ""),
                        "product": names.get(s.get("display_id", ""), ""),
                        "seconds": s.get("seconds", 0),
                        "started_at": s["started_at"],
                    }
                    for s in stints
                ],
                "conversations": len(stints),
                "user_turns": sum(s.get("user_turns", 0) for s in stints),
                "tools": tools,
                "products_viewed": skus,
                "reserved": doc["session_id"] in ordered,
                "rep_requested": doc["session_id"] in requested,
                "outcome": effective_outcome(
                    found, doc["session_id"] in ordered, doc["session_id"] in requested
                ),
                "wanted": found.get("wanted", "") if found else "",
                "reason": found.get("reason", "") if found else "",
                "cost_inr": round(sum(s.get("cost_inr", 0) for s in stints), 2),
            }
        )
    if outcome:
        visits = [v for v in visits if (v["outcome"] or "none") == outcome]
    visits.sort(key=lambda v: v["last_seen_at"], reverse=True)
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    return {"total": len(visits), "visits": visits[offset : offset + limit]}


async def purge_visits(before: str | date | None, actor: Actor) -> dict:
    """Delete stored visits last seen before the start of the day `before` (store time zone),
    or all of them when before is None. Managers only."""
    require_role(actor, "manager")
    if before in (None, ""):
        filters = []
        label = "all visits"
    else:
        try:
            day = before if isinstance(before, date) else date.fromisoformat(str(before))
        except ValueError:
            raise ServiceError("invalid", "before must be a date like 2026-12-13.", ["before"]) from None
        filters = [("last_seen", "<", midnight(day))]
        label = f"visits before {day.isoformat()}"
    deleted = await get_docstore().delete_where(COLLECTION, filters)
    await audit.record(actor, "delete", "data", "visits", f"Deleted {deleted} stored visits ({label})")
    return {"deleted": deleted}
