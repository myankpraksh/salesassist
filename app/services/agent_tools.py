"""Tools of the staff agent, shared by the agent in Gemini Enterprise and the web assistant.

Every tool is a plain async function with simple arguments (str, int, bool). They only call
the services in app/services and the systems in app/systems, so roles and audit entries are
enforced in one place, exactly as for the staff web app. No web imports here: this file is
copied to the staff agent (staff/app/services/) by scripts/deploy_staff.sh.

Who is acting: the person is kept in the session state under "staff" (`_actor`).
- Agent Runtime: `authenticate_staff(code)` puts it there (a 6 digit code from the web app).
  The role is read again from the team on every call, and the sign in ends after 8 hours.
- Web assistant: the endpoint puts the signed in person (via "web") there on every message.

Results are dicts with `status`: ok | auth_required | needs_confirmation | error. Writes carry
a one line `summary`. Service errors become {"status": "error", "code", "message", "problems"}.
"""

import functools
import logging
from datetime import date, datetime

from google.adk.tools import ToolContext

from app.services import (
    analytics,
    audit,
    help_requests,
    knowledge,
    planogram,
    team,
    visits,
)
from app.services.common import Actor, ServiceError, now, require_role
from app.store.docstore import get_docstore

log = logging.getLogger("salesassist")

STATE_KEY = "staff"
FAILS_KEY = "staff_bad_codes"
MAX_BAD_CODES = 5
SIGN_IN_SECONDS = 8 * 60 * 60
STORE = {"name": "Demo Store 12", "code": "STORE-12"}
STAFF = ("rep", "manager")
AUTH_MESSAGE = (
    "Ask the person for a 6 digit code from the staff web app (Assistant page) "
    "and call authenticate_staff."
)
KEEP = -1  # "leave as it is" for a whole number argument


class _Reply(Exception):
    """Stops a tool early with a ready answer (not signed in, needs a yes, ...)."""

    def __init__(self, result: dict):
        super().__init__(result.get("message", ""))
        self.result = result


def _error(error: ServiceError) -> dict:
    return {
        "status": "error",
        "code": error.code,
        "message": error.message,
        "problems": list(error.details),
    }


def _fail(code: str, message: str) -> _Reply:
    return _Reply({"status": "error", "code": code, "message": message, "problems": []})


