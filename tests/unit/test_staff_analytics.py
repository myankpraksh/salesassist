"""Date ranges, analytics numbers, stored visits and the summary."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.events import Event
from google.genai import types

from app.api import auth_routes, core
from app.services import analytics, help_requests, planogram, visits
from app.services.common import ServiceError, system_actor
from app.store.docstore import reset_docstore, use_memory_docstore

IST = ZoneInfo("Asia/Kolkata")
BOSS = {"email": "boss@x.test", "name": "Boss", "role": "manager", "via": "web"}
CSRF = {"X-Requested-With": "sa"}


def at(day: str, hh: int = 0, mm: int = 0, tz=IST) -> float:
    year, month, date = map(int, day.split("-"))
    return datetime(year, month, date, hh, mm, tzinfo=tz).timestamp()


NOW = at("2026-12-13", 12)


@pytest.fixture(autouse=True)
def store(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "K_SERVICE", "BOOTSTRAP_MANAGERS", "STORE_TZ"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(analytics, "now", lambda: NOW)
    found = use_memory_docstore()
    yield found
    reset_docstore()


def stint(display, started, seconds, cost=0.0, turns=1, tools=None, skus=None):
    return {
        "display_id": display, "started_at": started, "ended_at": started + seconds,
        "seconds": seconds, "user_turns": turns, "agent_turns": turns,
        "tools": tools or {}, "skus": skus or [], "cost_inr": cost,
    }


def put_visit(store, session, uid, stints):
    store.data.setdefault("visits", {})[session] = {
        "session_id": session, "uid": uid,
        "first_seen": min(s["started_at"] for s in stints),
        "last_seen": max(s["ended_at"] for s in stints),
        "total_seconds": sum(s["seconds"] for s in stints),
        "conversations": len(stints), "cost_inr": sum(s["cost_inr"] for s in stints), "stints": stints,
    }


def put_outcome(store, session, outcome, wanted="", reason="", when=NOW, display="34"):
    store.data.setdefault("events", {})[f"o{len(store.data.get('events', {}))}"] = {
        "type": "outcome", "session_id": session, "display_id": display, "outcome": outcome,
        "wanted": wanted, "reason": reason, "at": when,
    }


# ---- ranges --------------------------------------------------------------------------------


def test_range_presets():
    today = analytics.resolve_range("today", at=NOW)
    assert (today.from_date.isoformat(), today.to_date.isoformat()) == ("2026-12-13", "2026-12-13")
    assert today.since == at("2026-12-13") and today.until == at("2026-12-14")
    week = analytics.resolve_range("7d", at=NOW)
    assert [d.isoformat() for d in week.days()] == [f"2026-12-{n:02d}" for n in range(7, 14)]
    assert len(analytics.resolve_range("30d", at=NOW).days()) == 30
    assert len(analytics.resolve_range("90d", at=NOW).days()) == 90
    assert analytics.resolve_range("all", at=NOW).since is None
    custom = analytics.resolve_range("custom", "2026-12-10", "2026-12-11", "34", at=NOW)
    assert (custom.since, custom.until, custom.display) == (at("2026-12-10"), at("2026-12-12"), "34")
    assert analytics.resolve_range("custom", "2026-12-10", at=NOW).to_date.isoformat() == "2026-12-13"
    assert custom.as_dict()["tz"] == "Asia/Kolkata"


@pytest.mark.parametrize("args", [("weird",), ("custom",), ("custom", "12/10/2026"), ("custom", "2026-12-10", "2026-12-01"), ("custom", "2020-01-01", "2026-12-13")])
def test_bad_ranges_are_invalid(args):
    with pytest.raises(ServiceError) as error:
        analytics.resolve_range(*args)
    assert error.value.code == "invalid"


async def test_time_zone_edges(store):
    # 23:59 IST on the 12th is 18:29 UTC on the 12th; 00:00 IST on the 13th is 18:30 UTC on the 12th.
    put_visit(store, "late", "u1", [stint("34", at("2026-12-12", 23, 59), 30)])
    put_visit(store, "early", "u2", [stint("34", at("2026-12-13", 0, 0), 30)])
    today = await analytics.activity("today")
    assert today["totals"]["visits"] == 1 and today["hours"][0] == 1
    week = await analytics.activity("7d")
    by_day = {d["date"]: d["visits"] for d in week["days"]}
    assert by_day["2026-12-12"] == 1 and by_day["2026-12-13"] == 1


async def test_store_tz_setting_moves_the_day(store, monkeypatch):
    monkeypatch.setenv("STORE_TZ", "America/New_York")
    assert visits.day_of(at("2026-12-13", 2)).isoformat() == "2026-12-12"  # 02:00 IST is 15:30 the day before in New York
    assert (await analytics.activity("today"))["range"]["tz"] == "America/New_York"


async def test_days_are_zero_filled(store):
    put_visit(store, "s1", "u1", [stint("34", at("2026-12-10", 9), 60)])
    data = await analytics.activity("7d")
    assert [d["date"] for d in data["days"]] == [f"2026-12-{n:02d}" for n in range(7, 14)]
    assert [d["visits"] for d in data["days"]] == [0, 0, 0, 1, 0, 0, 0]
    assert all(d["orders"] == {"started": 0, "paid": 0, "value_paid_inr": 0} for d in data["days"])
    assert len(data["hours"]) == 24
    empty = await analytics.activity("custom", "2026-11-01", "2026-11-03")
    assert [d["date"] for d in empty["days"]] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert empty["totals"]["visits"] == 0 and empty["displays"] == [] and empty["reasons"] == []


async def test_all_starts_at_the_first_visit(store):
    put_visit(store, "old", "u1", [stint("34", at("2026-12-01", 9), 60)])
    data = await analytics.activity("all")
    assert data["range"]["from"] == "2026-12-01" and len(data["days"]) == 13
    assert (await analytics.activity("all"))["totals"]["visits"] == 1


# ---- numbers -----------------------------------------------------------------------------


async def seed_day(store):
    await planogram.ensure_seeded()
    put_visit(store, "s1", "u1", [stint("34", at("2026-12-13", 10, 15), 120, 1.5, 3, {"check_stock": 1}, ["CB-ASTER14-8"])])
    put_visit(store, "s2", "u1", [stint("28", at("2026-12-12", 14, 0), 60, 0.5)])
    put_visit(store, "s3", "u2", [stint("34", at("2026-12-13", 10, 40), 100, 1.0), stint("28", at("2026-12-13", 11, 0), 90, 0.2)])
    put_visit(store, "old", "u3", [stint("34", at("2026-11-01", 10), 50, 9.0)])
    put_outcome(store, "s1", "will_think", "first", "", NOW - 500)
    put_outcome(store, "s1", "left_without_buying", "Gaming Laptop", "Too Costly ", NOW - 100)
    put_outcome(store, "s2", "will_think", "chromebook", "too costly", NOW - 86400)
    put_outcome(store, "s3", "bought_or_reserved", "gaming laptop", "", NOW - 50)
    await help_requests.create("34", "s1", "price", "", system_actor())
    second = await help_requests.create("34", "s3", "emi", "", system_actor())
    await help_requests.accept(second["id"], {"email": "r@x.test", "name": "R", "role": "rep", "via": "web"})
    for item in store.data["requests"].values():
        item["created_at"] = at("2026-12-13", 11)
    from app.systems import get_systems

    orders = get_systems().orders
    voice = await orders.create_checkout([{"sku": "CB-ASTER14-8", "qty": 1}], display_id="34", session_id="s3")
    counter = await orders.create_checkout([{"sku": "CB-ASTER14-8", "qty": 1}], channel="rep")
    await orders.mark_paid(counter["order_id"], "cash", {"email": "r@x.test", "name": "R", "role": "rep", "via": "web"})
    for item in store.data["sys_orders"].values():
        item["created_at"] = at("2026-12-13", 12)
    return voice, counter


async def test_activity_numbers(store):
    await seed_day(store)
    data = await analytics.activity("7d")
    totals = data["totals"]
    from app.systems import get_systems

    paid_total = (await get_systems().orders.list_orders(status="paid"))["orders"][0]["total_inr"]
    assert totals == {
        "shoppers": 2, "visits": 3, "conversations": 4, "reservations": 1, "rep_requests": 2,
        "rep_requests_waiting": 1, "avg_visit_seconds": 123, "total_seconds": 370,
        "estimated_ai_cost_inr": 3.2, "repeat_shoppers": 1,
        "orders": {"started": 2, "paid": 1, "value_paid_inr": paid_total},
    }
    assert data["range"] == {"preset": "7d", "from": "2026-12-07", "to": "2026-12-13", "tz": "Asia/Kolkata", "display": ""}
    assert data["outcomes"] == {"bought_or_reserved": 1, "will_think": 1, "left_without_buying": 1, "handed_to_rep": 0}
    assert data["reasons"] == [{"reason": "too costly", "count": 2}]
    assert {w["wanted"]: w["count"] for w in data["wanted"]} == {"gaming laptop": 2, "chromebook": 1}
    assert data["hours"][10] == 2 and data["hours"][14] == 1 and sum(data["hours"]) == 3
    shown = {d["date"]: d for d in data["days"]}
    assert shown["2026-12-12"]["visits"] == 1 and shown["2026-12-12"]["seconds"] == 60
    assert shown["2026-12-13"] == {
        "date": "2026-12-13", "visits": 2, "conversations": 3, "reservations": 1, "rep_requests": 2, "seconds": 310,
        "orders": {"started": 2, "paid": 1, "value_paid_inr": paid_total},
    }
    first, second = data["displays"]
    assert first == {"display": "34", "product": "Aster Chromebook 14 (8 GB, 128 GB)", "visits": 2, "seconds": 220,
                     "avg_seconds": 110, "reservations": 1, "rep_requests": 2}
    assert (second["display"], second["visits"], second["seconds"], second["avg_seconds"]) == ("28", 2, 150, 75)
    assert second["product"]


async def test_activity_for_one_display_and_range(store):
    await seed_day(store)
    only = await analytics.activity("7d", display="28")
    assert only["totals"]["visits"] == 2 and only["totals"]["total_seconds"] == 150
    assert only["totals"]["reservations"] == 0 and only["totals"]["rep_requests"] == 0
    today = await analytics.activity("today")
    assert today["totals"]["visits"] == 2 and today["totals"]["repeat_shoppers"] == 0
    everything = await analytics.activity("all")
    assert everything["totals"]["visits"] == 4 and everything["totals"]["estimated_ai_cost_inr"] == 12.2


async def test_nothing_is_capped_at_200(store):
    for i in range(250):
        put_visit(store, f"s{i}", f"u{i}", [stint("34", at("2026-12-13", 9) + i, 10)])
    assert (await analytics.activity("today"))["totals"]["visits"] == 250
    assert (await analytics.visit_list("today", limit=1000))["total"] == 250
    assert len((await analytics.visit_list("today", limit=1000))["visits"]) == 250


async def test_visit_list(store):
    await seed_day(store)
    listing = await analytics.visit_list("7d")
    assert listing["total"] == 3
    assert [v["session_id"] for v in listing["visits"]] == ["s3", "s1", "s2"]  # newest first
    s1 = listing["visits"][1]
    assert (s1["shopper"], s1["seconds"], s1["conversations"], s1["user_turns"]) == ("u1", 120, 1, 3)
    assert s1["tools"] == {"check_stock": 1} and s1["products_viewed"] == ["CB-ASTER14-8"]
    assert (s1["outcome"], s1["wanted"], s1["reason"]) == ("left_without_buying", "Gaming Laptop", "Too Costly ")
    assert (s1["rep_requested"], s1["reserved"], s1["cost_inr"]) == (True, False, 1.5)
    assert s1["displays"][0]["display"] == "34" and s1["displays"][0]["product"].startswith("Aster")
    s3 = listing["visits"][0]
    assert s3["reserved"] is True and len(s3["displays"]) == 2 and s3["outcome"] == "bought_or_reserved"
    assert listing["visits"][2]["outcome"] == "will_think"
    assert (await analytics.visit_list("7d", outcome="will_think"))["total"] == 1
    assert (await analytics.visit_list("7d", outcome="none"))["total"] == 0
    assert [v["session_id"] for v in (await analytics.visit_list("7d", limit=1, offset=1))["visits"]] == ["s1"]
    assert (await analytics.visit_list("7d", display="28"))["total"] == 2


async def test_purge_visits(store):
    put_visit(store, "old", "u1", [stint("34", at("2026-11-01", 9), 10)])
    put_visit(store, "new", "u2", [stint("34", at("2026-12-13", 9), 10)])
    rep = {"email": "r@x.test", "role": "rep", "via": "web"}
    with pytest.raises(ServiceError):
        await visits.purge_visits(None, rep)
    with pytest.raises(ServiceError):
        await visits.purge_visits("nonsense", BOSS)
    assert await visits.purge_visits("2026-12-01", BOSS) == {"deleted": 1}
    assert list(store.data["visits"]) == ["new"]
    assert await visits.purge_visits(None, BOSS) == {"deleted": 1}
    assert store.data["visits"] == {}
    assert [a["entity"] for a in store.data["audit"].values()] == ["data", "data"]


# ---- the tracker and stint merging ------------------------------------------------------------


def call_event(name, args):
    part = types.Part.from_function_call(name=name, args=args)
    return Event(author="salesassist", content=types.Content(role="model", parts=[part]))


def answer_event(name, response):
    part = types.Part.from_function_response(name=name, response=response)
    return Event(author="salesassist", content=types.Content(role="user", parts=[part]))


async def test_tracker_counts_turns_tools_and_skus():
    tracker = visits.VisitTracker("s1", "u1", "34", started=100.0)
    for event in (
        Event(author="user", partial=True, input_transcription=types.Transcription(text="hel")),
        Event(author="user", input_transcription=types.Transcription(text="hello")),
        Event(author="user", input_transcription=types.Transcription(text="more")),
        Event(author="salesassist", output_transcription=types.Transcription(text="Namaste")),
        call_event("check_stock", {"sku": "CB-ASTER14-8"}),
        call_event("check_stock", {"sku": "TV-NIMBUS-55"}),
        call_event("start_checkout", {"items": [{"sku": "LT-VOLT-G15", "qty": 1}]}),
        answer_event("search_products", {"status": "ok", "products": [{"sku": "CB-ASTER14-8"}, {"sku": "RF-1"}]}),
        Event(author="salesassist", turn_complete=True),
    ):
        tracker.observe(event)
    tracker.observe(object())  # junk never raises
    found = tracker.stint(cost_inr=1.234, ended=160.0)
    assert (found["user_turns"], found["agent_turns"], found["seconds"], found["cost_inr"]) == (2, 1, 60, 1.23)
    assert found["tools"] == {"check_stock": 2, "start_checkout": 1}
    assert found["skus"] == ["CB-ASTER14-8", "TV-NIMBUS-55", "LT-VOLT-G15", "RF-1"]


async def test_stints_merge_into_one_visit(store):
    first = visits.VisitTracker("s1", "u1", "34", started=1000.0)
    first.observe(call_event("check_stock", {"sku": "A-1"}))
    second = visits.VisitTracker("s1", "u1", "28", started=2000.0)
    assert await first.save(1.0) and await second.save(0.5)
    visit = store.data["visits"]["s1"]
    assert (visit["session_id"], visit["uid"], visit["conversations"]) == ("s1", "u1", 2)
    assert visit["first_seen"] == 1000.0 and visit["last_seen"] > 2000.0
    assert visit["cost_inr"] == 1.5 and visit["total_seconds"] == sum(s["seconds"] for s in visit["stints"])
    assert [s["display_id"] for s in visit["stints"]] == ["34", "28"]
    assert visit["stints"][0]["tools"] == {"check_stock": 1}


async def test_only_fifty_stints_are_kept(store):
    for i in range(53):
        assert await visits.VisitTracker("s1", "u1", "34", started=float(i)).save()
    visit = store.data["visits"]["s1"]
    assert visit["conversations"] == 53 and len(visit["stints"]) == 50
    assert visit["stints"][0]["started_at"] == 3.0


async def test_a_failing_save_returns_false(store, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("firestore is down")

    monkeypatch.setattr(type(store), "modify", broken)
    assert await visits.VisitTracker("s1", "u1", "34").save() is False


# ---- the summary -----------------------------------------------------------------------------


async def test_summary_uses_the_numbers(store, monkeypatch):
    await seed_day(store)
    seen = {}

    def fake(data):
        seen.update(data)
        return "- people wanted gaming laptops"

    monkeypatch.setattr(analytics, "_summarise", fake)
    assert await analytics.summary_text("7d") == "\u2022 people wanted gaming laptops"
    assert seen["totals"]["visits"] == 3 and seen["reasons"] == [{"reason": "too costly", "count": 2}]
    assert {w["wanted"] for w in seen["wanted"]} == {"gaming laptop", "chromebook"}
    assert len(seen["sample_visits"]) == 3 and "session_id" not in str(seen["sample_visits"])


async def test_summary_without_data_does_not_call_the_model(store, monkeypatch):
    monkeypatch.setattr(analytics, "_summarise", lambda data: pytest.fail("called"))
    assert "No conversations" in await analytics.summary_text("today")


async def test_summary_failure_is_a_502(store, monkeypatch):
    put_visit(store, "s1", "u1", [stint("34", at("2026-12-13", 9), 10)])

    def broken(data):
        raise RuntimeError("quota")

    monkeypatch.setattr(analytics, "_summarise", broken)
    with pytest.raises(analytics.SummaryError):
        await analytics.summary_text("today")
    app = FastAPI()
    app.include_router(core.router)
    app.include_router(auth_routes.router)
    monkeypatch.setenv("STAFF_DEV_EMAIL", "boss@x.test")
    monkeypatch.setenv("BOOTSTRAP_MANAGERS", "boss@x.test")
    client = TestClient(app)
    assert client.post("/staff/api/summary", json={"range": "today"}, headers=CSRF).status_code == 502
    got = client.get("/staff/api/activity?range=custom&from=2026-12-13&to=2026-12-13&display=34")
    assert got.json()["totals"]["visits"] == 1
    assert client.get("/staff/api/activity?range=custom").status_code == 422
    assert client.get("/staff/api/visits?range=today").json()["total"] == 1
