"""The team: who may sign in to the staff app, and with which role.

Collection `staff/{email}` (lower case). People in the BOOTSTRAP_MANAGERS environment
variable (comma separated) are always managers and cannot be changed or removed.
The role is read from here on every request, so a removed person loses access at once.

Agent codes: a signed in person asks for a six digit code and tells it to the staff
agent. The code is stored only as a sha256, works once and for ten minutes, and the
agent gets the person's role as it is at the moment of use.
"""

import hashlib
import logging
import os
import re
import secrets

from app.store.docstore import get_docstore

from . import audit
from .common import Actor, ServiceError, now, require_role

log = logging.getLogger("salesassist")

COLLECTION = "staff"
CODES = "agent_codes"
ROLES = ("rep", "manager")
CODE_TTL_SECONDS = 10 * 60
# Made-up people for testing. The .test domain can never be a real Google account, so nobody
# can sign in as them: only an admin can switch to them (app/auth.py).
DEMO_USERS = (
    ("riya.sharma@demo.salesassist.test", "Riya Sharma", "rep"),
    ("arjun.mehta@demo.salesassist.test", "Arjun Mehta", "rep"),
    ("kavya.rao@demo.salesassist.test", "Kavya Rao", "manager"),
)
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def bootstrap_managers() -> set[str]:
    return {m.strip().lower() for m in os.getenv("BOOTSTRAP_MANAGERS", "").split(",") if m.strip()}


def is_bootstrap(email: str) -> bool:
    return normalise(email) in bootstrap_managers()


def normalise(email: str) -> str:
    return str(email or "").strip().lower()


def _default_name(email: str) -> str:
    return email.split("@")[0].replace(".", " ").replace("_", " ").title()


def _view(person: dict) -> dict:
    email = person["email"]
    boot = is_bootstrap(email)
    return {
        "email": email,
        "name": person.get("name") or _default_name(email),
        "role": "manager" if boot else person.get("role", "rep"),
        "active": True if boot else bool(person.get("active", True)),
        "last_login": person.get("last_login"),
        "added_by": person.get("added_by", ""),
        "bootstrap": boot,
        "demo": bool(person.get("demo")),
    }


def _new_person(email: str, name: str = "", role: str = "rep", added_by: str = "") -> dict:
    return {
        "email": email,
        "name": name or _default_name(email),
        "role": role,
        "active": True,
        "last_login": None,
        "added_by": added_by,
    }


async def ensure_seeded() -> None:
    """Make sure every bootstrap manager and the made-up test people have a record."""
    store = get_docstore()
    for email in sorted(bootstrap_managers()):
        if await store.get(COLLECTION, email) is None:
            await store.set(COLLECTION, email, _new_person(email, role="manager", added_by="bootstrap"))
    for email, name, role in DEMO_USERS:
        if await store.get(COLLECTION, email) is None:
            person = _new_person(email, name, role, added_by="demo seed")
            person["demo"] = True
            await store.set(COLLECTION, email, person)


async def list_people() -> list[dict]:
    people = {p["email"]: p for p in await get_docstore().list(COLLECTION)}
    for email in bootstrap_managers():
        people.setdefault(email, _new_person(email, role="manager", added_by="bootstrap"))
    return sorted((_view(p) for p in people.values()), key=lambda p: p["email"])


async def get_person(email: str) -> dict | None:
    email = normalise(email)
    if not email:
        return None
    person = await get_docstore().get(COLLECTION, email)
    if person is None:
        if email in bootstrap_managers():
            return _view(_new_person(email, role="manager", added_by="bootstrap"))
        return None
    person.setdefault("email", email)
    return _view(person)


async def role_of(email: str) -> str | None:
    """"rep", "manager", or None when the person is unknown or deactivated."""
    email = normalise(email)
    if email in bootstrap_managers():
        return "manager"
    person = await get_docstore().get(COLLECTION, email) if email else None
    if not person or not person.get("active", True):
        return None
    role = person.get("role")
    return role if role in ROLES else None


async def touch_login(email: str, name: str = "") -> None:
    """Remember the sign in time (and the name from Google when we have none)."""
    email = normalise(email)
    stamp = now()

    def change(current: dict | None):
        person = current or _new_person(
            email, name, "manager" if email in bootstrap_managers() else "rep", "bootstrap"
        )
        person["last_login"] = stamp
        if name and not person.get("name"):
            person["name"] = name
        return person, None

    await get_docstore().modify(COLLECTION, email, change)


