#!/usr/bin/env python3
"""Checks the mock store data (app/store/seed.json) or a piece of it.

  python3 scripts/validate_seed.py                    whole app/store/seed.json
  python3 scripts/validate_seed.py --products FILE    {"products": [...], "inventory": {...}}
  python3 scripts/validate_seed.py --layout FILE      {"map", "slots"}

Every problem is printed; the exit code is 1 if there is any.
This file is also the contract for new data: brands, categories, use cases and
the spec sheet keys each category must have.
"""

import argparse
import json
import re
import sys
from collections import Counter, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.store import routing  # noqa: E402

SEED_PATH = ROOT / "app/store/seed.json"

# Used by tests, the deck and demos: never change these.
DEMO_DISPLAYS = {"34": ("CB-ASTER14-8", [2, 1], "S"), "28": ("LT-VOLT-G15", [4, 1], "S"), "12": ("TV-NIMBUS-55", [2, 5], "N")}
DEMO_WALL = [[0, 4], [5, 4]]
DEMO_OFFER_IDS = ["hdfc-laptop", "icici-all", "sbi-tv"]
DEMO_EMI_BANKS = ["HDFC", "ICICI"]

# Invented names. Do not use real brands.
BRANDS = {"Aster", "Volt", "Nimbus", "Zenor", "Kivra", "Lumio", "Tavira", "Orbex", "Brisa", "Calden", "Nyra", "Veltro", "Quorra"}
BANKS = {"HDFC", "ICICI", "SBI", "Axis", "Kotak"}


def cat(prefixes, uses, spec_keys, low, high, memory=False):
    return {"prefixes": prefixes, "uses": set(uses), "spec_keys": spec_keys, "range": (low, high), "memory": memory}