def _safe(fn):
    """Turn service errors into plain answers; the model never sees a stack trace."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except _Reply as reply:
            return reply.result
        except ServiceError as error:
            return _error(error)
        except Exception:
            log.exception("Staff tool %s failed", fn.__name__)
            return {
                "status": "error",
                "code": "failed",
                "message": "Something went wrong on my side. Please try again.",
                "problems": [],
            }

    return wrapper


# ---- who is acting -------------------------------------------------------------------


def _state(tool_context):
    state = getattr(tool_context, "state", None)
    return state if state is not None else {}


def _auth_required(message: str = AUTH_MESSAGE) -> _Reply:
    return _Reply({"status": "auth_required", "message": message})


async def _actor(tool_context, *roles: str) -> Actor:
    """The signed in person, or a stop with auth_required. With roles, also checks the role
    (the services check again; this gives the plain refusal before any question is asked)."""
    state = _state(tool_context)
    person = state.get(STATE_KEY)
    if not person or not person.get("email"):
        raise _auth_required()
    if person.get("via") == "agent":
        if now() > person.get("until", 0):
            state[STATE_KEY] = None
            raise _auth_required("The sign in has ended. " + AUTH_MESSAGE)
        role = await team.role_of(person["email"])
        if not role:
            state[STATE_KEY] = None
            raise _auth_required("This person no longer has access to the staff app.")
        if role != person.get("role"):
            person = {**person, "role": role}
            state[STATE_KEY] = person
    actor: Actor = {
        "email": person["email"],
        "name": person.get("name") or person["email"],
        "role": person.get("role", ""),
        "via": person.get("via", "agent"),
    }
    require_role(actor, *(roles or STAFF))
    return actor


def _need_yes(confirmed: bool, message: str) -> None:
    """Destructive tools: stop with a description until the person has said yes."""
    if not confirmed:
        raise _Reply({"status": "needs_confirmation", "message": message})


def _ok(summary: str, **data) -> dict:
    return {"status": "ok", "summary": summary, **data}


def _when(timestamp) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp, visits.store_tz()).strftime("%Y-%m-%d %H:%M")


def _rupees(value) -> str:
    try:
        return f"Rs {round(float(value)):,}"
    except (TypeError, ValueError):
        return "Rs ?"


def _systems():
    from app.systems import get_systems

    return get_systems()


# ---- date ranges ---------------------------------------------------------------------

RANGE_NAMES = {
    "1d": "today",
    "day": "today",
    "week": "7d",
    "month": "30d",
    "quarter": "90d",
    "everything": "all",
}


def parse_range(range: str = "today", from_date: str = "", to_date: str = ""):
    """today, 7d, 30d, 90d, all, or two dates (from_date, and to_date or today).
    Days are store days. Returns the analytics DateRange (since, until, ...)."""
    preset = (range or "today").strip().lower()
    preset = RANGE_NAMES.get(preset, preset)
    if from_date or to_date:
        if not from_date:
            raise ServiceError("invalid", "Give from_date as well, like 2026-12-01.", ["from_date"])
        preset = "custom"
    return analytics.resolve_range(preset, from_date.strip(), to_date.strip())


# ---- read: people who are not signed in may use these ----------------------------------


@_safe
async def whoami(tool_context: ToolContext = None) -> dict:
    """Who is signed in right now, and with which role. Use it to check before a change."""
    person = _state(tool_context).get(STATE_KEY)
    if not person or not person.get("email"):
        return {"status": "ok", "signed_in": False, "message": "Nobody is signed in. " + AUTH_MESSAGE}
    return {
        "status": "ok",
        "signed_in": True,
        "name": person.get("name", ""),
        "email": person["email"],
        "role": person.get("role", ""),
    }


def _stock_fields(stock: dict | None) -> dict:
    places = {"sales_floor": 0, "backroom": 0, "warehouse": 0}
    for place in (stock or {}).get("locations", []):
        if place.get("type") in places:
            places[place["type"]] += place.get("on_hand", 0)
    return {
        "ready_now": (stock or {}).get("available_to_promise", 0),
        "on_floor": places["sales_floor"],
        "in_backroom": places["backroom"],
        "in_warehouse": places["warehouse"],
        "next_arrival": (stock or {}).get("next_arrival"),
    }


async def _display_of(sku: str) -> dict | None:
    found = await planogram.display_for_sku(sku)
    return {"id": found["id"], "name": found.get("name", "")} if found else None


@_safe
async def search_products(
    query: str = "", category: str = "", max_price: int = 0, tool_context: ToolContext = None
) -> dict:
    """Find products in the catalogue, with price, stock and the display each is on.

    Args:
        query: Words to look for in the name, brand, SKU or use, for example "gaming laptop".
        category: One category, for example "laptop" or "tv". Empty for all.
        max_price: Highest selling price in rupees. 0 means no limit.
    """
    systems = _systems()
    found = await systems.catalog.list_products(category=category or "", q=query or "")
    if max_price and max_price > 0:
        found = [p for p in found if p.get("price_inr", 0) <= max_price]
    total = len(found)
    found = found[:20]
    stock = await systems.inventory.get_stock_many([p["sku"] for p in found])
    products = []
    for p in found:
        display = await _display_of(p["sku"])
        products.append(
            {
                "sku": p["sku"],
                "name": p["name"],
                "brand": p.get("brand", ""),
                "category": p.get("category", ""),
                "price_inr": p.get("price_inr"),
                "mrp_inr": p.get("mrp_inr"),
                "on_display": display["id"] if display else None,
                **_stock_fields(stock.get(p["sku"])),
            }
        )
    return {
        "status": "ok",
        "total": total,
        "shown": len(products),
        "products": products,
        "categories": await systems.catalog.categories(),
    }


@_safe
async def get_product(sku: str, tool_context: ToolContext = None) -> dict:
    """One product with its specs, price, full stock (floor, backroom, warehouse, inbound),
    card offers and the display it is on.

    Args:
        sku: The product code, for example "CB-ASTER14-8".
    """
    systems = _systems()
    product = await systems.catalog.get_product(sku)
    if not product:
        raise ServiceError("not_found", f"No product has the code {sku}.")
    stock = await systems.inventory.get_stock(product["sku"])
    return {
        "status": "ok",
        "product": product,
        "stock": stock,
        "offers": await systems.promotions.offers_for(product["sku"]),
        "display": await _display_of(product["sku"]),
    }


@_safe
async def check_stock(sku: str, tool_context: ToolContext = None) -> dict:
    """How many of a product are ready now, where they are, and when more arrive.

    Args:
        sku: The product code.
    """
    systems = _systems()
    product = await systems.catalog.get_product(sku)
    if not product:
        raise ServiceError("not_found", f"No product has the code {sku}.")
    stock = await systems.inventory.get_stock(product["sku"])
    return {
        "status": "ok",
        "sku": product["sku"],
        "name": product["name"],
        **_stock_fields(stock),
        "inbound": (stock or {}).get("inbound", []),
        "reorder_point": (stock or {}).get("reorder_point"),
    }


def _order_row(order: dict) -> dict:
    return {
        "code": order["checkout_code"],
        "order_id": order["order_id"],
        "status": order["status"],
        "total_inr": order.get("total_inr"),
        "items": ", ".join(f"{line['qty']} x {line['name']}" for line in order.get("lines", [])),
        "channel": order.get("channel", ""),
        "display": order.get("display_id", ""),
        "customer": (order.get("customer") or {}).get("name", ""),
        "created": _when(order.get("created_at")),
    }


@_safe
async def list_orders(
    status: str = "", query: str = "", limit: int = 20, tool_context: ToolContext = None
) -> dict:
    """Orders and checkouts, newest first. Needs sign in.

    Args:
        status: pending_payment, paid, cancelled or expired. Empty for all.
        query: Part of the code, customer name, display or product.
        limit: How many to show, up to 50.
    """
    await _actor(tool_context)
    page = await _systems().orders.list_orders(
        status=status or "", q=query or "", limit=max(1, min(limit, 50))
    )
    return {"status": "ok", "total": page["total"], "orders": [_order_row(o) for o in page["orders"]]}


@_safe
async def get_order(code: str, tool_context: ToolContext = None) -> dict:
    """One order with its lines, discounts, GST, payment and customer. Needs sign in.

    Args:
        code: The checkout code, for example "SA-7K2P", or the order id.
    """
    await _actor(tool_context)
    order = await _systems().orders.get_order(code)
    if not order:
        raise ServiceError("not_found", "I could not find that order.")
    return {"status": "ok", "order": order}


async def _display_view(display: dict) -> dict:
    return {**display, "product": await planogram.product_name(display.get("sku"))}


@_safe
async def list_displays(include_retired: bool = False, tool_context: ToolContext = None) -> dict:
    """The displays on the shop floor: number, product, cell, facing and zone.

    Args:
        include_retired: Also show retired displays.
    """
    displays = await planogram.list_displays(include_retired=include_retired)
    return {"status": "ok", "displays": [await _display_view(d) for d in displays]}


@_safe
async def get_display(display_id: str, tool_context: ToolContext = None) -> dict:
    """One display, retired or not.

    Args:
        display_id: The display number, for example "34".
    """
    display = await planogram.get_display(display_id, include_retired=True)
    if display is None:
        raise ServiceError("not_found", f"Display {display_id} does not exist.")
    return {"status": "ok", "display": await _display_view(display)}


@_safe
async def check_placement(
    display_id: str = "",
    sku: str = "",
    cell_x: int = KEEP,
    cell_y: int = KEEP,
    facing: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Check, without changing anything, whether a display could stand there with that product.
    The problems it lists are in plain words.

    Args:
        display_id: An existing display number. Empty for a new display.
        sku: The product. Empty keeps the display's current product.
        cell_x: Column of the cell. -1 keeps the current one (needed for a new display).
        cell_y: Row of the cell. -1 keeps the current one (needed for a new display).
        facing: N, E, S or W. Empty keeps the current one.
    """
    current = await planogram.get_display(display_id) if display_id else None
    if display_id and current is None:
        raise ServiceError("not_found", f"Display {display_id} is not an active display.")
    if cell_x == KEEP and cell_y == KEEP and current:
        cell = current["cell"]
    elif cell_x == KEEP or cell_y == KEEP:
        raise ServiceError("invalid", "Give both cell_x and cell_y.", ["cell"])
    else:
        cell = [cell_x, cell_y]
    result = await planogram.check_placement(
        display_id or None,
        cell,
        facing.upper() if facing else (current["facing"] if current else ""),
        sku if sku else (current.get("sku") if current else None),
    )
    return {"status": "ok", **result}


