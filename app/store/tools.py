"""Tools the SalesAssist shopper agent calls, built on the store systems and our services.

Every result has `status`, `retryable` and `message`, the shape Google's Gemini Live guide
recommends. Prices, stock, offers and routes come only from the systems (catalogue, inventory,
promotions, orders) and the planogram. Nothing here invents a number.

Each tool that needs the session (checkout, rep call, outcome, directions) has a core function
that takes plain `display_id` and `session_id`; the agent tool reads them from the ADK tool
context, and the MCP server (app/mcp_server.py) passes them as arguments.
"""

import logging
import re
import weakref
from datetime import date, datetime

from google.adk.tools import ToolContext

from app.services import help_requests, knowledge, planogram
from app.services.common import ServiceError, new_id, now, system_actor
from app.services.visits import store_tz
from app.store.docstore import get_docstore
from app.systems import get_systems

log = logging.getLogger("salesassist")

MAX_CHECKOUTS_PER_SESSION = 3
AGENT_NAME = "shopper-agent"
OUTCOMES = ("bought_or_reserved", "will_think", "left_without_buying", "handed_to_rep")


# ---------------------------------------------------------------- replies


def _ok(message: str = "", **data) -> dict:
    return {"status": "ok", "retryable": False, "message": message, **data}


def _fail(
    message: str, retryable: bool = False, status: str = "not_found", **data
) -> dict:
    return {"status": status, "retryable": retryable, "message": message, **data}


def _from_error(error: ServiceError, **data) -> dict:
    """A service error as a reply the agent can say."""
    return _fail(
        error.message, retryable=error.code == "invalid", status=error.code, **data
    )


_seeded: weakref.WeakSet = weakref.WeakSet()


async def _ready() -> None:
    """The displays and the floor map exist (seeded once per data store, cheap after that)."""
    store = get_docstore()
    if store in _seeded:
        return
    await planogram.ensure_seeded()
    _seeded.add(store)


# ---------------------------------------------------------------- small helpers


def _norm(text) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def _to_int(value, default: int = 0) -> int:
    try:
        number = int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default
    return max(number, 0)


