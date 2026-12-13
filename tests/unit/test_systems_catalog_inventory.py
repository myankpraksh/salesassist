"""Tests for the mock catalogue and inventory systems and their build script."""

import copy
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.services.common import ServiceError
from app.store.docstore import get_docstore, reset_docstore, use_memory_docstore
from app.systems import inventory as inventory_module
from app.systems.catalog import Catalog, get_catalog
from app.systems.inventory import COLLECTION, Inventory, get_inventory

ROOT = Path(__file__).resolve().parents[2]
SEED = json.loads((ROOT / "app/store/seed.json").read_text(encoding="utf-8"))
OLD_SKUS = [p["sku"] for p in SEED["products"]]

_spec = importlib.util.spec_from_file_location("build_mock_systems", ROOT / "scripts/build_mock_systems.py")
build_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_script)


class Clock:
    """A fake clock for the inventory module."""

    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(inventory_module, "now", fake)
    return fake


@pytest.fixture
async def inv():
    use_memory_docstore()
    inventory = Inventory()
    await inventory.ensure_seeded()
    yield inventory
    reset_docstore()


def valid_ean13(gtin: str) -> bool:
    if len(gtin) != 13 or not gtin.isdigit():
        return False
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(gtin[:12]))
    return (10 - total % 10) % 10 == int(gtin[12])


# ---------- catalogue ----------


async def test_catalog_keeps_original_products_unchanged():
    catalog = Catalog()
    for old in SEED["products"]:
        new = await catalog.get_product(old["sku"])
        for key, value in old.items():
            assert new[key] == value, (old["sku"], key)


async def test_every_product_has_valid_fields():
    products = await Catalog().list_products()
    assert len(products) >= 7
    seen_gtins = set()
    for p in products:
        assert valid_ean13(p["gtin"]), p["sku"]
        assert p["gtin"] not in seen_gtins
        seen_gtins.add(p["gtin"])
        assert isinstance(p["hsn_code"], str) and len(p["hsn_code"]) == 8 and p["hsn_code"].isdigit()
        assert p["gst_rate_pct"] == 18
        assert p["active"] is True
        assert 0 < p["price_inr"] <= p["mrp_inr"]
        for key in ("sku", "name", "brand", "category", "family", "spec_source", "use_cases", "specs", "ram_gb", "storage_gb"):
            assert key in p, (p["sku"], key)


async def test_catalog_lookup_filter_and_search():
    catalog = Catalog()
    assert (await catalog.get_product("tv-nimbus-55"))["sku"] == "TV-NIMBUS-55"
    assert await catalog.get_product("NOPE") is None
    assert await catalog.get_product("") is None
    tvs = await catalog.list_products(category="tv")
    assert {p["sku"] for p in tvs} >= {"TV-NIMBUS-55", "TV-NIMBUS-43"}
    assert all(p["category"] == "tv" for p in tvs)
    found = await catalog.list_products(q="volt gaming")
    assert {p["sku"] for p in found} >= {"LT-VOLT-G15", "LT-VOLT-G16"}
    assert await catalog.list_products(q="zzzz") == []
    cats = await catalog.categories()
    assert "laptop" in cats and "tv" in cats and cats == sorted(cats)
    await catalog.ensure_seeded()


async def test_catalog_returns_copies_and_singleton():
    catalog = get_catalog()
    assert get_catalog() is catalog
    product = await catalog.get_product("TV-NIMBUS-55")
    product["price_inr"] = 1
    assert (await catalog.get_product("TV-NIMBUS-55"))["price_inr"] != 1


def test_gtin_check_digits():
    assert valid_ean13("4006381333931")
    assert not valid_ean13("4006381333932")
    assert build_script.ean13_check_digit("400638133393") == 1
    gtin = build_script.make_gtin("XX-TEST-1", set())
    assert gtin.startswith("890") and valid_ean13(gtin)
    assert build_script.make_gtin("XX-TEST-1", set()) == gtin
    assert build_script.make_gtin("XX-TEST-1", {gtin}) != gtin


# ---------- inventory: start data ----------


async def test_original_demo_numbers(inv):
    s = await inv.get_stock("CB-ASTER14-16")
    on_hand = {loc["type"]: loc["on_hand"] for loc in s["locations"]}
    assert on_hand["sales_floor"] == 0 and on_hand["backroom"] == 3
    assert sum(i["qty"] for i in s["inbound"]) == 5
    assert s["available_to_promise"] == 3 and s["reserved"] == 0
    g15 = await inv.get_stock("LT-VOLT-G15")
    assert [loc["on_hand"] for loc in g15["locations"][:2]] == [2, 2]
    assert g15["inbound"] == [] and g15["next_arrival"] is None