@_safe
async def get_floor_map(tool_context: ToolContext = None) -> dict:
    """The floor map: size, walls and zones."""
    return {"status": "ok", "map": await planogram.get_floor_map()}


@_safe
async def list_knowledge(kind: str = "", query: str = "", tool_context: ToolContext = None) -> dict:
    """The knowledge base documents (policies, FAQs, guides, spec sheets), without their text.

    Args:
        kind: policy, faq, guide, spec_sheet or other. Empty for all.
        query: Words that must appear in the title or text.
    """
    docs = await knowledge.list_docs(kind=kind or "", q=query or "")
    return {
        "status": "ok",
        "total": len(docs),
        "docs": [
            {
                "id": d["id"],
                "title": d["title"],
                "kind": d["kind"],
                "chars": len(d.get("body", "")),
                "index_status": d.get("index_status", ""),
                "updated": _when(d.get("updated_at")),
            }
            for d in docs[:50]
        ],
    }


@_safe
async def get_knowledge_doc(doc_id: str, tool_context: ToolContext = None) -> dict:
    """One knowledge document with its full text.

    Args:
        doc_id: The document id from list_knowledge.
    """
    doc = await knowledge.get_doc(doc_id)
    if doc is None:
        raise ServiceError("not_found", f"Document {doc_id} does not exist.")
    return {"status": "ok", "doc": doc}


@_safe
async def search_knowledge(query: str, tool_context: ToolContext = None) -> dict:
    """Search the knowledge base for policies, offer terms and spec details. Name the
    document title you used when you answer.

    Args:
        query: What to look for, in English.
    """
    return await knowledge.search(query, max_results=4)


# ---- read: sign in needed -----------------------------------------------------------


def _request_view(request: dict) -> dict:
    return {
        "id": request["id"],
        "display": request.get("display_id", ""),
        "reason": request.get("reason", ""),
        "brief": request.get("brief", ""),
        "status": request["status"],
        "rep": request.get("rep_name", ""),
        "minutes_ago": max(0, round((now() - request.get("created_at", 0)) / 60)),
        "notes": request.get("notes", []),
    }


@_safe
async def list_requests(
    status: str = "", display_id: str = "", limit: int = 20, tool_context: ToolContext = None
) -> dict:
    """Shoppers' help requests, newest first, with each shopper's brief. Needs sign in.

    Args:
        status: open, accepted, resolved or cancelled, or several with commas such as
            "open,accepted". Empty for all.
        display_id: Only this display. Empty for all.
        limit: How many to show, up to 50.
    """
    await _actor(tool_context)
    found = await help_requests.list_requests(
        status=status or "", display=display_id or "", limit=max(1, min(limit, 50))
    )
    return {"status": "ok", "total": len(found), "requests": [_request_view(r) for r in found]}


@_safe
async def get_request(request_id: str, tool_context: ToolContext = None) -> dict:
    """One help request with its notes. Needs sign in.

    Args:
        request_id: The request id from list_requests.
    """
    await _actor(tool_context)
    found = await help_requests.get(request_id)
    if not found:
        raise ServiceError("not_found", "No such request.")
    return {"status": "ok", "request": _request_view(found)}


