import asyncio
import time

from app.store import pricing, routing
from app.store.repo import FirestoreRepo, apply_hold, load_seed

SEED = load_seed()
DISPLAYS = {d["id"]: d for d in SEED["displays"]}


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
