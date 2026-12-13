import pytest

from app.store.docstore import MemoryDocStore


@pytest.fixture
def store():
    return MemoryDocStore()


async def test_set_get_update_delete(store):
    await store.set("things", "a", {"id": "a", "n": 1})
    assert await store.get("things", "a") == {"id": "a", "n": 1}
    assert await store.update("things", "a", {"n": 2}) == {"id": "a", "n": 2}
    assert await store.update("things", "missing", {"n": 2}) is None
    assert await store.delete("things", "a") is True
    assert await store.delete("things", "a") is False
    assert await store.get("things", "a") is None


async def test_documents_are_copies(store):
    doc = {"id": "a", "items": [1]}
    await store.set("things", "a", doc)
    doc["items"].append(2)
    got = await store.get("things", "a")
    got["items"].append(3)
    assert (await store.get("things", "a"))["items"] == [1]


async def test_list_filters_order_limit(store):
    for i in range(6):
        await store.set("t", str(i), {"id": str(i), "n": i, "kind": "even" if i % 2 == 0 else "odd"})
    found = await store.list("t", [("kind", "==", "even"), ("n", ">=", 2)], order_by="n", descending=True, limit=5)
    assert [d["n"] for d in found] == [4, 2]
    assert [d["n"] for d in await store.list("t", [("n", "in", [1, 5])], order_by="n")] == [1, 5]
    assert len(await store.list("t")) == 6


async def test_delete_where(store):
    for i in range(4):
        await store.set("t", str(i), {"n": i})
    assert await store.delete_where("t", [("n", "<", 2)]) == 2
    assert len(await store.list("t")) == 2
    assert await store.delete_where("t") == 2


async def test_modify_is_read_modify_write(store):
    def bump(current):
        doc = current or {"n": 0}
        return {**doc, "n": doc["n"] + 1}, doc["n"] + 1

    assert await store.modify("c", "x", bump) == 1
    assert await store.modify("c", "x", bump) == 2
    assert await store.modify("c", "x", lambda cur: (None, "unchanged")) == "unchanged"
    assert (await store.get("c", "x"))["n"] == 2
