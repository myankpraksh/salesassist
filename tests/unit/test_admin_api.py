import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import systems
from app.api import admin
from app.services import knowledge, planogram
from app.store.docstore import get_docstore, reset_docstore, use_memory_docstore

HEADERS = {"X-Requested-With": "sa"}
DEMO_MAP = {"width": 7, "height": 7, "walls": [[[0, 4], [5, 4]]]}


DEMO_SEED = {
    "map": {**DEMO_MAP, "zones": []},
    "displays": [
        {"id": "34", "name": "Laptops display 34", "sku": "CB-ASTER14-8", "cell": [2, 1], "facing": "S", "zone": ""},
        {"id": "28", "name": "Laptops display 28", "sku": "LT-VOLT-G15", "cell": [4, 1], "facing": "S", "zone": ""},
        {"id": "12", "name": "TVs display 12", "sku": "TV-NIMBUS-55", "cell": [2, 5], "facing": "N", "zone": ""},
    ],
}


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    seed = tmp_path / "planogram.json"
    seed.write_text(json.dumps(DEMO_SEED))
    monkeypatch.setattr(planogram, "SEED_FILE", seed)
    for name in ("KNOWLEDGE_DATA_STORE", "BOOTSTRAP_MANAGERS", "STAFF_DEV_ROLE", "K_SERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STAFF_DEV_EMAIL", "boss@x.com")
    use_memory_docstore()
    asyncio.run(planogram.ensure_seeded())
    yield
    reset_docstore()


def make_client() -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    return TestClient(app)


@pytest.fixture
def client():
    return make_client()


@pytest.fixture
def rep_client(monkeypatch):
    monkeypatch.setenv("STAFF_DEV_EMAIL", "rep@x.com")
    monkeypatch.setenv("STAFF_DEV_ROLE", "rep")
    return make_client()


# ------------------------------------------------------------ who may call


def test_anonymous_is_refused(client, monkeypatch):
    monkeypatch.delenv("STAFF_DEV_EMAIL")
    assert client.get("/staff/api/displays").status_code == 401
    assert client.put("/staff/api/map", json=DEMO_MAP, headers=HEADERS).status_code == 401
    assert client.get("/staff/api/audit").status_code == 401


def test_rep_reads_but_cannot_write(rep_client):
    assert rep_client.get("/staff/api/displays").status_code == 200
    assert rep_client.get("/staff/api/map").status_code == 200
    assert rep_client.get("/staff/api/knowledge").status_code == 200
    assert rep_client.get("/staff/api/knowledge/search", params={"q": "return"}).status_code == 200
    assert rep_client.post("/staff/api/displays/check", headers=HEADERS, json={"cell": [6, 0], "facing": "S"}).status_code == 200
    writes = [
        ("post", "/staff/api/displays", {"cell": [6, 0], "facing": "S"}),
        ("put", "/staff/api/displays/34", {"name": "x"}),
        ("delete", "/staff/api/displays/34", None),
        ("post", "/staff/api/displays/34/restore", None),
        ("put", "/staff/api/map", DEMO_MAP),
        ("post", "/staff/api/knowledge", {"title": "t", "kind": "faq", "body": "b"}),
        ("post", "/staff/api/knowledge/reindex", None),
        ("delete", "/staff/api/knowledge/x", None),
        ("post", "/staff/api/data/purge-visits", {"all": True}),
        ("post", "/staff/api/data/reset-demo", {"confirm": "RESET"}),
    ]
    for method, path, body in writes:
        response = getattr(rep_client, method)(path, headers=HEADERS, **({"json": body} if body is not None else {}))
        assert response.status_code == 403, (method, path)
    for path in ("/staff/api/audit", "/staff/api/settings"):
        assert rep_client.get(path).status_code == 403


def test_write_without_the_header_is_refused(client):
    assert client.post("/staff/api/displays", json={"cell": [6, 0]}).status_code == 403


# ------------------------------------------------------------ displays and the map


def test_list_displays_with_product_and_qr(client):
    body = client.get("/staff/api/displays").json()
    by_id = {d["id"]: d for d in body["displays"]}
    assert set(by_id) == {"12", "28", "34"}
    assert by_id["34"]["product"] == "Aster Chromebook 14 (8 GB, 128 GB)"
    assert by_id["34"]["qr_url"] == "/qr/34.svg"
    assert by_id["34"]["status"] == "active"


