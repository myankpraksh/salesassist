"""Writes the knowledge documents for the data store from the mock store data.

Run: python3 scripts/build_knowledge.py
"""

import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = json.loads((ROOT / "app/store/seed.json").read_text(encoding="utf-8"))
OUT = ROOT / "knowledge"


def page(name: str, title: str, body: str) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / f"{name}.html").write_text(
        f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head>\n<body>\n"
        f"<h1>{html.escape(title)}</h1>\n"
        f"<p>Demo document with mock data for a prototype.</p>\n{body}\n</body></html>\n",
        encoding="utf-8",
    )


def rows(pairs) -> str:
    cells = "".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in pairs
    )
    return f"<table>{cells}</table>"


for product in SEED["products"]:
    page(
        f"spec-{product['sku'].lower()}",
        f"Spec sheet: {product['name']}",
        f"<p>SKU {product['sku']}. Brand {product['brand']}. "
        f"Good for: {', '.join(product['use_cases'])}.</p>\n"
        + rows((k.replace("_", " "), v) for k, v in product["specs"].items()),
    )

for offer in SEED["offers"]:
    amount = (
        f"Rs {offer['value']} off"
        if offer["type"] == "flat"
        else f"{offer['value']}% off, at most Rs {offer['cap']}"
    )
    emi = [e for e in SEED["emi"] if e["bank"] == offer["bank"]]
    terms = [
        ("Bank", offer["bank"]),
        ("Card type", "Credit card only"),
        ("Benefit", f"Instant discount: {amount}"),
        ("Eligible categories", ", ".join(offer["categories"])),
        ("Minimum spend", f"Rs {offer['min_spend']}"),
        ("Offers per bill", "One bank offer per transaction"),
    ]
    for plan in emi:
        months = ", ".join(str(m) for m in plan["months"])
        terms.append(
            (
                "No-cost EMI",
                f"{months} months on a minimum of Rs {plan['min_spend']} after the "
                "discount. Can be combined with the instant discount.",
            )
        )
    page(f"offer-{offer['id']}", f"Offer terms: {offer['title']}", rows(terms))

page(
    "store-policy",
    "Store policy: reservations and sales reps",
    rows(
        [
            ("Reservation", "A reserved product is held for 2 hours."),
            ("Payment", "Only at the billing counter. Nothing is paid by phone or QR."),
            ("Price match", "Only a sales rep or manager can decide. Call a rep."),
        ]
    ),
)
print(f"Wrote {len(list(OUT.glob('*.html')))} documents to {OUT}")