async def upsert_person(email: str, data: dict, actor: Actor) -> dict:
    """Add or change a person. data may hold role, name, active. Managers only."""
    require_role(actor, "manager")
    email = normalise(email)
    if not EMAIL.match(email):
        raise ServiceError("invalid", "Enter a valid email address.", ["email"])
    role = data.get("role")
    if role is not None and role not in ROLES:
        raise ServiceError("invalid", "The role must be rep or manager.", ["role"])
    name = data.get("name")
    if name is not None:
        name = str(name).strip()[:80]
    active = data.get("active")
    if active is not None and not isinstance(active, bool):
        raise ServiceError("invalid", "active must be true or false.", ["active"])
    if email in bootstrap_managers():
        raise ServiceError("forbidden", "This manager is set up in the app settings and cannot be changed.")
    if normalise(actor.get("email", "")) == email:
        if (role is not None and role != "manager") or active is False:
            raise ServiceError("forbidden", "You cannot demote or deactivate yourself.")

    store = get_docstore()
    before = await store.get(COLLECTION, email)
    person = dict(before) if before else _new_person(email, "", "rep", normalise(actor.get("email", "")))
    if role is not None:
        person["role"] = role
    if name:
        person["name"] = name
    if active is not None:
        person["active"] = active
    person["email"] = email
    await store.set(COLLECTION, email, person)
    await audit.record(
        actor,
        "update" if before else "create",
        "team",
        email,
        f"{'Changed' if before else 'Added'} {email} as {person['role']}"
        + ("" if person.get("active", True) else " (inactive)"),
        before=before,
        after=person,
    )
    return _view(person)


async def deactivate_person(email: str, actor: Actor) -> dict:
    """Remove access. The record stays so the history is kept. Managers only."""
    require_role(actor, "manager")
    email = normalise(email)
    if email in bootstrap_managers():
        raise ServiceError("forbidden", "This manager is set up in the app settings and cannot be changed.")
    if normalise(actor.get("email", "")) == email:
        raise ServiceError("forbidden", "You cannot demote or deactivate yourself.")
    store = get_docstore()
    before = await store.get(COLLECTION, email)
    if before is None:
        raise ServiceError("not_found", "No such person.")
    person = {**before, "active": False}
    await store.set(COLLECTION, email, person)
    await audit.record(
        actor, "update", "team", email, f"Removed access for {email}", before=before, after=person
    )
    return _view(person)


# ---- agent codes -------------------------------------------------------------------


def _hash(code: str) -> str:
    return hashlib.sha256(str(code).strip().encode()).hexdigest()


async def issue_agent_code(actor: Actor) -> dict:
    """A one-time six digit code for the staff agent. Returns {"code", "expires_at"}."""
    require_role(actor, "rep", "manager")
    email = normalise(actor.get("email", ""))
    store = get_docstore()
    stamp = now()
    try:
        await store.delete_where(CODES, [("expires_at", "<", stamp)])
    except Exception:
        log.warning("Could not clear old agent codes", exc_info=True)
    expires = stamp + CODE_TTL_SECONDS
    for _ in range(10):
        code = f"{secrets.randbelow(1_000_000):06d}"
        key = _hash(code)

        def put(current: dict | None, key=key):
            if current and not current.get("used") and current.get("expires_at", 0) > stamp:
                return None, False  # Someone holds this code right now: pick another.
            record = {
                "email": email,
                "name": actor.get("name", ""),
                "created_at": stamp,
                "expires_at": expires,
                "used": False,
            }
            return record, True

        if await store.modify(CODES, key, put):
            await audit.record(actor, "other", "team", email, "Issued a code for the staff agent")
            return {"code": code, "expires_at": expires}
    raise ServiceError("conflict", "Could not make a code. Try again.")


async def redeem_agent_code(code: str) -> Actor | None:
    """Use a code once. Returns the person as an Actor (via "agent") with their role now."""
    code = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return None
    stamp = now()

    def use(current: dict | None):
        if not current or current.get("used") or current.get("expires_at", 0) <= stamp:
            return None, None
        return {**current, "used": True, "used_at": stamp}, current

    record = await get_docstore().modify(CODES, _hash(code), use)
    if not record:
        return None
    role = await role_of(record["email"])
    if not role:
        return None
    person = await get_person(record["email"]) or {}
    return {
        "email": record["email"],
        "name": person.get("name") or record.get("name") or record["email"],
        "role": role,
        "via": "agent",
    }
