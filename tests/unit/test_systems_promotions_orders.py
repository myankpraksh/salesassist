"""Promotions engine and orders system (mock external systems, section 4 of the contract)."""

import re
from datetime import timedelta
from typing import ClassVar

import pytest

from app.services import audit
from app.services.common import ServiceError, now, system_actor
from app.store.docstore import get_docstore, reset_docstore, use_memory_docstore
from app.systems import get_systems
from app.systems import orders as orders_module
from app.systems import promotions as promotions_module
from app.systems.catalog import get_catalog
from app.systems.inventory import get_inventory
from app.systems.orders import COLLECTION, get_orders
from app.systems.promotions import get_promotions

REP = {"email": "rep@example.com", "name": "Rep", "role": "rep", "via": "web"}
MANAGER = {"email": "boss@example.com", "name": "Boss", "role": "manager", "via": "web"}
HDFC = {"bank": "HDFC", "instrument": "credit_card"}
CODE = re.compile(r"^SA-[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{4}$")


@pytest.fixture(autouse=True)
def store():
    memory = use_memory_docstore()
    yield memory
    reset_docstore()


class FakeCatalog:
    """Products in categories the demo catalogue may not have, for the new campaigns."""

    PRODUCTS: ClassVar[dict] = {
        "PH-1": ("phone", 40000),
        "PH-CHEAP": ("phone", 12000),
        "AC-1": ("ac", 50000),
        "WATCH-1": ("smartwatch", 9000),
        "TAB-1": ("tablet", 25000),
        "AUD-1": ("audio", 15990),
        "AUD-EDGE": ("audio", 20000),
    }

    async def get_product(self, sku):
        if sku not in self.PRODUCTS:
            return None
        category, price = self.PRODUCTS[sku]
        return {
            "sku": sku,
            "name": f"Test {sku}",
            "category": category,
            "price_inr": price,
            "mrp_inr": price + 1000,
            "gst_rate_pct": 18,
            "active": True,
        }


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(promotions_module, "_catalog", lambda: FakeCatalog())


def card(result, bank):
    return next(c for c in result["cards"] if c["bank"] == bank)


def monthly(plans):
    return {p["months"]: p["monthly_inr"] for p in plans}


# ---------- promotions: pinned demo numbers ----------


async def test_hdfc_on_aster_8_is_34990_with_6_month_emi_5832():
    result = await get_promotions().offers_for("CB-ASTER14-8", "HDFC")
    hdfc = card(result, "HDFC")
    assert result["list_price_inr"] == 36990
    assert hdfc["effective_price_inr"] == 34990
    assert hdfc["discount_inr"] == 2000
    assert {"months": 6, "monthly_inr": 5832} in hdfc["no_cost_emi"]
    assert hdfc["campaign_id"] == "hdfc-laptop"
    assert hdfc["terms"]
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", hdfc["valid_till"])
    assert "HDFC" in hdfc["offer"]


async def test_hdfc_on_aster_16_is_39990_with_pinned_emi():
    hdfc = card(await get_promotions().offers_for("CB-ASTER14-16", "HDFC"), "HDFC")
    assert hdfc["effective_price_inr"] == 39990
    assert monthly(hdfc["no_cost_emi"]) == {3: 13330, 6: 6665, 9: 4444}


async def test_sbi_tv_discount_is_capped_at_3000_and_zero_for_cheaper_tv():
    big = card(await get_promotions().offers_for("TV-NIMBUS-55", "SBI"), "SBI")
    assert big["discount_inr"] == 3000
    assert big["effective_price_inr"] == 42990 - 3000
    assert big["campaign_id"] == "sbi-tv"
    small = card(await get_promotions().offers_for("TV-NIMBUS-43", "SBI"), "SBI")
    assert small["discount_inr"] == 0
    assert small["campaign_id"] is None


async def test_icici_percent_is_capped_and_emi_follows_the_original_plans():
    icici = card(await get_promotions().offers_for("TV-NIMBUS-55", "icici"), "ICICI")
    assert icici["discount_inr"] == 1500
    assert monthly(icici["no_cost_emi"]) == {3: 13830, 6: 6915}


async def test_offers_for_all_banks_is_sorted_and_has_one_card_per_bank():
    result = await get_promotions().offers_for("CB-ASTER14-8")
    prices = [c["effective_price_inr"] for c in result["cards"]]
    banks = [c["bank"] for c in result["cards"]]
    assert prices == sorted(prices)
    assert len(banks) == len(set(banks))
    assert result["cards"][0]["bank"] == "HDFC"


