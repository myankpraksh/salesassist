"""Help requests: the service rules and the REST routes."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth_routes, core
from app.services import help_requests as hr
from app.services.common import ServiceError, system_actor
from app.store.docstore import reset_docstore, use_memory_docstore

CSRF = {"X-Requested-With": "sa"}


def person(email, role="rep"):
    return {"email": email, "name": email.split("@")[0].title(), "role": role, "via": "web"}


RAVI, SANA, BOSS = person("ravi@x.test"), person("sana@x.test"), person("boss@x.test", "manager")


@pytest.fixture(autouse=True)
def store(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "K_SERVICE", "BOOTSTRAP_MANAGERS"):
        monkeypatch.delenv(name, raising=False)
    found = use_memory_docstore()
    yield found
    reset_docstore()


async def new(actor=None):
    return await hr.create("34", "s-1", "price match", "Budget 40k", actor or system_actor("shopper"))


async def test_create_and_flow(store):
    made = await new()
    assert made["status"] == "open" and made["display_id"] == "34" and made["notes"] == []
    taken = await hr.accept(made["id"], RAVI)
    assert (taken["status"], taken["rep_email"], taken["rep_name"]) == ("accepted", "ravi@x.test", "Ravi")
    assert (await hr.accept(made["id"], RAVI))["status"] == "accepted"  # same rep twice is fine
    with pytest.raises(ServiceError) as other:
        await hr.accept(made["id"], SANA)
    assert other.value.code == "conflict"
    noted = await hr.add_note(made["id"], "Shopper is at the TV bay", SANA)
    assert noted["notes"][0]["by"] == "Sana"
    done = await hr.resolve(made["id"], "Sold a laptop", RAVI)
    assert done["status"] == "resolved" and done["resolved_at"] and len(done["notes"]) == 2
    with pytest.raises(ServiceError):
        await hr.resolve(made["id"], "", RAVI)
    again = await hr.reopen(made["id"], SANA)
    assert (again["status"], again["rep_email"], again["accepted_at"]) == ("open", "", None)
    with pytest.raises(ServiceError):
        await hr.reopen(made["id"], SANA)
    entries = [a["entity"] + ":" + a["action"] for a in store.data["audit"].values()]
    assert entries.count("request:update") == 5 and "request:create" in entries


async def test_cancel_edit_and_delete_rules():
    made = await new()
    edited = await hr.update(made["id"], {"brief": "Wants 16 GB", "display_id": "28"}, RAVI)
    assert (edited["brief"], edited["display_id"]) == ("Wants 16 GB", "28")
    with pytest.raises(ServiceError):
        await hr.update(made["id"], {"status": "resolved"}, RAVI)
    with pytest.raises(ServiceError):
        await hr.update(made["id"], {"reason": " "}, RAVI)
    cancelled = await hr.update(made["id"], {"status": "cancelled"}, RAVI)
    assert cancelled["status"] == "cancelled"
    assert (await hr.reopen(made["id"], RAVI))["status"] == "open"
    with pytest.raises(ServiceError) as rep:
        await hr.delete(made["id"], RAVI)
    assert rep.value.code == "forbidden"
    await hr.delete(made["id"], BOSS)
    assert await hr.get(made["id"]) is None
    with pytest.raises(ServiceError) as gone:
        await hr.accept(made["id"], RAVI)
    assert gone.value.code == "not_found"


async def test_only_staff_may_write():
    made = await new()
    nobody = {"email": "a@x.test", "role": "visitor"}
    for call in (hr.accept(made["id"], nobody), hr.add_note(made["id"], "x", nobody), hr.reopen(made["id"], nobody)):
        with pytest.raises(ServiceError) as error:
            await call
        assert error.value.code == "forbidden"
    with pytest.raises(ServiceError):
        await hr.create("34", "", "", "", RAVI)  # a reason is needed


async def test_list_filters_and_order(store):
    a = await new()
    b = await hr.create("28", "s-2", "stock", "", RAVI)
    c = await hr.create("34", "s-3", "emi", "", RAVI)
    store.data["requests"][a["id"]]["created_at"] = 100.0
    store.data["requests"][b["id"]]["created_at"] = 200.0
    store.data["requests"][c["id"]]["created_at"] = 300.0
    await hr.accept(b["id"], RAVI)
    assert [r["id"] for r in await hr.list_requests()] == [c["id"], b["id"], a["id"]]
    assert [r["id"] for r in await hr.list_requests(status="open")] == [c["id"], a["id"]]
    assert len(await hr.list_requests(status="open,accepted")) == 3
    assert [r["id"] for r in await hr.list_requests(display="28")] == [b["id"]]
    assert [r["id"] for r in await hr.list_requests(since=150, until=300)] == [b["id"]]
    assert len(await hr.list_requests(limit=1)) == 1


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(auth_routes.router)
    app.include_router(core.router)
    return TestClient(app)


def as_user(monkeypatch, email):
    monkeypatch.setenv("STAFF_DEV_EMAIL", email)
    monkeypatch.setenv("BOOTSTRAP_MANAGERS", "boss@x.test")
    monkeypatch.setenv("STAFF_DEV_ROLE", "rep")  # used only for people who are not bootstrap managers


def test_requests_over_rest(client, monkeypatch):
    as_user(monkeypatch, "ravi@x.test")
    made = client.post("/staff/api/requests", json={"display_id": "34", "reason": "price", "brief": "b"}, headers=CSRF).json()
    assert made["display"] == "34" and made["minutes_ago"] == 0
    listed = client.get("/staff/api/requests?status=open").json()
    assert [r["id"] for r in listed["requests"]] == [made["id"]]
    taken = client.post(f"/staff/api/requests/{made['id']}/accept", headers=CSRF).json()
    assert taken["status"] == "accepted" and taken["rep"] == "Ravi"  # the signed in person
    assert client.post("/staff/api/requests", json={"reason": ""}, headers=CSRF).status_code == 422
    note = client.post(f"/staff/api/requests/{made['id']}/notes", json={"text": "on my way"}, headers=CSRF)
    assert note.json()["notes"][0]["text"] == "on my way"
    assert client.post(f"/staff/api/requests/{made['id']}/resolve", json={"note": "done"}, headers=CSRF).json()["status"] == "resolved"
    assert client.post(f"/staff/api/requests/{made['id']}/resolve", headers=CSRF).status_code == 409
    assert client.post(f"/staff/api/requests/{made['id']}/reopen", headers=CSRF).json()["status"] == "open"
    assert client.put(f"/staff/api/requests/{made['id']}", json={"status": "cancelled"}, headers=CSRF).json()["status"] == "cancelled"
    assert client.get("/staff/api/requests/nope").status_code == 404
    assert client.delete(f"/staff/api/requests/{made['id']}", headers=CSRF).status_code == 403
    as_user(monkeypatch, "boss@x.test")
    assert client.delete(f"/staff/api/requests/{made['id']}", headers=CSRF).status_code == 200
    assert client.get(f"/staff/api/requests/{made['id']}").json()["detail"] == "No such request."
    assert client.get("/staff/api/requests?range=7d").json()["requests"] == []
    assert client.get("/staff/api/requests?range=weird").status_code == 422
