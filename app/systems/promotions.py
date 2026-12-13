"""Mock promotions engine (bank offers, EMI schemes, GST breakdown).

Campaigns and EMI schemes are hardcoded in mock_data/promotions.json; dates there are offsets
from today. Nothing here is stored: every call is pure maths over that data and the catalogue.

Rules (docs/architecture.md, section 4):
- one bank campaign per transaction, the best one for the shopper;
- a campaign applies to its eligible lines; min_spend is checked on the eligible subtotal;
  the cap is per transaction; campaigns outside their dates never apply;
- EMI needs the payable amount to reach the scheme minimum; monthly = ceil(total / months);
- the GST breakdown is taken out of the GST inclusive total.
"""

import functools
import json
import math
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.common import ServiceError

DATA_PATH = Path(__file__).with_name("mock_data") / "promotions.json"
STORE_TZ = ZoneInfo("Asia/Kolkata")
DEFAULT_INSTRUMENT = "credit_card"
CENT = Decimal("0.01")


@functools.cache
def _data() -> dict:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def _catalog():
    """Looked up at call time so tests can swap the catalogue."""
    from app.systems.catalog import get_catalog

    return get_catalog()


def _today() -> date:
    return datetime.now(STORE_TZ).date()


def _as_date(value) -> date:
    if value is None:
        return _today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise ServiceError("invalid", "The date must look like 2026-12-13.") from err