async def test_unknown_sku_is_not_found():
    with pytest.raises(ServiceError) as err:
        await get_promotions().offers_for("NOPE-1")
    assert err.value.code == "not_found"


# ---------- promotions: data and dates ----------


async def test_campaign_and_emi_data_is_complete():
    promos = get_promotions()
    all_campaigns = await promos.list_campaigns(active_only=False)
    active = await promos.list_campaigns()
    assert len(all_campaigns) >= 14
    assert {"hdfc-laptop", "icici-all", "sbi-tv"} <= {c["id"] for c in active}
    assert len(all_campaigns) == len(active) + 2
    for c in all_campaigns:
        assert c["title"].startswith(c["bank"])
        assert 2 <= len(re.findall(r"[.;]", c["terms"])) <= 4
        if c["bank"] in ("Axis", "Kotak") or c["id"].startswith(("hdfc-", "icici-", "sbi-")):
            if c["id"] not in ("hdfc-laptop", "icici-all", "sbi-tv"):
                assert not {"laptop", "tv"} & set(c["categories"])
    from app.systems.promotions import _data

    schemes = _data()["emi_schemes"]
    assert {s["bank"] for s in schemes} >= {"HDFC", "ICICI", "SBI", "Axis", "Kotak"}
    assert next(s for s in schemes if s["bank"] == "HDFC")["months"] == [3, 6, 9]


async def test_expired_and_future_campaigns_never_apply(fake):
    promos = get_promotions()
    ids = {c["id"] for c in await promos.list_campaigns()}
    assert "hdfc-tablet-ended" not in ids
    assert "axis-watch-soon" not in ids
    everything = {c["id"]: c for c in await promos.list_campaigns(active_only=False)}
    assert everything["hdfc-tablet-ended"]["is_active"] is False
    assert everything["axis-watch-soon"]["is_active"] is False

    tablet = card(await promos.offers_for("TAB-1", "HDFC"), "HDFC")
    assert tablet["discount_inr"] == 0  # the ended 2,500 offer does not apply
    quote = await promos.quote([{"sku": "TAB-1", "qty": 1}], {"bank": "HDFC"})
    assert quote["discounts"] == []
    watch = await promos.quote([{"sku": "WATCH-1", "qty": 1}], {"bank": "Axis"})
    assert watch["discounts"] == []


async def test_on_date_moves_the_window(fake):
    promos = get_promotions()
    from app.systems.promotions import _today

    soon = _today() + timedelta(days=20)
    later = _today() + timedelta(days=45)
    on = await promos.quote([{"sku": "WATCH-1", "qty": 1}], {"bank": "Axis"}, on_date=soon)
    assert on["discounts"][0]["campaign_id"] == "axis-watch-soon"
    assert on["discount_inr"] == 900
    over = await promos.quote([{"sku": "WATCH-1", "qty": 1}], {"bank": "Axis"}, on_date=later.isoformat())
    assert over["discounts"] == []


# ---------- promotions: quote ----------


async def test_one_best_bank_offer_per_transaction(fake):
    # Axis has a phone offer (3,000) and an AC offer (10%, up to 7,500): only the best one applies.
    quote = await get_promotions().quote(
        [{"sku": "PH-1", "qty": 1}, {"sku": "AC-1", "qty": 1}], {"bank": "Axis"}
    )
    assert [d["campaign_id"] for d in quote["discounts"]] == ["axis-ac"]
    assert quote["discount_inr"] == 5000
    assert quote["total_inr"] == 90000 - 5000


async def test_quote_two_lines_with_quantity_two():
    quote = await get_promotions().quote(
        [{"sku": "CB-ASTER14-8", "qty": 2}, {"sku": "TV-NIMBUS-55", "qty": 1}], HDFC
    )
    first, second = quote["lines"]
    assert (first["sku"], first["qty"], first["unit_price_inr"], first["line_total_inr"]) == (
        "CB-ASTER14-8",
        2,
        36990,
        73980,
    )
    assert second["line_total_inr"] == 42990
    assert first["mrp_inr"] >= first["unit_price_inr"]
    assert quote["subtotal_inr"] == 116970
    # HDFC's laptop offer is a flat 2,000 per transaction, not per unit; the TV is not eligible.
    assert quote["discount_inr"] == 2000
    assert quote["discounts"][0]["bank"] == "HDFC"
    assert quote["total_inr"] == 114970
    assert quote["currency"] == "INR"
    assert monthly(quote["emi"]) == {3: 38324, 6: 19162, 9: 12775}
    assert {e["bank"] for e in quote["emi"]} == {"HDFC"}


