"""The shopper tools on the real mock systems and services (memory data store, no network)."""

import re
from types import SimpleNamespace

import pytest
from google.adk.tools import FunctionTool

from app.services import help_requests, knowledge, planogram, visits
from app.store import tools
from app.store.docstore import reset_docstore, use_memory_docstore
from app.systems import get_systems

CODE = re.compile(r"^SA-[A-Z0-9]{4}$")
REP = {"email": "rep@example.com", "name": "Rep", "role": "rep", "via": "web"}


@pytest.fixture(autouse=True)
async def store(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_DATA_STORE", raising=False)
    memory = use_memory_docstore()
    await planogram.ensure_seeded()
    await knowledge.ensure_seeded()
    yield memory
    reset_docstore()


def context(display_id="34", session_id="s1"):
    return SimpleNamespace(
        state={"display_id": display_id}, session=SimpleNamespace(id=session_id)
    )


def skus(result):
    return [p["sku"] for p in result["products"]]


# ------------------------------------------------------------------ search


async def test_best_laptop_under_budget_leaves_out_the_expensive_ones():
    result = await tools.search_products("best laptop under 45000")
    assert result["status"] == "ok"
    assert result["products"]
    assert all(p["category"] == "laptop" for p in result["products"])
    assert all(p["price_inr"] <= 45000 for p in result["products"])
    assert "LT-TAVSTD16-32-1TB" not in skus(result)  # 1,24,990
    assert result["filters"]["max_price"] == 45000
    # "best" puts the most capable in-stock laptop in the budget first
    prices = [p["price_inr"] for p in result["products"] if p["in_stock"]]
    assert prices == sorted(prices, reverse=True)


async def test_best_under_budget_without_a_number_still_answers():
    result = await tools.search_products("best laptop under budget")
    assert result["status"] == "ok"
    assert result["filters"]["use_case"] is None


async def test_fridge_under_25000():
    result = await tools.search_products("fridge under 25000")
    assert result["status"] == "ok"
    assert set(skus(result)) == {"RF-TAVIRA-190", "RF-TAVIRA-215"}
    assert all(p["category"] == "refrigerator" for p in result["products"])


async def test_a_use_case_does_not_hide_models_inside_the_budget():
    """"Family" fridges are the big ones, but the shopper's budget is the hard limit."""
    result = await tools.search_products(
        category="fridge", max_price=25000, use_case="large family"
    )
    assert result["status"] == "ok"
    assert set(skus(result)) == {"RF-TAVIRA-190", "RF-TAVIRA-215"}
    assert "only match the budget" in result["message"]


@pytest.mark.parametrize(
    ("said", "category"),
    [
        ("fridge", "refrigerator"),
        ("Refrigerator", "refrigerator"),
        ("AC", "ac"),
        ("air conditioner", "ac"),
        ("washing machine", "washing_machine"),
        ("mobile", "phone"),
        ("smartphone", "phone"),
        ("television", "tv"),
        ("laptops", "laptop"),
    ],
)
async def test_category_aliases(said, category):
    result = await tools.search_products(category=said, limit=8)
    assert result["status"] == "ok"
    assert {p["category"] for p in result["products"]} == {category}


async def test_budget_words_in_several_forms():
    assert (await tools.search_products("tv below 30k"))["filters"]["max_price"] == 30000
    assert (await tools.search_products("laptop within Rs 50,000"))["filters"]["max_price"] == 50000
    assert (await tools.search_products("tv up to 1.5 lakh"))["filters"]["max_price"] == 150000
    # a screen size or a "4k" label is not a budget
    assert (await tools.search_products("55 inch 4k tv"))["filters"]["max_price"] is None


async def test_unknown_category_gives_a_clear_empty_result():
    result = await tools.search_products(category="drone")
    assert result["status"] == "not_found"
    assert "does not sell drone" in result["message"]
    assert "laptop" in result["categories"]
    assert "products" not in result
    again = await tools.search_products("buy a drone")
    assert again["status"] == "not_found"


async def test_nothing_asked_means_ask_more():
    result = await tools.search_products()
    assert result["status"] == "needs_detail"
    assert result["retryable"] is True


async def test_demo_budget_search_keeps_the_display_34_laptop_first():
    result = await tools.search_products(
        category="laptop", max_price=40000, use_case="study"
    )
    first = result["products"][0]
    assert first["sku"] == "CB-ASTER14-8"
    assert first["on_display"] == "34"
    assert first["price_inr"] == 36990
    assert first["in_stock"] is True
    assert "8 GB" in first["summary"]


async def test_demo_gaming_laptop_is_on_display_28():
    result = await tools.search_products(use_case="gaming", category="laptop")
    assert result["products"][0]["sku"] == "LT-VOLT-G15"
    assert result["products"][0]["on_display"] == "28"
    tv = await tools.search_products("nimbus 55")
    assert tv["products"][0]["sku"] == "TV-NIMBUS-55"
    assert tv["products"][0]["on_display"] == "12"


async def test_nothing_in_budget_offers_the_closest_options():
    result = await tools.search_products(category="laptop", use_case="gaming", max_price=20000)
    assert result["status"] == "not_found"
    assert result["closest"]
    assert "products" not in result
    assert result["closest"][0]["price_inr"] > 20000


async def test_use_case_not_in_category_says_so():
    result = await tools.search_products(category="refrigerator", use_case="gaming")
    assert result["status"] == "not_found"
    assert result["closest"]
    assert "closest" in result["message"]


async def test_in_stock_comes_before_out_of_stock_and_shows_the_arrival():
    result = await tools.search_products(category="tv", max_price=30000, limit=8)
    flags = [p["in_stock"] for p in result["products"]]
    assert flags == sorted(flags, reverse=True)
    sold_out = next(p for p in result["products"] if p["sku"] == "TV-NIMBUS-43")
    assert sold_out["in_stock"] is False
    assert sold_out["available_now"] == 0
    assert sold_out["next_arrival"]["qty"] == 6


async def test_brand_ram_and_limit_filters():
    result = await tools.search_products(category="laptop", brand="aster", limit=2)
    assert len(result["products"]) == 2
    assert all(p["brand"] == "Aster" for p in result["products"])
    big = await tools.search_products(category="laptop", min_ram_gb=32, limit=8)
    assert big["products"]
    assert all(p["price_inr"] >= 86990 for p in big["products"])


async def test_list_products_in_category_for_staff():
    result = await tools.list_products_in_category("fridge")
    assert result["total"] == 6
    prices = [p["price_inr"] for p in result["products"]]
    assert prices == sorted(prices)
    assert (await tools.list_products_in_category("sofa"))["status"] == "not_found"


# ------------------------------------------------------------------ details, stock, offers


async def test_product_details_has_specs_offers_and_stock():
    result = await tools.get_product_details("cb-aster14-8")
    assert result["sku"] == "CB-ASTER14-8"
    assert result["price_inr"] == 36990
    assert result["specs"]["ram"] == "8 GB LPDDR5"
    assert result["on_display"] == "34"
    assert result["stock"]["in_stock"] is True
    hdfc = next(c for c in result["offers"] if c["bank"] == "HDFC")
    assert hdfc["effective_price_inr"] == 34990


async def test_unknown_sku_is_a_plain_not_found():
    for call in (
        tools.get_product_details("NOPE-1"),
        tools.check_stock("NOPE-1"),
        tools.get_offers("NOPE-1"),
        tools.get_directions(sku="NOPE-1", tool_context=context()),
    ):
        result = await call
        assert result["status"] == "not_found"
        assert "search_products" in result["message"]


async def test_stock_in_plain_facts():
    result = await tools.check_stock("CB-ASTER14-16")
    assert result["status"] == "ok"
    assert result["available_now"] == 3
    assert result["on_shelf"] == 0
    assert result["in_stockroom"] == 3
    assert result["in_warehouse"] == 4
    assert result["incoming"] == 5
    assert result["next_arrival"]["qty"] == 5
    assert "3 ready to buy now" in result["message"]
    assert "arriving on" in result["message"]
    assert "Do not promise" in result["message"]


async def test_stock_none_ready_but_an_arrival_date():
    result = await tools.check_stock("AC-CALDEN-2T5W")
    assert result["available_now"] == 0
    assert result["in_stock"] is False
    assert result["next_arrival"]["qty"] == 6
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", result["next_arrival"]["date"])
    assert result["message"].startswith("None is ready to buy right now.")
    assert "6 arriving on" in result["message"]
    assert "(in 2 days)" in result["message"]


async def test_stock_with_nothing_at_all_says_so():
    # No inbound order and no stock anywhere is not in the demo data, so build it.
    inventory = get_systems().inventory
    await inventory.reserve("CB-ASTER14-8", 10, "ref-all")
    result = await tools.check_stock("CB-ASTER14-8")
    assert result["available_now"] == 0
    assert result["on_hold"] == 10
    assert "Offer to call a rep" in result["message"]


async def test_demo_offer_numbers_on_display_34():
    result = await tools.get_offers("CB-ASTER14-8", "HDFC")
    assert result["status"] == "ok"
    assert result["name"].startswith("Aster Chromebook 14")
    assert result["list_price_inr"] == 36990
    card = result["cards"][0]
    assert card["bank"] == "HDFC"
    assert card["effective_price_inr"] == 34990
    assert {"months": 6, "monthly_inr": 5832} in card["no_cost_emi"]
    assert card["terms"]
    assert card["valid_till"]


async def test_demo_16_gb_under_hdfc():
    card = (await tools.get_offers("CB-ASTER14-16", "hdfc"))["cards"][0]
    assert card["effective_price_inr"] == 39990
    monthly = {e["months"]: e["monthly_inr"] for e in card["no_cost_emi"]}
    assert monthly == {3: 13330, 6: 6665, 9: 4444}


async def test_offers_for_all_banks_and_unknown_bank():
    every = await tools.get_offers("CB-ASTER14-8")
    banks = [c["bank"] for c in every["cards"]]
    assert "HDFC" in banks
    assert len(banks) > 1
    none = await tools.get_offers("CB-ASTER14-8", "Nowhere Bank")
    assert none["status"] == "no_offers"
    assert none["list_price_inr"] == 36990


async def test_expired_campaign_never_shows():
    tablet = await tools.get_offers("TB-NYRAREAD10-6-256", "HDFC")
    titles = " ".join(c["offer"] for c in tablet.get("cards", []))
    assert "ended" not in titles


# ------------------------------------------------------------------ directions


async def test_directions_from_the_current_display():
    result = await tools.get_directions(to_display="28", tool_context=context("34"))
    assert result["status"] == "ok"
    assert result["steps"] == [{"turn": "right", "bays": 2}]
    assert result["to_display"] == "28"
    assert "Display 28" in result["spoken_english"]
    assert result["to_product"].startswith("Volt")


async def test_directions_around_the_wall_and_to_a_product():
    result = await tools.get_directions(sku="TV-NIMBUS-55", tool_context=context("34"))
    assert [s["bays"] for s in result["steps"]] == [3, 2, 3]
    named = await tools.get_directions(to_display="Display 12", from_display="34")
    assert named["steps"] == result["steps"]


async def test_directions_errors():
    here = await tools.get_directions(to_display="34", tool_context=context("34"))
    assert here["status"] == "ok"
    assert "spoken_english" not in here
    missing = await tools.get_directions(to_display="99", tool_context=context("34"))
    assert missing["status"] == "not_found"
    assert "rep" in missing["message"]
    lost = await tools.get_directions(to_display="28", tool_context=context(""))
    assert lost["status"] == "not_found"
    not_shown = await tools.get_directions(
        sku="PH-ZENOR-Z3-4-64", tool_context=context("34")
    )
    assert not_shown["status"] == "not_displayed"
    empty = await tools.get_directions(tool_context=context("34"))
    assert empty["status"] == "invalid"


# ------------------------------------------------------------------ checkout and orders


async def test_checkout_needs_a_clear_yes():
    result = await tools.start_checkout("CB-ASTER14-8", tool_context=context())
    assert result["status"] == "needs_confirmation"
    assert result["retryable"] is True


async def test_checkout_success_with_the_hdfc_offer():
    before = (await tools.check_stock("CB-ASTER14-8"))["available_now"]
    ctx = context("34", "s-ok")
    result = await tools.start_checkout(
        "CB-ASTER14-8", bank="HDFC", customer_confirmed=True, tool_context=ctx
    )
    assert result["status"] == "ok"
    assert CODE.match(result["checkout_code"])
    assert result["code_spoken"].startswith("S A dash ")
    assert result["subtotal_inr"] == 36990
    assert result["discount_inr"] == 2000
    assert result["total_inr"] == 34990
    assert result["discounts"][0]["bank"] == "HDFC"
    assert {"months": 6, "monthly_inr": 5832} == {
        k: v for k, v in next(e for e in result["emi"] if e["months"] == 6).items()
        if k in ("months", "monthly_inr")
    }
    assert result["pay_at"] == "the billing counter"
    assert "only at the billing counter" in result["message"]
    assert result["expires_at"] > 0
    assert (await tools.check_stock("CB-ASTER14-8"))["available_now"] == before - 1

    order = await get_systems().orders.get_order(result["checkout_code"])
    assert order["session_id"] == "s-ok"
    assert order["display_id"] == "34"
    assert order["channel"] == "voice"
    assert order["status"] == "pending_payment"


async def test_repeating_the_same_checkout_gives_the_same_code_and_one_hold():
    ctx = context()
    first = await tools.start_checkout(
        "CB-ASTER14-8", bank="HDFC", customer_confirmed=True, tool_context=ctx
    )
    available = (await tools.check_stock("CB-ASTER14-8"))["available_now"]
    again = await tools.start_checkout(
        "cb-aster14-8", bank="hdfc", customer_confirmed=True, tool_context=ctx
    )
    assert again["checkout_code"] == first["checkout_code"]
    assert (await tools.check_stock("CB-ASTER14-8"))["available_now"] == available


async def test_changing_the_card_replaces_the_checkout():
    ctx = context()
    first = await tools.start_checkout(
        "CB-ASTER14-8", bank="HDFC", customer_confirmed=True, tool_context=ctx
    )
    available = (await tools.check_stock("CB-ASTER14-8"))["available_now"]
    second = await tools.start_checkout(
        "CB-ASTER14-8", bank="ICICI", customer_confirmed=True, tool_context=ctx
    )
    assert second["checkout_code"] != first["checkout_code"]
    assert second["discounts"][0]["bank"] == "ICICI"
    # the old hold is released, so only one unit is held
    assert (await tools.check_stock("CB-ASTER14-8"))["available_now"] == available
    old = await tools.check_order(first["checkout_code"])
    assert old["order_status"] == "cancelled"


async def test_checkout_without_a_card_has_no_discount():
    result = await tools.start_checkout(
        "TV-NIMBUS-55", customer_confirmed=True, tool_context=context("12")
    )
    assert result["discount_inr"] == 0
    assert result["total_inr"] == 42990
    named = await tools.start_checkout(
        "LT-VOLT-G15", bank="SBI", customer_confirmed=True, tool_context=context()
    )
    assert "No offer applies" in named["message"]


async def test_checkout_with_two_products_and_a_quantity():
    result = await tools.start_checkout(
        "CB-ASTER14-8",
        quantity=2,
        also_sku="TV-NIMBUS-55",
        customer_confirmed=True,
        tool_context=context(),
    )
    assert result["status"] == "ok"
    assert [(ln["sku"], ln["qty"]) for ln in result["lines"]] == [
        ("CB-ASTER14-8", 2),
        ("TV-NIMBUS-55", 1),
    ]
    assert result["total_inr"] == 2 * 36990 + 42990


async def test_short_stock_is_a_plain_reply_with_the_arrival_date():
    ctx = context()
    result = await tools.start_checkout(
        "CB-ASTER14-16", quantity=5, customer_confirmed=True, tool_context=ctx
    )
    assert result["status"] == "out_of_stock"
    assert result["retryable"] is False
    assert "Only 3 ready right now" in result["message"]
    assert "5 more arrive on" in result["message"]
    assert result["short"][0]["wanted"] == 5
    assert result["short"][0]["available_now"] == 3
    # nothing was held
    assert (await tools.check_stock("CB-ASTER14-16"))["available_now"] == 3

    none = await tools.start_checkout(
        "AC-CALDEN-2T5W", customer_confirmed=True, tool_context=ctx
    )
    assert none["status"] == "out_of_stock"
    assert "None is ready right now" in none["message"]
    assert "6 more arrive on" in none["message"]


async def test_checkout_error_cases():
    ctx = context()
    for bad in (0, -1, "two", 1.5, True, None):
        result = await tools.start_checkout(
            "CB-ASTER14-8", quantity=bad, customer_confirmed=True, tool_context=ctx
        )
        assert result["status"] == "invalid", bad
        assert result["retryable"] is True
    too_many = await tools.start_checkout(
        "CB-ASTER14-8", quantity=50, customer_confirmed=True, tool_context=ctx
    )
    assert too_many["status"] == "invalid"
    unknown = await tools.start_checkout(
        "NOPE-1", customer_confirmed=True, tool_context=ctx
    )
    assert unknown["status"] == "not_found"
    blank = await tools.start_checkout("", customer_confirmed=True, tool_context=ctx)
    assert blank["status"] == "invalid"


async def test_a_session_has_a_checkout_limit():
    ctx = context()
    for sku in ("CB-ASTER14-8", "LT-VOLT-G15", "TV-NIMBUS-55"):
        result = await tools.start_checkout(sku, customer_confirmed=True, tool_context=ctx)
        assert result["status"] == "ok"
    over = await tools.start_checkout(
        "LT-ASTER-S15", customer_confirmed=True, tool_context=ctx
    )
    assert over["status"] == "limit"


async def test_check_order_by_spoken_code_and_through_the_life_of_an_order():
    made = await tools.start_checkout(
        "LT-VOLT-G15", customer_confirmed=True, tool_context=context()
    )
    code = made["checkout_code"]
    spoken = code.replace("-", " ").lower()
    waiting = await tools.check_order(spoken)
    assert waiting["status"] == "ok"
    assert waiting["order_status"] == "pending_payment"
    assert waiting["total_inr"] == 58990
    assert "billing counter" in waiting["message"]
    orders = get_systems().orders
    await orders.mark_paid(waiting["order_id"], "upi", REP)
    assert (await tools.check_order(code))["order_status"] == "paid"
    assert "Paid" in (await tools.check_order(code))["message"]


async def test_check_order_unknown_code():
    result = await tools.check_order("SA-ZZZZ")
    assert result["status"] == "not_found"
    assert (await tools.check_order(""))["status"] == "not_found"


async def test_find_orders_for_staff():
    await tools.start_checkout(
        "LT-VOLT-G15", customer_confirmed=True, tool_context=context("28", "s-find")
    )
    found = await tools.find_orders(status="pending_payment", q="volt")
    assert found["total"] == 1
    assert found["orders"][0]["display_id"] == "28"
    assert found["orders"][0]["items"][0].startswith("1 x ")


# ------------------------------------------------------------------ reps, outcomes, knowledge


async def test_call_rep_creates_a_help_request():
    result = await tools.call_rep(
        "price match", "Budget 40k, Hinglish", context("34", "s-rep")
    )
    assert result["status"] == "ok"
    assert result["message"] == "A rep has been asked to come to this display."
    request = await help_requests.get(result["request_id"])
    assert request["display_id"] == "34"
    assert request["session_id"] == "s-rep"
    assert request["reason"] == "price match"
    assert request["brief"] == "Budget 40k, Hinglish"
    assert request["status"] == "open"
    listed = await help_requests.list_requests(status="open")
    assert [r["id"] for r in listed] == [request["id"]]


async def test_call_rep_needs_a_reason():
    result = await tools.call_rep("  ", "brief", context())
    assert result["status"] == "invalid"
    assert result["retryable"] is True


async def test_record_outcome_reaches_the_visit_services():
    ctx = context("28", "s9")
    await tools.record_outcome("will_think", "gaming laptop", "", ctx)
    done = await tools.record_outcome(
        "left_without_buying", "gaming laptop", "too costly", ctx
    )
    assert done["status"] == "ok"
    latest = (await visits.latest_outcomes(None))["s9"]
    assert latest["type"] == "outcome"
    assert latest["outcome"] == "left_without_buying"
    assert latest["reason"] == "too costly"
    assert latest["wanted"] == "gaming laptop"
    assert latest["display_id"] == "28"
    assert latest["at"] > 0


async def test_record_outcome_rejects_an_unknown_value():
    result = await tools.record_outcome("bought_it", "x", "", context())
    assert result["retryable"] is True
    assert await visits.latest_outcomes(None) == {}


async def test_search_store_knowledge_uses_the_knowledge_service():
    result = await tools.search_store_knowledge("return policy")
    assert result["status"] == "ok"
    assert result["results"]
    assert {"title", "doc_id", "kind", "snippet"} <= set(result["results"][0])
    nothing = await tools.search_store_knowledge("zzzzqqqq")
    assert nothing["status"] == "ok"
    assert nothing["results"] == []
    assert "not sure" in nothing["message"]
    assert tools.search_knowledge is tools.search_store_knowledge


async def test_knowledge_failure_is_a_retryable_reply(monkeypatch):
    async def broken(query, max_results=4):
        raise RuntimeError("down")

    monkeypatch.setattr(knowledge, "search", broken)
    result = await tools.search_store_knowledge("returns")
    assert result["status"] == "error"
    assert result["retryable"] is True


# ------------------------------------------------------------------ the agent and the MCP server


def test_every_agent_tool_makes_a_clean_declaration():
    from app.agent import SHOPPER_TOOLS

    names = []
    for func in SHOPPER_TOOLS:
        declaration = FunctionTool(func)._get_declaration()
        names.append(declaration.name)
        assert "tool_context" not in str(declaration)
    assert names == [
        "search_products",
        "get_product_details",
        "check_stock",
        "get_offers",
        "get_directions",
        "start_checkout",
        "check_order",
        "call_rep",
        "record_outcome",
        "search_store_knowledge",
    ]
    assert "reserve_product" not in names


async def test_display_facts_come_from_the_planogram_and_the_catalogue():
    from app.agent import display_facts, instruction

    facts = await display_facts("34")
    assert facts["sku"] == "CB-ASTER14-8"
    assert facts["price_inr"] == 36990
    assert facts["specs"]["ram"] == "8 GB LPDDR5"
    assert "CB-ASTER14-16" in [v["sku"] for v in facts["other_variants"]]
    assert await display_facts("999") is None

    text = await instruction(SimpleNamespace(state={"display_id": "34"}))
    assert "CB-ASTER14-16" in text
    assert "The store sells:" in text
    assert "washing machine" in text
    assert "billing counter" in text
    unknown = await instruction(SimpleNamespace(state={}))
    assert "The current display is unknown." in unknown

    # a change on the floor shows at the next connection
    manager = {"email": "m@x.com", "name": "M", "role": "manager", "via": "web"}
    await planogram.update_display("34", {"sku": "PH-ZENOR-Z3-4-64"}, manager)
    changed = await display_facts("34")
    assert changed["sku"] == "PH-ZENOR-Z3-4-64"


async def test_mcp_server_lists_the_shopper_tools_and_staff_helpers():
    from app.mcp_server import build_server

    listed = await build_server().list_tools()
    names = [t.name for t in listed]
    assert names == [
        "search_products",
        "get_product_details",
        "check_stock",
        "get_offers",
        "get_directions",
        "start_checkout",
        "check_order",
        "call_rep",
        "record_outcome",
        "search_store_knowledge",
        "list_products_in_category",
        "find_orders",
    ]


async def test_mcp_wrappers_pass_the_display_and_session_as_arguments():
    from app import mcp_server

    route = await mcp_server.get_directions("34", "28")
    assert route["steps"] == [{"turn": "right", "bays": 2}]
    made = await mcp_server.start_checkout(
        [{"sku": "CB-ASTER14-8", "qty": 1}], "HDFC", "34", "mcp-1"
    )
    assert made["total_inr"] == 34990
    order = await get_systems().orders.get_order(made["checkout_code"])
    assert order["session_id"] == "mcp-1"
    rep = await mcp_server.call_rep("34", "price match", "Budget 40k", "mcp-1")
    assert rep["status"] == "ok"
    assert (await mcp_server.record_outcome("34", "will_think", "", "", "mcp-1"))["status"] == "ok"
    bad = await mcp_server.start_checkout([{"sku": "CB-ASTER14-8", "qty": 0}])
    assert bad["status"] == "invalid"