def _money(value: Decimal) -> float:
    return float(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _bank_matches(wanted: str, name: str) -> bool:
    """Same loose match the old offers code used: "hdfc" and "HDFC Bank" both find HDFC."""
    wanted, name = wanted.strip().upper(), name.upper()
    return not wanted or name in wanted or wanted in name


def _window(campaign: dict, today: date) -> tuple[date, date]:
    return (
        today - timedelta(days=campaign["valid_from_days_ago"]),
        today + timedelta(days=campaign["valid_till_days_ahead"]),
    )


def _is_active(campaign: dict, on: date) -> bool:
    if campaign.get("status", "active") != "active":
        return False
    start, end = _window(campaign, _today())
    return start <= on <= end


def _eligible(campaign: dict, product: dict) -> bool:
    categories, skus = campaign.get("categories") or [], campaign.get("skus") or []
    if categories and product["category"] not in categories:
        return False
    return not skus or product["sku"] in skus


def _discount(campaign: dict, eligible_total: int) -> int:
    """Rupees the campaign takes off the eligible subtotal, or 0 when it does not apply."""
    if eligible_total <= 0 or eligible_total < campaign["min_spend"]:
        return 0
    if campaign["type"] == "flat":
        amount = campaign["value"]
    else:
        amount = eligible_total * campaign["value"] // 100
    if campaign.get("cap") is not None:
        amount = min(amount, campaign["cap"])
    return max(min(amount, eligible_total), 0)


def _instrument_ok(campaign: dict, instrument: str) -> bool:
    allowed = campaign.get("instruments") or []
    return not allowed or instrument in allowed


def _plans(bank: str, payable: int, instrument: str, no_cost_only: bool) -> list[dict]:
    """EMI plans of one bank (or of every bank when bank is "") the payable amount qualifies for."""
    plans = []
    for scheme in _data()["emi_schemes"]:
        if bank and scheme["bank"] != bank:
            continue
        if scheme.get("instrument", DEFAULT_INSTRUMENT) != instrument:
            continue
        if no_cost_only and not scheme["no_cost"]:
            continue
        if payable < scheme["min_spend"]:
            continue
        for months in scheme["months"]:
            plans.append(
                {
                    "bank": scheme["bank"],
                    "months": months,
                    "monthly_inr": math.ceil(payable / months),
                    "no_cost": scheme["no_cost"],
                    "processing_fee_inr": scheme.get("processing_fee_inr", 0),
                    "terms": scheme.get("terms", ""),
                }
            )
    return plans


def _gst(parts: list[tuple[float, int]], total: int) -> dict:
    """GST breakdown of a GST inclusive total. parts = [(rate_pct, net_amount_inr)] adding up to total."""
    taxable = sum(
        (Decimal(net) / (1 + Decimal(str(rate)) / 100) for rate, net in parts),
        Decimal(0),
    )
    taxable = taxable.quantize(CENT, rounding=ROUND_HALF_UP)
    tax = Decimal(total) - taxable
    cgst = (tax / 2).quantize(CENT, rounding=ROUND_HALF_UP)
    sgst = tax - cgst
    rates = {rate for rate, _ in parts}
    if len(rates) == 1:
        rate = rates.pop()
    else:
        rate = _money(tax / taxable * 100) if taxable else 0
    return {
        "rate_pct": int(rate) if float(rate).is_integer() else rate,
        "taxable_value_inr": _money(taxable),
        "cgst_inr": _money(cgst),
        "sgst_inr": _money(sgst),
        "total_gst_inr": _money(tax),
    }


def _split(discount: int, totals: list[int]) -> list[int]:
    """Share a discount over the lines in proportion to their totals (the last line takes the rest)."""
    whole = sum(totals)
    shares, left = [], discount
    for i, amount in enumerate(totals):
        share = left if i == len(totals) - 1 else discount * amount // whole
        shares.append(share)
        left -= share
    return shares


class Promotions:
    """Bank campaigns and EMI schemes over the catalogue."""

    async def ensure_seeded(self) -> None:
        """Nothing to seed: the data is static JSON. Kept so every system has the same call."""
        return None

    async def _product(self, sku: str) -> dict:
        product = await _catalog().get_product(sku)
        if not product or not product.get("active", True):
            raise ServiceError("not_found", f"I could not find a product with the code {sku}.")
        return product

    # ---------- campaigns ----------
    async def list_campaigns(self, active_only: bool = True) -> list[dict]:
        """Campaigns with their real dates. active_only keeps the ones valid today."""
        today = _today()
        found = []
        for campaign in _data()["campaigns"]:
            start, end = _window(campaign, today)
            is_active = _is_active(campaign, today)
            if active_only and not is_active:
                continue
            found.append(
                {
                    **campaign,
                    "categories": list(campaign.get("categories") or []),
                    "skus": list(campaign.get("skus") or []),
                    "instruments": list(campaign.get("instruments") or []),
                    "valid_from": start.isoformat(),
                    "valid_till": end.isoformat(),
                    "is_active": is_active,
                }
            )
        return found

    # ---------- single product ----------
    async def offers_for(self, sku: str, bank: str = "", on_date=None) -> dict:
        """Price after each bank card offer, with no-cost EMI, for one unit of a product.
        Cards are sorted by effective price. A card needs a discount or an EMI plan."""
        product = await self._product(sku)
        on = _as_date(on_date)
        price = product["price_inr"]
        campaigns = [c for c in _data()["campaigns"] if _is_active(c, on)]
        banks = sorted(
            {c["bank"] for c in campaigns} | {s["bank"] for s in _data()["emi_schemes"]}
        )
        cards = []
        for name in banks:
            if not _bank_matches(bank, name):
                continue
            best, best_discount = None, 0
            for campaign in campaigns:
                if campaign["bank"] != name or not _instrument_ok(campaign, DEFAULT_INSTRUMENT):
                    continue
                if not _eligible(campaign, product):
                    continue
                discount = _discount(campaign, price)
                if discount > best_discount:
                    best, best_discount = campaign, discount
            effective = price - best_discount
            plans = _plans(name, effective, DEFAULT_INSTRUMENT, no_cost_only=True)
            if not best_discount and not plans:
                continue
            _, end = _window(best, _today()) if best else (None, None)
            months_seen, no_cost_emi = set(), []
            for plan in plans:
                if plan["months"] not in months_seen:
                    months_seen.add(plan["months"])
                    no_cost_emi.append(
                        {"months": plan["months"], "monthly_inr": plan["monthly_inr"]}
                    )
            cards.append(
                {
                    "bank": name,
                    "discount_inr": best_discount,
                    "effective_price_inr": effective,
                    "offer": best["title"] if best else "",
                    "no_cost_emi": no_cost_emi,
                    "emi_processing_fee_inr": max(
                        (p["processing_fee_inr"] for p in plans), default=0
                    ),
                    "terms": best["terms"] if best else (plans[0]["terms"] if plans else ""),
                    "valid_till": end.isoformat() if end else None,
                    "campaign_id": best["id"] if best else None,
                }
            )
        cards.sort(key=lambda c: c["effective_price_inr"])
        return {"list_price_inr": price, "cards": cards}

    # ---------- basket ----------
    async def quote(self, lines: list[dict], payment: dict | None = None, on_date=None) -> dict:
        """Price a basket. lines = [{sku, qty}], payment = {bank, instrument} or None.
        With a payment bank the best campaign of that bank is applied and only its EMI is
        listed; without one there is no discount and EMI of every bank is listed."""
        if not lines:
            raise ServiceError("invalid", "Add at least one product.")
        on = _as_date(on_date)
        merged: dict[str, int] = {}
        for line in lines:
            qty = line.get("qty", 1)
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                raise ServiceError("invalid", "Quantity must be a whole number of 1 or more.")
            sku = (line.get("sku") or "").strip()
            merged[sku] = merged.get(sku, 0) + qty
        products = {sku: await self._product(sku) for sku in merged}

        out_lines = []
        for sku, qty in merged.items():
            product = products[sku]
            out_lines.append(
                {
                    "sku": product["sku"],
                    "name": product["name"],
                    "qty": qty,
                    "unit_price_inr": product["price_inr"],
                    "mrp_inr": product["mrp_inr"],
                    "line_total_inr": product["price_inr"] * qty,
                }
            )
        subtotal = sum(line["line_total_inr"] for line in out_lines)

        payment = payment or {}
        bank = (payment.get("bank") or "").strip()
        instrument = (payment.get("instrument") or DEFAULT_INSTRUMENT).strip().lower()
        best, best_amount = None, 0
        if bank:
            for campaign in _data()["campaigns"]:
                if not _is_active(campaign, on) or not _bank_matches(bank, campaign["bank"]):
                    continue
                if not _instrument_ok(campaign, instrument):
                    continue
                eligible = sum(
                    line["line_total_inr"]
                    for line in out_lines
                    if _eligible(campaign, products[line["sku"]])
                )
                amount = _discount(campaign, eligible)
                if amount > best_amount:
                    best, best_amount = campaign, amount
        discounts = []
        if best:
            discounts.append(
                {
                    "campaign_id": best["id"],
                    "title": best["title"],
                    "bank": best["bank"],
                    "amount_inr": best_amount,
                }
            )
        total = subtotal - best_amount

        shares = _split(best_amount, [line["line_total_inr"] for line in out_lines])
        parts = [
            (products[line["sku"]].get("gst_rate_pct", 18), line["line_total_inr"] - share)
            for line, share in zip(out_lines, shares, strict=True)
        ]

        if bank:
            plans = [p for p in _plans("", total, instrument, False) if _bank_matches(bank, p["bank"])]
        elif payment:
            plans = []  # a payment without a bank card (cash, UPI) has no EMI
        else:
            plans = _plans("", total, DEFAULT_INSTRUMENT, False)
        emi = [
            {
                "bank": p["bank"],
                "months": p["months"],
                "monthly_inr": p["monthly_inr"],
                "no_cost": p["no_cost"],
                "processing_fee_inr": p["processing_fee_inr"],
            }
            for p in plans
        ]
        return {
            "lines": out_lines,
            "subtotal_inr": subtotal,
            "discounts": discounts,
            "discount_inr": best_amount,
            "total_inr": total,
            "gst": _gst(parts, total),
            "emi": emi,
            "currency": "INR",
        }


@functools.cache
def get_promotions() -> Promotions:
    return Promotions()