def _qty(value) -> int | None:
    """A whole number of 1 or more, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and value >= 1 else None


def _today() -> date:
    return datetime.fromtimestamp(now(), store_tz()).date()


def _date_text(iso: str) -> str:
    """'15 December (in 2 days)' for an ISO date."""
    day = date.fromisoformat(iso)
    days = (day - _today()).days
    when = {0: "today", 1: "tomorrow"}.get(days, f"in {days} days" if days > 1 else "")
    text = f"{day.day} {day.strftime('%B')}"
    return f"{text} ({when})" if when else text


def _clock_text(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, store_tz()).strftime("%I:%M %p").lstrip("0")


def _spoken_code(code: str) -> str:
    return " ".join("dash" if ch == "-" else ch for ch in code)


def _clean_display(value) -> str:
    text = str(value or "").strip().lower().lstrip("#")
    text = text.removeprefix("display").strip().lstrip("#").strip()
    return text[:-2] if re.fullmatch(r"\d+\.0", text) else text


async def _product_or_none(sku: str) -> dict | None:
    sku = str(sku or "").strip()
    if not sku:
        return None
    product = await get_systems().catalog.get_product(sku)
    return product if product and product.get("active", True) else None


_NO_SKU = "I could not find that product. Use search_products to find the right one."


# ---------------------------------------------------------------- stock facts


def _stock_facts(stock: dict) -> dict:
    """Plain numbers from a get_stock result."""
    by_type = {loc["type"]: loc["on_hand"] for loc in stock["locations"]}
    inbound = [
        {"qty": i["qty"], "expected_date": i["expected_date"], "status": i["status"]}
        for i in stock["inbound"]
    ]
    arrival = None
    if stock["next_arrival"]:
        arrival = {
            **stock["next_arrival"],
            "text": _date_text(stock["next_arrival"]["date"]),
        }
    ready = stock["available_to_promise"]
    return {
        "in_stock": ready > 0,
        "available_now": ready,
        "on_shelf": by_type.get("sales_floor", 0),
        "in_stockroom": by_type.get("backroom", 0),
        "in_warehouse": by_type.get("warehouse", 0),
        "on_hold": stock["reserved"],
        "incoming": sum(i["qty"] for i in inbound),
        "inbound": inbound,
        "next_arrival": arrival,
    }


def _stock_message(facts: dict) -> str:
    if facts["available_now"] > 0:
        parts = [
            f"{facts['available_now']} ready to buy now: "
            f"{facts['on_shelf']} on the shelf and {facts['in_stockroom']} in the stockroom"
            + (
                f", {facts['on_hold']} on hold for other shoppers."
                if facts["on_hold"]
                else "."
            )
        ]
    else:
        parts = ["None is ready to buy right now."]
    for line in facts["inbound"][:2]:
        parts.append(f"{line['qty']} arriving on {_date_text(line['expected_date'])}.")
    if facts["in_warehouse"]:
        parts.append(
            f"{facts['in_warehouse']} more are at the warehouse, not in this store. "
            "Do not promise them; a rep can say if they can be brought in."
        )
    if not facts["available_now"] and not facts["inbound"] and not facts["in_warehouse"]:
        parts.append("No arrival is on record. Offer to call a rep.")
    return " ".join(parts)


# ---------------------------------------------------------------- search


CATEGORY_WORDS = {
    "laptop": ["laptop", "laptops", "notebook", "notebooks", "chromebook", "chromebooks"],
    "phone": [
        "phone", "phones", "mobile", "mobiles", "smartphone", "smartphones",
        "cell phone", "cellphone", "handset", "mobile phone", "mobile phones",
    ],
    "tv": [
        "tv", "tvs", "television", "televisions", "smart tv", "smart tvs",
        "led tv", "oled tv", "oled", "qled",
    ],
    "audio": [
        "audio", "headphone", "headphones", "earphone", "earphones", "earbuds",
        "earbud", "speaker", "speakers", "headset", "neckband", "bluetooth speaker",
    ],
    "ac": [
        "ac", "acs", "air conditioner", "air conditioners", "air conditioning",
        "split ac", "window ac", "aircon",
    ],
    "refrigerator": [
        "refrigerator", "refrigerators", "fridge", "fridges", "refrigeration",
    ],
    "washing_machine": [
        "washing machine", "washing machines", "washer", "washers", "washing",
        "front load", "top load", "washer dryer",
    ],
    "tablet": ["tablet", "tablets", "tab", "tabs", "ipad"],
    "smartwatch": [
        "smartwatch", "smartwatches", "smart watch", "smart watches", "watch", "watches",
    ],
    "camera": ["camera", "cameras", "dslr", "mirrorless", "action camera"],
}
ALIASES = {
    _norm(word): category for category, words in CATEGORY_WORDS.items() for word in words
}
ALIASES.update({_norm(c): c for c in CATEGORY_WORDS})
PRETTY = {"washing_machine": "washing machines"}
USE_SYNONYMS = {
    "student": "study", "students": "study", "school": "study", "college": "study",
    "homework": "study", "games": "gaming", "game": "gaming", "editing": "video editing",
    "video edit": "video editing", "movie": "movies", "film": "movies",
    "cricket": "sports", "sport": "sports", "work": "office", "wfh": "office",
    "programming": "coding", "developer": "coding", "photos": "photography",
    "photo": "photography", "child": "kids", "children": "kids", "music": "music",
}
STOP_WORDS = set(
    "best good great top a an the for me my i want need looking show find some any to "
    "buy get under below within upto up than less max maximum budget around about of in "
    "with and or please suggest recommend which what is are can you have do your cheap "
    "cheapest affordable rupees rupee rs inr lakh lakhs lac lacs k at most not more one "
    "ones new latest premium powerful value options option price priced cost costing "
    "should i'd would like that this these those it its".split()
)
BEST_WORDS = ("best", "top", "premium", "powerful", "high end", "highest")
BUDGET_CUES = (
    "under", "below", "within", "upto", "up to", "less than", "max", "maximum",
    "budget", "around", "about", "at most", "not more than", "rs", "inr", "for",
)
UNIT_AFTER = ("tv", "uhd", "video", "display", "hdr", "gb", "mp", "inch", "hz", "ton", "l", "kg")
KEY_SPECS = {
    "laptop": ("processor", "ram", "storage", "screen"),
    "phone": ("screen", "ram", "storage", "battery"),
    "tablet": ("screen", "ram", "storage"),
    "tv": ("screen", "refresh", "os"),
    "ac": ("capacity", "type", "energy rating"),
    "refrigerator": ("capacity", "type", "energy rating"),
    "washing_machine": ("capacity", "type", "energy rating"),
    "smartwatch": ("display", "battery"),
    "audio": ("type", "battery"),
    "camera": ("sensor", "video"),
}


def _pretty(category: str) -> str:
    return PRETTY.get(category, category.replace("_", " "))


def _find_category(text: str) -> tuple[str | None, set[str]]:
    """The category named in a text (longest alias wins) and the words that named it."""
    padded = f" {_norm(text)} "
    for alias in sorted(ALIASES, key=len, reverse=True):
        if f" {alias} " in padded:
            return ALIASES[alias], set(alias.split())
    for word in _norm(text).split():
        for form in (word, word.removesuffix("es"), word.removesuffix("s")):
            if form in ALIASES:
                return ALIASES[form], {word}
    return None, set()


def _find_budget(text: str) -> tuple[int, set[str]]:
    """A rupee ceiling from words like 'under 45000', '45k', '1.5 lakh' or 'rs 30,000'."""
    low = re.sub(r"(?<=\d),(?=\d)", "", text.lower().replace("₹", " rs "))
    pattern = re.compile(r"(\d+(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?)?(?![a-z0-9])")
    for found in pattern.finditer(low):
        value = float(found.group(1))
        suffix = found.group(2) or ""
        value *= 100000 if suffix.startswith(("lakh", "lac")) else 1000 if suffix else 1
        before = low[: found.start()].strip()
        after = low[found.end() :].split()[:1]
        cue = any(before.endswith(c) for c in BUDGET_CUES)
        if after and after[0] in UNIT_AFTER and not cue:
            continue
        if (cue and value >= 500) or (not cue and value >= 5000):
            return int(value), {_norm(found.group(0)), found.group(1)}
    return 0, set()


def _find_use_case(text: str, vocabulary: set[str]) -> tuple[str, set[str]]:
    padded = f" {_norm(text)} "
    for phrase in sorted(vocabulary | set(USE_SYNONYMS), key=len, reverse=True):
        if f" {phrase} " in padded:
            return USE_SYNONYMS.get(phrase, phrase), set(phrase.split())
    return "", set()


def _find_brand(text: str, brands: set[str]) -> tuple[str, set[str]]:
    padded = f" {_norm(text)} "
    for brand in brands:
        if f" {brand} " in padded:
            return brand, {brand}
    return "", set()


def _parse_text(text: str, vocabulary: set[str], brands: set[str]) -> dict:
    """Everything a free-text request says: category, budget, use case, brand, 'best'."""
    category, used = _find_category(text)
    budget, used_budget = _find_budget(text)
    use_case, used_use = _find_use_case(text, vocabulary)
    brand, used_brand = _find_brand(text, brands)
    consumed = used | used_budget | used_use | used_brand
    padded = f" {_norm(text)} "
    residual = [
        w
        for w in _norm(text).split()
        if w not in consumed and w not in STOP_WORDS and (len(w) >= 3 or w.isdigit())
    ]
    return {
        "category": category,
        "max_price": budget,
        "use_case": use_case,
        "brand": brand,
        "best": any(f" {w} " in padded for w in BEST_WORDS),
        "residual": residual,
    }


def _use_matches(product: dict, use_case: str) -> bool:
    wanted = _norm(use_case)
    have = [_norm(u) for u in product.get("use_cases", [])]
    return any(wanted == u or wanted in u.split() for u in have)


def _haystack(product: dict) -> str:
    return _norm(
        " ".join(
            [
                product["sku"], product["name"], product["brand"],
                product["category"], product.get("family", ""),
            ]
        )
    )


def _summary_line(product: dict) -> str:
    specs = product.get("specs", {})
    keys = [k for k in KEY_SPECS.get(product["category"], ()) if k in specs]
    values = [str(specs[k]) for k in keys] or [str(v) for v in list(specs.values())[:3]]
    return ", ".join(values)


def _item(product: dict, facts: dict | None, displays: dict[str, str]) -> dict:
    item = {
        "sku": product["sku"],
        "name": product["name"],
        "brand": product["brand"],
        "category": product["category"],
        "price_inr": product["price_inr"],
        "mrp_inr": product["mrp_inr"],
        "summary": _summary_line(product),
        "in_stock": bool(facts and facts["in_stock"]),
        "available_now": facts["available_now"] if facts else 0,
        "on_display": displays.get(product["sku"]),
    }
    if facts and not facts["in_stock"] and facts["next_arrival"]:
        item["next_arrival"] = {
            "date": facts["next_arrival"]["date"],
            "qty": facts["next_arrival"]["qty"],
        }
    return item


async def _display_map() -> dict[str, str]:
    """{sku: display id} for the active displays."""
    await _ready()
    return {
        d["sku"]: str(d["id"]) for d in await planogram.list_displays() if d.get("sku")
    }


async def _items(products: list[dict]) -> list[dict]:
    stock = await get_systems().inventory.get_stock_many([p["sku"] for p in products])
    displays = await _display_map()
    return [
        _item(p, _stock_facts(stock[p["sku"]]) if p["sku"] in stock else None, displays)
        for p in products
    ]


async def search_products(
    query: str = "",
    category: str = "",
    max_price: int = 0,
    use_case: str = "",
    brand: str = "",
    limit: int = 4,
    min_ram_gb: int = 0,
) -> dict:
    """Find products in this store by need and budget. Use it for any recommendation.

    Args:
        query: What the shopper said, for example "best laptop under 45000". Optional when the other fields are filled.
        category: laptop, phone, tv, audio, ac, refrigerator, washing machine, tablet, smartwatch or camera. Aliases such as fridge, mobile, air conditioner work. Empty means any.
        max_price: Budget ceiling in rupees. 0 means no limit.
        use_case: What it is for, for example study, office, gaming, coding, video editing, movies, sports, photography, large family, bedroom.
        brand: A brand name, for example Aster. Empty means any.
        limit: How many results, 1 to 8. Default 4.
        min_ram_gb: Minimum RAM in GB for laptops, phones and tablets. 0 means any.
    """
    await _ready()
    catalog = get_systems().catalog
    products = await catalog.list_products()
    categories = await catalog.categories()
    # "budget" is a phone tag, but "under budget" in a sentence is not a use case.
    vocabulary = {_norm(u) for p in products for u in p.get("use_cases", [])} - {"budget"}
    brands = {_norm(p["brand"]) for p in products}

    parsed = _parse_text(query, vocabulary, brands)
    category_text = str(category or "").strip()
    if category_text:
        from_arg = _parse_text(category_text, vocabulary, brands)
        if not (from_arg["category"] or parsed["category"]):
            return _fail(
                f"This store does not sell {category_text}. "
                f"It sells {', '.join(_pretty(c) for c in categories)}.",
                categories=categories,
            )
        for key in ("category", "use_case", "brand"):
            parsed[key] = from_arg[key] or parsed[key]
        parsed["max_price"] = from_arg["max_price"] or parsed["max_price"]
    chosen = parsed["category"] or ""
    budget = _to_int(max_price) or parsed["max_price"]
    given_use = _norm(use_case)
    use = USE_SYNONYMS.get(given_use, given_use) or parsed["use_case"]
    wanted_brand = _norm(brand) or parsed["brand"]
    ram = _to_int(min_ram_gb)
    limit = min(max(_to_int(limit, 4), 1), 8)
    residual = parsed["residual"]

    if not (chosen or budget or use or wanted_brand or residual):
        return _fail(
            "Ask what the shopper wants to buy and their budget.",
            retryable=True,
            status="needs_detail",
            categories=categories,
        )

    def hits(p: dict) -> int:
        text = _haystack(p)
        return sum(1 for w in residual if w in text)

    pool = [p for p in products if not chosen or p["category"] == chosen]
    if wanted_brand:
        pool = [p for p in pool if wanted_brand in _norm(p["brand"])]
    if ram:
        pool = [p for p in pool if (p.get("ram_gb") or 0) >= ram]
    if not (chosen or wanted_brand or use or budget) and residual:
        pool = [p for p in pool if hits(p)]
    if not pool:
        what = category_text or query or wanted_brand
        return _fail(
            f"Nothing in this store matches {what}. "
            f"It sells {', '.join(_pretty(c) for c in categories)}.",
            categories=categories,
        )

    by_use = [p for p in pool if not use or _use_matches(p, use)]
    matches = [p for p in by_use if not budget or p["price_inr"] <= budget]
    echo = {
        "category": chosen or None,
        "max_price": budget or None,
        "use_case": use or None,
        "brand": wanted_brand or None,
    }

    relaxed_note = ""
    if not matches and use and budget:
        # A use-case tag such as "large family" can rule out every cheap model. The budget
        # is the hard limit, so show what fits it and say the use case was not matched.
        in_budget = [p for p in pool if p["price_inr"] <= budget]
        if in_budget:
            matches = in_budget
            relaxed_note = f" None is made for {use}, so these only match the budget; say so."

    if not matches:
        # Nothing fits. Offer the nearest options and say plainly what was relaxed.
        if by_use:
            nearest = sorted(by_use, key=lambda p: p["price_inr"])[:3]
            message = (
                f"Nothing is within {budget} rupees. The cheapest options cost more; "
                "say so honestly."
            )
        else:
            relaxed = [p for p in pool if not budget or p["price_inr"] <= budget]
            nearest = sorted(relaxed or pool, key=lambda p: p["price_inr"])[:3]
            message = (
                f"Nothing here is made for {use}. These are the closest; say so honestly."
            )
        return {
            **_fail(message, filters=echo),
            "closest": await _items(nearest),
        }

    stock = await get_systems().inventory.get_stock_many([p["sku"] for p in matches])
    best = parsed["best"]

    def order(p: dict) -> tuple:
        ready = stock[p["sku"]]["available_to_promise"] > 0 if p["sku"] in stock else False
        return (
            -hits(p),
            0 if ready else 1,
            -p["price_inr"] if best else p["price_inr"],
            p["sku"],
        )

    matches.sort(key=order)
    shown = matches[:limit]
    return _ok(
        f"{len(matches)} match. Recommend the first one or two; say if one is not in stock now."
        + relaxed_note,
        products=await _items(shown),
        total_matches=len(matches),
        filters=echo,
    )


async def list_products_in_category(
    category: str, max_price: int = 0, limit: int = 20
) -> dict:
    """Every product of one category with price, stock and display, cheapest first.

    Args:
        category: laptop, phone, tv, audio, ac, refrigerator, washing machine, tablet, smartwatch or camera. Aliases work.
        max_price: Budget ceiling in rupees. 0 means no limit.
        limit: How many results, 1 to 50. Default 20.
    """
    catalog = get_systems().catalog
    found, _ = _find_category(category)
    if not found:
        categories = await catalog.categories()
        return _fail(
            f"This store does not sell {category}. "
            f"It sells {', '.join(_pretty(c) for c in categories)}.",
            categories=categories,
        )
    budget = _to_int(max_price)
    products = [
        p
        for p in await catalog.list_products(found)
        if not budget or p["price_inr"] <= budget
    ]
    products.sort(key=lambda p: (p["price_inr"], p["sku"]))
    limit = min(max(_to_int(limit, 20), 1), 50)
    return _ok(
        f"{len(products)} products.",
        category=found,
        products=await _items(products[:limit]),
        total=len(products),
    )


# ---------------------------------------------------------------- one product


async def get_product_details(sku: str) -> dict:
    """Specifications, price, offers and stock summary of one product, from the store systems.

    Args:
        sku: The product SKU, for example CB-ASTER14-16.
    """
    product = await _product_or_none(sku)
    if not product:
        return _fail(_NO_SKU)
    systems = get_systems()
    stock = await systems.inventory.get_stock(product["sku"])
    facts = _stock_facts(stock) if stock else None
    offers = await systems.promotions.offers_for(product["sku"])
    return _ok(
        sku=product["sku"],
        name=product["name"],
        brand=product["brand"],
        category=product["category"],
        price_inr=product["price_inr"],
        mrp_inr=product["mrp_inr"],
        gst_rate_pct=product.get("gst_rate_pct"),
        use_cases=product.get("use_cases", []),
        specs=product["specs"],
        source=product.get("spec_source", ""),
        on_display=(await _display_map()).get(product["sku"]),
        stock=(
            {
                "in_stock": facts["in_stock"],
                "available_now": facts["available_now"],
                "next_arrival": facts["next_arrival"],
                "message": _stock_message(facts),
            }
            if facts
            else None
        ),
        offers=offers["cards"],
    )


async def check_stock(sku: str) -> dict:
    """Live stock of a product: ready now, shelf, stockroom, warehouse and incoming with dates.

    Args:
        sku: The product SKU.
    """
    product = await _product_or_none(sku)
    if not product:
        return _fail(_NO_SKU)
    stock = await get_systems().inventory.get_stock(product["sku"])
    if not stock:
        return _fail("No stock record for this product. Offer to call a rep.")
    facts = _stock_facts(stock)
    return _ok(
        _stock_message(facts),
        sku=product["sku"],
        name=product["name"],
        **facts,
    )


async def get_offers(sku: str, bank: str = "") -> dict:
    """Price after each bank card offer, with no-cost EMI, terms and validity. Use for any offer or EMI question.

    Args:
        sku: The product SKU.
        bank: The shopper's bank, for example HDFC. Empty means all banks.
    """
    product = await _product_or_none(sku)
    if not product:
        return _fail(_NO_SKU)
    result = await get_systems().promotions.offers_for(product["sku"], bank or "")
    if not result["cards"]:
        return _fail(
            "No card offer or EMI for this bank on this product.",
            status="no_offers",
            sku=product["sku"],
            name=product["name"],
            list_price_inr=result["list_price_inr"],
        )
    return _ok(
        "Say the terms only if asked. Offers end on the valid_till date.",
        sku=product["sku"],
        name=product["name"],
        **result,
    )


# ---------------------------------------------------------------- directions


async def _display_name(display_id: str) -> str:
    display = await planogram.get_display(display_id)
    return (await planogram.product_name(display.get("sku"))) or "" if display else ""


async def route(from_display: str, to_display: str = "", sku: str = "") -> dict:
    """Walking steps from one display to another display or to the display of a product."""
    await _ready()
    start = _clean_display(from_display)
    target = _clean_display(to_display)
    if not target and str(sku or "").strip():
        product = await _product_or_none(sku)
        if not product:
            return _fail(_NO_SKU)
        display = await planogram.display_for_sku(product["sku"])
        if not display:
            return _fail(
                f"{product['name']} is not on a display. Offer to call a rep.",
                status="not_displayed",
            )
        target = str(display["id"])
    if not target:
        return _fail(
            "Say which display or product to walk to.", retryable=True, status="invalid"
        )
    if not start:
        return _fail("The current display is unknown. Offer to call a rep.")
    if start == target:
        return _ok("The shopper is already at this display.", to_display=target)
    try:
        result = await planogram.directions(start, target)
    except ServiceError as error:
        return _fail(f"{error.message} Offer to call a rep.", status=error.code)
    return _ok(**result, to_product=await _display_name(target))


async def get_directions(
    to_display: str = "",
    sku: str = "",
    from_display: str = "",
    tool_context: ToolContext | None = None,
) -> dict:
    """Walking directions from the shopper's display to another display, or to where a product is displayed.

    Args:
        to_display: The display to walk to, for example "28". Empty when you give a sku.
        sku: A product SKU, to be walked to the display that shows it.
        from_display: Leave empty: the shopper's current display is used.
    """
    here = from_display or (tool_context.state.get("display_id") if tool_context else "")
    return await route(here or "", to_display, sku)


# ---------------------------------------------------------------- checkout


def _checkout_reply(order: dict, bank: str = "", repeat: bool = False) -> dict:
    code = order["checkout_code"]
    lines = [
        {
            "sku": line["sku"],
            "name": line["name"],
            "qty": line["qty"],
            "unit_price_inr": line["unit_price_inr"],
            "line_total_inr": line["line_total_inr"],
        }
        for line in order["lines"]
    ]
    parts = [
        f"Checkout {code} is ready, total {order['total_inr']} rupees including GST.",
        f"Stock is held until {_clock_text(order['expires_at'])}.",
        "Say the code slowly, one letter or digit at a time.",
        "Payment is only at the billing counter with this code.",
    ]
    if order["discount_inr"]:
        parts.insert(1, f"It includes {order['discount_inr']} rupees off for the {bank} card.")
    elif bank:
        parts.insert(1, f"No offer applies to this basket for {bank}.")
    if repeat:
        parts.insert(0, "This checkout already exists; nothing new was created.")
    return _ok(
        " ".join(parts),
        checkout_code=code,
        code_spoken=_spoken_code(code),
        order_id=order["order_id"],
        order_status=order["status"],
        sku=lines[0]["sku"],
        name=lines[0]["name"],
        quantity=lines[0]["qty"],
        lines=lines,
        subtotal_inr=order["subtotal_inr"],
        discount_inr=order["discount_inr"],
        discounts=order["discounts"],
        total_inr=order["total_inr"],
        price_inr=order["total_inr"],
        gst=order["gst"],
        emi=order["emi"],
        expires_at=order["expires_at"],
        expires_at_text=_clock_text(order["expires_at"]),
        pay_at="the billing counter",
    )


async def _short_stock_reply(lines: list[dict], message: str) -> dict:
    inventory = get_systems().inventory
    catalog = get_systems().catalog
    short = []
    for line in lines:
        stock = await inventory.get_stock(line["sku"])
        facts = _stock_facts(stock) if stock else None
        if facts is None or facts["available_now"] < line["qty"]:
            product = await catalog.get_product(line["sku"])
            short.append(
                {
                    "sku": line["sku"],
                    "name": product["name"] if product else line["sku"],
                    "wanted": line["qty"],
                    "available_now": facts["available_now"] if facts else 0,
                    "next_arrival": facts["next_arrival"] if facts else None,
                }
            )
    arrival = next((s["next_arrival"] for s in short if s["next_arrival"]), None)
    extra = (
        f"{arrival['qty']} more arrive on {arrival['text']}."
        if arrival
        else "No arrival date is on record. Offer to call a rep."
    )
    return _fail(
        f"{message} {extra}", status="out_of_stock", retryable=False, short=short
    )


async def make_checkout(
    lines: list[dict],
    bank: str = "",
    display_id: str = "",
    session_id: str = "",
    state=None,
) -> dict:
    """Start a checkout for one or more products. `state` (a dict-like) keeps a session's
    checkouts, so the same request again returns the same code instead of holding stock twice."""
    wanted: dict[str, int] = {}
    for line in lines or []:
        raw_sku = str((line or {}).get("sku") or "").strip()
        qty = _qty((line or {}).get("qty", (line or {}).get("quantity", 1)))
        if not raw_sku:
            return _fail("Which product? I need its SKU.", True, "invalid")
        if qty is None:
            return _fail(
                "The quantity must be a whole number, 1 or more.", True, "invalid"
            )
        product = await _product_or_none(raw_sku)
        if not product:
            return _fail(_NO_SKU)
        wanted[product["sku"]] = wanted.get(product["sku"], 0) + qty
    if not wanted:
        return _fail("Which product? I need its SKU.", True, "invalid")
    order_lines = [{"sku": s, "qty": q} for s, q in wanted.items()]
    key = "|".join(f"{s}x{q}" for s, q in sorted(wanted.items()))
    bank = str(bank or "").strip()
    orders = get_systems().orders
    actor = system_actor(AGENT_NAME)

    kept = list(state.get("checkouts") or []) if state is not None else []
    active = []
    for entry in kept:
        order = await orders.get_order(entry["order_id"])
        if not order or order["status"] != "pending_payment":
            continue
        if entry["key"] == key:
            if entry.get("bank", "").lower() == bank.lower():
                return _checkout_reply(order, bank, repeat=True)
            try:  # same basket, other card: the new code replaces the old one
                await orders.cancel_order(
                    order["order_id"], "Shopper chose another card", actor
                )
            except ServiceError:
                pass
            continue
        active.append(entry)
    if len(active) >= MAX_CHECKOUTS_PER_SESSION:
        return _fail("Checkout limit reached. Call a rep.", status="limit")

    payment = {"bank": bank, "instrument": "credit_card"} if bank else None
    try:
        order = await orders.create_checkout(
            order_lines,
            payment,
            channel="voice",
            display_id=str(display_id or ""),
            session_id=str(session_id or ""),
        )
    except ServiceError as error:
        if error.code == "conflict":
            return await _short_stock_reply(order_lines, error.message)
        return _from_error(error)
    if state is not None:
        state["checkouts"] = [
            *active,
            {"key": key, "bank": bank, "order_id": order["order_id"]},
        ]
    return _checkout_reply(order, bank)


async def start_checkout(
    sku: str,
    quantity: int = 1,
    bank: str = "",
    customer_confirmed: bool = False,
    also_sku: str = "",
    also_quantity: int = 1,
    tool_context: ToolContext | None = None,
) -> dict:
    """Start a checkout: hold the stock and give the shopper a code to pay at the billing counter.

    Args:
        sku: The exact product SKU.
        quantity: How many units. Default 1.
        bank: The shopper's card bank, for example HDFC, so the best offer is applied. Empty if none.
        customer_confirmed: True only after the shopper clearly said yes to this exact model and quantity.
        also_sku: A second product SKU for the same checkout. Empty if none.
        also_quantity: Units of the second product. Default 1.
    """
    if not customer_confirmed:
        return _fail(
            "Name the exact model and ask the shopper to confirm first.",
            retryable=True,
            status="needs_confirmation",
        )
    items = [{"sku": sku, "qty": quantity}]
    if str(also_sku or "").strip():
        items.append({"sku": also_sku, "qty": also_quantity})
    state = tool_context.state if tool_context else None
    return await make_checkout(
        items,
        bank,
        display_id=state.get("display_id", "") if state is not None else "",
        session_id=tool_context.session.id if tool_context else "",
        state=state,
    )


def _clean_code(code: str) -> str:
    text = re.sub(r"[\s_]+", "", str(code or "").strip().upper())
    if text.startswith("SA") and not text.startswith("SA-"):
        text = "SA-" + text[2:]
    return text


async def check_order(code: str) -> dict:
    """Look up a checkout by its code: waiting for payment, paid, cancelled or expired.

    Args:
        code: The checkout code, for example SA-4K9P.
    """
    order = await get_systems().orders.get_order(_clean_code(code))
    if not order:
        return _fail("I could not find an order with that code. Ask the shopper to repeat it.")
    status = order["status"]
    message = {
        "pending_payment": (
            f"Waiting for payment at the billing counter. Stock is held until "
            f"{_clock_text(order['expires_at'])}."
        ),
        "paid": "Paid. The shopper can collect at the billing counter.",
        "cancelled": "This checkout was cancelled.",
        "expired": "This checkout expired and the stock hold was released. Offer to start a new one.",
    }[status]
    return _ok(
        message,
        checkout_code=order["checkout_code"],
        order_id=order["order_id"],
        order_status=status,
        lines=[
            {"sku": ln["sku"], "name": ln["name"], "qty": ln["qty"], "line_total_inr": ln["line_total_inr"]}
            for ln in order["lines"]
        ],
        discount_inr=order["discount_inr"],
        total_inr=order["total_inr"],
        expires_at=order["expires_at"],
    )


async def find_orders(status: str = "", q: str = "", limit: int = 10) -> dict:
    """Recent orders, newest first, for reps. Read only.

    Args:
        status: pending_payment, paid, cancelled or expired. Empty means any.
        q: Text to match: code, order id, display, SKU or product name.
        limit: How many, 1 to 50. Default 10.
    """
    limit = min(max(_to_int(limit, 10), 1), 50)
    found = await get_systems().orders.list_orders(status=status or "", q=q or "", limit=limit)
    return _ok(
        f"{found['total']} orders.",
        total=found["total"],
        orders=[
            {
                "checkout_code": o["checkout_code"],
                "order_id": o["order_id"],
                "status": o["status"],
                "display_id": o.get("display_id", ""),
                "total_inr": o["total_inr"],
                "items": [f"{ln['qty']} x {ln['name']}" for ln in o["lines"]],
                "created_at": o["created_at"],
                "expires_at": o["expires_at"],
            }
            for o in found["orders"]
        ],
    )


# ---------------------------------------------------------------- reps, outcomes, knowledge


async def send_rep_request(
    display_id: str, session_id: str, reason: str, brief: str
) -> dict:
    """Create a help request for a sales rep (core of call_rep)."""
    try:
        request = await help_requests.create(
            str(display_id or ""),
            str(session_id or ""),
            reason,
            brief,
            system_actor(AGENT_NAME),
        )
    except ServiceError as error:
        return _from_error(error)
    return _ok(
        "A rep has been asked to come to this display.", request_id=request["id"]
    )


async def call_rep(
    reason: str, brief: str, tool_context: ToolContext | None = None
) -> dict:
    """Ask a store sales rep to come to the shopper.

    Args:
        reason: Short reason, for example "wants price match".
        brief: One or two English lines for the rep: need, budget, products discussed, language.
    """
    state = tool_context.state if tool_context else {}
    return await send_rep_request(
        state.get("display_id", ""),
        tool_context.session.id if tool_context else "",
        reason,
        brief,
    )


async def save_outcome(
    display_id: str, session_id: str, outcome: str, shopper_wanted: str, reason: str
) -> dict:
    """Write an outcome event (core of record_outcome). The visits and analytics services read these."""
    if outcome not in OUTCOMES:
        return _fail(f"outcome must be one of {sorted(OUTCOMES)}", retryable=True)
    await get_docstore().set(
        "events",
        new_id("ev-"),
        {
            "type": "outcome",
            "display_id": display_id,
            "session_id": session_id,
            "outcome": outcome,
            "wanted": str(shopper_wanted or "")[:200],
            "reason": str(reason or "")[:200],
            "at": now(),
        },
    )
    return _ok("Noted.")


async def record_outcome(
    outcome: str,
    shopper_wanted: str,
    reason: str,
    tool_context: ToolContext | None = None,
) -> dict:
    """Note for the store manager how this shopper's visit is ending. Never mention it aloud.

    Args:
        outcome: One of bought_or_reserved, will_think, left_without_buying, handed_to_rep.
        shopper_wanted: One short English line on what they were looking for.
        reason: If they did not buy, why, in a few English words, for example "too costly" or "wanted 16 GB on display". Empty if not said. Never guess.
    """
    state = tool_context.state if tool_context else {}
    return await save_outcome(
        state.get("display_id"),
        tool_context.session.id if tool_context else "",
        outcome,
        shopper_wanted,
        reason,
    )


async def search_store_knowledge(query: str) -> dict:
    """Search the store's spec sheets, policies and FAQs. Use it for returns, warranty, delivery and details missing from the display facts. Never for offers.

    Args:
        query: What to look for, in English.
    """
    try:
        found = await knowledge.search(query, max_results=4)
    except Exception:
        log.warning("Knowledge search failed", exc_info=True)
        return _fail(
            "The knowledge search is not available right now. Offer to call a rep.",
            retryable=True,
            status="error",
            results=[],
        )
    if found.get("status") != "ok":
        return _fail(
            found.get("message") or "The knowledge search is not available right now.",
            retryable=bool(found.get("retryable", True)),
            status="error",
            results=[],
        )
    results = found.get("results", [])
    if not results:
        return _ok(
            "Nothing found. Say you are not sure and offer to call a rep.", results=[]
        )
    return _ok("Say which document it came from, briefly.", results=results)


search_knowledge = search_store_knowledge
