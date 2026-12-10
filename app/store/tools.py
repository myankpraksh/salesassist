"""Tools the SalesAssist agent calls.

Every result has `status`, `retryable` and `message`, the shape Google's
Gemini Live guide recommends. Numbers come from store data and code only.
"""

import time

from google.adk.tools import ToolContext

from . import pricing, routing
from .repo import active_holds, get_repo

MAX_RESERVATIONS_PER_SESSION = 3


def _ok(message: str = "", **data) -> dict:
    return {"status": "ok", "retryable": False, "message": message, **data}


def _fail(message: str, retryable: bool = False, status: str = "not_found") -> dict:
    return {"status": status, "retryable": retryable, "message": message}


async def _display_of(sku: str) -> str | None:
    for display_id, display in (await get_repo().get_displays()).items():
        if display["sku"] == sku:
            return display_id
    return None


async def _stock(sku: str) -> dict:
    inventory = await get_repo().get_inventory(sku)
    if not inventory:
        return {"available_now": 0, "on_shelf": 0, "in_stockroom": 0, "incoming": 0}
    held = len(active_holds(inventory, time.time()))
    return {
        "available_now": max(inventory["shelf"] + inventory["stockroom"] - held, 0),
        "on_shelf": inventory["shelf"],
        "in_stockroom": inventory["stockroom"],
        "incoming": inventory["incoming"],
    }


async def _summary(product: dict) -> dict:
    return {
        "sku": product["sku"],
        "name": product["name"],
        "price_inr": product["price_inr"],
        "on_display": await _display_of(product["sku"]),
        "available_now": (await _stock(product["sku"]))["available_now"],
    }


async def search_products(
    category: str = "",
    max_price_inr: int = 0,
    use_case: str = "",
    min_ram_gb: int = 0,
) -> dict:
    """Find products in this store by need and budget.

    Args:
        category: "laptop" or "tv". Empty means any.
        max_price_inr: Budget ceiling in rupees. 0 means no limit.
        use_case: One of study, office, browsing, coding, gaming, video editing, movies, sports.
        min_ram_gb: Minimum RAM in GB. 0 means any.
    """
    products = (await get_repo().get_products()).values()
    category = category.strip().lower().rstrip("s")
    use_case = use_case.strip().lower()
    matches = [
        p
        for p in products
        if (not category or p["category"] == category)
        and (not max_price_inr or p["price_inr"] <= max_price_inr)
        and (not use_case or use_case in p["use_cases"])
        and p["ram_gb"] >= min_ram_gb
    ]
    if not matches:
        cheapest = sorted(
            (
                p
                for p in products
                if (not category or p["category"] == category)
                and (not use_case or use_case in p["use_cases"])
            ),
            key=lambda p: p["price_inr"],
        )[:2]
        return {
            **_fail("Nothing matches. Closest options are listed; say so honestly."),
            "closest": [await _summary(p) for p in cheapest],
        }
    matches.sort(key=lambda p: p["price_inr"])
    return _ok(products=[await _summary(p) for p in matches[:4]])


async def get_product_details(sku: str) -> dict:
    """Full specifications of one product, from its spec sheet.

    Args:
        sku: The product SKU, for example CB-ASTER14-16.
    """
    product = await get_repo().get_product(sku)
    if not product:
        return _fail("Unknown SKU. Use search_products to find the right one.")
    return _ok(
        sku=sku,
        name=product["name"],
        price_inr=product["price_inr"],
        mrp_inr=product["mrp_inr"],
        specs=product["specs"],
        source=product["spec_source"],
        on_display=await _display_of(sku),
    )


async def check_stock(sku: str) -> dict:
    """Live stock of a product: shelf, stockroom and incoming.

    Args:
        sku: The product SKU.
    """
    product = await get_repo().get_product(sku)
    if not product:
        return _fail("Unknown SKU. Use search_products to find the right one.")
    return _ok(sku=sku, name=product["name"], **(await _stock(sku)))