async def test_quantity_can_lift_a_basket_over_the_minimum_spend():
    promos = get_promotions()
    one = await promos.quote([{"sku": "TV-NIMBUS-43", "qty": 1}], {"bank": "SBI"})
    two = await promos.quote([{"sku": "TV-NIMBUS-43", "qty": 2}], {"bank": "SBI"})
    assert one["discount_inr"] == 0
    assert two["discount_inr"] == 3000  # 10% of 57,980 is capped at 3,000


async def test_min_spend_is_checked_on_the_eligible_lines_only():
    # SBI's TV offer needs 40,000 of TVs. A laptop in the basket does not count.
    quote = await get_promotions().quote(
        [{"sku": "TV-NIMBUS-43", "qty": 1}, {"sku": "CB-ASTER14-8", "qty": 1}], {"bank": "SBI"}
    )
    assert quote["subtotal_inr"] == 65980
    assert quote["discount_inr"] == 0


async def test_no_payment_means_no_discount_and_all_banks_emi():
    quote = await get_promotions().quote([{"sku": "CB-ASTER14-8", "qty": 1}])
    assert quote["discounts"] == [] and quote["discount_inr"] == 0
    assert quote["total_inr"] == 36990
    assert {"HDFC", "ICICI", "SBI", "Axis", "Kotak"} <= {e["bank"] for e in quote["emi"]}
    upi = await get_promotions().quote(
        [{"sku": "CB-ASTER14-8", "qty": 1}], {"bank": "", "instrument": "upi"}
    )
    assert upi["emi"] == []


async def test_a_debit_card_gets_no_credit_card_offer():
    quote = await get_promotions().quote(
        [{"sku": "CB-ASTER14-8", "qty": 1}], {"bank": "HDFC", "instrument": "debit_card"}
    )
    assert quote["discount_inr"] == 0
    assert quote["emi"] == []


@pytest.mark.parametrize(
    "lines,payment",
    [
        ([{"sku": "CB-ASTER14-8", "qty": 1}], HDFC),
        ([{"sku": "CB-ASTER14-8", "qty": 3}, {"sku": "TV-NIMBUS-55", "qty": 2}], {"bank": "ICICI"}),
        ([{"sku": "TV-NIMBUS-43", "qty": 5}], {"bank": "SBI"}),
        ([{"sku": "LT-VOLT-G16", "qty": 1}], None),
    ],
)
async def test_gst_adds_up_to_the_total(lines, payment):
    quote = await get_promotions().quote(lines, payment)
    gst = quote["gst"]
    assert gst["rate_pct"] == 18
    assert round(gst["taxable_value_inr"] + gst["total_gst_inr"], 2) == quote["total_inr"]
    assert round(gst["cgst_inr"] + gst["sgst_inr"], 2) == gst["total_gst_inr"]
    assert round(gst["taxable_value_inr"] + gst["cgst_inr"] + gst["sgst_inr"], 2) == quote["total_inr"]
    assert gst["taxable_value_inr"] == round(quote["total_inr"] / 1.18, 2)
    assert abs(gst["cgst_inr"] - gst["sgst_inr"]) <= 0.011


async def test_gst_of_a_known_total():
    quote = await get_promotions().quote([{"sku": "CB-ASTER14-8", "qty": 1}], HDFC)
    assert quote["total_inr"] == 34990
    assert quote["gst"] == {
        "rate_pct": 18,
        "taxable_value_inr": 29652.54,
        "cgst_inr": 2668.73,
        "sgst_inr": 2668.73,
        "total_gst_inr": 5337.46,
    }