def test_create_update_retire_restore_cycle(client):
    created = client.post(
        "/staff/api/displays", headers=HEADERS, json={"cell": [6, 0], "facing": "S", "name": "New one"}
    )
    assert created.status_code == 200
    new = created.json()
    assert new["id"] == "35" and new["product"] is None
    updated = client.put("/staff/api/displays/35", headers=HEADERS, json={"name": "Renamed"})
    assert updated.json()["name"] == "Renamed"
    retired = client.delete("/staff/api/displays/35", headers=HEADERS)
    assert retired.json()["status"] == "retired"
    ids = [d["id"] for d in client.get("/staff/api/displays").json()["displays"]]
    assert "35" not in ids
    ids = [d["id"] for d in client.get("/staff/api/displays", params={"include_retired": "true"}).json()["displays"]]
    assert "35" in ids
    restored = client.post("/staff/api/displays/35/restore", headers=HEADERS)
    assert restored.json()["status"] == "active"


def test_error_statuses(client):
    bad = client.post("/staff/api/displays", headers=HEADERS, json={"cell": [2, 0], "facing": "S"})
    assert bad.status_code == 422
    body = bad.json()
    assert "blocked" in body["detail"] and body["problems"]
    assert client.post("/staff/api/displays", headers=HEADERS, json={"id": "34", "cell": [6, 0]}).status_code == 409
    assert client.put("/staff/api/displays/99", headers=HEADERS, json={"name": "x"}).status_code == 404
    assert client.get("/staff/api/displays/99").status_code == 404
    assert client.delete("/staff/api/displays/99", headers=HEADERS).status_code == 404
    assert client.put("/staff/api/displays/34", headers=HEADERS, json={"sku": "NOPE"}).status_code == 422


def test_check_placement_route(client):
    ok = client.post("/staff/api/displays/check", headers=HEADERS, json={"cell": [6, 0], "facing": "S", "sku": None}).json()
    assert ok == {"ok": True, "problems": []}
    bad = client.post("/staff/api/displays/check", headers=HEADERS, json={"cell": [2, 1], "facing": "S"}).json()
    assert bad["ok"] is False and "already used" in bad["problems"][0]
    same = client.post("/staff/api/displays/check", headers=HEADERS, json={"id": "34", "cell": [2, 1], "facing": "S", "sku": "CB-ASTER14-8"})
    assert same.json()["ok"] is True


def test_map_routes(client):
    assert client.get("/staff/api/map").json()["width"] == 7
    saved = client.put(
        "/staff/api/map",
        headers=HEADERS,
        json={**DEMO_MAP, "width": 8, "zones": [{"name": "Front", "x1": 0, "y1": 0, "x2": 7, "y2": 3}]},
    )
    assert saved.status_code == 200 and saved.json()["zones"][0]["name"] == "Front"
    rejected = client.put("/staff/api/map", headers=HEADERS, json={"width": 7, "height": 3, "walls": []})
    assert rejected.status_code == 422 and rejected.json()["problems"]
    assert client.get("/staff/api/map").json()["width"] == 8


# ------------------------------------------------------------ knowledge


def test_knowledge_crud_and_search(client):
    created = client.post(
        "/staff/api/knowledge",
        headers=HEADERS,
        json={"title": "Gift wrap", "kind": "faq", "body": "Gift wrap is free at the billing counter."},
    )
    assert created.status_code == 200
    doc_id = created.json()["id"]
    listing = client.get("/staff/api/knowledge", params={"q": "gift"}).json()
    assert listing["total"] == 1 and "body" not in listing["docs"][0] and listing["docs"][0]["chars"] > 0
    assert client.get(f"/staff/api/knowledge/{doc_id}").json()["body"].startswith("Gift wrap")
    found = client.get("/staff/api/knowledge/search", params={"q": "gift wrap"}).json()
    assert found["status"] == "ok" and found["results"][0]["doc_id"] == doc_id
    changed = client.put(f"/staff/api/knowledge/{doc_id}", headers=HEADERS, json={"body": "Gift wrap costs nothing."})
    assert changed.json()["body"] == "Gift wrap costs nothing."
    assert client.delete(f"/staff/api/knowledge/{doc_id}", headers=HEADERS).json()["deleted"] is True
    assert client.get(f"/staff/api/knowledge/{doc_id}").status_code == 404
    assert client.put(f"/staff/api/knowledge/{doc_id}", headers=HEADERS, json={"body": "x"}).status_code == 404
    bad = client.post("/staff/api/knowledge", headers=HEADERS, json={"title": "", "kind": "nope", "body": ""})
    assert bad.status_code == 422 and len(bad.json()["problems"]) == 3


