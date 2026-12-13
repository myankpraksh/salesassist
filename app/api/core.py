"""Staff REST API, part one: help requests, products, orders, activity, visits, summary,
team and the agent code. All under /staff/api, JSON, cookie auth, header
`X-Requested-With: sa` on writes (checked in app.auth). Role in brackets in each comment:
[staff] = rep or manager, [mgr] = manager.

A ServiceError becomes 404 not_found, 422 invalid, 409 conflict or 403 forbidden, as
{"detail": message, "problems": [...]}.
"""

import functools
import inspect
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi import Body as JsonBody
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.auth import require_manager, require_staff
from app.services import analytics, audit, help_requests, team, visits
from app.services.common import Actor, ServiceError

log = logging.getLogger("salesassist")
router = APIRouter(prefix="/staff/api")

Staff = Annotated[Actor, Depends(require_staff)]
Manager = Annotated[Actor, Depends(require_manager)]
Payload = Annotated[dict | None, JsonBody()]
STATUS = {"not_found": 404, "invalid": 422, "conflict": 409, "forbidden": 403}


def handled(fn):
    """Turn ServiceError (and a failed summary) into the JSON error answers."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ServiceError as error:
            return JSONResponse(
                {"detail": error.message, "problems": error.details}, status_code=STATUS[error.code]
            )
        except analytics.SummaryError as error:
            return JSONResponse({"detail": str(error), "problems": []}, status_code=502)

    return wrapper


def _systems():
    from app.systems import get_systems

    return get_systems()


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class NewRequest(Model):
    display_id: str = ""
    session_id: str = ""
    reason: str = ""
    brief: str = ""


class EditRequest(Model):
    display_id: str | None = None
    reason: str | None = None
    brief: str | None = None
    status: str | None = None


class NoteBody(Model):
    text: str = ""


class ResolveBody(Model):
    note: str = ""


class OrderLine(Model):
    sku: str
    qty: int = 1


class NewOrder(Model):
    lines: list[OrderLine]
    bank: str = ""
    instrument: str = ""
    display_id: str = ""
    customer_name: str = ""


class PaidBody(Model):
    method: str = ""


class CancelBody(Model):
    reason: str = ""


class PersonBody(Model):
    role: str | None = None
    name: str | None = None
    active: bool | None = None


class PurgeBody(Model):
    before: str | None = None
    all: bool = False


# ---- help requests ---------------------------------------------------------------------


def _request_out(request: dict) -> dict:
    return {
        **request,
        "display": request.get("display_id", ""),
        "rep": request.get("rep_name", ""),
        "minutes_ago": max(0, round((time.time() - request.get("created_at", 0)) / 60)),
    }


@router.get("/requests")
@handled
async def list_requests(
    status: str = "",
    display: str = "",
    range: str = "",
    from_: str = Query("", alias="from"),
    to: str = "",
    limit: int = 100,
    *,
    actor: Staff,
):
    """[staff] Newest first. status can be several, like open,accepted."""
    since = until = None
    if range:
        r = analytics.resolve_range(range, from_, to)
        since, until = r.since, r.until
    found = await help_requests.list_requests(status, display, since, until, min(max(limit, 1), 1000))
    return {"requests": [_request_out(r) for r in found], "total": len(found)}


@router.post("/requests")
@handled
async def create_request(body: NewRequest, *, actor: Staff):
    """[staff] A request entered by hand."""
    made = await help_requests.create(body.display_id, body.session_id, body.reason, body.brief, actor)
    return _request_out(made)


async def _found(request_id: str) -> dict:
    found = await help_requests.get(request_id)
    if not found:
        raise ServiceError("not_found", "No such request.")
    return found


@router.get("/requests/{request_id}")
@handled
async def get_request(request_id: str, *, actor: Staff):
    return _request_out(await _found(request_id))


@router.put("/requests/{request_id}")
@handled
async def edit_request(request_id: str, body: EditRequest, *, actor: Staff):
    return _request_out(
        await help_requests.update(request_id, body.model_dump(exclude_unset=True), actor)
    )


@router.post("/requests/{request_id}/accept")
@handled
async def accept_request(request_id: str, *, actor: Staff):
    """The rep is the signed in person, not typed."""
    return _request_out(await help_requests.accept(request_id, actor))


@router.post("/requests/{request_id}/resolve")
@handled
async def resolve_request(request_id: str, body: ResolveBody | None = None, *, actor: Staff):
    return _request_out(await help_requests.resolve(request_id, body.note if body else "", actor))


@router.post("/requests/{request_id}/reopen")
@handled
async def reopen_request(request_id: str, *, actor: Staff):
    return _request_out(await help_requests.reopen(request_id, actor))


@router.post("/requests/{request_id}/notes")
@handled
async def note_request(request_id: str, body: NoteBody, *, actor: Staff):
    return _request_out(await help_requests.add_note(request_id, body.text, actor))


@router.delete("/requests/{request_id}")
@handled
async def delete_request(request_id: str, *, actor: Manager):
    """[mgr]"""
    await help_requests.delete(request_id, actor)
    return {"deleted": request_id}


# ---- products -------------------------------------------------------------------------


def _stock_fields(stock: dict | None) -> dict:
    places = {"sales_floor": 0, "backroom": 0, "warehouse": 0}
    for place in (stock or {}).get("locations", []):
        if place.get("type") in places:
            places[place["type"]] += place.get("on_hand", 0)
    return {
        "available_to_promise": (stock or {}).get("available_to_promise", 0),
        "on_floor": places["sales_floor"],
        "in_backroom": places["backroom"],
        "in_warehouse": places["warehouse"],
        "next_arrival": (stock or {}).get("next_arrival"),
    }


async def _display_of(sku: str):
    """The display a SKU is on: {"id", "name", ...} from the planogram, or None."""
    try:
        from app.services import planogram

        found = planogram.display_for_sku(sku)
        if inspect.isawaitable(found):
            found = await found
    except Exception:
        log.info("No planogram answer for %s", sku, exc_info=True)
        return None
    if isinstance(found, dict | type(None)):
        return found
    return {"id": str(found)}


def _product_out(product: dict, stock: dict | None, display: dict | None) -> dict:
    return {
        "sku": product["sku"],
        "name": product["name"],
        "brand": product.get("brand", ""),
        "category": product.get("category", ""),
        "price_inr": product.get("price_inr"),
        "mrp_inr": product.get("mrp_inr"),
        "gst_rate_pct": product.get("gst_rate_pct"),
        "on_display": str(display["id"]) if display else None,
        **_stock_fields(stock),
    }


@router.get("/products")
@handled
async def list_products(
    q: str = "", category: str = "", limit: int = 50, *, actor: Staff
):
    """[staff] The catalogue with stock and the display each product is on."""
    systems = _systems()
    found = (await systems.catalog.list_products(category=category, q=q))[: min(max(limit, 1), 500)]
    stock = await systems.inventory.get_stock_many([p["sku"] for p in found])
    products = [
        _product_out(p, stock.get(p["sku"]), await _display_of(p["sku"])) for p in found
    ]
    return {"categories": await systems.catalog.categories(), "products": products}


@router.get("/products/{sku}")
@handled
async def get_product(sku: str, *, actor: Staff):
    """[staff] One product with the full stock, the offers and the display."""
    systems = _systems()
    product = await systems.catalog.get_product(sku)
    if not product:
        raise ServiceError("not_found", "No such product.")
    stock = await systems.inventory.get_stock(product["sku"])
    display = await _display_of(product["sku"])
    offers = await systems.promotions.offers_for(product["sku"])
    return {
        **product,
        **_product_out(product, stock, display),
        "stock": stock,
        "offers_for": offers,
        "offers": offers,
        "display": display,
    }


# ---- orders ----------------------------------------------------------------------------


@router.get("/orders")
@handled
async def list_orders(
    status: str = "", q: str = "", limit: int = 100, offset: int = 0, *, actor: Staff
):
    """[staff] Newest first: {"total", "orders"}."""
    return await _systems().orders.list_orders(status=status, q=q, limit=limit, offset=offset)


@router.get("/orders/{ref}")
@handled
async def get_order(ref: str, *, actor: Staff):
    order = await _systems().orders.get_order(ref)
    if not order:
        raise ServiceError("not_found", "No such order.")
    return order


@router.post("/orders")
@handled
async def start_order(body: NewOrder, *, actor: Staff):
    """[staff] A rep starts a checkout for a shopper. Holds the stock for two hours."""
    payment = {"bank": body.bank, "instrument": body.instrument} if body.bank else None
    customer = {"name": body.customer_name} if body.customer_name else None
    order = await _systems().orders.create_checkout(
        [line.model_dump() for line in body.lines],
        payment=payment,
        channel="rep",
        display_id=body.display_id,
        customer=customer,
    )
    await audit.record(
        actor,
        "create",
        "order",
        order["order_id"],
        f"Started checkout {order['checkout_code']} for {order['total_inr']} INR",
    )
    return order


async def _order_id(ref: str) -> str:
    order = await _systems().orders.get_order(ref)
    if not order:
        raise ServiceError("not_found", "No such order.")
    return order["order_id"]


@router.post("/orders/{order_id}/mark-paid")
@handled
async def mark_paid(order_id: str, body: PaidBody, *, actor: Staff):
    orders = _systems().orders
    return await orders.mark_paid(await _order_id(order_id), body.method, actor)


@router.post("/orders/{order_id}/cancel")
@handled
async def cancel_order(order_id: str, body: CancelBody | None = None, *, actor: Staff):
    orders = _systems().orders
    return await orders.cancel_order(await _order_id(order_id), body.reason if body else "", actor)


# ---- analytics and visits [mgr] ---------------------------------------------------------


@router.get("/activity")
@handled
async def get_activity(
    range: str = "today",
    from_: str = Query("", alias="from"),
    to: str = "",
    display: str = "",
    *,
    actor: Manager,
):
    return await analytics.activity(range, from_, to, display)


@router.get("/visits")
@handled
async def get_visits(
    range: str = "today",
    from_: str = Query("", alias="from"),
    to: str = "",
    display: str = "",
    outcome: str = "",
    limit: int = 100,
    offset: int = 0,
    *,
    actor: Manager,
):
    return await analytics.visit_list(range, from_, to, display, outcome, limit, offset)


@router.post("/summary")
@handled
async def post_summary(payload: Payload = None, *, actor: Manager):
    data = payload or {}
    text = await analytics.summary_text(
        str(data.get("range") or "7d"),
        str(data.get("from") or ""),
        str(data.get("to") or ""),
        str(data.get("display") or ""),
    )
    return {"summary": text}


# ---- team [mgr] and the agent code ---------------------------------------------------------


@router.get("/team")
@handled
async def get_team(*, actor: Manager):
    return {"people": await team.list_people()}


@router.put("/team/{email}")
@handled
async def put_person(email: str, body: PersonBody, *, actor: Manager):
    return await team.upsert_person(email, body.model_dump(exclude_unset=True), actor)


@router.delete("/team/{email}")
@handled
async def remove_person(email: str, *, actor: Manager):
    return await team.deactivate_person(email, actor)


@router.post("/agent-code")
@handled
async def agent_code(*, actor: Staff):
    """[staff] A six digit code for the staff agent, valid for 10 minutes, once."""
    return await team.issue_agent_code(actor)


@router.post("/data/purge-visits")
@handled
async def purge(body: PurgeBody, *, actor: Manager):
    """[mgr] {"before": "YYYY-MM-DD"} or {"all": true}."""
    if not body.all and not body.before:
        raise ServiceError("invalid", "Give a date in before, or all: true.", ["before"])
    return await visits.purge_visits(None if body.all else body.before, actor)