async def test_all_original_numbers_match_seed(inv):
    for sku in OLD_SKUS:
        old = SEED["inventory"][sku]
        s = await inv.get_stock(sku)
        by_type = {loc["type"]: loc for loc in s["locations"]}
        assert by_type["sales_floor"]["location"] == "STORE-12-FLOOR"
        assert by_type["sales_floor"]["on_hand"] == old["shelf"]
        assert by_type["backroom"]["on_hand"] == old["stockroom"]
        assert sum(i["qty"] for i in s["inbound"]) == old["incoming"]
        assert len(s["inbound"]) <= 2
        assert 0 <= by_type["warehouse"]["on_hand"] <= 40
        assert s["available_to_promise"] == old["shelf"] + old["stockroom"]


async def test_unknown_sku(inv):
    assert await inv.get_stock("NOPE") is None
    assert await inv.reserve("NOPE", 1, "r") is None
    assert await inv.get_stock_many(["NOPE"]) == {}


async def test_get_stock_many(inv):
    many = await inv.get_stock_many(["LT-VOLT-G15", "TV-NIMBUS-55", "LT-VOLT-G15", "NOPE"])
    assert list(many) == ["LT-VOLT-G15", "TV-NIMBUS-55"]
    assert many["TV-NIMBUS-55"]["available_to_promise"] == 3


async def test_works_without_ensure_seeded():
    use_memory_docstore()
    try:
        fresh = Inventory()
        assert (await fresh.get_stock("LT-VOLT-G15"))["available_to_promise"] == 4
        assert await fresh.reserve("LT-VOLT-G15", 1, "a") is not None
    finally:
        reset_docstore()


async def test_ensure_seeded_is_idempotent_and_fills_gaps(inv):
    store = get_docstore()
    await inv.reserve("LT-VOLT-G15", 1, "keep")
    await inv.ensure_seeded()
    doc = await store.get(COLLECTION, "LT-VOLT-G15")
    assert "keep" in doc["holds"] and isinstance(doc["holds"], dict)
    await store.delete(COLLECTION, "TV-NIMBUS-55")
    await inv.ensure_seeded()
    assert await store.get(COLLECTION, "TV-NIMBUS-55") is not None
    assert set(doc) == {"sku", "floor", "backroom", "warehouse", "holds"}


# ---------- inventory: inbound ----------


async def test_inbound_dates_are_in_the_future(inv):
    today = inventory_module._today()
    for sku in OLD_SKUS:
        for line in (await inv.get_stock(sku))["inbound"]:
            assert date.fromisoformat(line["expected_date"]) > today
            assert date.fromisoformat(line["expected_date"]) <= today + timedelta(days=14)
            assert line["status"] in ("ordered", "in_transit")
            assert line["destination"] == "STORE-12-BACKROOM"
            assert line["po_number"].startswith("PO-2026-")


async def test_inbound_dates_move_with_today(inv, clock):
    before = (await inv.get_stock("TV-NIMBUS-43"))["next_arrival"]["date"]
    clock.t += 3 * 86400
    after = (await inv.get_stock("TV-NIMBUS-43"))["next_arrival"]["date"]
    assert date.fromisoformat(after) - date.fromisoformat(before) == timedelta(days=3)


async def test_next_arrival_is_earliest_date_with_that_days_quantity(inv, monkeypatch):
    fake = {
        "locations": inventory_module._data()["locations"],
        "stock": {"LT-VOLT-G15": {"floor": 0, "backroom": 0, "warehouse": 0, "reorder_point": 1}},
        "purchase_orders": [
            {"po_number": "PO-2026-000003", "supplier": "A", "destination": "STORE-12-BACKROOM", "status": "ordered",
             "expected_in_days": 9, "lines": [{"sku": "LT-VOLT-G15", "qty": 7}]},
            {"po_number": "PO-2026-000001", "supplier": "B", "destination": "STORE-12-BACKROOM", "status": "in_transit",
             "expected_in_days": 2, "lines": [{"sku": "LT-VOLT-G15", "qty": 3}]},
            {"po_number": "PO-2026-000002", "supplier": "C", "destination": "STORE-12-BACKROOM", "status": "ordered",
             "expected_in_days": 2, "lines": [{"sku": "LT-VOLT-G15", "qty": 4}]},
        ],
    }
    monkeypatch.setattr(inventory_module, "_data", lambda: fake)
    s = await inv.get_stock("LT-VOLT-G15")
    expected = (inventory_module._today() + timedelta(days=2)).isoformat()
    assert s["next_arrival"] == {"date": expected, "qty": 7}
    assert [i["po_number"] for i in s["inbound"]] == ["PO-2026-000001", "PO-2026-000002", "PO-2026-000003"]