def test_knowledge_upload(client):
    text = client.post(
        "/staff/api/knowledge/upload",
        headers=HEADERS,
        files={"file": ("opening_hours.txt", b"We open at 10 am.", "text/plain")},
        data={"kind": "faq"},
    )
    assert text.status_code == 200
    assert text.json()["title"] == "Opening hours" and text.json()["kind"] == "faq"
    page = b"<html><head><title>Warranty</title></head><body><h1>Warranty</h1><p>One year.</p><script>x()</script></body></html>"
    html_doc = client.post(
        "/staff/api/knowledge/upload", headers=HEADERS, files={"file": ("w.html", page, "text/html")}
    )
    assert html_doc.status_code == 200
    assert html_doc.json()["title"] == "Warranty" and "One year." in html_doc.json()["body"]
    assert "x()" not in html_doc.json()["body"]
    md = client.post(
        "/staff/api/knowledge/upload",
        headers=HEADERS,
        files={"file": ("guide.md", b"# Guide\n\n- one", "text/markdown")},
        data={"title": "My guide", "kind": "guide"},
    )
    assert md.json()["title"] == "My guide" and md.json()["body"].startswith("# Guide")


def test_knowledge_upload_refusals(client):
    pdf = client.post("/staff/api/knowledge/upload", headers=HEADERS, files={"file": ("a.pdf", b"%PDF", "application/pdf")})
    assert pdf.status_code == 422
    big = client.post(
        "/staff/api/knowledge/upload",
        headers=HEADERS,
        files={"file": ("big.txt", b"a" * (1024 * 1024 + 1), "text/plain")},
    )
    assert big.status_code == 422 and "1 MB" in big.json()["detail"]
    too_long = client.post(
        "/staff/api/knowledge/upload",
        headers=HEADERS,
        files={"file": ("long.txt", b"a" * (150 * 1024), "text/plain")},
    )
    assert too_long.status_code == 422 and "100 KB" in too_long.json()["detail"]
    binary = client.post(
        "/staff/api/knowledge/upload", headers=HEADERS, files={"file": ("b.txt", b"\xff\xfe\x00bad", "text/plain")}
    )
    assert binary.status_code == 422
    empty = client.post("/staff/api/knowledge/upload", headers=HEADERS, files={"file": ("e.txt", b"  ", "text/plain")})
    assert empty.status_code == 422


def test_knowledge_reindex_without_a_data_store(client):
    asyncio.run(knowledge.ensure_seeded())
    result = client.post("/staff/api/knowledge/reindex", headers=HEADERS).json()
    assert result["configured"] is False and result["docs"] > 10


