import json

import pytest

from app.services import audit, planogram
from app.services.common import ServiceError, system_actor
from app.store import routing
from app.store.docstore import reset_docstore, use_memory_docstore

MANAGER = {"email": "m@x.com", "name": "M", "role": "manager", "via": "web"}
REP = {"email": "r@x.com", "name": "R", "role": "rep", "via": "web"}

DEMO_MAP = {"width": 7, "height": 7, "walls": [[[0, 4], [5, 4]]]}
DEMO_DISPLAYS = {
    "34": {"cell": [2, 1], "facing": "S"},
    "28": {"cell": [4, 1], "facing": "S"},
    "12": {"cell": [2, 5], "facing": "N"},
}
SKUS = [
    "CB-ASTER14-8",
    "LT-VOLT-G15",
    "TV-NIMBUS-55",
    "TV-NIMBUS-43",
    "PH-ONE",
    "PH-TWO",
    "PH-THREE",
]


class FakeCatalog:
    async def list_products(self, category="", q=""):
        return [{"sku": sku, "name": f"Product {sku}"} for sku in SKUS]

    async def get_product(self, sku):
        return {"sku": sku, "name": f"Product {sku}"} if sku in SKUS else None


REAL_SEED = planogram.SEED_FILE
DEMO_SEED = {
    "map": {**DEMO_MAP, "zones": []},
    "displays": [
        {"id": "34", "name": "Laptops display 34", "sku": "CB-ASTER14-8", "cell": [2, 1], "facing": "S", "zone": ""},
        {"id": "28", "name": "Laptops display 28", "sku": "LT-VOLT-G15", "cell": [4, 1], "facing": "S", "zone": ""},
        {"id": "12", "name": "TVs display 12", "sku": "TV-NIMBUS-55", "cell": [2, 5], "facing": "N", "zone": ""},
    ],
}


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    """The tests run on a pinned 7 by 7 demo seed, so a rebuilt planogram.json cannot change them."""
    seed = tmp_path / "planogram.json"
    seed.write_text(json.dumps(DEMO_SEED))
    monkeypatch.setattr(planogram, "SEED_FILE", seed)
    monkeypatch.setattr(planogram, "_get_catalog", lambda: FakeCatalog())
    use_memory_docstore()
    yield
    reset_docstore()


async def seeded():
    await planogram.ensure_seeded()


# ------------------------------------------------------------ routing on the demo map


def test_demo_routes_on_the_seven_by_seven_map():
    route = routing.directions(DEMO_MAP, DEMO_DISPLAYS, "34", "28")
    assert route["steps"] == [{"turn": "right", "bays": 2}]
    route = routing.directions(DEMO_MAP, DEMO_DISPLAYS, "34", "12")
    assert [s["bays"] for s in route["steps"]] == [3, 2, 3]


async def test_seed_file_keeps_the_demo_routes(monkeypatch):
    """Whatever the real planogram.json holds (3 demo displays or a full layout), the demo works."""
    monkeypatch.setattr(planogram, "SEED_FILE", REAL_SEED)
    await seeded()
    real = planogram.load_seed()
    assert planogram.check_floor(real["map"], real["displays"]) == []
    route = await planogram.directions("34", "28")
    assert route["steps"] == [{"turn": "right", "bays": 2}]
    assert route["arrival_side"] == "left"
    route = await planogram.directions("34", "12")
    assert [s["turn"] for s in route["steps"]] == ["right", "right", "right"]
    assert [s["bays"] for s in route["steps"]] == [3, 2, 3]


async def test_seed_is_idempotent_and_valid():
    await seeded()
    await seeded()
    displays = await planogram.list_displays()
    assert [d["id"] for d in displays] == ["12", "28", "34"]
    seed = planogram.load_seed()
    assert planogram.check_floor(seed["map"], seed["displays"]) == []
    stored = await planogram.get_floor_map()
    assert stored["walls"] == [[[0, 4], [5, 4]]]


