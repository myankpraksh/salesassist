"""Shared bits of every service: who is acting, errors, ids and time."""

import time
import uuid
from typing import TypedDict


class Actor(TypedDict, total=False):
    email: str
    name: str
    role: str  # "rep" | "manager" | "system"
    via: str  # "web" | "agent" | "system"
    by: str  # set when an admin is acting as this person (switch user)


def system_actor(name: str = "system") -> Actor:
    return {"email": name, "name": name, "role": "system", "via": "system"}


class ServiceError(Exception):
    """Raised by services. The REST layer maps code to 404, 422, 409 or 403;
    agent tools turn it into {"status": "error", "message": ...}."""

    CODES = ("not_found", "invalid", "conflict", "forbidden")

    def __init__(self, code: str, message: str, details: list | None = None):
        super().__init__(message)
        assert code in self.CODES, code
        self.code = code
        self.message = message
        self.details = details or []


def require_role(actor: Actor | None, *roles: str) -> Actor:
    """Every service write calls this itself, so the web app and the agent are held to the same rule."""
    if not actor or actor.get("role") not in (*roles, "system"):
        raise ServiceError("forbidden", f"This needs the role: {' or '.join(roles)}.")
    return actor


def now() -> float:
    return time.time()


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"