async def test_emi_needs_the_payable_amount_to_reach_the_minimum(fake):
    promos = get_promotions()
    # HDFC needs 20,000: 15,990 is below it, 20,000 exactly is enough.
    below = await promos.quote([{"sku": "AUD-1", "qty": 1}], {"bank": "HDFC"})
    assert below["emi"] == []
    exact = await promos.quote([{"sku": "AUD-EDGE", "qty": 1}], {"bank": "HDFC"})
    assert monthly(exact["emi"]) == {3: 6667, 6: 3334, 9: 2223}
    # ICICI needs 30,000: a 25,000 tablet gets no ICICI card at all (no offer, no EMI).
    tab = await promos.offers_for("TAB-1", "ICICI")
    assert tab["cards"] == []
    kotak = await promos.quote([{"sku": "PH-CHEAP", "qty": 1}], {"bank": "Kotak"})
    assert kotak["emi"] and kotak["emi"][0]["processing_fee_inr"] == 199
    assert monthly(kotak["emi"]) == {3: 4000, 6: 2000}
    axis = await promos.quote([{"sku": "PH-CHEAP", "qty": 1}], {"bank": "Axis"})
    assert axis["emi"] == []  # 12,000 is under Axis's 15,000


async def test_emi_minimum_uses_the_price_after_discount():
    # ICICI needs 30,000 after the offer: LT-ASTER-S15 (38,990 - 1,500) is above it.
    icici = card(await get_promotions().offers_for("LT-ASTER-S15", "ICICI"), "ICICI")
    assert icici["effective_price_inr"] == 38990 - 1500
    assert monthly(icici["no_cost_emi"]) == {3: 12497, 6: 6249}


async def test_quote_rejects_empty_and_bad_lines():
    promos = get_promotions()
    for bad in ([], [{"sku": "CB-ASTER14-8", "qty": 0}]):
        with pytest.raises(ServiceError) as err:
            await promos.quote(bad)
        assert err.value.code == "invalid"
    with pytest.raises(ServiceError) as err:
        await promos.quote([{"sku": "NOPE", "qty": 1}])
    assert err.value.code == "not_found"


# ---------- orders ----------


async def atp(sku):
    return (await get_inventory().get_stock(sku))["available_to_promise"]


async def reserved(sku):
    return (await get_inventory().get_stock(sku))["reserved"]


async def make(qty=1, sku="CB-ASTER14-8", **kwargs):
    return await get_orders().create_checkout([{"sku": sku, "qty": qty}], **kwargs)


async def test_checkout_holds_stock_and_creates_a_pending_order():
    before = await atp("CB-ASTER14-8")
    order = await make(2, payment=HDFC, display_id="34", session_id="s1", customer={"name": " Asha "})
    assert await atp("CB-ASTER14-8") == before - 2
    assert await reserved("CB-ASTER14-8") == 2
    assert re.match(r"^ORD-[0-9A-F]{8}$", order["order_id"])
    assert CODE.match(order["checkout_code"])
    assert order["status"] == "pending_payment"
    assert order["channel"] == "voice"
    assert (order["display_id"], order["session_id"]) == ("34", "s1")
    assert order["expires_at"] - order["created_at"] == 2 * 60 * 60
    assert order["subtotal_inr"] == 73980 and order["discount_inr"] == 2000
    assert order["total_inr"] == 71980
    assert order["discounts"][0]["campaign_id"] == "hdfc-laptop"
    assert order["payment"] == {"bank": "HDFC", "instrument": "credit_card"}
    assert order["paid"] is None and order["cancelled"] is None
    assert order["customer"] == {"name": "Asha"}
    assert order["gst"]["rate_pct"] == 18 and order["emi"]
    stored = await get_docstore().get(COLLECTION, order["order_id"])
    assert stored == order


async def test_get_order_by_id_or_code_in_any_letter_case():
    order = await make()
    orders = get_orders()
    assert (await orders.get_order(order["order_id"]))["order_id"] == order["order_id"]
    assert (await orders.get_order(order["order_id"].lower()))["order_id"] == order["order_id"]
    assert (await orders.get_order(order["checkout_code"].lower()))["order_id"] == order["order_id"]
    assert (await orders.get_order(f" {order['checkout_code']} "))["order_id"] == order["order_id"]
    assert await orders.get_order("SA-ZZZZ") is None
    assert await orders.get_order("") is None