async def test_map_is_stored_as_json_text():
    from app.store.docstore import get_docstore

    await seeded()
    doc = await get_docstore().get("config", "floor_map")
    assert isinstance(doc["json"], str)
    assert json.loads(doc["json"])["height"] == 7


# ------------------------------------------------------------ pure rules


def test_check_map_problems():
    assert planogram.check_map(DEMO_MAP) == []
    assert planogram.check_map({"width": 0, "height": 5})
    diagonal = {"width": 5, "height": 5, "walls": [[[0, 0], [2, 2]]]}
    assert "straight line" in planogram.check_map(diagonal)[0]
    outside = {"width": 5, "height": 5, "walls": [[[0, 9], [3, 9]]]}
    assert "outside" in planogram.check_map(outside)[0]
    zones = {"width": 5, "height": 5, "walls": [], "zones": [{"name": "A", "x1": 0, "y1": 0, "x2": 9, "y2": 1}]}
    assert planogram.check_map(zones)


def test_check_floor_lists_every_problem():
    displays = [
        {"id": "1", "cell": [1, 1], "facing": "S", "sku": "A"},
        {"id": "2", "cell": [1, 1], "facing": "S", "sku": "B"},
        {"id": "3", "cell": [9, 9], "facing": "S", "sku": None},
        {"id": "x", "cell": [3, 3], "facing": "Q", "sku": None},
    ]
    problems = planogram.check_floor(DEMO_MAP, displays, lambda s: s != "B")
    text = " ".join(problems)
    assert "already used by display 1" in text
    assert "outside the floor" in text
    assert "1 to 3 digits" in text
    assert "facing must be" in text


# ------------------------------------------------------------ CRUD and validation


async def test_create_assigns_next_number_and_audits():
    await seeded()
    display = await planogram.create_display(
        {"cell": [5, 1], "facing": "S", "sku": "PH-ONE"}, MANAGER
    )
    assert display["id"] == "35"
    assert display["status"] == "active"
    assert (await planogram.display_for_sku("PH-ONE"))["id"] == "35"
    entries = (await audit.list_entries(entity="display"))["entries"]
    assert entries[0]["action"] == "create"
    assert entries[0]["actor_email"] == "m@x.com"


async def test_create_without_facing_picks_an_open_side():
    await seeded()
    display = await planogram.create_display({"id": "7", "cell": [0, 0]}, MANAGER)
    assert display["facing"] == "S"


async def test_blocked_facing_and_wall_facing_are_refused():
    await seeded()
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"cell": [2, 0], "facing": "S"}, MANAGER)
    assert error.value.code == "invalid"
    assert "blocked by display 34" in " ".join(error.value.details)
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"cell": [1, 3], "facing": "S"}, MANAGER)
    assert "wall" in " ".join(error.value.details)


async def test_duplicate_cell_unknown_and_duplicate_sku_are_refused():
    await seeded()
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"cell": [2, 1], "facing": "E"}, MANAGER)
    assert "already used by display 34" in " ".join(error.value.details)
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"cell": [6, 0], "facing": "S", "sku": "NOPE"}, MANAGER)
    assert "not in the catalogue" in " ".join(error.value.details)
    with pytest.raises(ServiceError) as error:
        await planogram.create_display(
            {"cell": [6, 0], "facing": "S", "sku": "CB-ASTER14-8"}, MANAGER
        )
    assert "already on display 34" in " ".join(error.value.details)


async def test_outside_floor_and_bad_id_are_refused():
    await seeded()
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"cell": [7, 0], "facing": "S"}, MANAGER)
    assert "outside the floor" in " ".join(error.value.details)
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"id": "1234", "cell": [6, 0], "facing": "S"}, MANAGER)
    assert error.value.code == "invalid"
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"id": "34", "cell": [6, 0], "facing": "S"}, MANAGER)
    assert error.value.code == "conflict"