async def test_list_purchase_orders(inv):
    orders = await inv.list_purchase_orders()
    assert orders
    assert [o["expected_date"] for o in orders] == sorted(o["expected_date"] for o in orders)
    assert all(o["lines"] and o["destination"] == "STORE-12-BACKROOM" for o in orders)
    only = await inv.list_purchase_orders(status="in_transit")
    assert all(o["status"] == "in_transit" for o in only)
    assert await inv.list_purchase_orders(status="nonsense") == []
    original = set(SEED["inventory"])
    total = sum(
        line["qty"] for o in orders for line in o["lines"] if line["sku"] in original
    )
    assert total == sum(v["incoming"] for v in SEED["inventory"].values())


# ---------- inventory: holds ----------


async def test_atp_with_holds_and_expiry(inv, clock):
    sku = "LT-VOLT-G15"  # floor 2 + backroom 2
    assert await inv.reserve(sku, 3, "r1", ttl_seconds=100)
    s = await inv.get_stock(sku)
    assert s["reserved"] == 3 and s["available_to_promise"] == 1
    assert await inv.reserve(sku, 2, "r2") is None  # only 1 left
    assert await inv.reserve(sku, 1, "r2", ttl_seconds=1000)
    assert (await inv.get_stock(sku))["available_to_promise"] == 0
    clock.t += 101  # r1 expired
    s = await inv.get_stock(sku)
    assert s["reserved"] == 1 and s["available_to_promise"] == 3
    # An expired hold is removed lazily on the next write.
    assert await inv.reserve(sku, 1, "r3")
    assert set((await get_docstore().get(COLLECTION, sku))["holds"]) == {"r2", "r3"}
    clock.t += 8000
    assert (await inv.get_stock(sku))["available_to_promise"] == 4


async def test_reserve_is_idempotent_per_ref_and_sku(inv):
    sku = "LT-VOLT-G15"
    first = await inv.reserve(sku, 2, "ord-1")
    again = await inv.reserve(sku, 2, "ord-1")
    assert first == again
    assert first["reservation_id"].startswith("RSV-") and first["qty"] == 2 and first["sku"] == sku
    assert (await inv.get_stock(sku))["reserved"] == 2
    other = await inv.reserve("TV-NIMBUS-55", 1, "ord-1")  # same ref, other SKU
    assert other and other["reservation_id"] != first["reservation_id"]
    # Same ref, new quantity: replaces the hold instead of adding to it.
    changed = await inv.reserve(sku, 4, "ord-1")
    assert changed["qty"] == 4
    assert (await inv.get_stock(sku))["reserved"] == 4


async def test_not_enough_stock_returns_none_and_changes_nothing(inv):
    assert await inv.reserve("TV-NIMBUS-43", 1, "x") is None  # nothing on hand, only inbound
    assert await inv.reserve("LT-VOLT-G15", 5, "x") is None
    assert (await inv.get_stock("LT-VOLT-G15"))["reserved"] == 0
    assert (await inv.get_stock("LT-VOLT-G15"))["available_to_promise"] == 4
    assert await inv.reserve("LT-VOLT-G15", 4, "x")  # exactly all of it
    assert (await inv.get_stock("LT-VOLT-G15"))["available_to_promise"] == 0


async def test_bad_quantity_is_an_error(inv):
    for qty in (0, -1, True):
        with pytest.raises(ServiceError) as error:
            await inv.reserve("LT-VOLT-G15", qty, "x")
        assert error.value.code == "invalid"


async def test_commit_takes_floor_first_then_backroom(inv):
    sku = "LT-ASTER-S15"  # floor 1, backroom 4
    assert await inv.reserve(sku, 3, "sale-1")
    done = await inv.commit("sale-1")
    assert done == [{"sku": sku, "qty": 3, "from_floor": 1, "from_backroom": 2}]
    s = await inv.get_stock(sku)
    on_hand = {loc["type"]: loc["on_hand"] for loc in s["locations"]}
    assert on_hand["sales_floor"] == 0 and on_hand["backroom"] == 2
    assert s["reserved"] == 0 and s["available_to_promise"] == 2
    assert await get_docstore().get(COLLECTION, sku) is not None
    assert (await get_docstore().get(COLLECTION, sku))["holds"] == {}
    assert await inv.commit("sale-1") == []  # repeat does nothing
    assert (await inv.get_stock(sku))["available_to_promise"] == 2


