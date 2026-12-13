"""Staff REST for displays, the floor map, knowledge, the audit log, settings and data tools,
plus the public QR pages. See docs/architecture.md, section 6.

One `router` with full paths (`/staff/api/...` and the public `/qr`), so the lead wires one
object. Reads need a signed in rep or manager; writes need a manager (app.auth also checks the
header `X-Requested-With: sa`). Services raise ServiceError; `service_errors` turns it into
`{"detail": message, "problems": [...]}` with the status from section 6.
"""

import functools
import html
import inspect
import io
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import PurePath
from zoneinfo import ZoneInfo

import segno
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app.auth import require_manager, require_staff
from app.services import audit, knowledge, planogram
from app.services.common import Actor, ServiceError
from app.store.docstore import get_docstore

log = logging.getLogger("salesassist")

API = "/staff/api"
STATUS = {"not_found": 404, "invalid": 422, "conflict": 409, "forbidden": 403}
MAX_UPLOAD_BYTES = 1024 * 1024
UPLOAD_TYPES = (".txt", ".md", ".html")
STORE = {"name": "Demo Store 12", "code": "STORE-12"}

router = APIRouter()

# FastAPI defaults, built once here (ruff B008 dislikes calls inside signatures).
STAFF = Depends(require_staff)
MANAGER = Depends(require_manager)
BODY = Body(...)
FILE = File(...)
TITLE_FIELD = Form("")
KIND_FIELD = Form("other")
FROM = Query("", alias="from")
TO = Query("", alias="to")


