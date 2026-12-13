import pytest

from app.services import audit, knowledge, planogram
from app.services.common import ServiceError, system_actor
from app.store.docstore import get_docstore, reset_docstore, use_memory_docstore

MANAGER = {"email": "m@x.com", "name": "M", "role": "manager", "via": "web"}
REP = {"email": "r@x.com", "name": "R", "role": "rep", "via": "web"}
STORE = "projects/p/locations/global/collections/default_collection/dataStores/salesassist-knowledge"

PRODUCTS = [
    {
        "sku": "TV-ONE-55",
        "name": "One 55 inch TV",
        "brand": "One",
        "category": "tv",
        "price_inr": 1,
        "ram_gb": None,
        "storage_gb": None,
        "use_cases": ["movies"],
        "specs": {"screen": "55 inch 4K", "refresh_rate": "60 Hz"},
        "hsn_code": "85287217",
        "gst_rate_pct": 18,
    },
    {
        "sku": "LT-TWO",
        "name": "Two Laptop (16 GB, 512 GB)",
        "brand": "Two",
        "category": "laptop",
        "ram_gb": 16,
        "storage_gb": 512,
        "use_cases": ["study", "coding"],
        "specs": {"processor": "Fast chip", "os": "ChromeOS", "refresh_rate": "60 Hz"},
    },
]


class FakeCatalog:
    async def list_products(self, category="", q=""):
        return PRODUCTS


class FakeRemote:
    """Stands in for the data store: records calls, can fail on chosen ids."""

    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.fail: set[str] = set()
        self.calls: list[tuple] = []

    def upsert(self, doc, create):
        self.calls.append(("upsert", doc["id"], create))
        if doc["id"] in self.fail:
            raise RuntimeError("Discovery Engine answered 500: boom")
        self.docs[doc["id"]] = doc

    def delete(self, doc_id):
        self.calls.append(("delete", doc_id))
        self.docs.pop(doc_id, None)

    def list_ids(self):
        return list(self.docs)


