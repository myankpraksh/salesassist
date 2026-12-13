"""Builds app/services/mock_data/planogram.json from a floor layout and the catalogue.

Usage:
    uv run python scripts/build_planogram.py --layout E:\\work\\buildwithgemini\\_enrich\\layout.json
    uv run python scripts/build_planogram.py --layout layout.json --dry-run

layout.json: {"map": {width, height, walls, zones}, "slots": [{id, cell, facing, category}]}.
The three demo displays (34, 28, 12) are kept from the current planogram.json. Every other
slot gets one catalogue SKU: per category the families are ordered by price spread (widest
first), a family that is already on a demo display is skipped, and inside a family the
middle price variant is taken, preferring variants that are in stock (floor + backroom).
Slots that cannot be filled are dropped and printed. The result is checked with the same
rules the service uses, and the demo walking routes are asserted. Nothing is written when
there is a problem (unless --force).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services import planogram  # noqa: E402
from app.store import routing  # noqa: E402

DEMO_IDS = ("34", "28", "12")
OUT = ROOT / "app" / "services" / "mock_data" / "planogram.json"
INVENTORY = ROOT / "app" / "systems" / "mock_data" / "inventory.json"
LABELS = {
    "laptop": "Laptops",
    "phone": "Phones",
    "tv": "TVs",
    "audio": "Audio",
    "ac": "AC",
    "refrigerator": "Refrigerators",
    "washing_machine": "Washing machines",
    "tablet": "Tablets",
    "smartwatch": "Watches",
    "camera": "Cameras",
}


def label_of(category: str) -> str:
    return LABELS.get(category) or category.replace("_", " ").capitalize()


def in_stock(stock: dict, sku: str) -> bool:
    entry = stock.get(sku) or {}
    return entry.get("floor", 0) + entry.get("backroom", 0) > 0


def pick_variant(variants: list[dict], stock: dict) -> dict:
    """The middle price variant, among the ones in stock when there are any."""
    pool = [p for p in variants if in_stock(stock, p["sku"])] or variants
    pool = sorted(pool, key=lambda p: (p["price_inr"], p["sku"]))
    return pool[(len(pool) - 1) // 2]


def families_by_spread(products: list[dict], category: str, skip_families: set) -> list[list[dict]]:
    """Families of a category, widest price spread first, without the skipped families."""
    groups: dict[str, list[dict]] = {}
    for product in products:
        if product["category"] == category and product["family"] not in skip_families:
            groups.setdefault(product["family"], []).append(product)

    def spread(item):
        family, variants = item
        prices = [p["price_inr"] for p in variants]
        return (-(max(prices) - min(prices)), family)

    return [variants for _, variants in sorted(groups.items(), key=spread)]


def build(
    layout: dict, products: list[dict], stock: dict, demo: list[dict]
) -> tuple[dict, list[dict], list[tuple[dict, str]]]:
    """(map, displays, dropped) where dropped is a list of (slot, reason)."""
    store_map = planogram.normalize_map(layout["map"])
    by_sku = {p["sku"]: p for p in products}
    skip_families = {by_sku[d["sku"]]["family"] for d in demo if d.get("sku") in by_sku}
    used = {d["sku"] for d in demo if d.get("sku")}
    queues: dict[str, list[list[dict]]] = {}
    displays = [
        {**d, "zone": planogram.zone_for(store_map, d["cell"])} for d in demo
    ]
    dropped = []
    for slot in layout["slots"]:
        category = slot["category"]
        if category not in queues:
            queues[category] = families_by_spread(products, category, skip_families)
        if not queues[category]:
            reason = (
                f"no catalogue family left for category {category}"
                if any(p["category"] == category for p in products)
                else f"the catalogue has no category {category}"
            )
            dropped.append((slot, reason))
            continue
        product = pick_variant(queues[category].pop(0), stock)
        if product["sku"] in used:
            dropped.append((slot, f"{product['sku']} is already used"))
            continue
        used.add(product["sku"])
        slot_id = str(slot["id"])
        displays.append(
            {
                "id": slot_id,
                "name": f"{label_of(category)} display {slot_id}",
                "sku": product["sku"],
                "cell": list(slot["cell"]),
                "facing": slot["facing"],
                "zone": planogram.zone_for(store_map, slot["cell"]),
            }
        )
    displays.sort(key=lambda d: (len(d["id"]), d["id"]))
    return store_map, displays, dropped


def validate(store_map: dict, displays: list[dict], skus: set) -> list[str]:
    """Every rule of the service, plus the demo walking routes."""
    problems = planogram.check_floor(store_map, displays, skus.__contains__)
    if problems:
        return problems
    grid = {d["id"]: {"cell": d["cell"], "facing": d["facing"]} for d in displays}
    if not set(DEMO_IDS) <= set(grid):
        return ["The demo displays 34, 28 and 12 are missing."]
    route = routing.directions(store_map, grid, "34", "28")
    if not route or route["steps"] != [{"turn": "right", "bays": 2}]:
        problems.append(f"Demo route 34 to 28 changed: {route and route['spoken_english']}")
    route = routing.directions(store_map, grid, "34", "12")
    steps = route["steps"] if route else []
    if [s["turn"] for s in steps] != ["right"] * 3 or [s["bays"] for s in steps] != [3, 2, 3]:
        problems.append(f"Demo route 34 to 12 changed: {route and route['spoken_english']}")
    return problems


def render(store_map: dict, displays: list[dict]) -> str:
    """JSON with the map on one line and one display per line."""
    line = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    rows = ",\n".join(f"    {line(d)}" for d in displays)
    return f'{{\n  "map": {line(store_map)},\n  "displays": [\n{rows}\n  ]\n}}\n'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--layout", required=True, type=Path, help="layout.json from the layout helper")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--dry-run", action="store_true", help="check and print, write nothing")
    parser.add_argument("--force", action="store_true", help="write even when the check finds problems")
    args = parser.parse_args()

    from app.systems.catalog import get_catalog

    layout = json.loads(args.layout.read_text(encoding="utf-8"))
    products = asyncio.run(get_catalog().list_products())
    stock = json.loads(INVENTORY.read_text(encoding="utf-8")).get("stock", {}) if INVENTORY.exists() else {}
    current = json.loads(args.out.read_text(encoding="utf-8"))["displays"] if args.out.exists() else []
    demo = [d for d in current if d["id"] in DEMO_IDS]
    if len(demo) != len(DEMO_IDS):
        print(f"ERROR: {args.out} must hold the demo displays {', '.join(DEMO_IDS)}.")
        return 1

    store_map, displays, dropped = build(layout, products, stock, demo)
    names = {p["sku"]: p["name"] for p in products}
    print(f"Map {store_map['width']} x {store_map['height']}, {len(store_map['walls'])} walls, "
          f"{len(store_map['zones'])} zones")
    print(f"{len(displays)} displays ({len(demo)} demo, {len(displays) - len(demo)} new):")
    for d in displays:
        print(f"  {d['id']:>3}  {d['cell']!s:<9} {d['facing']}  {d['sku']:<20} {d['name']}  [{d['zone']}]"
              f"  {names.get(d['sku'], '?')}")
    counts: dict[str, int] = {}
    for d in displays:
        counts[d["name"].split(" display")[0]] = counts.get(d["name"].split(" display")[0], 0) + 1
    print("Per kind: " + ", ".join(f"{k} {n}" for k, n in counts.items()))
    if dropped:
        print(f"{len(dropped)} slots dropped (could not be filled):")
        for slot, reason in dropped:
            print(f"  slot {slot['id']} {slot['cell']} {slot['category']}: {reason}")
    problems = validate(store_map, displays, {p["sku"] for p in products})
    if problems:
        print(f"VALIDATION: {len(problems)} problems")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("VALIDATION: ok (all rules hold, every display reachable, demo routes 34 to 28 and 34 to 12 unchanged)")
    if args.dry_run:
        print("Dry run: nothing written.")
        return 1 if problems else 0
    if problems and not args.force:
        print(f"Not written. Fix the layout, or use --force to write {args.out} anyway.")
        return 2
    args.out.write_text(render(store_map, displays), encoding="utf-8")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
