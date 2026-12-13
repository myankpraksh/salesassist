"""Sign in, sign out, who am I, and the staff app shell.

  GET  /staff/api/config   public: {"google_client_id", "dev_login"}
  POST /staff/api/login    {"credential": "<Google ID token>"} -> {"email","name","role","picture"}
  GET  /staff/api/me       the same object, or 401
  POST /staff/api/logout   clears the cookies
  GET  /staff/api/switch-users   admins only: the people an admin can switch to
  POST /staff/api/switch   admins only: {"email": "<person>"} to act as them, "" to go back
  GET  /staff, /staff/{page}   the app shell (app/static/staff/index.html); /rep and /manager go to /staff
"""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

from app import auth
from app.services import audit, team
from app.services.common import Actor

log = logging.getLogger("salesassist")
router = APIRouter()
INDEX = Path(__file__).resolve().parent.parent / "static" / "staff" / "index.html"
NO_STORE = {"Cache-Control": "no-store"}

PLACEHOLDER = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    "<title>SalesAssist staff</title></head><body>"
    "<h1>SalesAssist staff app</h1><p>The staff screens are not installed yet.</p>"
    "</body></html>"
)


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    credential: str = ""


def _person_out(actor: Actor, picture: str = "") -> dict:
    return {"email": actor["email"], "name": actor["name"], "role": actor["role"], "picture": picture}


@router.get("/staff/api/config")
async def config() -> dict:
    return {"google_client_id": auth.google_client_id(), "dev_login": bool(auth.dev_email())}


@router.post("/staff/api/login")
async def login(request: Request, body: LoginBody):
    auth.check_csrf(request)
    if auth.dev_email():
        found = await auth.identify(request)
        return _person_out(found[0]) if found else JSONResponse({"detail": "not_authorised"}, 403)
    if not body.credential:
        return JSONResponse({"detail": "credential_required"}, status_code=422)
    try:
        google = await auth.verify_google_credential(body.credential)
    except auth.AuthError as error:
        status = 503 if str(error) == "google_signin_not_configured" else 401
        return JSONResponse({"detail": str(error)}, status_code=status)
    email = google["email"]
    role = await team.role_of(email)
    if not role:
        return JSONResponse({"detail": "not_authorised", "email": email}, status_code=403)
    person = await team.get_person(email) or {}
    await team.touch_login(email, google["name"])
    name = person.get("name") or google["name"] or email
    actor: Actor = {"email": email, "name": name, "role": role, "via": "web"}
    try:
        await audit.record(actor, "login", "team", email, f"{name} signed in")
    except Exception:
        log.warning("Could not audit the sign in", exc_info=True)
    response = JSONResponse(_person_out(actor, google["picture"]))
    auth.set_session(response, request, email, name, google["picture"])
    return response


async def _me_out(request: Request) -> dict:
    real = await auth.real_identity(request)
    found = await auth.identify(request)
    if not real or not found:
        raise HTTPException(401, "Sign in first")
    out = _person_out(*found)
    out["can_switch"] = auth.is_admin(real[0])
    if out["can_switch"]:
        out["admin"] = {"email": real[0]["email"], "name": real[0]["name"]}
    out["acting_as"] = bool(found[0].get("by"))
    return out


@router.get("/staff/api/me")
async def me(request: Request) -> dict:
    return await _me_out(request)


@router.get("/staff/api/switch-users")
async def switch_users(request: Request) -> dict:
    real = await auth.real_identity(request)
    if not real:
        raise HTTPException(401, "Sign in first")
    if not auth.is_admin(real[0]):
        raise HTTPException(403, "Admins only")
    people = [p for p in await team.list_people() if p["active"] and p["email"] != real[0]["email"]]
    return {
        "admin": {"email": real[0]["email"], "name": real[0]["name"], "role": real[0]["role"]},
        "people": [
            {"email": p["email"], "name": p["name"], "role": p["role"], "demo": p["demo"]} for p in people
        ],
    }


class SwitchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    email: str = ""


@router.post("/staff/api/switch")
async def switch(request: Request, body: SwitchBody):
    auth.check_csrf(request)
    real = await auth.real_identity(request)
    if not real:
        raise HTTPException(401, "Sign in first")
    admin = real[0]
    if not auth.is_admin(admin):
        raise HTTPException(403, "Admins only")
    target = team.normalise(body.email)
    summary = "Switched back to their own account"
    if target and target != admin["email"]:
        person = await team.get_person(target)
        if not person or not person["active"]:
            raise HTTPException(404, "That person is not on the team or is deactivated")
        summary = f"Switched to {person['name']} ({person['role']})"
    else:
        target = ""
    try:
        await audit.record(admin, "other", "team", target or admin["email"], summary)
    except Exception:
        log.warning("Could not audit the switch", exc_info=True)
    response = JSONResponse({"ok": True})
    auth.set_acting_as(response, request, target)
    return response


@router.post("/staff/api/logout")
async def logout(request: Request, _: None = Depends(auth.check_csrf)):
    response = JSONResponse({"ok": True})
    auth.clear_session(response, request)
    auth.set_acting_as(response, request, "")
    return response


def _shell():
    if INDEX.is_file():
        return FileResponse(INDEX, headers=NO_STORE)
    return HTMLResponse(PLACEHOLDER, headers=NO_STORE)


@router.get("/staff")
async def staff_home():
    return _shell()


@router.get("/staff/{page}")
async def staff_page(page: str):
    """One segment only, so /staff/api/... is never swallowed. The app uses hash routes."""
    if page == "api":
        raise HTTPException(404, "Not found")
    return _shell()


@router.get("/rep")
@router.get("/manager")
async def old_pages() -> RedirectResponse:
    return RedirectResponse("/staff")
