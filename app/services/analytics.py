"""Date-range analytics for the manager: numbers only, from stored visits, outcomes,
help requests and orders, in the store time zone (env STORE_TZ, default Asia/Kolkata).

`resolve_range` turns today, 7d, 30d, 90d, all or custom into [since, until) epochs and
the list of store days. Every day of the range is in the result, zeros included.
"""

import asyncio
import json
import logging
import os
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import help_requests, visits
from .common import ServiceError, now

log = logging.getLogger("salesassist")

PRESETS = ("today", "7d", "30d", "90d", "all", "custom")
PRESET_DAYS = {"today": 1, "7d": 7, "30d": 30, "90d": 90}
MAX_DAYS = 400
OUTCOMES = ("bought_or_reserved", "will_think", "left_without_buying", "handed_to_rep")


class SummaryError(Exception):
    """The summary could not be written (the model failed)."""


@dataclass
class DateRange:
    preset: str
    from_date: date | None  # None for "all": the first day with data
    to_date: date
    tz: ZoneInfo
    display: str = ""

    @property
    def since(self) -> float | None:
        return None if self.from_date is None else visits.midnight(self.from_date)

    @property
    def until(self) -> float:
        return visits.midnight(self.to_date + timedelta(days=1))

    def days(self, first: date | None = None) -> list[date]:
        start = self.from_date or first or self.to_date
        start = min(start, self.to_date)
        return [start + timedelta(days=i) for i in range((self.to_date - start).days + 1)]

    def as_dict(self, first: date | None = None) -> dict:
        start = self.from_date or first or self.to_date
        return {
            "preset": self.preset,
            "from": min(start, self.to_date).isoformat(),
            "to": self.to_date.isoformat(),
            "tz": str(self.tz),
            "display": self.display,
        }


def _parse_day(text: str, name: str) -> date:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        raise ServiceError("invalid", f"{name} must be a date like 2026-12-13.", [name]) from None


def resolve_range(
    preset: str = "today",
    from_: str = "",
    to: str = "",
    display: str = "",
    at: float | None = None,
) -> DateRange:
    """`at` is "now" as an epoch (for tests). Days are store days; 7d includes today."""
    preset = (preset or "today").strip().lower()
    if preset not in PRESETS:
        raise ServiceError("invalid", f"range must be one of {', '.join(PRESETS)}.", ["range"])
    tz = visits.store_tz()
    today = datetime.fromtimestamp(at if at is not None else now(), tz).date()
    display = str(display or "").strip()
    if preset == "all":
        return DateRange(preset, None, today, tz, display)
    if preset == "custom":
        if not from_:
            raise ServiceError("invalid", "A custom range needs from.", ["from"])
        start = _parse_day(from_, "from")
        end = _parse_day(to, "to") if to else today
        if end < start:
            raise ServiceError("invalid", "to must not be before from.", ["to"])
        if (end - start).days >= MAX_DAYS:
            raise ServiceError("invalid", f"A range can be at most {MAX_DAYS} days.", ["to"])
        return DateRange(preset, start, end, tz, display)
    return DateRange(preset, today - timedelta(days=PRESET_DAYS[preset] - 1), today, tz, display)


def _top(counter: Counter, key: str, size: int) -> list[dict]:
    return [{key: name, "count": count} for name, count in counter.most_common(size)]


def _orders_block(orders: list[dict]) -> dict:
    paid = [o for o in orders if o.get("status") == "paid"]
    return {
        "started": len(orders),
        "paid": len(paid),
        "value_paid_inr": sum(o.get("total_inr", 0) for o in paid),
    }


async def activity(preset: str = "today", from_: str = "", to: str = "", display: str = "") -> dict:
    """Everything the dashboard shows for the range. See docs/staff-app-api.md."""
    return await _build(resolve_range(preset, from_, to, display))


