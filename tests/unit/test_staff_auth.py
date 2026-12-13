"""Sign in, roles, CSRF, the team rules and agent codes."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.api import auth_routes, core
from app.services import team
from app.services.common import ServiceError
from app.store.docstore import reset_docstore, use_memory_docstore

CSRF = {"X-Requested-With": "sa"}
BOSS = "boss@shop.test"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "STAFF_DEV_ROLE", "K_SERVICE", "BOOTSTRAP_MANAGERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-1")
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setenv("BOOTSTRAP_MANAGERS", BOSS)


@pytest.fixture
def store():
    found = use_memory_docstore()
    yield found
    reset_docstore()


def add_person(store, email, role="rep", active=True):
    store.data.setdefault("staff", {})[email] = {
        "email": email, "name": email.split("@")[0], "role": role,
        "active": active, "last_login": None, "added_by": "test",
    }


@pytest.fixture
def google(monkeypatch):
    """Google's check, replaced: the token text names the person."""
    seen = {}

    def verify(token, request, audience=None):
        seen["audience"] = audience
        if token.startswith("bad"):
            raise ValueError("Token used too late")
        email, _, verified = token.partition("|")
        return {"email": email, "email_verified": verified != "unverified",
                "name": email.split("@")[0].title(), "picture": "http://pic/x"}

    monkeypatch.setattr(auth.id_token, "verify_oauth2_token", verify)
    return seen


def make_client(reverse=False):
    app = FastAPI()
    routers = [auth_routes.router, core.router]
    for router in reversed(routers) if reverse else routers:
        app.include_router(router)
    return TestClient(app)


@pytest.fixture
def client(store, google):
    return make_client()


def sign_in(client, email, headers=None):
    return client.post("/staff/api/login", json={"credential": email}, headers=CSRF if headers is None else headers)


# ---- Google token and the cookie -------------------------------------------------------


def test_login_checks_the_token_and_sets_a_safe_cookie(client, store, google):
    add_person(store, "ravi@shop.test")
    response = sign_in(client, "ravi@shop.test")
    assert response.status_code == 200
    assert response.json() == {"email": "ravi@shop.test", "name": "ravi", "role": "rep", "picture": "http://pic/x"}
    assert google["audience"] == "client-1"
    cookie = response.headers["set-cookie"]
    assert "sa_staff=" in cookie and "HttpOnly" in cookie and "Max-Age=28800" in cookie
    assert "samesite=lax" in cookie.lower() and "Secure" not in cookie
    assert client.get("/staff/api/me").json()["email"] == "ravi@shop.test"
    assert store.data["staff"]["ravi@shop.test"]["last_login"]
    assert any(a["action"] == "login" for a in store.data["audit"].values())


def test_cookie_is_secure_behind_https(client, store):
    add_person(store, "ravi@shop.test")
    cookie = sign_in(client, "ravi@shop.test", {**CSRF, "x-forwarded-proto": "https"}).headers["set-cookie"]
    assert "Secure" in cookie


def test_bad_tokens_and_unknown_people_are_refused(client, store):
    assert sign_in(client, "bad-token").status_code == 401
    assert sign_in(client, "ravi@shop.test|unverified").status_code == 401
    unknown = sign_in(client, "nobody@shop.test")
    assert unknown.status_code == 403
    assert unknown.json() == {"detail": "not_authorised", "email": "nobody@shop.test"}
    add_person(store, "gone@shop.test", active=False)
    assert sign_in(client, "gone@shop.test").status_code == 403
    assert client.post("/staff/api/login", json={}, headers=CSRF).status_code == 422
    assert client.get("/staff/api/me").status_code == 401