async def test_unreachable_display_is_refused():
    await seeded()
    # A second wall closes the area south of the first one, where display 12 stands.
    box = {
        "width": 7,
        "height": 7,
        "walls": [[[0, 4], [5, 4]], [[5, 4], [5, 7]]],
    }
    with pytest.raises(ServiceError) as error:
        await planogram.update_floor_map(box, MANAGER)
    assert "cannot be reached" in " ".join(error.value.details)


async def test_update_display_moves_and_validates():
    await seeded()
    moved = await planogram.update_display("28", {"cell": [5, 1], "name": "Gaming laptops"}, MANAGER)
    assert moved["cell"] == [5, 1] and moved["name"] == "Gaming laptops"
    with pytest.raises(ServiceError) as error:
        await planogram.update_display("28", {"sku": "TV-NIMBUS-55"}, MANAGER)
    assert "already on display 12" in " ".join(error.value.details)
    cleared = await planogram.update_display("28", {"sku": None}, MANAGER)
    assert cleared["sku"] is None
    assert await planogram.display_for_sku("LT-VOLT-G15") is None
    with pytest.raises(ServiceError) as error:
        await planogram.update_display("28", {"colour": "red"}, MANAGER)
    assert error.value.code == "invalid"
    with pytest.raises(ServiceError) as error:
        await planogram.update_display("99", {"name": "x"}, MANAGER)
    assert error.value.code == "not_found"


async def test_move_that_strands_a_display_is_refused():
    await seeded()
    # Display 12 stands south of the wall. The only ways round are the cells [5,4] and [6,4];
    # the first display closes one and the second would close the other.
    await planogram.create_display({"id": "50", "cell": [5, 4], "facing": "N", "sku": "PH-ONE"}, MANAGER)
    with pytest.raises(ServiceError) as error:
        await planogram.create_display({"id": "51", "cell": [6, 4], "facing": "N"}, MANAGER)
    assert "cannot be reached" in " ".join(error.value.details)
    # The refused display was not written.
    assert await planogram.get_display("51") is None


async def test_retire_and_restore():
    await seeded()
    retired = await planogram.retire_display("28", MANAGER)
    assert retired["status"] == "retired"
    assert await planogram.get_display("28") is None
    assert (await planogram.get_display("28", include_retired=True))["status"] == "retired"
    assert [d["id"] for d in await planogram.list_displays()] == ["12", "34"]
    assert len(await planogram.list_displays(include_retired=True)) == 3
    assert await planogram.display_for_sku("LT-VOLT-G15") is None
    with pytest.raises(ServiceError) as error:
        await planogram.directions("34", "28")
    assert error.value.code == "not_found"
    with pytest.raises(ServiceError) as error:
        await planogram.update_display("28", {"name": "x"}, MANAGER)
    assert error.value.code == "conflict"
    # The number stays taken, the cell and the product are free.
    taken = await planogram.create_display({"cell": [4, 1], "facing": "S", "sku": "LT-VOLT-G15"}, MANAGER)
    assert taken["id"] == "35"
    with pytest.raises(ServiceError) as error:
        await planogram.restore_display("28", MANAGER)
    assert error.value.code == "invalid"
    await planogram.retire_display("35", MANAGER)
    restored = await planogram.restore_display("28", MANAGER)
    assert restored["status"] == "active"
    actions = [e["action"] for e in (await audit.list_entries(entity="display"))["entries"]]
    assert {"delete", "restore", "create"} <= set(actions)


async def test_retire_twice_conflicts():
    await seeded()
    await planogram.retire_display("28", MANAGER)
    with pytest.raises(ServiceError) as error:
        await planogram.retire_display("28", MANAGER)
    assert error.value.code == "conflict"


# ------------------------------------------------------------ roles