CATEGORIES = {
    "laptop": cat(("CB", "LT"), ["study", "office", "browsing", "coding", "gaming", "video editing", "3d design", "video calls", "multitasking", "travel"],
                  ["screen", "processor", "ram", "storage", "battery", "weight", "os"], 25000, 250000, True),
    "phone": cat(("PH",), ["photography", "gaming", "social media", "everyday", "long battery", "budget", "video", "business"],
                 ["screen", "processor", "ram", "storage", "rear camera", "front camera", "battery", "charging", "os", "network"], 7000, 180000, True),
    "tablet": cat(("TB",), ["study", "drawing", "reading", "movies", "kids", "office"],
                  ["screen", "processor", "ram", "storage", "battery", "os", "connectivity", "weight"], 10000, 120000, True),
    "tv": cat(("TV",), ["movies", "sports", "gaming", "everyday", "small room", "large room"],
              ["screen", "refresh", "hdr", "sound", "os", "ports"], 12000, 300000),
    "audio": cat(("AU",), ["music", "calls", "gaming", "workout", "movies", "travel", "party"],
                 ["type", "battery", "connectivity", "noise cancellation", "water resistance", "weight"], 800, 60000),
    "smartwatch": cat(("SW",), ["fitness", "calls", "everyday", "kids"],
                      ["display", "battery", "water resistance", "sensors", "connectivity", "compatibility", "weight"], 1500, 60000),
    "camera": cat(("CM",), ["travel", "vlogging", "beginner", "sports", "family"],
                  ["type", "sensor", "lens", "video", "screen", "battery", "connectivity", "weight"], 25000, 250000),
    "ac": cat(("AC",), ["bedroom", "living room", "small room", "large room", "power saving"],
              ["type", "capacity", "energy rating", "cooling capacity", "room size", "noise", "warranty"], 28000, 90000),
    "refrigerator": cat(("RF",), ["small family", "large family", "single person", "power saving"],
                        ["type", "capacity", "energy rating", "compressor", "shelves", "dimensions", "warranty"], 15000, 150000),
    "washing_machine": cat(("WM",), ["small family", "large family", "apartment", "power saving"],
                           ["type", "capacity", "energy rating", "motor", "spin speed", "programs", "dimensions", "warranty"], 12000, 90000),
}
NEW_CATEGORIES = set(CATEGORIES) - {"laptop", "tv"}
# Displays to add on the bigger floor, by category.
SLOTS = {"laptop": 6, "phone": 5, "tablet": 2, "tv": 4, "audio": 3, "smartwatch": 2, "camera": 1, "ac": 3, "refrigerator": 3, "washing_machine": 3}
REQUIRED = ["sku", "name", "brand", "category", "price_inr", "mrp_inr", "ram_gb", "storage_gb", "use_cases", "specs", "family", "spec_source"]


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_product(p: dict, demo: bool = False) -> list[str]:
    sku = p.get("sku", "?")
    errs: list[str] = []

    def bad(message: str) -> None:
        errs.append(f"{sku}: {message}")

    missing = [k for k in REQUIRED if k not in p]
    if missing:
        bad(f"missing fields {missing}")
        return errs
    spec = CATEGORIES.get(p["category"])
    if not spec:
        bad(f"unknown category {p['category']!r}")
        return errs
    if not re.fullmatch(r"[A-Z]{2}(-[A-Z0-9]+){1,5}", sku) or len(sku) > 26:
        bad("SKU must look like PH-ZENOR-Z5-8-128 (2 capital letters, then up to 5 parts, 26 characters at most)")
    if sku.split("-")[0] not in spec["prefixes"]:
        bad(f"SKU prefix must be one of {spec['prefixes']} for {p['category']}")
    if p["brand"] not in BRANDS:
        bad(f"brand {p['brand']!r} is not in the allowed invented brands {sorted(BRANDS)}")
    if p["brand"] not in p["name"] or not 8 <= len(p["name"]) <= 80:
        bad("name must contain the brand and be 8 to 80 characters")
    for key in ("price_inr", "mrp_inr", "ram_gb", "storage_gb"):
        if not is_int(p[key]):
            bad(f"{key} must be a whole number")
    if all(is_int(p[k]) for k in ("price_inr", "mrp_inr")):
        low, high = spec["range"]
        if not low <= p["price_inr"] <= high:
            bad(f"price {p['price_inr']} is outside the usual range {low} to {high} for {p['category']}")
        if p["price_inr"] % 10:
            bad("price must be a multiple of 10 (for example 34990)")
        if not p["price_inr"] <= p["mrp_inr"] <= p["price_inr"] * 1.8:
            bad("mrp_inr must be at least the price and at most 1.8 times the price")
    if all(is_int(p[k]) for k in ("ram_gb", "storage_gb")):
        has_memory = p["ram_gb"] > 0 and p["storage_gb"] > 0
        if spec["memory"] and not has_memory:
            bad("laptops, phones and tablets need ram_gb and storage_gb above 0")
        if not spec["memory"] and (p["ram_gb"] or p["storage_gb"]):
            bad("ram_gb and storage_gb must be 0 for this category (put sizes in specs)")
    uses = p["use_cases"]
    if not isinstance(uses, list) or not 2 <= len(uses) <= 5 or len(set(uses)) != len(uses):
        bad("use_cases must be 2 to 5 different items")
    elif not set(uses) <= spec["uses"]:
        bad(f"use_cases {sorted(set(uses) - spec['uses'])} are not in the list for {p['category']}: {sorted(spec['uses'])}")
    specs = p["specs"]
    if not isinstance(specs, dict) or not specs:
        bad("specs must be a non-empty object")
    else:
        if not demo:
            absent = [k for k in spec["spec_keys"] if k not in specs]
            if absent:
                bad(f"specs is missing {absent}")
        for key, value in specs.items():
            if not isinstance(value, str) or not 1 <= len(value) <= 120:
                bad(f"spec {key!r} must be a text of 1 to 120 characters")
            if not re.fullmatch(r"[a-z0-9 ]+", key):
                bad(f"spec key {key!r} must be lower case letters, digits and spaces")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(p["family"])):
        bad("family must be lower case words joined by hyphens")
    if p["spec_source"] != f"Spec sheet {sku} (demo)":
        bad(f"spec_source must be exactly 'Spec sheet {sku} (demo)'")
    return errs


def check_inventory(sku: str, inv) -> list[str]:
    if not isinstance(inv, dict) or set(inv) != {"shelf", "stockroom", "incoming"}:
        return [f"{sku}: inventory must have exactly shelf, stockroom and incoming"]
    return [f"{sku}: inventory {k} must be a whole number from 0 to 60" for k, v in inv.items() if not is_int(v) or not 0 <= v <= 60]


def check_catalogue(products: list[dict], inventory: dict, demo_skus: set) -> list[str]:
    errs = []
    skus = [p.get("sku") for p in products]
    errs += [f"{s}: SKU appears more than once" for s, n in Counter(skus).items() if n > 1]
    for p in products:
        errs += check_product(p, demo=p.get("sku") in demo_skus)
    errs += [f"{s}: no inventory entry" for s in skus if s not in inventory]
    errs += [f"{s}: inventory for an unknown SKU" for s in inventory if s not in skus]
    for sku, inv in inventory.items():
        errs += check_inventory(sku, inv)
    families: dict = {}
    for p in products:
        families.setdefault(p.get("family"), set()).add((p.get("category"), p.get("brand")))
    errs += [f"family {f}: variants must share one category and brand" for f, v in families.items() if len(v) > 1]
    return errs