@pytest.fixture(autouse=True)
def store(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_DATA_STORE", raising=False)
    monkeypatch.setattr(planogram, "_get_catalog", lambda: FakeCatalog())
    import app.systems.catalog as catalog

    monkeypatch.setattr(catalog, "get_catalog", lambda: FakeCatalog())
    use_memory_docstore()
    yield
    reset_docstore()


@pytest.fixture
def remote(monkeypatch):
    fake = FakeRemote()
    monkeypatch.setenv("KNOWLEDGE_DATA_STORE", STORE)
    monkeypatch.setattr(knowledge, "_remote_upsert", fake.upsert)
    monkeypatch.setattr(knowledge, "_remote_delete", fake.delete)
    monkeypatch.setattr(knowledge, "_remote_list_ids", fake.list_ids)
    return fake


# ------------------------------------------------------------ CRUD without a data store


async def test_create_update_delete_and_audit():
    doc = await knowledge.create_doc("Opening hours", "faq", "We open at 10 in the morning.", MANAGER)
    assert doc["id"] == "opening-hours"
    assert doc["index_status"] == "pending"
    assert doc["updated_by"] == "m@x.com"
    again = await knowledge.create_doc("Opening hours", "faq", "Another text.", MANAGER)
    assert again["id"] != doc["id"]
    changed = await knowledge.update_doc(doc["id"], {"body": "We open at 9."}, MANAGER)
    assert changed["body"] == "We open at 9." and changed["title"] == "Opening hours"
    assert (await knowledge.get_doc(doc["id"]))["body"] == "We open at 9."
    gone = await knowledge.delete_doc(doc["id"], MANAGER)
    assert gone["deleted"] is True
    assert await knowledge.get_doc(doc["id"]) is None
    actions = [e["action"] for e in (await audit.list_entries(entity="knowledge"))["entries"]]
    assert actions.count("create") == 2 and "update" in actions and "delete" in actions


async def test_validation():
    cases = [
        ("", "faq", "text"),
        ("T", "weird", "text"),
        ("T", "faq", ""),
        ("T", "faq", "x" * (100 * 1024 + 1)),
        ("x" * 201, "faq", "text"),
    ]
    for title, kind, body in cases:
        with pytest.raises(ServiceError) as error:
            await knowledge.create_doc(title, kind, body, MANAGER)
        assert error.value.code == "invalid"
    with pytest.raises(ServiceError) as error:
        await knowledge.update_doc("nope", {"body": "x"}, MANAGER)
    assert error.value.code == "not_found"
    with pytest.raises(ServiceError) as error:
        await knowledge.delete_doc("nope", MANAGER)
    assert error.value.code == "not_found"
    created = await knowledge.create_doc("A", "faq", "text", MANAGER)
    with pytest.raises(ServiceError) as error:
        await knowledge.update_doc(created["id"], {"colour": "red"}, MANAGER)
    assert error.value.code == "invalid"


async def test_roles():
    doc = await knowledge.create_doc("A", "faq", "text", MANAGER)
    for actor in (REP, None):
        with pytest.raises(ServiceError) as error:
            await knowledge.create_doc("B", "faq", "text", actor)
        assert error.value.code == "forbidden"
        with pytest.raises(ServiceError):
            await knowledge.update_doc(doc["id"], {"body": "x"}, actor)
        with pytest.raises(ServiceError):
            await knowledge.delete_doc(doc["id"], actor)
        with pytest.raises(ServiceError):
            await knowledge.reindex_all(actor)
    # Reads need no actor.
    assert len(await knowledge.list_docs()) == 1
    assert (await audit.list_entries())["total"] == 1


async def test_list_filters():
    await knowledge.create_doc("Laptop guide", "guide", "Pick enough memory.", MANAGER)
    await knowledge.create_doc("Returns", "policy", "Seven days to return.", MANAGER)
    assert [d["title"] for d in await knowledge.list_docs(kind="policy")] == ["Returns"]
    assert [d["title"] for d in await knowledge.list_docs(q="memory")] == ["Laptop guide"]
    assert await knowledge.list_docs(kind="faq") == []


# ------------------------------------------------------------ sync with a fake data store


async def test_create_and_update_sync_one_document(remote):
    doc = await knowledge.create_doc("Opening hours", "faq", "We open at 10.", MANAGER)
    assert doc["index_status"] == "indexed"
    assert remote.calls == [("upsert", "opening-hours", True)]
    updated = await knowledge.update_doc(doc["id"], {"body": "We open at 9."}, MANAGER)
    assert updated["index_status"] == "indexed"
    assert remote.calls[-1] == ("upsert", "opening-hours", False)
    await knowledge.delete_doc(doc["id"], MANAGER)
    assert remote.calls[-1] == ("delete", "opening-hours")
    assert remote.docs == {}


async def test_sync_error_keeps_the_document(remote):
    remote.fail.add("opening-hours")
    doc = await knowledge.create_doc("Opening hours", "faq", "We open at 10.", MANAGER)
    assert doc["index_status"] == "error"
    assert "boom" in doc["index_error"]
    stored = await knowledge.get_doc("opening-hours")
    assert stored["body"] == "We open at 10." and stored["index_status"] == "error"
    remote.fail.clear()
    result = await knowledge.reindex_all(MANAGER)
    assert result["indexed"] == 1 and result["errors"] == []
    assert (await knowledge.get_doc("opening-hours"))["index_status"] == "indexed"


async def test_reindex_removes_strangers(remote):
    await knowledge.create_doc("A", "faq", "text", MANAGER)
    await knowledge.create_doc("B", "faq", "text", MANAGER)
    remote.docs["spec-old.html"] = {}
    remote.docs["offer-hdfc"] = {}
    result = await knowledge.reindex_all(system_actor("script"))
    assert result["docs"] == 2 and result["indexed"] == 2 and result["removed"] == 2
    assert set(remote.docs) == {"a", "b"}


async def test_reindex_reports_errors_without_stopping(remote):
    await knowledge.create_doc("A", "faq", "text", MANAGER)
    await knowledge.create_doc("B", "faq", "text", MANAGER)
    remote.fail.add("b")
    result = await knowledge.reindex_all(MANAGER)
    assert result["indexed"] == 1 and len(result["errors"]) == 1
    assert result["errors"][0].startswith("b:") and "boom" in result["errors"][0]


async def test_reindex_without_a_data_store_sends_nothing():
    await knowledge.create_doc("A", "faq", "text", MANAGER)
    result = await knowledge.reindex_all(MANAGER)
    assert result["configured"] is False and result["indexed"] == 0
    assert (await knowledge.get_doc("a"))["index_status"] == "pending"


def test_data_store_urls(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_DATA_STORE", STORE)
    assert knowledge._endpoint(STORE) == (
        "https://discoveryengine.googleapis.com/v1/" + STORE + "/branches/default_branch/documents"
    )
    eu = STORE.replace("global", "eu")
    assert knowledge._endpoint(eu).startswith("https://eu-discoveryengine.googleapis.com/v1/")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "other")
    assert knowledge._project_of(STORE) == "other"
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT")
    assert knowledge._project_of(STORE) == "p"


def test_upsert_requests(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_DATA_STORE", STORE)
    seen = []
    monkeypatch.setattr(knowledge, "_call", lambda method, url, **kw: seen.append((method, url, kw)) or {})
    doc = {"id": "a", "title": "A <b>", "kind": "faq", "body": "Hello"}
    knowledge._remote_upsert(doc, create=True)
    method, url, kw = seen[-1]
    assert method == "POST" and kw["params"] == {"documentId": "a"}
    assert kw["json"]["content"]["mimeType"] == "text/html" and kw["json"]["id"] == "a"
    assert kw["json"]["structData"] == {"title": "A <b>", "kind": "faq"}
    knowledge._remote_upsert(doc, create=False)
    method, url, kw = seen[-1]
    assert method == "PATCH" and kw["params"] == {"allowMissing": "true"}
    assert url == f"https://discoveryengine.googleapis.com/v1/{STORE}/branches/default_branch/documents/a"


def test_create_falls_back_to_patch_on_conflict(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_DATA_STORE", STORE)
    seen = []

    def call(method, url, **kw):
        seen.append(method)
        if method == "POST":
            error = RuntimeError("exists")
            error.status = 409
            raise error
        return {}

    monkeypatch.setattr(knowledge, "_call", call)
    knowledge._remote_upsert({"id": "a", "title": "A", "kind": "faq", "body": "x"}, create=True)
    assert seen == ["POST", "PATCH"]


# ------------------------------------------------------------ search


async def test_keyword_search_finds_the_best_document():
    await knowledge.create_doc("How to choose a laptop", "guide", "Eight GB of memory is enough for study.", MANAGER)
    await knowledge.create_doc("Returns", "policy", "Unopened items can be returned in 7 days.", MANAGER)
    result = await knowledge.search("can I return an opened item?")
    assert result["status"] == "ok"
    assert result["results"][0]["doc_id"] == "returns"
    assert set(result["results"][0]) == {"title", "doc_id", "kind", "snippet"}
    result = await knowledge.search("laptop memory")
    assert result["results"][0]["title"] == "How to choose a laptop"
    assert "memory" in result["results"][0]["snippet"].lower()
    assert (await knowledge.search("xyzzy"))["results"] == []
    assert (await knowledge.search(""))["results"] == []
    for number in range(6):
        await knowledge.create_doc(f"Laptop note {number}", "faq", "laptop laptop", MANAGER)
    assert len((await knowledge.search("laptop", max_results=3))["results"]) == 3


class FakeTool:
    def __init__(self, response):
        self.response = response
        self.queries = []

    def discovery_engine_search(self, query):
        self.queries.append(query)
        return self.response


async def test_remote_search_is_normalised(monkeypatch, remote):
    await knowledge.create_doc("Store policy", "policy", "Pay at the counter.", MANAGER)
    tool = FakeTool(
        {
            "status": "success",
            "results": [
                {"title": "Store policy", "url": "", "content": "<p>Pay at the <b>counter</b>.</p>"},
                {"title": "Stranger", "url": "gs://bucket/offer-hdfc.html", "content": "x"},
            ],
        }
    )
    monkeypatch.setattr(knowledge, "_search_tool", lambda store, n: tool)
    result = await knowledge.search("where do I pay")
    assert tool.queries == ["where do I pay"]
    assert result == {
        "status": "ok",
        "results": [
            {"title": "Store policy", "doc_id": "store-policy", "kind": "policy", "snippet": "Pay at the counter."},
            {"title": "Stranger", "doc_id": "offer-hdfc", "kind": "other", "snippet": "x"},
        ],
    }


async def test_remote_search_errors_are_plain(monkeypatch, remote):
    monkeypatch.setattr(knowledge, "_search_tool", lambda s, n: FakeTool({"status": "error", "error_message": "secret detail"}))
    result = await knowledge.search("hello")
    assert result["status"] == "error" and result["retryable"] is True
    assert "secret" not in result["message"]

    def broken(store, n):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(knowledge, "_search_tool", broken)
    assert (await knowledge.search("hello"))["status"] == "error"


# ------------------------------------------------------------ seed and helpers


async def test_seed_builds_the_start_documents():
    await knowledge.ensure_seeded()
    docs = await knowledge.list_docs()
    by_kind = {}
    for doc in docs:
        by_kind.setdefault(doc["kind"], []).append(doc)
    assert len(by_kind["spec_sheet"]) == len(PRODUCTS)
    assert {"policy", "faq", "guide", "spec_sheet"} <= set(by_kind)
    assert not [d for d in docs if "offer" in d["id"]]
    assert all(d["index_status"] == "pending" for d in docs)
    ids = {d["id"] for d in docs}
    assert {"spec-tv-one-55", "spec-lt-two", "policy-reservation-checkout"} <= ids
    assert all(knowledge.ID_PATTERN.match(i) for i in ids)
    # Idempotent: a second call changes nothing, and edits survive it.
    await knowledge.update_doc("spec-lt-two", {"body": "Edited."}, MANAGER)
    await knowledge.ensure_seeded()
    assert len(await knowledge.list_docs()) == len(docs)
    assert (await knowledge.get_doc("spec-lt-two"))["body"] == "Edited."


async def test_seed_policy_text():
    await knowledge.ensure_seeded()
    policy = (await knowledge.get_doc("policy-reservation-checkout"))["body"]
    assert "2 hours" in policy and "billing counter" in policy
    assert "rep or a manager" in (await knowledge.get_doc("policy-price-match"))["body"]
    returns = await knowledge.get_doc("policy-returns-exchange")
    assert "DEMO" in returns["title"].upper() + returns["body"] and "7 days" in returns["body"]
    seeded = await get_docstore().list("kb_docs")
    text = " ".join(d["body"] for d in seeded)
    assert "Rs " not in text and "price match" in text.lower()


async def test_spec_sheet_text():
    text = knowledge.spec_sheet(PRODUCTS[1])
    assert "SKU: LT-TWO" in text and "16 GB RAM" in text and "Processor: Fast chip" in text
    assert "OS: ChromeOS" in text and "Refresh rate: 60 Hz" in text
    assert "price" in text.lower()  # only the line saying prices are not on the sheet
    assert "price_inr" not in text


def test_to_html_and_back():
    page = knowledge.to_html("A & B", "# Head\n\nSome <text>.\n- one\n- two\n\nLast line")
    assert "<title>A &amp; B</title>" in page
    assert "<h2>Head</h2>" in page and "<ul>" in page and "&lt;text&gt;" in page
    title, text = knowledge.html_to_text(page)
    assert title == "A & B"
    assert "## Head" in text and "- one" in text and "Last line" in text


def test_html_to_text_drops_scripts():
    _, text = knowledge.html_to_text("<html><script>alert(1)</script><body><p>Hi</p><p>There</p></body></html>")
    assert text == "Hi\n\nThere"