async def test_rep_and_anonymous_cannot_write():
    await seeded()
    for actor in (REP, None, {}):
        with pytest.raises(ServiceError) as error:
            await planogram.create_display({"cell": [6, 0], "facing": "S"}, actor)
        assert error.value.code == "forbidden"
        with pytest.raises(ServiceError):
            await planogram.update_display("28", {"name": "x"}, actor)
        with pytest.raises(ServiceError):
            await planogram.retire_display("28", actor)
        with pytest.raises(ServiceError):
            await planogram.restore_display("28", actor)
        with pytest.raises(ServiceError):
            await planogram.update_floor_map(DEMO_MAP, actor)
    assert (await audit.list_entries())["total"] == 0


async def test_system_actor_may_write():
    await seeded()
    display = await planogram.create_display({"cell": [6, 0], "facing": "S"}, system_actor())
    assert display["id"] == "35"


# ------------------------------------------------------------ the map


async def test_map_update_with_zones_and_audit():
    await seeded()
    new_map = {
        "width": 9,
        "height": 9,
        "walls": [[[0, 4], [5, 4]]],
        "zones": [{"name": "Front", "x1": 0, "y1": 0, "x2": 8, "y2": 3}],
    }
    saved = await planogram.update_floor_map(new_map, MANAGER)
    assert saved["zones"][0]["name"] == "Front"
    assert (await planogram.get_floor_map())["width"] == 9
    display = await planogram.create_display({"cell": [8, 0], "facing": "S"}, MANAGER)
    assert display["zone"] == "Front"
    entry = (await audit.list_entries(entity="map"))["entries"][0]
    assert entry["before"]["width"] == 7 and entry["after"]["width"] == 9


async def test_map_update_rejected_when_a_display_would_become_invalid():
    await seeded()
    with pytest.raises(ServiceError) as error:
        await planogram.update_floor_map({"width": 7, "height": 4, "walls": []}, MANAGER)
    assert "outside the floor" in " ".join(error.value.details)
    # A wall across the face of display 34 is also refused.
    with pytest.raises(ServiceError) as error:
        await planogram.update_floor_map(
            {"width": 7, "height": 7, "walls": [[[0, 2], [4, 2]], [[0, 4], [5, 4]]]}, MANAGER
        )
    assert "wall on the side it faces" in " ".join(error.value.details)
    assert (await planogram.get_floor_map())["height"] == 7
    with pytest.raises(ServiceError) as error:
        await planogram.update_floor_map({"width": 7, "height": 7, "walls": [[[0, 0], [3, 3]]]}, MANAGER)
    assert error.value.code == "invalid"


async def test_wall_change_that_strands_a_display_is_refused():
    await seeded()
    # Walls across the whole floor at row 4 leave no way round to display 12.
    with pytest.raises(ServiceError) as error:
        await planogram.update_floor_map(
            {"width": 7, "height": 7, "walls": [[[0, 4], [7, 4]]]}, MANAGER
        )
    assert "cannot be reached" in " ".join(error.value.details)


# ------------------------------------------------------------ check_placement and directions


async def test_check_placement_reports_without_writing():
    await seeded()
    ok = await planogram.check_placement(None, [6, 0], "S", "PH-ONE")
    assert ok == {"ok": True, "problems": []}
    bad = await planogram.check_placement(None, [2, 0], "S", "NOPE")
    assert bad["ok"] is False
    assert len(bad["problems"]) == 2
    assert all("new display" in p.lower() or "product" in p for p in bad["problems"])
    same = await planogram.check_placement("34", [2, 1], "S", "CB-ASTER14-8")
    assert same["ok"] is True
    missing = await planogram.check_placement("99", [6, 0], "S", None)
    assert missing["ok"] is False
    assert len(await planogram.list_displays()) == 3


async def test_directions_unknown_display():
    await seeded()
    with pytest.raises(ServiceError) as error:
        await planogram.directions("34", "99")
    assert error.value.code == "not_found"


