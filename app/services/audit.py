"""Who changed what. Every service write records one entry here.

Collection `audit`. `before` and `after` are stored as JSON text (Firestore cannot
hold nested arrays, and the floor map has some).
"""

import json

from app.store.docstore import get_docstore

from .common import Actor, new_id, now

COLLECTION = "audit"


async def record(
    actor: Actor,
    action: str,
    entity: str,
    entity_id: str,
    summary: str,
    before=None,
    after=None,
) -> dict:
    """action: create | update | delete | restore | login | other. entity: display, map,
    knowledge, team, request, order, data. summary: one plain sentence."""
    entry = {
        "id": new_id("a-"),
        "at": now(),
        "actor_email": actor.get("email", ""),
        "actor_name": actor.get("name", ""),
        "via": actor.get("via", "web"),
        "action": action,
        "entity": entity,
        "entity_id": str(entity_id),
        "summary": (f"{summary} (admin {actor['by']} acting as this person)" if actor.get("by") else summary)[:300],
        "before": json.dumps(before, default=str) if before is not None else "",
        "after": json.dumps(after, default=str) if after is not None else "",
    }
    await get_docstore().set(COLLECTION, entry["id"], entry)
    return entry


async def list_entries(
    since: float | None = None,
    until: float | None = None,
    entity: str = "",
    actor_email: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Newest first. Returns {"total": n, "entries": [...]} (before/after parsed back to objects)."""
    filters = []
    if since is not None:
        filters.append(("at", ">=", since))
    if until is not None:
        filters.append(("at", "<=", until))
    if entity:
        filters.append(("entity", "==", entity))
    if actor_email:
        filters.append(("actor_email", "==", actor_email.lower()))
    found = await get_docstore().list(COLLECTION, filters, order_by="at", descending=True)
    page = found[offset : offset + limit]
    for entry in page:
        for key in ("before", "after"):
            entry[key] = json.loads(entry[key]) if entry.get(key) else None
    return {"total": len(found), "entries": page}