@_safe
async def get_activity(
    range: str = "today",
    from_date: str = "",
    to_date: str = "",
    display_id: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Shopper activity in a period: visits, conversations, reservations, rep calls, orders,
    busiest displays, why shoppers did not buy, and what they wanted. Managers only.

    Args:
        range: today, 7d, 30d, 90d or all. Ignored when from_date is given.
        from_date: First day, like 2026-12-01 (store time zone).
        to_date: Last day, like 2026-12-13. Empty means today.
        display_id: Only this display. Empty for the whole store.
    """
    await _actor(tool_context, "manager")
    r = parse_range(range, from_date, to_date)
    data = await analytics.activity(r.preset, from_date.strip(), to_date.strip(), display_id)
    if len(data.get("days", [])) > 14:  # keep long ranges short: only days with something
        data["days"] = [d for d in data["days"] if d.get("visits") or d.get("rep_requests")]
    return {"status": "ok", **data}


@_safe
async def list_visits(
    range: str = "today",
    display_id: str = "",
    outcome: str = "",
    limit: int = 20,
    from_date: str = "",
    to_date: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Shopper visits in a period, newest first, with what they wanted and how it ended.
    Managers only.

    Args:
        range: today, 7d, 30d, 90d or all. Ignored when from_date is given.
        display_id: Only this display. Empty for all.
        outcome: bought_or_reserved, will_think, left_without_buying, handed_to_rep or none
            (no outcome noted). Empty for all.
        limit: How many to show, up to 50.
        from_date: First day, like 2026-12-01.
        to_date: Last day. Empty means today.
    """
    await _actor(tool_context, "manager")
    r = parse_range(range, from_date, to_date)
    found = await visits.list_visits(
        r.since, r.until, display_id or "", outcome or "", max(1, min(limit, 50)), 0
    )
    return {"status": "ok", "range": r.as_dict(), **found}


@_safe
async def list_team(tool_context: ToolContext = None) -> dict:
    """The people who may use the staff app, with role and last sign in. Managers only."""
    await _actor(tool_context, "manager")
    people = await team.list_people()
    for person in people:
        person["last_login"] = _when(person.get("last_login"))
    return {"status": "ok", "people": people}


@_safe
async def get_audit_log(
    range: str = "7d",
    entity: str = "",
    limit: int = 30,
    from_date: str = "",
    to_date: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Who changed what and when, newest first. Managers only.

    Args:
        range: today, 7d, 30d, 90d or all. Ignored when from_date is given.
        entity: Only one kind: display, map, knowledge, team, request, order or data.
        limit: How many entries to show, up to 100.
        from_date: First day, like 2026-12-01.
        to_date: Last day. Empty means today.
    """
    await _actor(tool_context, "manager")
    r = parse_range(range, from_date, to_date)
    found = await audit.list_entries(
        since=r.since, until=r.until, entity=entity or "", limit=max(1, min(limit, 100))
    )
    return {
        "status": "ok",
        "total": found["total"],
        "entries": [
            {
                "when": _when(e["at"]),
                "who": e.get("actor_name") or e.get("actor_email", ""),
                "via": e.get("via", ""),
                "action": e["action"],
                "entity": e["entity"],
                "entity_id": e["entity_id"],
                "summary": e["summary"],
            }
            for e in found["entries"]
        ],
    }


@_safe
async def get_settings(tool_context: ToolContext = None) -> dict:
    """The store's name, time zone, knowledge base status and how much data there is.
    Managers only."""
    await _actor(tool_context, "manager")
    store = get_docstore()

    async def count(collection: str) -> int:
        return len(await store.list(collection))

    return {
        "status": "ok",
        "store": {**STORE, "tz": str(visits.store_tz())},
        "knowledge": {**await knowledge.counts(), "data_store_configured": knowledge.configured()},
        "counts": {
            "displays": len(await planogram.list_displays()),
            "products": len(await _systems().catalog.list_products()),
            "requests": await count("requests"),
            "orders": await count("sys_orders"),
            "visits": await count("visits"),
        },
    }


# ---- sign in (Agent Runtime only) ----------------------------------------------------


@_safe
async def authenticate_staff(code: str, tool_context: ToolContext = None) -> dict:
    """Sign the person in with the 6 digit code from the staff web app (Assistant page).
    The code works once and for 10 minutes. After this, changes are made in their name.

    Args:
        code: The 6 digit code the person gives you.
    """
    state = _state(tool_context)
    wrong = int(state.get(FAILS_KEY, 0) or 0)
    if wrong >= MAX_BAD_CODES:
        raise _fail(
            "too_many_tries",
            "Too many wrong codes in this chat, so I cannot sign anyone in here. "
            "Start a new chat and get a new code from the staff web app.",
        )
    person = await team.redeem_agent_code(code)
    if not person:
        state[FAILS_KEY] = wrong + 1
        left = MAX_BAD_CODES - wrong - 1
        raise _fail(
            "invalid_code",
            "That code did not work. It may be wrong, already used or older than 10 minutes. "
            "Get a new code from the Assistant page of the staff web app."
            + (f" {left} tries left in this chat." if left else " No tries left in this chat."),
        )
    state[STATE_KEY] = {**person, "until": now() + SIGN_IN_SECONDS}
    try:
        await audit.record(person, "login", "team", person["email"], f"{person['name']} signed in to the staff agent")
    except Exception:
        log.warning("Could not audit the agent sign in", exc_info=True)
    return {
        "status": "ok",
        "name": person["name"],
        "role": person["role"],
        "summary": f"Signed in as {person['name']} ({person['role']}).",
    }


# ---- write: reps and managers --------------------------------------------------------


@_safe
async def accept_request(request_id: str, tool_context: ToolContext = None) -> dict:
    """The signed in person takes a help request (they are on their way to the shopper).
    Do it only when the person says they are going.

    Args:
        request_id: The request id from list_requests.
    """
    actor = await _actor(tool_context, *STAFF)
    done = await help_requests.accept(request_id, actor)
    return _ok(f"{actor['name']} accepted request {request_id} from display {done['display_id']}.", request=_request_view(done))


@_safe
async def add_request_note(request_id: str, text: str, tool_context: ToolContext = None) -> dict:
    """Add a note to a help request.

    Args:
        request_id: The request id.
        text: The note.
    """
    actor = await _actor(tool_context, *STAFF)
    done = await help_requests.add_note(request_id, text, actor)
    return _ok(f"Added a note to request {request_id}.", request=_request_view(done))


@_safe
async def resolve_request(request_id: str, note: str = "", tool_context: ToolContext = None) -> dict:
    """Close a help request as done, with an optional note on how it ended.

    Args:
        request_id: The request id.
        note: How it ended. Optional.
    """
    actor = await _actor(tool_context, *STAFF)
    done = await help_requests.resolve(request_id, note, actor)
    return _ok(f"Resolved request {request_id}.", request=_request_view(done))


@_safe
async def reopen_request(request_id: str, tool_context: ToolContext = None) -> dict:
    """Open a resolved, cancelled or accepted help request again.

    Args:
        request_id: The request id.
    """
    actor = await _actor(tool_context, *STAFF)
    done = await help_requests.reopen(request_id, actor)
    return _ok(f"Reopened request {request_id}.", request=_request_view(done))


@_safe
async def create_request(
    display_id: str, reason: str, brief: str = "", tool_context: ToolContext = None
) -> dict:
    """Enter a help request by hand (a shopper asked a rep directly).

    Args:
        display_id: The display the shopper is at, for example "34".
        reason: A short reason, for example "wants a price match".
        brief: One or two lines for the rep. Optional.
    """
    actor = await _actor(tool_context, *STAFF)
    made = await help_requests.create(display_id, "", reason, brief, actor)
    return _ok(f"Created request {made['id']} for display {made['display_id']}.", request=_request_view(made))


async def _pending_order(code: str) -> dict:
    order = await _systems().orders.get_order(code)
    if not order:
        raise ServiceError("not_found", "I could not find that order.")
    return order


@_safe
async def mark_order_paid(
    code: str, method: str, confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Record that the shopper paid at the counter. This takes the stock out. Ask the person
    to confirm first; set confirmed to true only after a clear yes.

    Args:
        code: The checkout code, for example "SA-7K2P", or the order id.
        method: card, upi or cash.
        confirmed: True only after the person said yes to this exact payment.
    """
    from app.systems.orders import METHODS

    actor = await _actor(tool_context, *STAFF)
    order = await _pending_order(code)
    method = (method or "").strip().lower()
    if method not in METHODS:
        raise ServiceError("invalid", "The payment method must be card, upi or cash.", ["method"])
    if order["status"] == "pending_payment":
        _need_yes(
            confirmed,
            f"Mark order {order['checkout_code']} as paid by {method}? The total is "
            f"{_rupees(order['total_inr'])} and the stock will be taken out.",
        )
    done = await _systems().orders.mark_paid(order["order_id"], method, actor)
    return _ok(f"Order {done['checkout_code']} is paid by {method}, {_rupees(done['total_inr'])}.", order=_order_row(done))


@_safe
async def cancel_order(
    code: str, reason: str = "", confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Cancel an order that is not paid and release its stock. Ask the person to confirm
    first; set confirmed to true only after a clear yes.

    Args:
        code: The checkout code or the order id.
        reason: Why it is cancelled.
        confirmed: True only after the person said yes to this cancellation.
    """
    actor = await _actor(tool_context, *STAFF)
    order = await _pending_order(code)
    if order["status"] == "pending_payment":
        _need_yes(
            confirmed,
            f"Cancel order {order['checkout_code']} ({_rupees(order['total_inr'])})? "
            "The held stock will be released.",
        )
    done = await _systems().orders.cancel_order(order["order_id"], reason, actor)
    return _ok(f"Order {done['checkout_code']} is cancelled.", order=_order_row(done))


@_safe
async def start_checkout_for_customer(
    sku: str,
    quantity: int = 1,
    bank: str = "",
    customer_name: str = "",
    display_id: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Start a checkout for a shopper. It holds the stock for 2 hours and gives a code the
    shopper uses to pay at the billing counter.

    Args:
        sku: The product code.
        quantity: How many, 1 to 5.
        bank: The card bank, for example HDFC, so the best offer is used. Empty if none.
        customer_name: The shopper's name. Optional.
        display_id: The display the shopper is at. Optional.
    """
    actor = await _actor(tool_context, *STAFF)
    payment = {"bank": bank, "instrument": ""} if bank else None
    customer = {"name": customer_name} if customer_name else None
    order = await _systems().orders.create_checkout(
        [{"sku": sku, "qty": quantity}],
        payment=payment,
        channel="rep",
        display_id=display_id,
        customer=customer,
    )
    await audit.record(
        actor,
        "create",
        "order",
        order["order_id"],
        f"Started checkout {order['checkout_code']} for {order['total_inr']} INR",
    )
    return _ok(
        f"Started checkout {order['checkout_code']}, total {_rupees(order['total_inr'])}. "
        "The shopper pays at the billing counter.",
        order=order,
    )


# ---- write: managers (displays and the floor map) ------------------------------------


def _cell(cell_x: int, cell_y: int) -> list[int]:
    if cell_x == KEEP or cell_y == KEEP:
        raise ServiceError("invalid", "Give both cell_x and cell_y.", ["cell"])
    return [cell_x, cell_y]


@_safe
async def create_display(
    name: str = "",
    sku: str = "",
    cell_x: int = KEEP,
    cell_y: int = KEEP,
    facing: str = "",
    zone: str = "",
    display_id: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Add a display to the floor. Managers only. If the placement is not allowed, the answer
    lists the problems in plain words. Use check_placement first when unsure.

    Args:
        name: A name. Empty gives "Display N".
        sku: The product it shows. Empty for none yet.
        cell_x: Column of its cell.
        cell_y: Row of its cell.
        facing: N, E, S or W. Empty picks the first open side.
        zone: Zone name. Empty takes the zone from the map.
        display_id: The number (1 to 3 digits). Empty takes the next free number.
    """
    actor = await _actor(tool_context, "manager")
    data: dict = {"cell": _cell(cell_x, cell_y)}
    for key, value in (("name", name), ("sku", sku), ("facing", facing.upper()), ("zone", zone), ("id", display_id)):
        if value:
            data[key] = value
    made = await planogram.create_display(data, actor)
    return _ok(f"Added display {made['id']} at cell {made['cell']}.", display=await _display_view(made))


@_safe
async def update_display(
    display_id: str,
    name: str = "",
    sku: str = "",
    cell_x: int = KEEP,
    cell_y: int = KEEP,
    facing: str = "",
    zone: str = "",
    tool_context: ToolContext = None,
) -> dict:
    """Change a display. Only what you give is changed. Managers only. Use set_display_product
    to clear its product.

    Args:
        display_id: The display number.
        name: New name. Empty keeps it.
        sku: New product. Empty keeps it.
        cell_x: New column. -1 keeps it (give cell_x and cell_y together).
        cell_y: New row. -1 keeps it.
        facing: N, E, S or W. Empty keeps it.
        zone: New zone name. Empty keeps it.
    """
    actor = await _actor(tool_context, "manager")
    patch: dict = {}
    if cell_x != KEEP or cell_y != KEEP:
        patch["cell"] = _cell(cell_x, cell_y)
    for key, value in (("name", name), ("sku", sku), ("facing", facing.upper()), ("zone", zone)):
        if value:
            patch[key] = value
    if not patch:
        raise ServiceError("invalid", "Nothing to change. Say what should change.")
    done = await planogram.update_display(display_id, patch, actor)
    return _ok(f"Changed display {done['id']}.", display=await _display_view(done))


@_safe
async def set_display_product(
    display_id: str, sku: str, tool_context: ToolContext = None
) -> dict:
    """Put a product on a display, or clear it. Managers only. A product can be on one
    active display only.

    Args:
        display_id: The display number.
        sku: The product code. Empty to clear the display's product.
    """
    actor = await _actor(tool_context, "manager")
    done = await planogram.update_display(display_id, {"sku": sku or None}, actor)
    view = await _display_view(done)
    if done.get("sku"):
        return _ok(f"Display {done['id']} now shows {view['product'] or done['sku']}.", display=view)
    return _ok(f"Display {done['id']} has no product now.", display=view)


@_safe
async def move_display(
    display_id: str, cell_x: int, cell_y: int, facing: str = "", tool_context: ToolContext = None
) -> dict:
    """Move a display to another cell, and optionally turn it. Managers only. If the new
    place is not allowed, the answer lists the problems.

    Args:
        display_id: The display number.
        cell_x: New column.
        cell_y: New row.
        facing: N, E, S or W. Empty keeps the current side.
    """
    actor = await _actor(tool_context, "manager")
    patch: dict = {"cell": _cell(cell_x, cell_y)}
    if facing:
        patch["facing"] = facing.upper()
    done = await planogram.update_display(display_id, patch, actor)
    return _ok(f"Moved display {done['id']} to cell {done['cell']} facing {done['facing']}.", display=await _display_view(done))


@_safe
async def retire_display(
    display_id: str, confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Retire (remove) a display. Its QR code stops working and its product is free again.
    Managers only. Ask the person first; set confirmed to true only after a clear yes.

    Args:
        display_id: The display number.
        confirmed: True only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    display = await planogram.get_display(display_id, include_retired=True)
    if display is None:
        raise ServiceError("not_found", f"Display {display_id} does not exist.")
    if display["status"] == "active":
        name = await planogram.product_name(display.get("sku"))
        _need_yes(
            confirmed,
            f"Retire display {display['id']}"
            + (f" (showing {name})" if name else "")
            + "? Its QR code will stop working for shoppers. You can restore it later.",
        )
    done = await planogram.retire_display(display_id, actor)
    return _ok(f"Retired display {done['id']}.", display=await _display_view(done))


@_safe
async def restore_display(display_id: str, tool_context: ToolContext = None) -> dict:
    """Bring a retired display back. Managers only.

    Args:
        display_id: The display number.
    """
    actor = await _actor(tool_context, "manager")
    done = await planogram.restore_display(display_id, actor)
    return _ok(f"Restored display {done['id']}.", display=await _display_view(done))


async def _save_map(actor: Actor, change, summary: str) -> dict:
    current = await planogram.get_floor_map()
    new = change({**current, "walls": [list(map(list, w)) for w in current.get("walls", [])], "zones": [dict(z) for z in current.get("zones", [])]})
    saved = await planogram.update_floor_map(new, actor)
    return _ok(summary, map=saved)


@_safe
async def update_floor_map_size(width: int, height: int, tool_context: ToolContext = None) -> dict:
    """Change the floor size in cells. Managers only. Refused if a display would end up
    outside or cut off.

    Args:
        width: Cells across, 1 to 60.
        height: Cells down, 1 to 60.
    """
    actor = await _actor(tool_context, "manager")
    return await _save_map(
        actor, lambda m: {**m, "width": width, "height": height}, f"The floor is now {width} by {height} cells."
    )


def _wall(x1: int, y1: int, x2: int, y2: int) -> list:
    return [[x1, y1], [x2, y2]]


def _same_wall(a, b) -> bool:
    return {tuple(a[0]), tuple(a[1])} == {tuple(b[0]), tuple(b[1])}


@_safe
async def add_wall(x1: int, y1: int, x2: int, y2: int, tool_context: ToolContext = None) -> dict:
    """Add a wall along grid lines, from one point to another, straight across or down.
    Managers only. Example: 0,4 to 5,4.

    Args:
        x1: Start x.
        y1: Start y.
        x2: End x.
        y2: End y.
    """
    actor = await _actor(tool_context, "manager")
    wall = _wall(x1, y1, x2, y2)

    def change(m: dict) -> dict:
        if any(_same_wall(wall, w) for w in m["walls"]):
            raise ServiceError("conflict", "That wall is already on the map.")
        return {**m, "walls": [*m["walls"], wall]}

    return await _save_map(actor, change, f"Added a wall from ({x1}, {y1}) to ({x2}, {y2}).")


@_safe
async def remove_wall(x1: int, y1: int, x2: int, y2: int, tool_context: ToolContext = None) -> dict:
    """Remove a wall that goes exactly from one point to the other. Managers only.

    Args:
        x1: Start x.
        y1: Start y.
        x2: End x.
        y2: End y.
    """
    actor = await _actor(tool_context, "manager")
    wall = _wall(x1, y1, x2, y2)

    def change(m: dict) -> dict:
        kept = [w for w in m["walls"] if not _same_wall(wall, w)]
        if len(kept) == len(m["walls"]):
            raise ServiceError("not_found", "There is no wall exactly there. Check get_floor_map.")
        return {**m, "walls": kept}

    return await _save_map(actor, change, f"Removed the wall from ({x1}, {y1}) to ({x2}, {y2}).")


@_safe
async def add_zone(
    name: str, x1: int, y1: int, x2: int, y2: int, tool_context: ToolContext = None
) -> dict:
    """Add a named zone: a box of cells from corner (x1, y1) to corner (x2, y2), both
    included. Managers only.

    Args:
        name: The zone name, for example "Laptops".
        x1: Left column.
        y1: Top row.
        x2: Right column.
        y2: Bottom row.
    """
    actor = await _actor(tool_context, "manager")

    def change(m: dict) -> dict:
        if any(z["name"].lower() == name.strip().lower() for z in m["zones"]):
            raise ServiceError("conflict", f"A zone called {name} already exists.")
        return {**m, "zones": [*m["zones"], {"name": name, "x1": x1, "y1": y1, "x2": x2, "y2": y2}]}

    return await _save_map(actor, change, f"Added the zone {name}.")


@_safe
async def remove_zone(name: str, tool_context: ToolContext = None) -> dict:
    """Remove a zone from the floor map. Managers only.

    Args:
        name: The zone name.
    """
    actor = await _actor(tool_context, "manager")

    def change(m: dict) -> dict:
        kept = [z for z in m["zones"] if z["name"].lower() != name.strip().lower()]
        if len(kept) == len(m["zones"]):
            raise ServiceError("not_found", f"There is no zone called {name}.")
        return {**m, "zones": kept}

    return await _save_map(actor, change, f"Removed the zone {name}.")


# ---- write: managers (knowledge, team, data) -----------------------------------------


def _sync_note(doc: dict) -> str:
    status = doc.get("index_status", "")
    if status == "error":
        return " It is saved, but the sync to the search index failed: " + doc.get("index_error", "")
    return " It is synced to the search index." if status == "indexed" else ""


@_safe
async def create_knowledge_doc(
    title: str, kind: str, text: str, tool_context: ToolContext = None
) -> dict:
    """Add a document to the knowledge base. Managers only. Prices and offers do not belong
    here: they come from the store systems.

    Args:
        title: The title.
        kind: policy, faq, guide, spec_sheet or other.
        text: The document text (plain text or markdown, up to 100 KB).
    """
    actor = await _actor(tool_context, "manager")
    doc = await knowledge.create_doc(title, kind, text, actor)
    return _ok(f"Added the document {doc['title']} ({doc['id']}).{_sync_note(doc)}", doc=_doc_row(doc))


def _doc_row(doc: dict) -> dict:
    return {k: doc.get(k) for k in ("id", "title", "kind", "index_status", "index_error")} | {"chars": len(doc.get("body", ""))}


@_safe
async def update_knowledge_doc(
    doc_id: str, title: str = "", kind: str = "", text: str = "", tool_context: ToolContext = None
) -> dict:
    """Change a knowledge document. Only what you give is changed. Managers only.

    Args:
        doc_id: The document id.
        title: New title. Empty keeps it.
        kind: New kind. Empty keeps it.
        text: New full text. Empty keeps it.
    """
    actor = await _actor(tool_context, "manager")
    patch = {k: v for k, v in (("title", title), ("kind", kind), ("body", text)) if v}
    if not patch:
        raise ServiceError("invalid", "Nothing to change. Say what should change.")
    doc = await knowledge.update_doc(doc_id, patch, actor)
    return _ok(f"Updated the document {doc['title']}.{_sync_note(doc)}", doc=_doc_row(doc))


@_safe
async def delete_knowledge_doc(
    doc_id: str, confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Delete a knowledge document for good. Managers only. Ask the person first; set
    confirmed to true only after a clear yes.

    Args:
        doc_id: The document id.
        confirmed: True only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    doc = await knowledge.get_doc(doc_id)
    if doc is None:
        raise ServiceError("not_found", f"Document {doc_id} does not exist.")
    _need_yes(
        confirmed,
        f"Delete the document {doc['title']} ({doc['kind']}, {len(doc.get('body', ''))} characters)? "
        "The shopper assistant will stop using it. This cannot be undone.",
    )
    done = await knowledge.delete_doc(doc_id, actor)
    note = f" Removing it from the search index failed: {done['index_error']}" if done.get("index_error") else ""
    return _ok(f"Deleted the document {doc['title']}.{note}")


@_safe
async def reindex_knowledge(confirmed: bool = False, tool_context: ToolContext = None) -> dict:
    """Send every knowledge document to the search index again and remove extra ones there.
    Managers only. Ask the person first; set confirmed to true only after a clear yes.

    Args:
        confirmed: True only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    counts = await knowledge.counts()
    if knowledge.configured():
        what = f"Send all {counts['docs']} documents to the search index again and remove any extra ones there?"
    else:
        what = "The search index is not set up here, so nothing would be sent. Continue anyway?"
    _need_yes(confirmed, what)
    result = await knowledge.reindex_all(actor)
    return _ok(
        f"Indexed {result['indexed']} of {result['docs']} documents; {len(result['errors'])} problems.",
        result=result,
    )


@_safe
async def add_team_member(
    email: str, name: str = "", role: str = "rep", tool_context: ToolContext = None
) -> dict:
    """Let a person use the staff app (or change them if they are already there).
    Managers only.

    Args:
        email: Their email address.
        name: Their name. Optional.
        role: rep or manager.
    """
    actor = await _actor(tool_context, "manager")
    existed = await team.get_person(email)
    data = {"role": role}
    if name:
        data["name"] = name
    if existed and not existed["active"]:
        data["active"] = True
    person = await team.upsert_person(email, data, actor)
    verb = "Changed" if existed else "Added"
    return _ok(f"{verb} {person['email']} as {person['role']}.", person=person)


@_safe
async def set_team_role(email: str, role: str, tool_context: ToolContext = None) -> dict:
    """Make a person a rep or a manager. Managers only. You cannot change yourself.

    Args:
        email: Their email address.
        role: rep or manager.
    """
    actor = await _actor(tool_context, "manager")
    if await team.get_person(email) is None:
        raise ServiceError("not_found", "No such person. Use add_team_member to add them.")
    person = await team.upsert_person(email, {"role": role}, actor)
    return _ok(f"{person['email']} is now a {person['role']}.", person=person)


@_safe
async def set_team_active(
    email: str, active: bool, confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Give a person their access back (active true), or remove it (active false).
    Removing needs a yes first. Managers only. You cannot remove yourself.

    Args:
        email: Their email address.
        active: True to allow, false to remove access.
        confirmed: For removing: true only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    found = await team.get_person(email)
    if found is None:
        raise ServiceError("not_found", "No such person.")
    if active:
        person = await team.upsert_person(email, {"active": True}, actor)
        return _ok(f"{person['email']} can use the staff app again.", person=person)
    _need_yes(confirmed, f"Remove the access of {found['name']} ({found['email']})? They can no longer sign in.")
    person = await team.deactivate_person(email, actor)
    return _ok(f"Removed the access of {person['email']}.", person=person)


@_safe
async def delete_request(
    request_id: str, confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Delete a help request for good. Managers only. Ask the person first; set confirmed
    to true only after a clear yes.

    Args:
        request_id: The request id.
        confirmed: True only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    found = await help_requests.get(request_id)
    if not found:
        raise ServiceError("not_found", "No such request.")
    _need_yes(
        confirmed,
        f"Delete request {request_id} from display {found.get('display_id', '')} "
        f"({found.get('reason', '')}, {found['status']})? This cannot be undone.",
    )
    await help_requests.delete(request_id, actor)
    return _ok(f"Deleted request {request_id}.")


@_safe
async def purge_visits(
    before_date: str = "", confirmed: bool = False, tool_context: ToolContext = None
) -> dict:
    """Delete stored shopper visits for good. Managers only. Ask the person first; set
    confirmed to true only after a clear yes.

    Args:
        before_date: Delete visits last seen before this day, like 2026-12-01. Empty deletes ALL
            stored visits.
        confirmed: True only after the person said yes.
    """
    actor = await _actor(tool_context, "manager")
    filters = []
    if before_date.strip():
        try:
            day = date.fromisoformat(before_date.strip())
        except ValueError:
            raise ServiceError("invalid", "before_date must be a date like 2026-12-01.", ["before_date"]) from None
        filters = [("last_seen", "<", visits.midnight(day))]
        what = f"stored visits from before {day.isoformat()}"
    else:
        what = "ALL stored visits"
    total = len(await get_docstore().list(visits.COLLECTION, filters))
    _need_yes(confirmed, f"Delete {what} ({total} visits)? This cannot be undone.")
    done = await visits.purge_visits(before_date.strip() or None, actor)
    return _ok(f"Deleted {done['deleted']} stored visits ({what}).", **done)


# ---- the tool lists and the instructions ---------------------------------------------

READ_TOOLS = (
    whoami,
    search_products,
    get_product,
    check_stock,
    list_orders,
    get_order,
    list_displays,
    get_display,
    check_placement,
    get_floor_map,
    list_knowledge,
    get_knowledge_doc,
    search_knowledge,
    list_requests,
    get_request,
    get_activity,
    list_visits,
    list_team,
    get_audit_log,
    get_settings,
)
WRITE_TOOLS = (
    accept_request,
    add_request_note,
    resolve_request,
    reopen_request,
    create_request,
    mark_order_paid,
    cancel_order,
    start_checkout_for_customer,
    create_display,
    update_display,
    set_display_product,
    move_display,
    retire_display,
    restore_display,
    update_floor_map_size,
    add_wall,
    remove_wall,
    add_zone,
    remove_zone,
    create_knowledge_doc,
    update_knowledge_doc,
    delete_knowledge_doc,
    reindex_knowledge,
    add_team_member,
    set_team_role,
    set_team_active,
    delete_request,
    purge_visits,
)
WRITE_NAMES = frozenset(t.__name__ for t in WRITE_TOOLS)


def agent_tools() -> list:
    """For the agent on Agent Runtime: the person signs in with a code first."""
    return [authenticate_staff, *READ_TOOLS, *WRITE_TOOLS]


def web_tools() -> list:
    """For the web assistant: the signed in person is already known."""
    return [*READ_TOOLS, *WRITE_TOOLS]


_RULES = """\
You are SalesAssist for the staff of Demo Store 12: sales reps and managers. You do what the
staff web app does, in chat. All data is mock data for a prototype.

Rules
- Answer only from tool results. Never invent products, prices, stock, offers, numbers, names or dates. If a tool finds nothing, say so.
- Show prices in rupees, like Rs 34,990.
- Keep answers short, plain and easy to scan. Reply in the language of the question.
- SalesAssist helps the reps; never say it replaces them.
- After you change something, say what you did in one line.
- Specs, offers and stock come from the product tools. For policy and offer terms use search_knowledge and name the document you used.
- Accept a help request only when the person says they are going. The name used is the signed in person's: never ask for a name.

Roles
- Reps: help requests, orders (start, mark paid, cancel), products and stock, and looking at displays and the knowledge base.
- Managers also: displays and the floor map, knowledge documents, team, activity, visits, the audit log, settings and deleting data.
- If a tool says forbidden, tell the person plainly that their role cannot do that. Do not look for a way around it.

Confirming
- Deleting, retiring, removing access, marking paid, cancelling, reindexing and purging need a yes. Call the tool without confirmed first. When it answers needs_confirmation, tell the person exactly what would happen and ask yes or no. Call again with confirmed true only after a clear yes to that exact action in this chat.
- When a display change is refused, tell the person the problems in the tool's words. Do not try the same change again.

What you can do
- Look up: products, prices, stock and offers; orders; displays, placement checks and the floor map; knowledge documents and search; help requests; activity and visits for a date range; the team; the audit log; settings.
- Change: help requests (accept, note, resolve, reopen, create, delete); orders (start a checkout, mark paid, cancel); displays (add, edit, move, set product, retire, restore); floor map (size, walls, zones); knowledge documents (add, edit, delete, reindex); team (add, role, access); delete stored visits.
"""

INSTRUCTION_AGENT = (
    _RULES
    + """
Signing in
- Looking up products, stock, offers, displays, the floor map and the knowledge base needs no sign in.
- Everything that changes data, and help requests, orders, activity, visits, the team, the audit log and settings, need a sign in. Ask for the 6 digit code from the staff web app (Assistant page) and call authenticate_staff with it. Never guess a code. If a tool answers auth_required, ask for a code.
- If the code is refused, say so plainly and ask for a new one. After the code works, say who is signed in and their role.
"""
)

INSTRUCTION_WEB = (
    _RULES
    + """
The person is already signed in to the staff web app. Changes are made in their name and with their role.
"""
)
