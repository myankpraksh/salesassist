#!/usr/bin/env python3
"""Builds the mock catalogue and inventory data for app/systems from the demo seed.

  python scripts/build_mock_systems.py                    the 7 original products only
  python scripts/build_mock_systems.py --fragments DIR    plus every DIR/products-*.json

A fragment is {"products": [...], "inventory": {sku: {"shelf", "stockroom", "incoming"}}}
with the same product fields as app/store/seed.json.

Writes app/systems/mock_data/catalog.json and inventory.json. The output is identical on
every run: random choices come from a generator seeded per SKU. A duplicate SKU, a product
without stock numbers or an unknown category stops the build with an error.
"""

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED_PATH = ROOT / "app/store/seed.json"
OUT_DIR = ROOT / "app/systems/mock_data"

SEED = "salesassist-mock-systems-v1"
STORE_CODE = "STORE-12"
WAREHOUSE_CODE = "DC-HYD-01"
GST_RATE_PCT = 18
PO_YEAR = 2026
PO_START = 4200

# Plausible 8 digit HSN codes per category (mock values for a prototype).
HSN_CODES = {
    "laptop": "84713010",
    "phone": "85171300",
    "tablet": "84713090",
    "tv": "85287219",
    "audio": "85183000",
    "smartwatch": "85176290",
    "camera": "85258900",
    "ac": "84151010",
    "refrigerator": "84181090",
    "washing_machine": "84501190",
}

# Invented supplier names. A brand always ships through the same supplier.
SUPPLIERS = [
    "Meridian Distribution Pvt Ltd",
    "Sagar Electronics Wholesale",
    "Bluepeak Trade Links LLP",
    "Konark Tech Supplies",
    "Anvaya Logistics and Trading",
    "Praxis Channel Partners",
    "Triveni Digital Distributors",
    "Harbor Lane Imports",
]

LOCATIONS = [
    {"location": f"{STORE_CODE}-FLOOR", "name": "Demo Store 12 sales floor", "type": "sales_floor"},
    {"location": f"{STORE_CODE}-BACKROOM", "name": "Demo Store 12 backroom", "type": "backroom"},
    {"location": WAREHOUSE_CODE, "name": "Hyderabad distribution centre", "type": "warehouse"},
]


class BuildError(Exception):
    pass


def rng_for(*parts: str) -> random.Random:
    return random.Random(":".join([SEED, *parts]))


def ean13_check_digit(digits12: str) -> int:
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits12))
    return (10 - total % 10) % 10


def make_gtin(sku: str, taken: set[str]) -> str:
    """Deterministic 13 digit EAN: 890 (India prefix) + 9 digits from the SKU + check digit."""
    attempt = 0
    while True:
        digest = hashlib.sha256(f"{SEED}:gtin:{sku}:{attempt}".encode()).hexdigest()
        body = "890" + f"{int(digest, 16) % 10**9:09d}"
        gtin = body + str(ean13_check_digit(body))
        if gtin not in taken:
            return gtin
        attempt += 1


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_inputs(fragments: Path | None) -> tuple[list[dict], dict]:
    seed = read_json(SEED_PATH)
    products = list(seed["products"])
    stock = dict(seed["inventory"])
    sources = {p["sku"]: "seed.json" for p in products}
    if fragments is not None:
        if not fragments.is_dir():
            raise BuildError(f"fragments folder not found: {fragments}")
        for path in sorted(fragments.glob("products-*.json")):
            data = read_json(path)
            frag_stock = data.get("inventory", {})
            for product in data.get("products", []):
                sku = product.get("sku")
                if not sku:
                    raise BuildError(f"{path.name}: a product has no sku")
                if sku in sources:
                    raise BuildError(f"duplicate SKU {sku}: in {path.name} and in {sources[sku]}")
                if sku not in frag_stock:
                    raise BuildError(f"{path.name}: no inventory entry for {sku}")
                sources[sku] = path.name
                products.append(product)
                stock[sku] = frag_stock[sku]
            unknown = [s for s in frag_stock if s not in sources or sources[s] != path.name]
            if unknown:
                raise BuildError(f"{path.name}: inventory for unknown SKUs {unknown}")
    seen: set[str] = set()
    for product in products:
        if product["sku"] in seen:
            raise BuildError(f"duplicate SKU {product['sku']}")
        seen.add(product["sku"])
    return products, stock