async def get_offers(sku: str, bank: str = "") -> dict:
    """Price after each bank card offer, with no-cost EMI. Use for any offer or EMI question.

    Args:
        sku: The product SKU.
        bank: The shopper's bank, for example HDFC. Empty means all banks.
    """
    product = await get_repo().get_product(sku)
    if not product:
        return _fail("Unknown SKU. Use search_products to find the right one.")
    offers, emi = await get_repo().get_offers()
    result = pricing.price_with_offers(
        product["price_inr"], product["category"], offers, emi, bank
    )
    if not result["cards"]:
        return {
            **_fail("No card offer or EMI for this bank on this product."),
            "list_price_inr": product["price_inr"],
        }
    return _ok(sku=sku, name=product["name"], **result)


async def get_directions(display_id: str, tool_context: ToolContext) -> dict:
    """Walking directions from the shopper's current display to another display.

    Args:
        display_id: The display to walk to, for example "28".
    """
    here = tool_context.state.get("display_id")
    displays = await get_repo().get_displays()
    display_id = display_id.strip().lower().removeprefix("display").strip()
    if display_id not in displays:
        return _fail("There is no such display in this store.")
    if here not in displays:
        return _fail("The current display is unknown. Offer to call a rep.")
    if display_id == here:
        return _ok("The shopper is already at this display.")
    route = routing.directions(await get_repo().get_map(), displays, here, display_id)
    if not route:
        return _fail("No walkable route on the map. Offer to call a rep.")
    return _ok(**route)


async def reserve_product(
    sku: str, customer_confirmed: bool, tool_context: ToolContext
) -> dict:
    """Hold one unit for the shopper to buy at the billing counter.

    Args:
        sku: The exact product SKU to hold.
        customer_confirmed: True only after the shopper clearly said yes to reserving this exact model.
    """
    if not customer_confirmed:
        return _fail(
            "Ask the shopper to confirm this exact model first.",
            retryable=True,
            status="needs_confirmation",
        )
    product = await get_repo().get_product(sku)
    if not product:
        return _fail("Unknown SKU. Use search_products to find the right one.")
    reserved = list(tool_context.state.get("reserved_skus") or [])
    if sku not in reserved and len(reserved) >= MAX_RESERVATIONS_PER_SESSION:
        return _fail("Reservation limit reached. Call a rep.", status="limit")
    reservation = await get_repo().reserve(
        sku,
        key=f"{tool_context.session.id}:{sku}",
        details={
            "session_id": tool_context.session.id,
            "display_id": tool_context.state.get("display_id"),
        },
    )
    if not reservation:
        return _fail("Out of stock right now.", status="out_of_stock")
    if sku not in reserved:
        tool_context.state["reserved_skus"] = [*reserved, sku]
    return _ok(
        "Held for 2 hours. Tell the shopper the code; they pay at the billing counter.",
        sku=sku,
        name=product["name"],
        price_inr=product["price_inr"],
        reservation_code=reservation["code"],
    )


async def record_outcome(
    outcome: str, shopper_wanted: str, reason: str, tool_context: ToolContext
) -> dict:
    """Note for the store manager how this shopper's visit is ending. Never mention it aloud.

    Args:
        outcome: One of bought_or_reserved, will_think, left_without_buying, handed_to_rep.
        shopper_wanted: One short English line on what they were looking for.
        reason: If they did not buy, why, in a few English words, for example "too costly" or "wanted 16 GB on display". Empty if not said. Never guess.
    """
    allowed = {
        "bought_or_reserved",
        "will_think",
        "left_without_buying",
        "handed_to_rep",
    }
    if outcome not in allowed:
        return _fail(f"outcome must be one of {sorted(allowed)}", retryable=True)
    await get_repo().log_event(
        {
            "type": "outcome",
            "display_id": tool_context.state.get("display_id"),
            "session_id": tool_context.session.id,
            "outcome": outcome,
            "wanted": shopper_wanted[:200],
            "reason": reason[:200],
            "at": time.time(),
        }
    )
    return _ok("Noted.")


async def call_rep(reason: str, brief: str, tool_context: ToolContext) -> dict:
    """Ask a store sales rep to come to the shopper.

    Args:
        reason: Short reason, for example "wants price match".
        brief: One or two English lines for the rep: need, budget, products discussed, language.
    """
    await get_repo().create_task(
        {
            "type": "assist",
            "display_id": tool_context.state.get("display_id"),
            "session_id": tool_context.session.id,
            "reason": reason[:200],
            "brief": brief[:600],
            "status": "open",
            "created_at": time.time(),
        }
    )
    return _ok("A rep has been asked to come to this display.")
