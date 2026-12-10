import asyncio
import time
from types import SimpleNamespace

import pytest

from app.store import pricing, routing, staff_tools, tools
from app.store.repo import FirestoreRepo, MemoryRepo, apply_hold, load_seed

SEED = load_seed()
DISPLAYS = {d["id"]: d for d in SEED["displays"]}


@pytest.fixture(autouse=True)
def repo(monkeypatch):
    fresh = MemoryRepo()
    monkeypatch.setattr(tools, "get_repo", lambda: fresh)
    return fresh


def context(display_id="34", session_id="s1"):
    return SimpleNamespace(
        state={"display_id": display_id}, session=SimpleNamespace(id=session_id)
    )


def test_hdfc_price_matches_the_deck():
    result = pricing.price_with_offers(36990, "laptop", SEED["offers"], SEED["emi"])
    hdfc = next(c for c in result["cards"] if c["bank"] == "HDFC")
    assert hdfc["effective_price_inr"] == 34990
    assert {"months": 6, "monthly_inr": 5832} in hdfc["no_cost_emi"]


def test_percent_offer_is_capped_and_needs_minimum_spend():
    sbi = next(o for o in SEED["offers"] if o["id"] == "sbi-tv")
    assert pricing.offer_discount(42990, "tv", sbi) == 3000
    assert pricing.offer_discount(28990, "tv", sbi) == 0
    assert pricing.offer_discount(42990, "laptop", sbi) == 0


def test_two_bays_right_from_34_to_28():
    route = routing.directions(SEED["map"], DISPLAYS, "34", "28")
    assert route["steps"] == [{"turn": "right", "bays": 2}]
    assert route["arrival_side"] == "left"


def test_route_goes_round_the_wall():
    route = routing.directions(SEED["map"], DISPLAYS, "34", "12")
    assert [s["turn"] for s in route["steps"]] == ["right", "right", "right"]
    assert [s["bays"] for s in route["steps"]] == [3, 2, 3]
    assert route["arrival_side"] == "left"


def test_default_facing_uses_first_open_side():
    grid = routing.Grid(SEED["map"], DISPLAYS)
    assert grid.facing_of({"cell": [2, 1]}) == "S"


def test_hold_is_idempotent_and_respects_stock():
    inventory = {"shelf": 1, "stockroom": 0, "incoming": 0}
    now = time.time()
    inventory, first = apply_hold(inventory, "a:x", now)
    inventory, again = apply_hold(inventory, "a:x", now)
    inventory, other = apply_hold(inventory, "b:x", now)
    assert first == again
    assert other is None
    _, later = apply_hold(inventory, "b:x", now + 3 * 60 * 60)
    assert later is not None


async def test_reserve_needs_a_yes():
    result = await tools.reserve_product("CB-ASTER14-16", False, context())
    assert result["status"] == "needs_confirmation"


async def test_reserve_reduces_available_stock(repo):
    before = (await tools.check_stock("CB-ASTER14-16"))["available_now"]
    ctx = context()
    result = await tools.reserve_product("CB-ASTER14-16", True, ctx)
    again = await tools.reserve_product("CB-ASTER14-16", True, ctx)
    assert result["reservation_code"] == again["reservation_code"]
    assert (await tools.check_stock("CB-ASTER14-16"))["available_now"] == before - 1


async def test_out_of_stock_cannot_be_reserved():
    result = await tools.reserve_product("TV-NIMBUS-43", True, context())
    assert result["status"] == "out_of_stock"


async def test_search_by_budget_and_use():
    result = await tools.search_products(
        category="laptop", max_price_inr=40000, use_case="study"
    )
    assert result["products"][0]["sku"] == "CB-ASTER14-8"
    gaming = await tools.search_products(use_case="gaming", category="laptop")
    assert gaming["products"][0]["on_display"] == "28"


async def test_nothing_in_budget_offers_closest():
    result = await tools.search_products(use_case="gaming", max_price_inr=20000)
    assert result["status"] == "not_found"
    assert result["closest"]


async def test_call_rep_creates_a_task(repo):
    await tools.call_rep("price match", "Budget 40k, Hinglish", context())
    assert repo.tasks["task-1"]["display_id"] == "34"


async def test_manager_sees_why_a_shopper_left(repo, monkeypatch):
    monkeypatch.setattr(staff_tools, "get_repo", lambda: repo)
    ctx = context("28", "s9")
    await tools.record_outcome("will_think", "gaming laptop", "", ctx)
    await tools.record_outcome(
        "left_without_buying", "gaming laptop", "too costly", ctx
    )
    activity = await staff_tools.get_store_activity("28")
    assert activity["outcomes"] == {"left_without_buying": 1}
    assert activity["visits"][0]["reason"] == "too costly"


async def test_rep_takes_a_request_once(repo, monkeypatch):
    monkeypatch.setattr(staff_tools, "get_repo", lambda: repo)
    await tools.call_rep("price match", "Budget 40k", context())
    request = (await staff_tools.list_help_requests())["requests"][0]
    first = await staff_tools.accept_help_request(request["id"], "Ravi")
    second = await staff_tools.accept_help_request(request["id"], "Sana")
    assert first["rep"] == second["rep"] == "Ravi"
    assert not (await staff_tools.list_help_requests())["requests"]


def test_firestore_client_is_not_shared_between_event_loops(monkeypatch):
    """A client used on a second loop fails on real Firestore, not on the memory repo."""
    from google.cloud import firestore

    monkeypatch.setattr(firestore, "AsyncClient", lambda **kwargs: object())
    repo = FirestoreRepo(project="p")

    async def use():
        return repo.db, repo.db

    first, second = asyncio.run(use()), asyncio.run(use())
    assert first[0] is first[1]
    assert first[0] is not second[0]