def test_login_needs_google_configured(client, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID")
    assert sign_in(client, BOSS).status_code == 503
    assert client.get("/staff/api/config").json() == {"google_client_id": "", "dev_login": False}


def test_bootstrap_manager_signs_in_without_a_record(client, store):
    assert sign_in(client, BOSS).json()["role"] == "manager"
    assert store.data["staff"][BOSS]["role"] == "manager"


def test_tampered_or_expired_cookie_is_refused(client, store, monkeypatch):
    add_person(store, "ravi@shop.test")
    sign_in(client, "ravi@shop.test")
    monkeypatch.setattr(auth, "MAX_AGE", -1)
    assert client.get("/staff/api/me").status_code == 401
    monkeypatch.setattr(auth, "MAX_AGE", 8 * 60 * 60)
    assert client.get("/staff/api/me").status_code == 200
    client.cookies.clear()
    client.cookies.set("sa_staff", "garbage")
    assert client.get("/staff/api/me").status_code == 401


def test_logout_clears_the_cookie(client, store):
    add_person(store, "ravi@shop.test")
    sign_in(client, "ravi@shop.test")
    assert client.post("/staff/api/logout").status_code == 403  # no CSRF header
    assert client.post("/staff/api/logout", headers=CSRF).status_code == 200
    assert client.get("/staff/api/me").status_code == 401


def test_writes_need_the_csrf_header(client, store):
    add_person(store, "ravi@shop.test")
    assert sign_in(client, "ravi@shop.test", {}).status_code == 403
    sign_in(client, "ravi@shop.test")
    assert client.post("/staff/api/agent-code").status_code == 403
    assert client.post("/staff/api/agent-code", headers={"X-Requested-With": "other"}).status_code == 403
    assert client.post("/staff/api/agent-code", headers=CSRF).status_code == 200


# ---- roles on every endpoint ---------------------------------------------------------------

STAFF_CALLS = [
    ("GET", "/staff/api/requests", None),
    ("GET", "/staff/api/requests/rq-1", None),
    ("POST", "/staff/api/requests", {"display_id": "34", "reason": "price"}),
    ("PUT", "/staff/api/requests/rq-1", {"brief": "new"}),
    ("POST", "/staff/api/requests/rq-1/notes", {"text": "hi"}),
    ("POST", "/staff/api/requests/rq-1/accept", None),
    ("POST", "/staff/api/requests/rq-1/resolve", {"note": "done"}),
    ("POST", "/staff/api/requests/rq-1/reopen", None),
    ("GET", "/staff/api/products", None),
    ("GET", "/staff/api/products/CB-ASTER14-8", None),
    ("GET", "/staff/api/orders", None),
    ("POST", "/staff/api/agent-code", None),
]
MANAGER_CALLS = [
    ("GET", "/staff/api/activity?range=7d", None),
    ("GET", "/staff/api/visits?range=today", None),
    ("POST", "/staff/api/summary", {"range": "7d"}),
    ("GET", "/staff/api/team", None),
    ("PUT", "/staff/api/team/new@shop.test", {"role": "rep"}),
    ("DELETE", "/staff/api/team/rep@shop.test", None),
    ("POST", "/staff/api/data/purge-visits", {"all": True}),
    ("DELETE", "/staff/api/requests/rq-1", None),
]


def call(client, method, path, body):
    return client.request(method, path, json=body, headers=CSRF)


@pytest.fixture
def roster(store):
    add_person(store, "rep@shop.test", "rep")
    store.data["requests"] = {"rq-1": {
        "id": "rq-1", "display_id": "34", "session_id": "s", "reason": "price", "brief": "",
        "status": "open", "rep_email": "", "rep_name": "", "notes": [],
        "created_at": 1.0, "accepted_at": None, "resolved_at": None}}


@pytest.mark.parametrize("reverse", [False, True])
def test_anonymous_gets_401_everywhere(store, google, roster, reverse):
    client = make_client(reverse)
    for method, path, body in STAFF_CALLS + MANAGER_CALLS:
        assert call(client, method, path, body).status_code == 401, (method, path)


def test_rep_cannot_use_manager_endpoints(client, roster):
    sign_in(client, "rep@shop.test")
    for method, path, body in MANAGER_CALLS:
        assert call(client, method, path, body).status_code == 403, (method, path)
    for method, path, body in STAFF_CALLS:
        assert call(client, method, path, body).status_code in (200, 409), (method, path)


def test_manager_can_use_everything(client, roster):
    sign_in(client, BOSS)
    for method, path, body in STAFF_CALLS + MANAGER_CALLS:
        got = call(client, method, path, body)
        assert got.status_code in (200, 409), (method, path, got.text)


def test_removed_person_loses_access_at_once(client, store, roster):
    sign_in(client, "rep@shop.test")
    assert client.get("/staff/api/requests").status_code == 200
    store.data["staff"]["rep@shop.test"]["active"] = False
    assert client.get("/staff/api/requests").status_code == 401
    assert client.get("/staff/api/me").status_code == 401


def test_role_is_read_on_every_request(client, store, roster):
    sign_in(client, "rep@shop.test")
    assert client.get("/staff/api/team").status_code == 403
    store.data["staff"]["rep@shop.test"]["role"] = "manager"
    assert client.get("/staff/api/team").status_code == 200
    store.data["staff"]["rep@shop.test"]["role"] = "rep"
    assert client.get("/staff/api/team").status_code == 403


def test_team_rules_over_rest(client, roster):
    sign_in(client, BOSS)
    people = client.get("/staff/api/team").json()["people"]
    assert [p["email"] for p in people] == [BOSS, "rep@shop.test"]
    added = client.put("/staff/api/team/New@Shop.test", json={"role": "rep", "name": "Nina"}, headers=CSRF)
    assert added.json()["email"] == "new@shop.test" and added.json()["added_by"] == BOSS
    assert client.put("/staff/api/team/x@shop.test", json={"role": "boss"}, headers=CSRF).status_code == 422
    assert client.put("/staff/api/team/not-an-email", json={"role": "rep"}, headers=CSRF).status_code == 422
    assert client.delete(f"/staff/api/team/{BOSS}", headers=CSRF).status_code == 403
    assert client.delete("/staff/api/team/rep@shop.test", headers=CSRF).json()["active"] is False
    assert client.delete("/staff/api/team/ghost@shop.test", headers=CSRF).status_code == 404


def test_dev_login_only_off_cloud_run(store, monkeypatch):
    monkeypatch.setenv("STAFF_DEV_EMAIL", "dev@shop.test")
    client = make_client()
    assert client.get("/staff/api/config").json()["dev_login"] is True
    me = client.get("/staff/api/me").json()
    assert (me["email"], me["role"]) == ("dev@shop.test", "manager")
    monkeypatch.setenv("STAFF_DEV_ROLE", "rep")
    assert client.get("/staff/api/me").json()["role"] == "rep"
    monkeypatch.setenv("K_SERVICE", "salesassist")
    assert client.get("/staff/api/config").json()["dev_login"] is False
    assert client.get("/staff/api/me").status_code == 401


def test_staff_pages_and_redirects(client):
    assert "SalesAssist" in client.get("/staff").text
    assert client.get("/staff/requests").status_code == 200
    assert client.get("/staff/api").status_code == 404
    moved = client.get("/rep", follow_redirects=False)
    assert moved.status_code in (302, 307) and moved.headers["location"] == "/staff"
    assert client.get("/manager", follow_redirects=False).headers["location"] == "/staff"


# ---- team service rules -----------------------------------------------------------------------


def boss():
    return {"email": BOSS, "name": "Boss", "role": "manager", "via": "web"}


async def test_team_service_rules(store):
    me = {"email": "mia@shop.test", "name": "Mia", "role": "manager", "via": "web"}
    await team.upsert_person("mia@shop.test", {"role": "manager"}, boss())
    with pytest.raises(ServiceError) as demote:
        await team.upsert_person("mia@shop.test", {"role": "rep"}, me)
    assert demote.value.code == "forbidden"
    with pytest.raises(ServiceError):
        await team.deactivate_person("mia@shop.test", me)
    with pytest.raises(ServiceError):
        await team.upsert_person(BOSS, {"role": "rep"}, me)
    with pytest.raises(ServiceError):
        await team.deactivate_person(BOSS, me)
    await team.upsert_person("mia@shop.test", {"name": "Mia M"}, me)  # her own name is fine
    rep = {"email": "r@shop.test", "name": "R", "role": "rep", "via": "web"}
    with pytest.raises(ServiceError) as rep_edit:
        await team.upsert_person("x@shop.test", {"role": "rep"}, rep)
    assert rep_edit.value.code == "forbidden"
    assert await team.role_of(BOSS) == "manager"
    assert await team.role_of("MIA@shop.test") == "manager"
    await team.deactivate_person("mia@shop.test", boss())
    assert await team.role_of("mia@shop.test") is None
    audited = {a["entity"] for a in store.data["audit"].values()}
    assert audited == {"team"}


async def test_seeding_adds_bootstrap_managers(store):
    await team.ensure_seeded()
    await team.ensure_seeded()
    people = list(store.data["staff"])
    assert BOSS in people and people.count(BOSS) == 1
    assert len(people) == 1 + len(team.DEMO_USERS)  # the boss and the made-up test people


# ---- agent codes -----------------------------------------------------------------------------


async def test_agent_code_is_single_use_and_stored_hashed(store, monkeypatch):
    add_person(store, "rep@shop.test", "rep")
    actor = {"email": "rep@shop.test", "name": "Rep", "role": "rep", "via": "web"}
    issued = await team.issue_agent_code(actor)
    assert len(issued["code"]) == 6 and issued["code"].isdigit()
    assert issued["code"] not in str(store.data["agent_codes"])
    assert len(next(iter(store.data["agent_codes"]))) == 64
    who = await team.redeem_agent_code(issued["code"])
    assert who == {"email": "rep@shop.test", "name": "rep", "role": "rep", "via": "agent"}
    assert await team.redeem_agent_code(issued["code"]) is None
    assert await team.redeem_agent_code("000000") is None
    assert await team.redeem_agent_code("abc") is None


async def test_agent_code_expires_after_ten_minutes(store, monkeypatch):
    add_person(store, "rep@shop.test", "rep")
    actor = {"email": "rep@shop.test", "name": "Rep", "role": "rep", "via": "web"}
    clock = [1000.0]
    monkeypatch.setattr(team, "now", lambda: clock[0])
    issued = await team.issue_agent_code(actor)
    assert issued["expires_at"] == 1600.0
    clock[0] = 1599.0
    assert await team.redeem_agent_code(issued["code"]) is not None
    again = await team.issue_agent_code(actor)
    clock[0] = 2200.0
    assert await team.redeem_agent_code(again["code"]) is None


async def test_agent_code_carries_the_role_at_redemption(store):
    add_person(store, "rep@shop.test", "rep")
    actor = {"email": "rep@shop.test", "name": "Rep", "role": "rep", "via": "web"}
    first = await team.issue_agent_code(actor)
    store.data["staff"]["rep@shop.test"]["role"] = "manager"
    assert (await team.redeem_agent_code(first["code"]))["role"] == "manager"
    second = await team.issue_agent_code(actor)
    store.data["staff"]["rep@shop.test"]["active"] = False
    assert await team.redeem_agent_code(second["code"]) is None
    with pytest.raises(ServiceError):
        await team.issue_agent_code({"email": "x", "role": "visitor"})