def service_errors(fn):
    """Endpoint decorator: ServiceError becomes a JSON error with the right status code."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ServiceError as error:
            return JSONResponse(
                {"detail": error.message, "problems": error.details},
                status_code=STATUS.get(error.code, 422),
            )

    return wrapper


def _invalid(message: str) -> ServiceError:
    return ServiceError("invalid", message, [message])


def store_tz() -> ZoneInfo:
    try:
        return ZoneInfo(os.getenv("STORE_TZ", "").strip() or "Asia/Kolkata")
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def _midnight(day: date) -> float:
    return datetime.combine(day, datetime.min.time(), tzinfo=store_tz()).timestamp()


def _parse_day(text: str | None, label: str) -> date:
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        raise _invalid(f"{label} must be a date like 2026-12-13.") from None


def date_range(preset: str, start: str, end: str) -> tuple[float | None, float | None]:
    """(since, until) in epoch seconds for range=today|7d|30d|90d|all|custom (store time zone)."""
    preset = (preset or "all").lower()
    today = datetime.now(store_tz()).date()
    if preset == "all":
        return None, None
    if preset == "today":
        return _midnight(today), None
    if preset in ("7d", "30d", "90d"):
        return _midnight(today - timedelta(days=int(preset[:-1]) - 1)), None
    if preset == "custom":
        first, last = _parse_day(start, "from"), _parse_day(end, "to")
        if last < first:
            raise _invalid("The end date is before the start date.")
        return _midnight(first), _midnight(last + timedelta(days=1)) - 0.001
    raise _invalid("range must be today, 7d, 30d, 90d, all or custom.")


# ---------------------------------------------------------------- displays and the map


async def _display_view(display: dict) -> dict:
    return {
        **display,
        "product": await planogram.product_name(display.get("sku")),
        "qr_url": f"/qr/{display['id']}.svg",
        "shopper_url": f"/d/{display['id']}",
    }


@router.get(f"{API}/displays")
@service_errors
async def list_displays(include_retired: bool = False, actor: Actor = STAFF):
    displays = await planogram.list_displays(include_retired=include_retired)
    return {"displays": [await _display_view(d) for d in displays]}


@router.post(f"{API}/displays/check")
@service_errors
async def check_display(body: dict = BODY, actor: Actor = STAFF):
    """Would this placement work? Body: {id (omit for a new display), cell, facing, sku}."""
    return await planogram.check_placement(
        body.get("id") or body.get("display_id"), body.get("cell"), body.get("facing"), body.get("sku")
    )


@router.get(API + "/displays/{display_id}")
@service_errors
async def get_display(display_id: str, actor: Actor = STAFF):
    display = await planogram.get_display(display_id, include_retired=True)
    if display is None:
        raise ServiceError("not_found", f"Display {display_id} does not exist.")
    return await _display_view(display)


@router.post(f"{API}/displays")
@service_errors
async def create_display(body: dict = BODY, actor: Actor = MANAGER):
    return await _display_view(await planogram.create_display(body, actor))


@router.put(API + "/displays/{display_id}")
@service_errors
async def update_display(display_id: str, body: dict = BODY, actor: Actor = MANAGER):
    return await _display_view(await planogram.update_display(display_id, body, actor))


@router.delete(API + "/displays/{display_id}")
@service_errors
async def retire_display(display_id: str, actor: Actor = MANAGER):
    return await _display_view(await planogram.retire_display(display_id, actor))


@router.post(API + "/displays/{display_id}/restore")
@service_errors
async def restore_display(display_id: str, actor: Actor = MANAGER):
    return await _display_view(await planogram.restore_display(display_id, actor))


@router.get(f"{API}/map")
@service_errors
async def get_map(actor: Actor = STAFF):
    return await planogram.get_floor_map()


@router.put(f"{API}/map")
@service_errors
async def put_map(body: dict = BODY, actor: Actor = MANAGER):
    return await planogram.update_floor_map(body, actor)


# ---------------------------------------------------------------- knowledge


def _summary(doc: dict) -> dict:
    """A list row: everything but the text, plus its size."""
    return {**{k: v for k, v in doc.items() if k != "body"}, "chars": len(doc.get("body", ""))}


@router.get(f"{API}/knowledge")
@service_errors
async def list_knowledge(kind: str = "", q: str = "", actor: Actor = STAFF):
    docs = await knowledge.list_docs(kind=kind, q=q)
    return {"docs": [_summary(d) for d in docs], "total": len(docs)}


@router.get(f"{API}/knowledge/search")
@service_errors
async def search_knowledge(q: str = "", max_results: int = 4, actor: Actor = STAFF):
    return await knowledge.search(q, max_results=max_results)


@router.get(API + "/knowledge/{doc_id}")
@service_errors
async def get_knowledge(doc_id: str, actor: Actor = STAFF):
    doc = await knowledge.get_doc(doc_id)
    if doc is None:
        raise ServiceError("not_found", f"Document {doc_id} does not exist.")
    return doc


@router.post(f"{API}/knowledge")
@service_errors
async def create_knowledge(body: dict = BODY, actor: Actor = MANAGER):
    return await knowledge.create_doc(body.get("title"), body.get("kind", "other"), body.get("body"), actor)


@router.post(f"{API}/knowledge/upload")
@service_errors
async def upload_knowledge(
    file: UploadFile = FILE,
    title: str = TITLE_FIELD,
    kind: str = KIND_FIELD,
    actor: Actor = MANAGER,
):
    """A .txt, .md or .html file (up to 1 MB) becomes a document. HTML is turned into text."""
    name = file.filename or "document"
    suffix = PurePath(name).suffix.lower()
    if suffix not in UPLOAD_TYPES:
        raise _invalid("Upload a .txt, .md or .html file.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise _invalid("The file is too big: the limit is 1 MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _invalid("The file must be saved as UTF-8 text.") from None
    found_title = ""
    if suffix == ".html":
        found_title, text = knowledge.html_to_text(text)
    stem = PurePath(name).stem.replace("_", " ").replace("-", " ").strip()
    return await knowledge.create_doc(
        title.strip() or found_title or stem.capitalize(), kind or "other", text, actor
    )


@router.post(f"{API}/knowledge/reindex")
@service_errors
async def reindex_knowledge(actor: Actor = MANAGER):
    return await knowledge.reindex_all(actor)


@router.put(API + "/knowledge/{doc_id}")
@service_errors
async def update_knowledge(doc_id: str, body: dict = BODY, actor: Actor = MANAGER):
    return await knowledge.update_doc(doc_id, body, actor)


@router.delete(API + "/knowledge/{doc_id}")
@service_errors
async def delete_knowledge(doc_id: str, actor: Actor = MANAGER):
    return await knowledge.delete_doc(doc_id, actor)


# ---------------------------------------------------------------- audit, settings, data tools


@router.get(f"{API}/audit")
@service_errors
async def get_audit(
    range: str = "all",
    entity: str = "",
    actor: str = "",
    limit: int = 100,
    offset: int = 0,
    start: str = FROM,
    end: str = TO,
    who: Actor = MANAGER,
):
    since, until = date_range(range, start, end)
    return await audit.list_entries(
        since=since,
        until=until,
        entity=entity,
        actor_email=actor,
        limit=max(1, min(limit, 500)),
        offset=max(0, offset),
    )


async def _count(collection: str) -> int:
    return len(await get_docstore().list(collection))


async def _product_count() -> int:
    try:
        from app.systems.catalog import get_catalog

        return len(await get_catalog().list_products())
    except ImportError:
        return 0


@router.get(f"{API}/settings")
@service_errors
async def get_settings(actor: Actor = MANAGER):
    return {
        "store": {**STORE, "tz": str(store_tz())},
        "google_signin_configured": bool(os.getenv("GOOGLE_CLIENT_ID", "").strip()),
        "knowledge": {**await knowledge.counts(), "data_store_configured": knowledge.configured()},
        "counts": {
            "displays": len(await planogram.list_displays()),
            "products": await _product_count(),
            "requests": await _count("requests"),
            "orders": await _count("sys_orders"),
            "visits": await _count("visits"),
        },
    }


@router.post(f"{API}/data/purge-visits")
@service_errors
async def purge_visits(body: dict = BODY, actor: Actor = MANAGER):
    """Delete stored visits (and their events) last seen before a date, or all of them."""
    store = get_docstore()
    if body.get("all") is True:
        filters, label = [], "all visits"
    elif body.get("before"):
        day = _parse_day(body["before"], "before")
        filters, label = [("last_seen", "<", _midnight(day))], f"visits before {day.isoformat()}"
    else:
        raise _invalid('Send {"before": "YYYY-MM-DD"} or {"all": true}.')
    sessions = [v.get("session_id") or v.get("id") for v in await store.list("visits", filters)]
    visits = await store.delete_where("visits", filters)
    events = 0
    if filters:
        events += await store.delete_where("events", [("at", "<", filters[0][2])])
        for session in sessions:
            if session:
                events += await store.delete_where("events", [("session_id", "==", session)])
    else:
        events = await store.delete_where("events")
    await audit.record(
        actor, "delete", "data", "visits", f"Deleted {visits} stored visits and {events} events ({label})."
    )
    return {"visits_deleted": visits, "events_deleted": events}


@router.post(f"{API}/data/reset-demo")
@service_errors
async def reset_demo(body: dict = BODY, actor: Actor = MANAGER):
    """Clears orders, holds, requests, visits and events. Keeps displays, knowledge and team."""
    if body.get("confirm") != "RESET":
        raise _invalid('Send {"confirm": "RESET"} to reset the demo data.')
    orders_reset = False
    try:
        from app import systems

        get_systems = getattr(systems, "get_systems", None)
        orders = getattr(get_systems(), "orders", None) if get_systems else None
        if orders is not None and hasattr(orders, "reset_state"):
            result = orders.reset_state()
            if inspect.isawaitable(result):
                await result
            orders_reset = True
    except ImportError:
        log.warning("reset-demo: the systems are not available")
    store = get_docstore()
    cleared = {name: await store.delete_where(name) for name in ("requests", "visits", "events")}
    await audit.record(
        actor, "other", "data", "demo", "Reset the demo data: orders, requests, visits and events."
    )
    return {"reset": True, "orders_reset": orders_reset, "cleared": cleared}


# ---------------------------------------------------------------- public QR pages


def _base_url(request: Request) -> str:
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{scheme}://{request.headers.get('host', request.url.netloc)}"


@router.get("/qr", response_class=HTMLResponse)
async def qr_page(request: Request) -> str:
    """Printable codes, one per active display."""
    await planogram.ensure_seeded()
    base = _base_url(request)
    cards = []
    for display in await planogram.list_displays():
        did = display["id"]
        code = segno.make(f"{base}/d/{did}", error="q").svg_inline(scale=6, border=2)
        name = await planogram.product_name(display.get("sku")) or display.get("name") or ""
        cards.append(
            f'<section class="qr"><h2>Ask me about this</h2>{code}'
            f"<p>{html.escape(name)}</p>"
            f"<small>Display {html.escape(did)} · scan and talk, no app</small></section>"
        )
    style = (
        "body{font-family:system-ui,sans-serif;margin:0;padding:16px}"
        "main{display:flex;flex-wrap:wrap;gap:16px}"
        ".qr{border:1px solid #ccc;border-radius:8px;padding:12px;text-align:center;width:240px;"
        "break-inside:avoid}.qr h2{font-size:18px;margin:0 0 8px}.qr p{margin:8px 0 4px;font-weight:600}"
        ".qr svg{width:200px;height:200px}"
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Display QR codes</title><style>{style}</style><link rel="icon" href="data:,">'
        f"</head><body><main>{''.join(cards) or '<p>No displays yet.</p>'}</main></body></html>"
    )


@router.get("/qr/{display_id}.svg")
async def qr_svg(display_id: str, request: Request) -> Response:
    """The QR code of one active display. A retired or unknown display answers 404."""
    await planogram.ensure_seeded()
    if await planogram.get_display(display_id) is None:
        raise HTTPException(404, "This display is not available")
    buffer = io.BytesIO()
    segno.make(f"{_base_url(request)}/d/{display_id}", error="q").save(
        buffer, kind="svg", scale=8, border=2
    )
    return Response(buffer.getvalue(), media_type="image/svg+xml")