async def _build(r: DateRange) -> dict:
    tz = r.tz
    rows = await visits.stints_in_range(r.since, r.until, r.display)
    orders = [
        o
        for o in await visits.fetch_orders(r.since, r.until)
        if not r.display or o.get("display_id") == r.display
    ]
    requests = [
        q
        for q in await help_requests.list_requests(since=r.since, until=r.until, limit=1_000_000)
        if not r.display or q.get("display_id") == r.display
    ]
    outcomes = await visits.latest_outcomes(r.since)
    names = await visits.display_products()
    ordered_sessions = {o.get("session_id") for o in orders if o.get("session_id")}
    requested_sessions = {q.get("session_id") for q in requests if q.get("session_id")}

    def local(ts: float) -> datetime:
        return datetime.fromtimestamp(ts, tz)

    firsts = [local(row["stints"][0]["started_at"]).date() for row in rows]
    firsts += [local(o["created_at"]).date() for o in orders if o.get("created_at")]
    firsts += [local(q["created_at"]).date() for q in requests]
    days = {d.isoformat(): _blank_day(d) for d in r.days(min(firsts) if firsts else None)}
    hours = [0] * 24
    shoppers: set[str] = set()
    shopper_days: dict[str, set[date]] = {}
    per_display: dict[str, dict] = {}
    total_seconds = 0
    cost = 0.0
    conversations = 0
    outcome_counts = dict.fromkeys(OUTCOMES, 0)
    reasons: Counter = Counter()
    wanted: Counter = Counter()

    def display_row(display_id: str) -> dict:
        return per_display.setdefault(
            display_id,
            {
                "display": display_id,
                "product": names.get(display_id, ""),
                "visits": 0,
                "seconds": 0,
                "avg_seconds": 0,
                "reservations": 0,
                "rep_requests": 0,
                "_sessions": set(),
            },
        )

    for row in rows:
        doc, stints = row["visit"], row["stints"]
        first = local(stints[0]["started_at"])
        day = days.get(first.date().isoformat())
        if day:
            day["visits"] += 1
        hours[first.hour] += 1
        shoppers.add(doc.get("uid", ""))
        for stint in stints:
            started = local(stint["started_at"])
            shopper_days.setdefault(doc.get("uid", ""), set()).add(started.date())
            slot = days.get(started.date().isoformat())
            if slot:
                slot["conversations"] += 1
                slot["seconds"] += stint.get("seconds", 0)
            conversations += 1
            total_seconds += stint.get("seconds", 0)
            cost += stint.get("cost_inr", 0)
            entry = display_row(stint.get("display_id", ""))
            entry["seconds"] += stint.get("seconds", 0)
            entry["_sessions"].add(doc["session_id"])
        found = outcomes.get(doc["session_id"])
        final = visits.effective_outcome(
            found, doc["session_id"] in ordered_sessions, doc["session_id"] in requested_sessions
        )
        if final in outcome_counts:
            outcome_counts[final] += 1
        if found:
            reason = str(found.get("reason", "")).strip().lower()
            if reason and found.get("outcome") != "bought_or_reserved":
                reasons[reason] += 1
            want = str(found.get("wanted", "")).strip().lower()
            if want:
                wanted[want] += 1

    reservations = 0
    for order in orders:
        slot = days.get(local(order["created_at"]).date().isoformat())
        if slot:
            slot["_orders"].append(order)
        if order.get("session_id"):
            reservations += 1
            if slot:
                slot["reservations"] += 1
            if order.get("display_id"):
                display_row(order["display_id"])["reservations"] += 1
    waiting = 0
    for request in requests:
        slot = days.get(local(request["created_at"]).date().isoformat())
        if slot:
            slot["rep_requests"] += 1
        if request.get("status") == "open":
            waiting += 1
        if request.get("display_id"):
            display_row(request["display_id"])["rep_requests"] += 1

    day_list = []
    for key in sorted(days):
        slot = days[key]
        slot["orders"] = _orders_block(slot.pop("_orders"))
        day_list.append(slot)
    table = []
    for entry in per_display.values():
        entry["visits"] = len(entry.pop("_sessions"))
        entry["avg_seconds"] = round(entry["seconds"] / entry["visits"]) if entry["visits"] else 0
        table.append(entry)
    table.sort(key=lambda e: (-e["visits"], -e["seconds"], e["display"]))
    count = len(rows)
    return {
        "range": r.as_dict(min(firsts) if firsts else None),
        "totals": {
            "shoppers": len(shoppers),
            "visits": count,
            "conversations": conversations,
            "reservations": reservations,
            "rep_requests": len(requests),
            "rep_requests_waiting": waiting,
            "avg_visit_seconds": round(total_seconds / count) if count else 0,
            "total_seconds": total_seconds,
            "estimated_ai_cost_inr": round(cost, 2),
            "repeat_shoppers": sum(1 for d in shopper_days.values() if len(d) > 1),
            "orders": _orders_block(orders),
        },
        "days": day_list,
        "hours": hours,
        "displays": table,
        "outcomes": outcome_counts,
        "reasons": _top(reasons, "reason", 15),
        "wanted": _top(wanted, "wanted", 10),
    }