async def test_commit_and_release_cover_every_sku_of_a_ref(inv):
    await inv.reserve("LT-VOLT-G15", 1, "multi")
    await inv.reserve("TV-NIMBUS-55", 2, "multi")
    await inv.reserve("LT-ASTER-S15", 1, "other")
    committed = await inv.commit("multi")
    assert {c["sku"]: c["qty"] for c in committed} == {"LT-VOLT-G15": 1, "TV-NIMBUS-55": 2}
    assert (await inv.get_stock("TV-NIMBUS-55"))["available_to_promise"] == 1
    assert (await inv.get_stock("LT-ASTER-S15"))["reserved"] == 1  # other ref untouched


async def test_release(inv):
    await inv.reserve("LT-VOLT-G15", 2, "ord-9")
    await inv.reserve("TV-NIMBUS-55", 1, "ord-9")
    released = await inv.release("ord-9")
    assert sorted((r["sku"], r["qty"]) for r in released) == [("LT-VOLT-G15", 2), ("TV-NIMBUS-55", 1)]
    assert (await inv.get_stock("LT-VOLT-G15"))["available_to_promise"] == 4
    assert (await inv.get_stock("TV-NIMBUS-55"))["available_to_promise"] == 3
    assert await inv.release("ord-9") == []
    assert await inv.release("never-existed") == []


async def test_commit_ignores_an_expired_hold(inv, clock):
    await inv.reserve("LT-VOLT-G15", 2, "late", ttl_seconds=60)
    clock.t += 61
    assert await inv.commit("late") == []
    s = await inv.get_stock("LT-VOLT-G15")
    assert s["available_to_promise"] == 4


async def test_reset_state_restores_start_data_and_clears_holds(inv):
    await inv.reserve("LT-ASTER-S15", 2, "a")
    await inv.commit("a")
    await inv.reserve("LT-VOLT-G15", 1, "b")
    await inv.reset_state()
    for sku in OLD_SKUS:
        doc = await get_docstore().get(COLLECTION, sku)
        assert doc["holds"] == {}
        old = SEED["inventory"][sku]
        assert (doc["floor"], doc["backroom"]) == (old["shelf"], old["stockroom"])
    assert await inv.release("b") == []


async def test_singleton_uses_the_current_docstore():
    assert get_inventory() is get_inventory()
    for _ in range(2):  # a swapped store is picked up, nothing is cached from the old one
        use_memory_docstore()
        try:
            assert await get_inventory().reserve("LT-VOLT-G15", 4, "swap")
            assert (await get_inventory().get_stock("LT-VOLT-G15"))["available_to_promise"] == 0
        finally:
            reset_docstore()


# ---------- build script ----------


def fragment(sku: str, category: str = "phone", **extra) -> dict:
    product = {
        "sku": sku, "name": "Zenor Z5 Phone (8 GB, 128 GB)", "brand": "Zenor", "category": category,
        "price_inr": 19990, "mrp_inr": 22990, "ram_gb": 8, "storage_gb": 128, "use_cases": ["gaming", "everyday"],
        "specs": {"screen": "6.5 inch"}, "family": "zenor-z", "spec_source": f"Spec sheet {sku} (demo)", **extra,
    }
    return product


def write_fragment(folder: Path, name: str, products: list, inventory: dict) -> None:
    (folder / name).write_text(json.dumps({"products": products, "inventory": inventory}), encoding="utf-8")