async def test_one_checkout_can_hold_several_products():
    orders = get_orders()
    a_before, b_before = await atp("CB-ASTER14-8"), await atp("TV-NIMBUS-55")
    order = await orders.create_checkout(
        [{"sku": "CB-ASTER14-8", "qty": 2}, {"sku": "TV-NIMBUS-55", "qty": 1}], HDFC
    )
    assert await atp("CB-ASTER14-8") == a_before - 2
    assert await atp("TV-NIMBUS-55") == b_before - 1
    assert [line["sku"] for line in order["lines"]] == ["CB-ASTER14-8", "TV-NIMBUS-55"]


async def test_short_stock_is_a_conflict_and_leaves_nothing_held():
    orders = get_orders()
    before = await atp("CB-ASTER14-8")
    with pytest.raises(ServiceError) as err:
        await orders.create_checkout(
            [{"sku": "CB-ASTER14-8", "qty": 1}, {"sku": "TV-NIMBUS-43", "qty": 1}]
        )
    assert err.value.code == "conflict"
    assert "Nimbus 43" in err.value.message
    assert await atp("CB-ASTER14-8") == before
    assert await reserved("CB-ASTER14-8") == 0
    assert (await orders.list_orders())["total"] == 0


async def test_asking_for_more_than_is_ready_names_the_product_and_the_count():
    ready = await atp("CB-ASTER14-16")
    assert ready == 3
    with pytest.raises(ServiceError) as err:
        await make(5, sku="CB-ASTER14-16")
    assert err.value.code == "conflict"
    assert "Aster Chromebook 14 (16 GB" in err.value.message
    assert "3" in err.value.message
    assert await atp("CB-ASTER14-16") == ready


async def test_second_checkout_cannot_take_what_the_first_holds():
    await make(3, sku="CB-ASTER14-16")
    with pytest.raises(ServiceError) as err:
        await make(1, sku="CB-ASTER14-16")
    assert err.value.code == "conflict"


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [{"sku": "CB-ASTER14-8", "qty": 0}],
        [{"sku": "CB-ASTER14-8", "qty": 6}],
        [{"sku": "CB-ASTER14-8", "qty": "2"}],
        [{"sku": "CB-ASTER14-8", "qty": 3}, {"sku": "CB-ASTER14-8", "qty": 3}],
        [{"qty": 1}],
        [
            {"sku": s, "qty": 1}
            for s in (
                "CB-ASTER14-8",
                "CB-ASTER14-16",
                "LT-VOLT-G15",
                "LT-VOLT-G16",
                "LT-ASTER-S15",
                "TV-NIMBUS-55",
                "TV-NIMBUS-43",
            )
        ],
    ],
)
async def test_bad_lines_are_invalid_and_hold_nothing(lines):
    with pytest.raises(ServiceError) as err:
        await get_orders().create_checkout(lines)
    assert err.value.code == "invalid"
    assert await reserved("CB-ASTER14-8") == 0


async def test_unknown_product_is_not_found():
    with pytest.raises(ServiceError) as err:
        await get_orders().create_checkout([{"sku": "NOPE-1", "qty": 1}])
    assert err.value.code == "not_found"


async def test_six_different_products_are_allowed():
    skus = ["CB-ASTER14-8", "LT-VOLT-G15", "LT-VOLT-G16", "LT-ASTER-S15", "TV-NIMBUS-55", "CB-ASTER14-16"]
    order = await get_orders().create_checkout([{"sku": s, "qty": 1} for s in skus])
    assert len(order["lines"]) == 6


async def test_checkout_codes_have_the_right_format_and_are_unique():
    codes = {(await make())["checkout_code"] for _ in range(8)}
    assert len(codes) == 8
    assert all(CODE.match(c) for c in codes)


async def test_a_taken_code_is_never_reused(monkeypatch):
    await get_docstore().set(
        COLLECTION, "ORD-OLD00001", {"order_id": "ORD-OLD00001", "checkout_code": "SA-AAAA"}
    )
    letters = iter("AAAABBBB")
    monkeypatch.setattr(orders_module.secrets, "choice", lambda _alphabet: next(letters))
    order = await make()
    assert order["checkout_code"] == "SA-BBBB"


async def test_expiry_releases_the_stock():
    orders = get_orders()
    before = await atp("CB-ASTER14-8")
    order = await make(2)
    assert await atp("CB-ASTER14-8") == before - 2
    assert await orders.expire_due() == 0  # not due yet
    await get_docstore().update(COLLECTION, order["order_id"], {"expires_at": now() - 1})
    assert await orders.expire_due() == 1
    assert (await orders.get_order(order["order_id"]))["status"] == "expired"
    assert await atp("CB-ASTER14-8") == before
    assert await orders.expire_due() == 0


