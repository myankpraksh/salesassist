"""Who is calling the staff API: Google sign-in, a signed cookie, and roles.

require_staff(request) -> Actor    any signed in rep or manager, else HTTP 401
require_manager(request) -> Actor  a manager, else HTTP 403 (401 when not signed in)
Both are FastAPI dependencies (use Depends(require_staff)). Actor["via"] is "web".

The cookie `sa_staff` only says WHO signed in (signed with SESSION_SECRET, 8 hours).
The role is read from the team service on every request, so a removed person loses
access at once. Every POST, PUT and DELETE must send `X-Requested-With: sa`.
Dev login: with STAFF_DEV_EMAIL set and no K_SERVICE (not on Cloud Run) every request
is that person. All settings are read when used, never at import time.
"""

import asyncio
import logging
import os
import secrets

from fastapi import HTTPException, Request, Response
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.services import team
from app.services.common import Actor

log = logging.getLogger("salesassist")

COOKIE = "sa_staff"
AS_COOKIE = "sa_as"  # admin only: the email of the person they are acting as
MAX_AGE = 8 * 60 * 60
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "sa"
_fallback_secret = secrets.token_hex(32)
_google_request = None


class AuthError(Exception):
    """Raised when a Google token is not acceptable."""


def google_client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def _secret() -> str:
    secret = os.getenv("SESSION_SECRET", "").strip()
    if not secret:
        log.warning("SESSION_SECRET is not set: sign-ins are lost when the server restarts")
    return secret or _fallback_secret


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_secret(), salt="sa-staff-session")


def dev_email() -> str:
    """The dev login person, or "" when it is off (not set, or running on Cloud Run)."""
    if os.getenv("K_SERVICE"):
        return ""
    return os.getenv("STAFF_DEV_EMAIL", "").strip().lower()


def _dev_actor() -> Actor | None:
    email = dev_email()
    if not email:
        return None
    if email in team.bootstrap_managers():
        role = "manager"
    else:
        role = os.getenv("STAFF_DEV_ROLE", "manager").strip().lower()
        role = role if role in team.ROLES else "manager"
    return {"email": email, "name": email.split("@")[0].title(), "role": role, "via": "web"}


# ---- the cookie ----------------------------------------------------------------------


def is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip().lower() == "https"


def set_session(response: Response, request: Request, email: str, name: str, picture: str = "") -> None:
    token = _serializer().dumps({"e": email, "n": name, "p": picture})
    response.set_cookie(
        COOKIE,
        token,
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )


def clear_session(response: Response, request: Request) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=is_https(request))


def _read_cookie(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=MAX_AGE)
    except BadSignature:
        return None
    return data if isinstance(data, dict) and data.get("e") else None


# ---- Google --------------------------------------------------------------------------


async def verify_google_credential(credential: str) -> dict:
    """Check a Google ID token. Returns {"email", "name", "picture"} or raises AuthError."""
    global _google_request
    client_id = google_client_id()
    if not client_id:
        raise AuthError("google_signin_not_configured")
    if _google_request is None:
        _google_request = google_requests.Request()
    try:
        claims = await asyncio.to_thread(
            id_token.verify_oauth2_token, credential, _google_request, client_id
        )
    except Exception as error:
        log.info("Google token rejected: %s", error)
        raise AuthError("invalid_token") from None
    email = str(claims.get("email", "")).strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise AuthError("email_not_verified")
    return {"email": email, "name": claims.get("name") or "", "picture": claims.get("picture") or ""}


# ---- who is calling ------------------------------------------------------------------


async def real_identity(request: Request) -> tuple[Actor, str] | None:
    """The person who really signed in (never the switched-to person)."""
    dev = _dev_actor()
    if dev:
        return dev, ""
    session = _read_cookie(request)
    if not session:
        return None
    email = str(session["e"]).lower()
    role = await team.role_of(email)
    if not role:
        return None
    person = await team.get_person(email) or {}
    name = person.get("name") or session.get("n") or email
    return {"email": email, "name": name, "role": role, "via": "web"}, session.get("p", "")


def is_admin(actor: Actor) -> bool:
    """Admins are the bootstrap managers. Only they can switch to another person."""
    return actor.get("role") == "manager" and team.is_bootstrap(actor.get("email", ""))


def set_acting_as(response: Response, request: Request, email: str) -> None:
    if not email:
        response.delete_cookie(AS_COOKIE, path="/", httponly=True, samesite="lax", secure=is_https(request))
        return
    response.set_cookie(
        AS_COOKIE,
        _serializer().dumps({"as": email}),
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )


def _read_acting_as(request: Request) -> str:
    token = request.cookies.get(AS_COOKIE)
    if not token:
        return ""
    try:
        data = _serializer().loads(token, max_age=MAX_AGE)
    except BadSignature:
        return ""
    return str(data.get("as", "")).lower() if isinstance(data, dict) else ""


async def identify(request: Request) -> tuple[Actor, str] | None:
    """The caller. For an admin who switched user this is the person they switched to, with
    `by` set to the admin's email; the role is whatever that person has now."""
    found = await real_identity(request)
    if not found:
        return None
    actor, picture = found
    target = _read_acting_as(request)
    if target and is_admin(actor) and target != actor["email"]:
        role = await team.role_of(target)
        person = await team.get_person(target) if role else None
        if role and person:
            return (
                {"email": target, "name": person["name"], "role": role, "via": "web", "by": actor["email"]},
                "",
            )
    return actor, picture


def check_csrf(request: Request) -> None:
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(403, "Missing X-Requested-With header")


async def require_staff(request: Request) -> Actor:
    found = await identify(request)
    if not found:
        raise HTTPException(401, "Sign in first")
    check_csrf(request)
    return found[0]


async def require_manager(request: Request) -> Actor:
    actor = await require_staff(request)
    if actor["role"] != "manager":
        raise HTTPException(403, "Managers only")
    return actor