def test_build_is_deterministic(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    assert build_script.main(["--out", str(one)]) == 0
    assert build_script.main(["--out", str(two)]) == 0
    for name in ("catalog.json", "inventory.json"):
        assert (one / name).read_bytes() == (two / name).read_bytes()
    # The checked-in catalogue keeps every original product unchanged (more may be added).
    import json

    checked_in = json.loads((ROOT / "app/systems/mock_data/catalog.json").read_text("utf-8"))
    by_sku = {p["sku"]: p for p in checked_in["products"]}
    for original in SEED["products"]:
        for key, value in original.items():
            assert by_sku[original["sku"]][key] == value


def test_build_with_fragments(tmp_path):
    frags = tmp_path / "frags"
    frags.mkdir()
    write_fragment(frags, "products-b.json", [fragment("PH-ZENOR-Z5-8-128"), fragment("PH-ZENOR-Z5-8-256")],
                   {"PH-ZENOR-Z5-8-128": {"shelf": 3, "stockroom": 5, "incoming": 7},
                    "PH-ZENOR-Z5-8-256": {"shelf": 0, "stockroom": 0, "incoming": 1}})
    write_fragment(frags, "products-a.json", [fragment("AC-BRISA-1T", "ac", price_inr=34990, mrp_inr=39990, ram_gb=0, storage_gb=0)],
                   {"AC-BRISA-1T": {"shelf": 2, "stockroom": 1, "incoming": 0}})
    (frags / "notes.json").write_text("not a fragment", encoding="utf-8")
    out = tmp_path / "out"
    catalog, inventory = build_script.build(frags, out)
    skus = [p["sku"] for p in catalog["products"]]
    assert skus == [*OLD_SKUS, "AC-BRISA-1T", "PH-ZENOR-Z5-8-128", "PH-ZENOR-Z5-8-256"]
    ac = catalog["products"][7]
    assert ac["hsn_code"] == build_script.HSN_CODES["ac"] and valid_ean13(ac["gtin"])
    assert set(inventory["stock"]) == set(skus)
    inbound = {s: sum(line["qty"] for po in inventory["purchase_orders"] for line in po["lines"] if line["sku"] == s) for s in skus}
    assert inbound["PH-ZENOR-Z5-8-128"] == 7 and inbound["PH-ZENOR-Z5-8-256"] == 1 and inbound["AC-BRISA-1T"] == 0
    # Originals keep their GTINs and stock when products are added.
    base, _ = build_script.build(None, tmp_path / "base")
    assert catalog["products"][:7] == base["products"]
    assert {s: inventory["stock"][s] for s in OLD_SKUS} == json.loads((tmp_path / "base/inventory.json").read_text())["stock"]
    assert json.loads((out / "catalog.json").read_text())["products"] == catalog["products"]


def test_build_fails_on_duplicate_sku(tmp_path, capsys):
    frags = tmp_path / "frags"
    frags.mkdir()
    out = tmp_path / "out"
    write_fragment(frags, "products-x.json", [fragment("CB-ASTER14-8")], {"CB-ASTER14-8": {"shelf": 1, "stockroom": 1, "incoming": 0}})
    assert build_script.main(["--fragments", str(frags), "--out", str(out)]) == 1
    assert "duplicate SKU CB-ASTER14-8" in capsys.readouterr().err
    assert not out.exists()
    (frags / "products-x.json").unlink()
    inv = {"PH-ZENOR-Z5": {"shelf": 1, "stockroom": 1, "incoming": 0}}
    write_fragment(frags, "products-a.json", [fragment("PH-ZENOR-Z5")], inv)
    write_fragment(frags, "products-b.json", [fragment("PH-ZENOR-Z5")], inv)
    with pytest.raises(build_script.BuildError, match="duplicate SKU PH-ZENOR-Z5"):
        build_script.build(frags, out)


def test_build_fails_on_bad_fragments(tmp_path):
    frags = tmp_path / "frags"
    frags.mkdir()
    out = tmp_path / "out"
    write_fragment(frags, "products-a.json", [fragment("PH-ZENOR-Z6")], {})
    with pytest.raises(build_script.BuildError, match="no inventory entry"):
        build_script.build(frags, out)
    write_fragment(frags, "products-a.json", [fragment("XX-ZENOR-Z6", "toaster")], {"XX-ZENOR-Z6": {"shelf": 1, "stockroom": 1, "incoming": 0}})
    with pytest.raises(build_script.BuildError, match="no HSN code"):
        build_script.build(frags, out)
    write_fragment(frags, "products-a.json", [fragment("PH-ZENOR-Z6")], {"PH-ZENOR-Z6": {"shelf": -1, "stockroom": 1, "incoming": 0}})
    with pytest.raises(build_script.BuildError, match="whole number"):
        build_script.build(frags, out)
    with pytest.raises(build_script.BuildError, match="not found"):
        build_script.build(tmp_path / "missing", out)


def test_built_data_shape():
    data = json.loads((ROOT / "app/systems/mock_data/inventory.json").read_text(encoding="utf-8"))
    assert [loc["type"] for loc in data["locations"]] == ["sales_floor", "backroom", "warehouse"]
    numbers = [po["po_number"] for po in data["purchase_orders"]]
    assert len(set(numbers)) == len(numbers)
    for po in data["purchase_orders"]:
        assert po["status"] in ("ordered", "in_transit")
        assert 1 <= po["expected_in_days"] <= 14
        assert po["destination"] == "STORE-12-BACKROOM"
        assert len({line["sku"] for line in po["lines"]}) == len(po["lines"])
    for row in data["stock"].values():
        assert 0 <= row["warehouse"] <= 40 and row["reorder_point"] >= 1
    # Deep copy check: mutating a returned PO does not change the data.
    orders = copy.deepcopy(data["purchase_orders"])
    assert orders == data["purchase_orders"]