def build_catalog(products: list[dict]) -> dict:
    taken: set[str] = set()
    out = []
    for product in products:
        category = product.get("category")
        if category not in HSN_CODES:
            raise BuildError(f"{product['sku']}: no HSN code for category {category!r}")
        gtin = make_gtin(product["sku"], taken)
        taken.add(gtin)
        out.append(
            {
                **product,
                "gtin": gtin,
                "hsn_code": HSN_CODES[category],
                "gst_rate_pct": GST_RATE_PCT,
                "active": True,
            }
        )
    return {
        "store": {"code": STORE_CODE, "name": "Demo Store 12", "note": "Mock data for a prototype"},
        "products": out,
    }


def check_counts(sku: str, row: dict) -> None:
    for key in ("shelf", "stockroom", "incoming"):
        value = row.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise BuildError(f"{sku}: inventory {key} must be a whole number of 0 or more")


def warehouse_qty(rng: random.Random, price: int) -> int:
    """0 to 40, lower for high value items, zero for some."""
    top = 40 if price < 20000 else 25 if price < 60000 else 8
    if rng.random() < 0.3:
        return 0
    return rng.randint(1, top)


def split_incoming(rng: random.Random, qty: int) -> list[int]:
    if qty >= 2 and rng.random() < 0.5:
        first = rng.randint(1, qty - 1)
        return [first, qty - first]
    return [qty] if qty else []


def build_inventory(products: list[dict], stock: dict) -> dict:
    rows: dict[str, dict] = {}
    lines: list[tuple[str, str, int, int, str]] = []  # sku, supplier, qty, eta, status
    for product in products:
        sku, price = product["sku"], product["price_inr"]
        row = stock[sku]
        check_counts(sku, row)
        rng = rng_for("stock", sku)
        high_value = price >= 60000
        rows[sku] = {
            "floor": row["shelf"],
            "backroom": row["stockroom"],
            "warehouse": warehouse_qty(rng, price),
            "reorder_point": rng.randint(1, 3) if high_value else rng.randint(2, 6),
        }
        supplier = SUPPLIERS[rng_for("supplier", product["brand"]).randrange(len(SUPPLIERS))]
        etas: list[int] = []
        for qty in split_incoming(rng, row["incoming"]):
            eta = rng.randint(1, 14)
            while eta in etas:  # two lines of one SKU never share an arrival day
                eta = rng.randint(1, 14)
            etas.append(eta)
            status = "in_transit" if eta <= 7 and rng.random() < 0.7 else "ordered"
            lines.append((sku, supplier, qty, eta, status))

    # One PO per (supplier, arrival day, status), numbered in a stable order.
    groups: dict[tuple[str, int, str], list[dict]] = {}
    for sku, supplier, qty, eta, status in lines:
        groups.setdefault((supplier, eta, status), []).append({"sku": sku, "qty": qty})
    po_rng = rng_for("po-numbers")
    number = PO_START
    orders = []
    for (supplier, eta, status), po_lines in sorted(groups.items(), key=lambda kv: (kv[1][0]["sku"], kv[0])):
        number += po_rng.randint(1, 9)
        orders.append(
            {
                "po_number": f"PO-{PO_YEAR}-{number:06d}",
                "supplier": supplier,
                "destination": f"{STORE_CODE}-BACKROOM",
                "status": status,
                "expected_in_days": eta,
                "lines": po_lines,
            }
        )
    return {"locations": LOCATIONS, "stock": rows, "purchase_orders": orders}


def dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def build(fragments: Path | None = None, out_dir: Path = OUT_DIR) -> tuple[dict, dict]:
    products, stock = load_inputs(fragments)
    catalog = build_catalog(products)
    inventory = build_inventory(products, stock)
    # Self check: the inbound PO quantities must equal the old "incoming" exactly.
    for sku, row in stock.items():
        total = sum(line["qty"] for po in inventory["purchase_orders"] for line in po["lines"] if line["sku"] == sku)
        if total != row["incoming"]:
            raise BuildError(f"{sku}: PO quantities {total} differ from incoming {row['incoming']}")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "catalog.json").write_text(dump(catalog), encoding="utf-8", newline="\n")
    (out_dir / "inventory.json").write_text(dump(inventory), encoding="utf-8", newline="\n")
    return catalog, inventory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fragments", type=Path, help="folder with products-*.json files")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="output folder (default: app/systems/mock_data)")
    args = parser.parse_args(argv)
    try:
        catalog, inventory = build(args.fragments, args.out)
    except BuildError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(
        f"wrote {len(catalog['products'])} products and {len(inventory['purchase_orders'])} purchase orders to {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