async def test_an_overdue_order_expires_when_it_is_read():
    orders = get_orders()
    before = await atp("CB-ASTER14-8")
    order = await make()
    await get_docstore().update(COLLECTION, order["order_id"], {"expires_at": now() - 1})
    assert (await orders.get_order(order["checkout_code"]))["status"] == "expired"
    assert await atp("CB-ASTER14-8") == before


async def test_mark_paid_commits_stock_and_is_idempotent():
    orders = get_orders()
    inventory = get_inventory()
    stock = await inventory.get_stock("CB-ASTER14-8")
    on_hand = sum(loc["on_hand"] for loc in stock["locations"] if loc["type"] != "warehouse")
    order = await make(2, payment=HDFC)
    paid = await orders.mark_paid(order["order_id"], "card", REP)
    assert paid["status"] == "paid"
    assert paid["paid"]["method"] == "card" and paid["paid"]["ref"] and paid["paid"]["at"]
    after = await inventory.get_stock("CB-ASTER14-8")
    assert after["reserved"] == 0
    assert sum(loc["on_hand"] for loc in after["locations"] if loc["type"] != "warehouse") == on_hand - 2
    assert after["available_to_promise"] == on_hand - 2

    again = await orders.mark_paid(order["checkout_code"], "upi", REP)  # by code, other method
    assert again["status"] == "paid" and again["paid"] == paid["paid"]
    final = await inventory.get_stock("CB-ASTER14-8")
    assert final["available_to_promise"] == on_hand - 2  # committed once only
    entries = (await audit.list_entries(entity="order"))["entries"]
    assert len(entries) == 1
    assert entries[0]["actor_email"] == REP["email"] and entries[0]["entity_id"] == order["order_id"]


async def test_mark_paid_validates_the_method_and_the_order():
    orders = get_orders()
    order = await make()
    with pytest.raises(ServiceError) as err:
        await orders.mark_paid(order["order_id"], "cheque", REP)
    assert err.value.code == "invalid"
    with pytest.raises(ServiceError) as err:
        await orders.mark_paid("ORD-NOTHERE", "cash", REP)
    assert err.value.code == "not_found"
    assert (await orders.get_order(order["order_id"]))["status"] == "pending_payment"


async def test_a_paid_order_stays_paid_and_cannot_be_cancelled():
    orders = get_orders()
    order = await make()
    await orders.mark_paid(order["order_id"], "cash", MANAGER)
    with pytest.raises(ServiceError) as err:
        await orders.cancel_order(order["order_id"], "changed my mind", REP)
    assert err.value.code == "conflict"
    assert (await orders.get_order(order["order_id"]))["status"] == "paid"


async def test_cancel_releases_stock_and_is_idempotent():
    orders = get_orders()
    before = await atp("CB-ASTER14-8")
    order = await make(3)
    cancelled = await orders.cancel_order(order["order_id"], "Shopper left", REP)
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancelled"]["reason"] == "Shopper left"
    assert await atp("CB-ASTER14-8") == before
    again = await orders.cancel_order(order["order_id"], "other reason", MANAGER)
    assert again["cancelled"] == cancelled["cancelled"]
    assert len((await audit.list_entries(entity="order"))["entries"]) == 1


async def test_a_cancelled_or_expired_order_cannot_be_paid():
    orders = get_orders()
    first = await make()
    await orders.cancel_order(first["order_id"], "no", REP)
    with pytest.raises(ServiceError) as err:
        await orders.mark_paid(first["order_id"], "card", REP)
    assert err.value.code == "conflict"

    before = await atp("CB-ASTER14-8")
    second = await make()
    await get_docstore().update(COLLECTION, second["order_id"], {"expires_at": now() - 1})
    with pytest.raises(ServiceError) as err:
        await orders.mark_paid(second["order_id"], "card", REP)
    assert err.value.code == "conflict"
    assert (await orders.get_order(second["order_id"]))["status"] == "expired"
    assert await atp("CB-ASTER14-8") == before


