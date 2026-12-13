"""The admin can switch to another person to test their view; nobody else can."""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.api import auth_routes, core
from app.services import team
from app.store.docstore import reset_docstore, use_memory_docstore

CSRF = {"X-Requested-With": "sa"}
ADMIN = "boss@shop.test"
RIYA = "riya.sharma@demo.salesassist.test"
KAVYA = "kavya.rao@demo.salesassist.test"
REAL_REP = "dev@shop.test"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "STAFF_DEV_ROLE", "K_SERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-1")
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setenv("BOOTSTRAP_MANAGERS", ADMIN)


@pytest.fixture
def store():
    found = use_memory_docstore()
    asyncio.run(team.ensure_seeded())
    found.data["staff"][REAL_REP] = {
        "email": REAL_REP, "name": "Dev", "role": "rep", "active": True, "last_login": None, "added_by": "t",
    }
    yield found
    reset_docstore()


@pytest.fixture(autouse=True)
def google(monkeypatch):
    def verify(token, request, audience=None):
        return {"email": token, "email_verified": True, "name": token.split("@")[0].title(), "picture": ""}

    monkeypatch.setattr(auth.id_token, "verify_oauth2_token", verify)


@pytest.fixture
def make(store):
    def build(email):
        app = FastAPI()
        app.include_router(auth_routes.router)
        app.include_router(core.router)
        client = TestClient(app)
        assert client.post("/staff/api/login", json={"credential": email}, headers=CSRF).status_code == 200
        return client

    return build


def test_three_made_up_people_are_seeded_once(store):
    people = {p["email"]: p for p in asyncio.run(team.list_people())}
    assert people[RIYA]["role"] == "rep" and people[RIYA]["demo"] is True
    assert people[KAVYA]["role"] == "manager"
    asyncio.run(team.ensure_seeded())  # again: no duplicates, nothing changed
    assert len(asyncio.run(team.list_people())) == len(people)


def test_admin_can_list_and_switch_and_the_whole_api_follows(make):
    client = make(ADMIN)
    me = client.get("/staff/api/me").json()
    assert me["can_switch"] is True and me["role"] == "manager" and me["acting_as"] is False
    listed = client.get("/staff/api/switch-users").json()
    assert {p["email"] for p in listed["people"]} >= {RIYA, KAVYA, REAL_REP}
    assert ADMIN not in {p["email"] for p in listed["people"]}

    assert client.get("/staff/api/team").status_code == 200  # manager endpoint
    assert client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF).status_code == 200
    me = client.get("/staff/api/me").json()
    assert me["email"] == RIYA and me["role"] == "rep" and me["acting_as"] is True
    assert me["can_switch"] is True  # the admin can still switch back
    assert client.get("/staff/api/team").status_code == 403  # a rep cannot see the team
    assert client.get("/staff/api/requests").status_code == 200

    assert client.post("/staff/api/switch", json={"email": KAVYA}, headers=CSRF).status_code == 200
    assert client.get("/staff/api/me").json()["role"] == "manager"

    assert client.post("/staff/api/switch", json={"email": ""}, headers=CSRF).status_code == 200
    me = client.get("/staff/api/me").json()
    assert me["email"] == ADMIN and me["acting_as"] is False


def test_nobody_else_can_switch(make):
    client = make(REAL_REP)
    assert client.get("/staff/api/me").json()["can_switch"] is False
    assert client.get("/staff/api/switch-users").status_code == 403
    assert client.post("/staff/api/switch", json={"email": ADMIN}, headers=CSRF).status_code == 403


def test_a_manager_who_is_not_an_admin_cannot_switch(make, store):
    store.data["staff"][REAL_REP]["role"] = "manager"
    client = make(REAL_REP)
    assert client.get("/staff/api/me").json()["can_switch"] is False
    assert client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF).status_code == 403


def test_a_forged_switch_cookie_does_nothing_for_a_non_admin(make):
    client = make(REAL_REP)
    client.cookies.set(auth.AS_COOKIE, auth._serializer().dumps({"as": ADMIN}))
    me = client.get("/staff/api/me").json()
    assert me["email"] == REAL_REP and me["role"] == "rep"
    assert client.get("/staff/api/team").status_code == 403


def test_switch_needs_csrf_and_a_real_active_person(make, store):
    client = make(ADMIN)
    assert client.post("/staff/api/switch", json={"email": RIYA}).status_code == 403
    assert client.post("/staff/api/switch", json={"email": "nobody@x.test"}, headers=CSRF).status_code == 404
    store.data["staff"][RIYA]["active"] = False
    assert client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF).status_code == 404


def test_deactivating_the_person_ends_the_switch_at_once(make, store):
    client = make(ADMIN)
    client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF)
    store.data["staff"][RIYA]["active"] = False
    me = client.get("/staff/api/me").json()
    assert me["email"] == ADMIN and me["acting_as"] is False


def test_changes_made_while_switched_are_audited_with_the_admin(make, store):
    client = make(ADMIN)
    client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF)
    made = client.post(
        "/staff/api/requests", json={"display_id": "34", "reason": "Test", "brief": "x"}, headers=CSRF
    )
    assert made.status_code in (200, 201)
    entries = list(store.data["audit"].values())
    switched = [e for e in entries if "Switched to Riya" in e["summary"]]
    assert switched and switched[0]["actor_email"] == ADMIN
    acted = [e for e in entries if e["actor_email"] == RIYA]
    assert not acted or all(ADMIN in e["summary"] for e in acted)


def test_signing_out_clears_the_switch(make):
    client = make(ADMIN)
    client.post("/staff/api/switch", json={"email": RIYA}, headers=CSRF)
    client.post("/staff/api/logout", headers=CSRF)
    assert client.get("/staff/api/me").status_code == 401