def test_reindex_route_with_a_data_store(client, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_DATA_STORE", "projects/p/locations/global/collections/default_collection/dataStores/s")
    pushed = []
    monkeypatch.setattr(knowledge, "_remote_upsert", lambda doc, create: pushed.append(doc["id"]))
    monkeypatch.setattr(knowledge, "_remote_list_ids", lambda: ["spec-old", "a-note"])
    deleted = []
    monkeypatch.setattr(knowledge, "_remote_delete", deleted.append)
    client.post("/staff/api/knowledge", headers=HEADERS, json={"title": "A note", "kind": "faq", "body": "text"})
    result = client.post("/staff/api/knowledge/reindex", headers=HEADERS).json()
    assert result["indexed"] == 1 and result["removed"] == 1
    assert deleted == ["spec-old"]
    assert client.get("/staff/api/settings").json()["knowledge"]["indexed"] == 1


# ------------------------------------------------------------ audit and settings


def test_audit_lists_writes_and_filters(client):
    client.post("/staff/api/displays", headers=HEADERS, json={"cell": [6, 0], "facing": "S"})
    client.post("/staff/api/knowledge", headers=HEADERS, json={"title": "A", "kind": "faq", "body": "b"})
    everything = client.get("/staff/api/audit").json()
    assert everything["total"] == 2
    entry = everything["entries"][0]
    assert entry["entity"] == "knowledge" and entry["actor_email"] == "boss@x.com"
    only = client.get("/staff/api/audit", params={"entity": "display"}).json()
    assert [e["entity"] for e in only["entries"]] == ["display"]
    assert client.get("/staff/api/audit", params={"range": "today"}).json()["total"] == 2
    assert client.get("/staff/api/audit", params={"range": "7d", "limit": 1}).json()["entries"].__len__() == 1
    assert client.get("/staff/api/audit", params={"actor": "other@x.com"}).json()["total"] == 0
    assert client.get("/staff/api/audit", params={"range": "custom", "from": "2020-01-01", "to": "2020-01-31"}).json()["total"] == 0
    assert client.get("/staff/api/audit", params={"range": "custom", "from": "2020-01-01"}).status_code == 422
    assert client.get("/staff/api/audit", params={"range": "forever"}).status_code == 422


def test_settings(client):
    asyncio.run(knowledge.ensure_seeded())
    body = client.get("/staff/api/settings").json()
    assert body["store"] == {"name": "Demo Store 12", "code": "STORE-12", "tz": "Asia/Kolkata"}
    assert body["google_signin_configured"] is False
    assert set(body["counts"]) == {"displays", "products", "requests", "orders", "visits"}
    assert body["counts"]["displays"] == 3 and body["counts"]["products"] > 10
    assert body["knowledge"]["docs"] == body["knowledge"]["pending"] > 10


# ------------------------------------------------------------ data tools


def put(collection, doc_id, doc):
    asyncio.run(get_docstore().set(collection, doc_id, doc))


def count(collection):
    return len(asyncio.run(get_docstore().list(collection)))


def test_purge_visits_before_a_date_and_all(client):
    old, new = 1_700_000_000, 1_900_000_000  # Nov 2023 and Mar 2030
    put("visits", "s1", {"session_id": "s1", "last_seen": old})
    put("visits", "s2", {"session_id": "s2", "last_seen": new})
    put("events", "e1", {"session_id": "s1", "at": old})
    put("events", "e2", {"session_id": "s2", "at": new})
    put("events", "e3", {"session_id": "s1", "at": new})  # belongs to a purged visit
    result = client.post("/staff/api/data/purge-visits", headers=HEADERS, json={"before": "2025-01-01", "all": False})
    assert result.json() == {"visits_deleted": 1, "events_deleted": 2}
    assert count("visits") == 1 and count("events") == 1
    assert client.post("/staff/api/data/purge-visits", headers=HEADERS, json={"before": "soon"}).status_code == 422
    assert client.post("/staff/api/data/purge-visits", headers=HEADERS, json={"before": None}).status_code == 422
    result = client.post("/staff/api/data/purge-visits", headers=HEADERS, json={"before": None, "all": True})
    assert result.json() == {"visits_deleted": 1, "events_deleted": 1}
    assert count("visits") == 0 and count("events") == 0
    entries = client.get("/staff/api/audit", params={"entity": "data"}).json()["entries"]
    assert len(entries) == 2


def test_reset_demo(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        systems, "get_systems", lambda: SimpleNamespace(orders=SimpleNamespace(reset_state=lambda: calls.append(1))), raising=False
    )
    put("requests", "r1", {"id": "r1"})
    put("visits", "v1", {"session_id": "v1", "last_seen": 1})
    put("events", "e1", {"at": 1})
    put("kb_docs", "keep", {"id": "keep", "title": "t", "kind": "faq", "body": "b"})
    refused = client.post("/staff/api/data/reset-demo", headers=HEADERS, json={"confirm": "yes"})
    assert refused.status_code == 422 and calls == []
    done = client.post("/staff/api/data/reset-demo", headers=HEADERS, json={"confirm": "RESET"})
    assert done.status_code == 200
    assert done.json() == {"reset": True, "orders_reset": True, "cleared": {"requests": 1, "visits": 1, "events": 1}}
    assert calls == [1]
    assert count("requests") == count("visits") == count("events") == 0
    assert count("kb_docs") == 1
    assert client.get("/staff/api/audit", params={"entity": "data"}).json()["total"] == 1


def test_reset_demo_works_without_the_orders_system(client, monkeypatch):
    monkeypatch.delattr(systems, "get_systems", raising=False)
    done = client.post("/staff/api/data/reset-demo", headers=HEADERS, json={"confirm": "RESET"})
    assert done.json()["orders_reset"] is False


# ------------------------------------------------------------ public QR pages


def test_qr_page_and_svg(client, monkeypatch):
    monkeypatch.delenv("STAFF_DEV_EMAIL")  # public: no sign in
    page = client.get("/qr")
    assert page.status_code == 200
    assert "Aster Chromebook 14" in page.text and "Display 34" in page.text and "<svg" in page.text
    svg = client.get("/qr/34.svg")
    assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in svg.content
    assert client.get("/qr/999.svg").status_code == 404


def test_retired_display_has_no_qr_and_no_shopper_page(client):
    client.delete("/staff/api/displays/28", headers=HEADERS)
    assert client.get("/qr/28.svg").status_code == 404
    assert "Display 28" not in client.get("/qr").text
    assert asyncio.run(planogram.get_display("28")) is None
    client.post("/staff/api/displays/28/restore", headers=HEADERS)
    assert client.get("/qr/28.svg").status_code == 200


def test_reset_demo_with_the_real_systems(client):
    put("requests", "r1", {"id": "r1"})
    done = client.post("/staff/api/data/reset-demo", headers=HEADERS, json={"confirm": "RESET"})
    assert done.status_code == 200
    assert done.json()["orders_reset"] is True
    assert count("requests") == 0