@pytest.mark.parametrize(
    "actor", [None, {}, {"email": "x@example.com", "role": "viewer"}, {"email": "y", "role": "customer"}]
)
async def test_only_a_rep_or_manager_can_pay_or_cancel(actor):
    orders = get_orders()
    order = await make()
    with pytest.raises(ServiceError) as err:
        await orders.mark_paid(order["order_id"], "card", actor)
    assert err.value.code == "forbidden"
    with pytest.raises(ServiceError) as err:
        await orders.cancel_order(order["order_id"], "x", actor)
    assert err.value.code == "forbidden"
    assert (await orders.get_order(order["order_id"]))["status"] == "pending_payment"
    assert (await audit.list_entries(entity="order"))["total"] == 0


async def test_the_system_actor_may_pay_and_cancel():
    orders = get_orders()
    one, two = await make(), await make()
    assert (await orders.mark_paid(one["order_id"], "upi", system_actor()))["status"] == "paid"
    assert (await orders.cancel_order(two["order_id"], "demo", system_actor()))["status"] == "cancelled"


async def test_list_orders_filters_and_pages():
    orders = get_orders()
    a = await make(sku="CB-ASTER14-8", customer={"name": "Asha Rao"}, display_id="34", session_id="sess-a")
    b = await make(sku="TV-NIMBUS-55", display_id="12")
    c = await make(sku="LT-VOLT-G15", payment=HDFC)
    d = await make(sku="LT-ASTER-S15")
    e = await make(sku="CB-ASTER14-8")
    await orders.mark_paid(b["order_id"], "card", REP)
    await orders.cancel_order(c["order_id"], "no", REP)
    await get_docstore().update(COLLECTION, e["order_id"], {"expires_at": now() - 1})

    everything = await orders.list_orders()
    assert everything["total"] == 5
    stamps = [o["created_at"] for o in everything["orders"]]
    assert stamps == sorted(stamps, reverse=True)
    for status, expected in (
        ("paid", [b]),
        ("cancelled", [c]),
        ("pending_payment", [a, d]),
        ("expired", [e]),
    ):
        found = await orders.list_orders(status=status)
        assert {o["order_id"] for o in found["orders"]} == {o["order_id"] for o in expected}
        assert found["total"] == len(expected)

    assert (await orders.list_orders(q=a["checkout_code"].lower()))["total"] == 1
    assert (await orders.list_orders(q="asha"))["orders"][0]["order_id"] == a["order_id"]
    assert (await orders.list_orders(q="sess-a"))["total"] == 1
    assert (await orders.list_orders(q="nimbus 55"))["total"] == 1  # a product name matches
    assert (await orders.list_orders(q="TV-NIMBUS-55"))["orders"][0]["order_id"] == b["order_id"]
    assert (await orders.list_orders(q="aster"))["total"] == 3
    assert (await orders.list_orders(status="paid", q="aster"))["total"] == 0

    page = await orders.list_orders(limit=2, offset=0)
    rest = await orders.list_orders(limit=2, offset=4)
    middle = await orders.list_orders(limit=2, offset=2)
    assert (page["total"], len(page["orders"]), len(middle["orders"]), len(rest["orders"])) == (5, 2, 2, 1)
    ids = [o["order_id"] for o in page["orders"] + middle["orders"] + rest["orders"]]
    assert ids == [o["order_id"] for o in everything["orders"]]

    assert (await orders.list_orders(since=now() + 100))["total"] == 0
    assert (await orders.list_orders(until=now() + 100))["total"] == 5
    assert (await orders.list_orders(until=now() - 3600))["total"] == 0


async def test_list_orders_expires_overdue_orders_first():
    order = await make()
    await get_docstore().update(COLLECTION, order["order_id"], {"expires_at": now() - 1})
    assert (await get_orders().list_orders(status="expired"))["total"] == 1


async def test_reset_state_clears_orders_and_restores_stock():
    orders = get_orders()
    start = await atp("CB-ASTER14-8")
    paid = await make(2)
    await orders.mark_paid(paid["order_id"], "cash", REP)
    await make(1)
    assert await atp("CB-ASTER14-8") == start - 3
    await orders.reset_state()
    assert (await orders.list_orders())["total"] == 0
    assert await atp("CB-ASTER14-8") == start
    assert await reserved("CB-ASTER14-8") == 0


def test_get_systems_returns_the_four_cached_systems():
    systems = get_systems()
    assert systems.catalog is get_catalog()
    assert systems.inventory is get_inventory()
    assert systems.promotions is get_promotions()
    assert systems.orders is get_orders()
