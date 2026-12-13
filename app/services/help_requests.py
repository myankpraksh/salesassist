"""Help requests: a shopper asks for a sales rep.

Collection `requests/{id}`. Status flow: open -> accepted -> resolved, or cancelled;
resolved, cancelled and accepted requests can be reopened. Reps and managers do all of
it; only a manager deletes. The shopper agent creates requests as the system actor.
"""

from app.store.docstore import get_docstore

from . import audit
from .common import Actor, ServiceError, new_id, now, require_role

COLLECTION = "requests"
STATUSES = ("open", "accepted", "resolved", "cancelled")
STAFF = ("rep", "manager")


def _who(actor: Actor) -> str:
    return actor.get("name") or actor.get("email") or "someone"


def _text(value, name: str, limit: int, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ServiceError("invalid", f"{name} is required.", [name])
    return text[:limit]


async def create(display_id: str, session_id: str, reason: str, brief: str, actor: Actor) -> dict:
    require_role(actor, *STAFF)
    request = {
        "id": new_id("rq-"),
        "display_id": _text(display_id, "display_id", 20),
        "session_id": _text(session_id, "session_id", 128),
        "reason": _text(reason, "reason", 200, required=True),
        "brief": _text(brief, "brief", 1000),
        "status": "open",
        "rep_email": "",
        "rep_name": "",
        "notes": [],
        "created_at": now(),
        "accepted_at": None,
        "resolved_at": None,
    }
    await get_docstore().set(COLLECTION, request["id"], request)
    await audit.record(
        actor, "create", "request", request["id"], f"New help request: {request['reason']}", after=request
    )
    return request


async def get(request_id: str) -> dict | None:
    if not request_id or "/" in request_id:
        return None
    return await get_docstore().get(COLLECTION, request_id)


async def list_requests(
    status: str = "",
    display: str = "",
    since: float | None = None,
    until: float | None = None,
    limit: int = 100,
) -> list[dict]:
    """Newest first. status may be one status or several separated by commas."""
    filters = []
    if since is not None:
        filters.append(("created_at", ">=", since))
    if until is not None:
        filters.append(("created_at", "<", until))
    statuses = [s.strip() for s in str(status or "").split(",") if s.strip()]
    if statuses:
        filters.append(("status", "in", statuses))
    if display:
        filters.append(("display_id", "==", str(display)))
    return await get_docstore().list(
        COLLECTION, filters, order_by="created_at", descending=True, limit=max(1, limit)
    )


async def _change(request_id: str, actor: Actor, step, action_text: str, action: str = "update") -> dict:
    """Read-change-write in one step. step(request) edits it or raises ServiceError."""
    require_role(actor, *STAFF)
    if not request_id or "/" in request_id:
        raise ServiceError("not_found", "No such request.")
    before: dict = {}

    def run(current: dict | None):
        if current is None:
            raise ServiceError("not_found", "No such request.")
        before.clear()
        before.update(current)
        changed = dict(current)
        step(changed)
        return changed, changed

    after = await get_docstore().modify(COLLECTION, request_id, run)
    await audit.record(
        actor, action, "request", request_id, action_text.format(who=_who(actor)), before=before, after=after
    )
    return after


async def accept(request_id: str, actor: Actor) -> dict:
    def step(r: dict) -> None:
        if r["status"] == "accepted" and r.get("rep_email") == actor.get("email"):
            return  # Accepting twice is fine for the same person.
        if r["status"] == "accepted":
            raise ServiceError("conflict", f"{r.get('rep_name') or 'Another rep'} already took this request.")
        if r["status"] != "open":
            raise ServiceError("conflict", f"This request is {r['status']}.")
        r.update(
            status="accepted",
            rep_email=actor.get("email", ""),
            rep_name=_who(actor),
            accepted_at=now(),
        )

    return await _change(request_id, actor, step, "{who} accepted a help request")


async def resolve(request_id: str, note: str, actor: Actor) -> dict:
    note = _text(note, "note", 1000)

    def step(r: dict) -> None:
        if r["status"] in ("resolved", "cancelled"):
            raise ServiceError("conflict", f"This request is already {r['status']}.")
        if r["status"] == "open":
            r.update(rep_email=actor.get("email", ""), rep_name=_who(actor), accepted_at=now())
        r.update(status="resolved", resolved_at=now())
        if note:
            r["notes"] = [*r.get("notes", []), {"at": now(), "by": _who(actor), "text": note}]

    return await _change(request_id, actor, step, "{who} resolved a help request")


async def cancel(request_id: str, reason: str, actor: Actor) -> dict:
    reason = _text(reason, "reason", 1000)

    def step(r: dict) -> None:
        if r["status"] in ("resolved", "cancelled"):
            raise ServiceError("conflict", f"This request is already {r['status']}.")
        r.update(status="cancelled", resolved_at=now())
        if reason:
            r["notes"] = [*r.get("notes", []), {"at": now(), "by": _who(actor), "text": reason}]

    return await _change(request_id, actor, step, "{who} cancelled a help request")


async def reopen(request_id: str, actor: Actor) -> dict:
    def step(r: dict) -> None:
        if r["status"] == "open":
            raise ServiceError("conflict", "This request is already open.")
        r.update(status="open", rep_email="", rep_name="", accepted_at=None, resolved_at=None)

    return await _change(request_id, actor, step, "{who} reopened a help request")


async def add_note(request_id: str, text: str, actor: Actor) -> dict:
    text = _text(text, "text", 1000, required=True)

    def step(r: dict) -> None:
        r["notes"] = [*r.get("notes", []), {"at": now(), "by": _who(actor), "text": text}]

    return await _change(request_id, actor, step, "{who} added a note to a help request")


async def update(request_id: str, patch: dict, actor: Actor) -> dict:
    """Change display_id, reason, brief, or set status to cancelled. Use accept, resolve and
    reopen for the other status changes."""
    clean: dict = {}
    for key, limit in (("display_id", 20), ("reason", 200), ("brief", 1000)):
        if key in patch:
            clean[key] = _text(patch[key], key, limit, required=key == "reason")
    status = patch.get("status")
    if status is not None and status not in ("cancelled",):
        raise ServiceError(
            "invalid", "Use accept, resolve or reopen to change the status.", ["status"]
        )
    if not clean and status is None:
        raise ServiceError("invalid", "Nothing to change.")

    def step(r: dict) -> None:
        if status == "cancelled":
            if r["status"] in ("resolved", "cancelled"):
                raise ServiceError("conflict", f"This request is already {r['status']}.")
            r.update(status="cancelled", resolved_at=now())
        r.update(clean)

    return await _change(request_id, actor, step, "{who} edited a help request")


async def delete(request_id: str, actor: Actor) -> None:
    require_role(actor, "manager")
    before = await get(request_id)
    if before is None:
        raise ServiceError("not_found", "No such request.")
    await get_docstore().delete(COLLECTION, request_id)
    await audit.record(actor, "delete", "request", request_id, "Deleted a help request", before=before)