def _stand_cells(grid: routing.Grid, displays: dict, errs: list) -> dict:
    stands = {}
    for display_id, d in displays.items():
        x, y = d["cell"]
        if not (is_int(x) and is_int(y) and 0 <= x < grid.width and 0 <= y < grid.height):
            errs.append(f"display {display_id}: cell {d['cell']} is outside the floor")
            continue
        if d.get("facing") not in routing.HEADINGS:
            errs.append(f"display {display_id}: facing must be N, E, S or W")
            continue
        stand = routing._move((x, y), d["facing"])
        if not grid.can_step((x, y), stand):
            errs.append(f"display {display_id}: the side it faces ({d['facing']}) is blocked by a wall, the edge or another display")
            continue
        stands[display_id] = stand
    return stands


def check_floor(store_map: dict, displays: dict) -> list[str]:
    """Walls, cells, facing, and that a shopper can walk from any display to any other."""
    errs: list[str] = []
    try:
        grid = routing.Grid(store_map, displays)
    except (ValueError, KeyError, TypeError) as error:
        return [f"map is invalid: {error}"]
    cells = Counter(tuple(d["cell"]) for d in displays.values())
    errs += [f"two displays share cell {c}" for c, n in cells.items() if n > 1]
    stands = _stand_cells(grid, displays, errs)
    if not stands:
        return errs
    start = next(iter(stands.values()))
    seen, queue = {start}, deque([start])
    while queue:
        cell = queue.popleft()
        for heading in routing.ORDER:
            nxt = routing._move(cell, heading)
            if nxt not in seen and grid.can_step(cell, nxt):
                seen.add(nxt)
                queue.append(nxt)
    errs += [f"display {i}: shoppers cannot walk there from the other displays (blocked by walls or displays)" for i, s in stands.items() if s not in seen]
    return errs


def check_offers(offers: list[dict], emi: list[dict], new_only: bool, existing_ids: set) -> list[str]:
    errs = []
    ids = [o.get("id") for o in offers]
    errs += [f"offer {i}: id appears more than once" for i, n in Counter(ids).items() if n > 1]
    for o in offers:
        i = o.get("id", "?")
        if any(k not in o for k in ("id", "bank", "title", "type", "value", "cap", "min_spend", "categories")):
            errs.append(f"offer {i}: missing fields")
            continue
        if new_only and i in existing_ids:
            errs.append(f"offer {i}: id is already used by a demo offer")
        if o["bank"] not in BANKS:
            errs.append(f"offer {i}: bank must be one of {sorted(BANKS)}")
        if o["type"] not in ("flat", "percent") or not all(is_int(o[k]) and o[k] > 0 for k in ("value", "cap", "min_spend")):
            errs.append(f"offer {i}: type must be flat or percent, value, cap and min_spend positive whole numbers")
            continue
        if o["type"] == "flat" and o["value"] != o["cap"]:
            errs.append(f"offer {i}: for flat offers cap must equal value")
        if o["type"] == "percent" and not 1 <= o["value"] <= 20:
            errs.append(f"offer {i}: percent must be 1 to 20")
        if o["cap"] > 10000:
            errs.append(f"offer {i}: cap above 10000 is not realistic")
        cats = o["categories"]
        allowed = NEW_CATEGORIES if new_only else set(CATEGORIES)
        if not cats or not set(cats) <= allowed:
            errs.append(f"offer {i}: categories must be a non-empty subset of {sorted(allowed)}")
        if not o["title"].startswith(o["bank"]):
            errs.append(f"offer {i}: title should start with the bank name, like the demo offers")
    banks = [e.get("bank") for e in emi]
    errs += [f"emi {b}: more than one plan for this bank" for b, n in Counter(banks).items() if n > 1]
    for e in emi:
        if any(k not in e for k in ("bank", "months", "min_spend", "no_cost")):
            errs.append(f"emi {e.get('bank')}: missing fields")
            continue
        if e["bank"] not in BANKS or not e["months"] or not set(e["months"]) <= {3, 6, 9, 12} or not is_int(e["min_spend"]) or e["min_spend"] < 10000 or e["no_cost"] is not True:
            errs.append(f"emi {e['bank']}: bank, months (3, 6, 9, 12), min_spend (10000 or more) or no_cost (true) is wrong")
        if new_only and e["bank"] in DEMO_EMI_BANKS:
            errs.append(f"emi {e['bank']}: the demo plan for this bank must not be changed")
    return errs


def check_reps(reps: list[dict]) -> list[str]:
    errs = []
    errs += [f"rep {i}: appears more than once" for i, n in Counter(r.get("id") for r in reps).items() if n > 1]
    for r in reps:
        if set(r) != {"id", "name", "zone", "status"} or r["zone"] not in CATEGORIES or r["status"] != "free":
            errs.append(f"rep {r.get('id')}: needs id, name, zone (a category) and status 'free'")
    return errs