async def test_new_display_changes_directions_at_once():
    await seeded()
    await planogram.create_display({"id": "60", "cell": [3, 2], "facing": "S"}, MANAGER)
    route = await planogram.directions("34", "28")
    assert route["steps"] != [{"turn": "right", "bays": 2}]


async def test_product_name():
    assert await planogram.product_name("PH-ONE") == "Product PH-ONE"
    assert await planogram.product_name("NOPE") is None
    assert await planogram.product_name(None) is None


# ------------------------------------------------------------ scripts/build_planogram.py


def load_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "build_planogram.py"
    spec = importlib.util.spec_from_file_location("build_planogram", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def product(sku, family, category, price):
    return {"sku": sku, "name": sku, "family": family, "category": category, "price_inr": price}


SAMPLE_PRODUCTS = [
    # Phones: family A has a wide spread, B a narrow one, C is a single variant.
    product("PH-A1", "a", "phone", 10000),
    product("PH-A2", "a", "phone", 20000),
    product("PH-A3", "a", "phone", 50000),
    product("PH-B1", "b", "phone", 30000),
    product("PH-B2", "b", "phone", 31000),
    product("PH-C1", "c", "phone", 15000),
    # Laptops: the demo display 34 already shows family "cb", so it is skipped.
    product("CB-ASTER14-8", "cb", "laptop", 36990),
    product("CB-OTHER", "cb", "laptop", 41990),
    product("LT-VOLT-G15", "volt", "laptop", 58990),
    product("LT-NEW-1", "new", "laptop", 20000),
    product("LT-NEW-2", "new", "laptop", 30000),
    product("TV-NIMBUS-55", "nimbus", "tv", 40000),
]
SAMPLE_STOCK = {
    "PH-A1": {"floor": 0, "backroom": 0},
    "PH-A2": {"floor": 2, "backroom": 0},
    "PH-A3": {"floor": 0, "backroom": 4},
    "PH-B1": {"floor": 1, "backroom": 0},
    "PH-B2": {"floor": 0, "backroom": 0},
}
SAMPLE_LAYOUT = {
    "map": {
        "width": 10,
        "height": 8,
        "walls": [[[0, 4], [5, 4]]],
        "zones": [{"name": "Front", "x1": 0, "y1": 0, "x2": 9, "y2": 3}, {"name": "Back", "x1": 0, "y1": 4, "x2": 9, "y2": 7}],
    },
    "slots": [
        {"id": "40", "cell": [7, 0], "facing": "S", "category": "phone"},
        {"id": "41", "cell": [8, 0], "facing": "S", "category": "phone"},
        {"id": "42", "cell": [9, 0], "facing": "S", "category": "phone"},
        {"id": "43", "cell": [9, 2], "facing": "S", "category": "phone"},
        {"id": "20", "cell": [7, 3], "facing": "N", "category": "laptop"},
        {"id": "21", "cell": [8, 3], "facing": "N", "category": "laptop"},
        {"id": "70", "cell": [8, 6], "facing": "N", "category": "toaster"},
    ],
}
SAMPLE_DEMO = [
    {**d, "zone": ""} for d in DEMO_SEED["displays"]
]


def test_build_assigns_skus_by_the_rules():
    script = load_script()
    store_map, displays, dropped = script.build(SAMPLE_LAYOUT, SAMPLE_PRODUCTS, SAMPLE_STOCK, SAMPLE_DEMO)
    by_id = {d["id"]: d for d in displays}
    assert set(by_id) == {"34", "28", "12", "40", "41", "42", "20"}
    # Widest spread first: family a (spread 40000), then b (1000), then c (0).
    # Family a: the variants in stock are A2 and A3; the middle (lower middle) price is A2.
    assert by_id["40"]["sku"] == "PH-A2"
    assert by_id["41"]["sku"] == "PH-B1"  # only B1 is in stock
    assert by_id["42"]["sku"] == "PH-C1"  # no stock anywhere: all variants, the middle one
    # Laptops: family cb is on a demo display and volt too, so only "new" is left; its middle variant.
    assert by_id["20"]["sku"] == "LT-NEW-1"
    # Slot 43 has no phone family left, slot 21 no laptop family, slot 70 no category.
    reasons = {slot["id"]: reason for slot, reason in dropped}
    assert set(reasons) == {"43", "21", "70"}
    assert "no catalogue family left" in reasons["43"] and "no category toaster" in reasons["70"]
    assert by_id["40"]["name"] == "Phones display 40" and by_id["20"]["name"] == "Laptops display 20"
    assert by_id["40"]["zone"] == "Front" and by_id["34"]["zone"] == "Front"
    assert by_id["12"]["zone"] == "Back"
    assert [d["id"] for d in displays] == ["12", "20", "28", "34", "40", "41", "42"]
    assert store_map["zones"][0]["name"] == "Front"


def test_build_validates_and_keeps_demo_routes():
    script = load_script()
    store_map, displays, _ = script.build(SAMPLE_LAYOUT, SAMPLE_PRODUCTS, SAMPLE_STOCK, SAMPLE_DEMO)
    skus = {p["sku"] for p in SAMPLE_PRODUCTS}
    assert script.validate(store_map, displays, skus) == []
    # Displays in the gap of the wall make the way round longer: the demo route changes and is reported.
    blocked = [*displays, {"id": "99", "name": "x", "sku": None, "cell": [5, 4], "facing": "N", "zone": ""}]
    blocked.append({"id": "98", "name": "x", "sku": None, "cell": [6, 4], "facing": "N", "zone": ""})
    assert any("Demo route 34 to 12 changed" in p for p in script.validate(store_map, blocked, skus))
    assert script.validate(store_map, displays, {"PH-A2"})  # unknown products are reported


class SampleCatalog:
    async def list_products(self, category="", q=""):
        return SAMPLE_PRODUCTS


def test_build_script_writes_a_file_the_service_reads(tmp_path, monkeypatch, capsys):
    script = load_script()
    monkeypatch.setattr("app.systems.catalog.get_catalog", lambda: SampleCatalog())
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps(SAMPLE_LAYOUT))
    out = tmp_path / "out.json"
    out.write_text(json.dumps(DEMO_SEED))
    monkeypatch.setattr(script, "INVENTORY", tmp_path / "missing.json")
    monkeypatch.setattr("sys.argv", ["build_planogram.py", "--layout", str(layout), "--out", str(out)])
    assert script.main() == 0
    text = capsys.readouterr().out
    assert "VALIDATION: ok" in text and "slots dropped" in text and "slot 70" in text
    written = json.loads(out.read_text())
    assert len(written["displays"]) == 7 and written["map"]["zones"][1]["name"] == "Back"
    assert planogram.check_floor(written["map"], written["displays"]) == []
    # The written file is a valid seed.
    monkeypatch.setattr(planogram, "SEED_FILE", out)
    use_memory_docstore()
    import asyncio

    asyncio.run(planogram.ensure_seeded())
    assert len(asyncio.run(planogram.list_displays())) == 7


def test_build_script_refuses_to_write_a_broken_layout(tmp_path, monkeypatch, capsys):
    script = load_script()
    monkeypatch.setattr("app.systems.catalog.get_catalog", lambda: SampleCatalog())
    broken = {**SAMPLE_LAYOUT, "slots": [{"id": "40", "cell": [2, 0], "facing": "S", "category": "phone"}]}
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps(broken))
    out = tmp_path / "out.json"
    out.write_text(json.dumps(DEMO_SEED))
    monkeypatch.setattr(script, "INVENTORY", tmp_path / "missing.json")
    monkeypatch.setattr("sys.argv", ["build_planogram.py", "--layout", str(layout), "--out", str(out)])
    assert script.main() == 2
    assert "Not written" in capsys.readouterr().out
    assert json.loads(out.read_text()) == DEMO_SEED
