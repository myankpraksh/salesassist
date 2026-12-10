"""Offer and EMI maths. Done in code so the model never calculates a price."""

import math


def offer_discount(price: int, category: str, offer: dict) -> int:
    """Rupees the offer takes off this price, or 0 if it does not apply."""
    if category not in offer["categories"] or price < offer["min_spend"]:
        return 0
    if offer["type"] == "flat":
        discount = offer["value"]
    else:
        discount = price * offer["value"] // 100
    return min(discount, offer["cap"], price)


def price_with_offers(
    price: int, category: str, offers: list[dict], emi: list[dict], bank: str = ""
) -> dict:
    """Effective price per bank card, with no-cost EMI where the bank allows it."""
    wanted = bank.strip().upper()
    cards = []
    banks = sorted({o["bank"] for o in offers} | {e["bank"] for e in emi})
    for name in banks:
        if wanted and name.upper() not in wanted and wanted not in name.upper():
            continue
        best_discount, best_title = 0, ""
        for offer in offers:
            if offer["bank"] != name:
                continue
            discount = offer_discount(price, category, offer)
            if discount > best_discount:
                best_discount, best_title = discount, offer["title"]
        effective = price - best_discount
        plans = [
            {"months": months, "monthly_inr": math.ceil(effective / months)}
            for plan in emi
            if plan["bank"] == name and effective >= plan["min_spend"]
            for months in plan["months"]
        ]
        if best_discount or plans:
            cards.append(
                {
                    "bank": name,
                    "discount_inr": best_discount,
                    "effective_price_inr": effective,
                    "offer": best_title,
                    "no_cost_emi": plans,
                }
            )
    cards.sort(key=lambda c: c["effective_price_inr"])
    return {"list_price_inr": price, "cards": cards}