def check_seed(seed: dict) -> list[str]:
    errs = check_catalogue(seed["products"], seed["inventory"], {s for s, *_ in DEMO_DISPLAYS.values()} | {p["sku"] for p in seed["products"][:7]})
    skus = {p["sku"] for p in seed["products"]}
    displays = {d["id"]: d for d in seed["displays"]}
    for d in seed["displays"]:
        if not re.fullmatch(r"[0-9]{1,3}", str(d["id"])):
            errs.append(f"display {d['id']}: id must be 1 to 3 digits")
        if d["sku"] not in skus:
            errs.append(f"display {d['id']}: unknown SKU {d['sku']}")
    errs += [f"SKU {s} is on more than one display" for s, n in Counter(d["sku"] for d in seed["displays"]).items() if n > 1]
    for display_id, (sku, cell, facing) in DEMO_DISPLAYS.items():
        d = displays.get(display_id)
        if not d or (d["sku"], d["cell"], d.get("facing")) != (sku, cell, facing):
            errs.append(f"demo display {display_id} must stay {sku} at {cell} facing {facing}")
    if DEMO_WALL not in seed["map"].get("walls", []):
        errs.append(f"the demo wall {DEMO_WALL} must stay in the map")
    errs += check_floor(seed["map"], displays)
    errs += check_offers(seed["offers"], seed["emi"], False, set())
    errs += check_reps(seed["reps"])
    if [o["id"] for o in seed["offers"][:3]] != DEMO_OFFER_IDS:
        errs.append("the three demo offers must stay first and unchanged")
    return errs


def check_products_file(data: dict, base: dict) -> list[str]:
    products, inventory = data.get("products", []), data.get("inventory", {})
    existing = {p["sku"] for p in base["products"]}
    errs = [f"{p['sku']}: already exists in seed.json" for p in products if p.get("sku") in existing]
    errs += check_catalogue(products, inventory, set())
    new_families = Counter()
    base_families = {p["family"] for p in base["products"]}
    for p in products:
        if p.get("family") in base_families:
            errs.append(f"{p['sku']}: family {p['family']} already exists in the demo data; use a new family name")
    for category in {p.get("category") for p in products}:
        fams = {p["family"] for p in products if p.get("category") == category}
        new_families[category] = len(fams)
    print("products per category:", dict(Counter(p.get("category") for p in products)))
    print("families per category:", dict(new_families))
    return errs


def check_layout(layout: dict, base: dict) -> list[str]:
    errs = []
    store_map, slots = layout.get("map", {}), layout.get("slots", [])
    if not (is_int(store_map.get("width")) and is_int(store_map.get("height")) and 7 <= store_map["width"] <= 40 and 7 <= store_map["height"] <= 30):
        errs.append("map needs whole number width (7 to 40) and height (7 to 30)")
        return errs
    if DEMO_WALL not in store_map.get("walls", []):
        errs.append(f"the demo wall {DEMO_WALL} must be kept in the map")
    displays = {i: {"cell": c, "facing": f} for i, (_, c, f) in DEMO_DISPLAYS.items()}
    for s in slots:
        if set(s) != {"id", "cell", "facing", "category"} or s["category"] not in CATEGORIES or not re.fullmatch(r"[0-9]{1,3}", str(s["id"])):
            errs.append(f"slot {s.get('id')}: needs id (1 to 3 digits), cell, facing and category")
            continue
        if s["id"] in displays:
            errs.append(f"slot {s['id']}: id is already used")
        if s["cell"][0] <= 6 and s["cell"][1] <= 6:
            errs.append(f"slot {s['id']}: cells with x and y both 6 or less belong to the demo hall; use cells beyond it")
        displays[s["id"]] = {"cell": s["cell"], "facing": s["facing"]}
    counts = Counter(s.get("category") for s in slots)
    if dict(counts) != SLOTS:
        errs.append(f"slots per category must be exactly {SLOTS}, got {dict(counts)}")
    errs += check_floor(store_map, displays)
    print("slots per category:", dict(counts))
    return errs


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--products")
    parser.add_argument("--layout")
    args = parser.parse_args()
    base = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    if args.products:
        errs = check_products_file(json.loads(Path(args.products).read_text(encoding="utf-8")), base)
    elif args.layout:
        errs = check_layout(json.loads(Path(args.layout).read_text(encoding="utf-8")), base)
    else:
        errs = check_seed(base)
    for e in errs:
        print("PROBLEM", e)
    print("OK" if not errs else f"{len(errs)} problems")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