def _blank_day(day: date) -> dict:
    return {
        "date": day.isoformat(),
        "visits": 0,
        "conversations": 0,
        "reservations": 0,
        "rep_requests": 0,
        "seconds": 0,
        "_orders": [],
    }


async def visit_list(
    preset: str = "today",
    from_: str = "",
    to: str = "",
    display: str = "",
    outcome: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """The visits of a date range (see visits.list_visits)."""
    r = resolve_range(preset, from_, to, display)
    return await visits.list_visits(r.since, r.until, r.display, outcome, limit, offset)


# ---- the written summary -----------------------------------------------------------------


def tidy_summary(text: str) -> str:
    """Plain bullet lines: no markdown stars and no 'Here is the summary' lead-in."""
    lines = []
    for raw in (text or "").replace("**", "").replace("`", "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line[:2] in ("* ", "- ", "• "):
            line = "• " + line[2:].strip()
        elif not lines and line.endswith(":"):
            continue
        lines.append(line)
    return "\n".join(lines)


def _summarise(data: dict) -> str:
    from app.services import model_fallback

    prompt = (
        "You are helping a store manager. In at most four short bullet points, say "
        "what shoppers wanted, why some did not buy, and one thing to do next. Use "
        "only this data, do not invent numbers, and say if there is too little data."
        "\n\n" + json.dumps(data, default=str)
    )
    return model_fallback.generate_text(prompt, os.getenv("SUMMARY_MODEL", "gemini-3.8-flash"))


async def summary_text(preset: str = "today", from_: str = "", to: str = "", display: str = "") -> str:
    """A short Gemini summary of the range, from the same numbers. Raises SummaryError."""
    r = resolve_range(preset, from_, to, display)
    data = await _build(r)
    totals = data["totals"]
    if not totals["visits"] and not totals["conversations"]:
        return "No conversations in this period."
    sample = (await visits.list_visits(r.since, r.until, r.display, limit=30))["visits"]
    payload = {
        "range": data["range"],
        "totals": totals,
        "outcomes": data["outcomes"],
        "reasons": data["reasons"],
        "wanted": data["wanted"],
        "busiest_displays": data["displays"][:5],
        "sample_visits": [
            {
                "display": v["displays"][0]["display"] if v["displays"] else "",
                "seconds": v["seconds"],
                "outcome": v["outcome"],
                "wanted": v["wanted"],
                "reason": v["reason"],
                "rep_requested": v["rep_requested"],
                "reserved": v["reserved"],
            }
            for v in sample
        ],
    }
    try:
        return tidy_summary(await asyncio.to_thread(_summarise, payload))
    except Exception as error:
        log.exception("Summary failed")
        raise SummaryError("Could not write the summary right now") from error
