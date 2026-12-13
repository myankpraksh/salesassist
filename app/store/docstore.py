"""One small document store behind every service: Firestore in the cloud, memory locally.

Collections hold plain dicts. A document keeps its own `id` field when it needs one.
Firestore cannot store nested arrays, so keep arrays of objects, not arrays of arrays.

Queries: `list(collection, filters, order_by, descending, limit)` where filters are
(field, op, value) with op in ==, !=, <, <=, >, >=, in. Only the first filter goes to
Firestore (so no composite indexes are needed); every filter is re-checked in Python,
and ordering and the limit are applied in Python too.
"""

import asyncio
import copy
import functools
import os
import weakref
from collections.abc import Callable, Sequence
from typing import Any

Filter = tuple[str, str, Any]
OPS: dict[str, Callable[[Any, Any], bool]] = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<": lambda a, b: a is not None and a < b,
    "<=": lambda a, b: a is not None and a <= b,
    ">": lambda a, b: a is not None and a > b,
    ">=": lambda a, b: a is not None and a >= b,
    "in": lambda a, b: a in b,
}


def matches(doc: dict, filters: Sequence[Filter]) -> bool:
    return all(OPS[op](doc.get(field), value) for field, op, value in filters)


def _finish(docs: list[dict], filters, order_by, descending, limit) -> list[dict]:
    docs = [d for d in docs if matches(d, filters)]
    if order_by:
        docs.sort(
            key=lambda d: (d.get(order_by) is None, d.get(order_by, 0)),
            reverse=descending,
        )
    return docs[:limit] if limit else docs


class MemoryDocStore:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, dict]] = {}

    async def get(self, collection: str, doc_id: str) -> dict | None:
        return copy.deepcopy(self.data.get(collection, {}).get(doc_id))

    async def set(self, collection: str, doc_id: str, data: dict) -> None:
        self.data.setdefault(collection, {})[doc_id] = copy.deepcopy(data)

    async def update(self, collection: str, doc_id: str, patch: dict) -> dict | None:
        """Merge top-level fields into an existing document. None if it is missing."""
        doc = self.data.get(collection, {}).get(doc_id)
        if doc is None:
            return None
        doc.update(copy.deepcopy(patch))
        return copy.deepcopy(doc)

    async def delete(self, collection: str, doc_id: str) -> bool:
        return self.data.get(collection, {}).pop(doc_id, None) is not None

    async def list(
        self,
        collection: str,
        filters: Sequence[Filter] = (),
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict]:
        docs = [copy.deepcopy(d) for d in self.data.get(collection, {}).values()]
        return _finish(docs, filters, order_by, descending, limit)

    async def delete_where(self, collection: str, filters: Sequence[Filter] = ()) -> int:
        """Delete every matching document (all of them with no filters). Returns the count."""
        items = self.data.get(collection, {})
        gone = [i for i, d in items.items() if matches(d, filters)]
        for doc_id in gone:
            del items[doc_id]
        return len(gone)

    async def modify(
        self, collection: str, doc_id: str, fn: Callable[[dict | None], tuple[dict | None, Any]]
    ) -> Any:
        """Atomic read-modify-write. fn(current or None) returns (new document or None
        to leave it unchanged, a result). fn must be quick and have no side effects:
        in Firestore it may run more than once."""
        current = copy.deepcopy(self.data.get(collection, {}).get(doc_id))
        new, result = fn(current)
        if new is not None:
            self.data.setdefault(collection, {})[doc_id] = copy.deepcopy(new)
        return result


class FirestoreDocStore:
    def __init__(self, project: str | None = None, database: str | None = None) -> None:
        from google.cloud import firestore

        self.firestore = firestore
        self._kwargs = {}
        if project:
            self._kwargs["project"] = project
        if database:
            self._kwargs["database"] = database
        self._clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    @property
    def db(self):
        """One client per event loop: an async client only works on the loop that made it."""
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            client = self._clients[loop] = self.firestore.AsyncClient(**self._kwargs)
        return client

    def _ref(self, collection: str, doc_id: str):
        if not doc_id or "/" in doc_id:
            raise ValueError(f"bad document id {doc_id!r}")
        return self.db.collection(collection).document(doc_id)

    async def get(self, collection: str, doc_id: str) -> dict | None:
        snapshot = await self._ref(collection, doc_id).get()
        return snapshot.to_dict() if snapshot.exists else None

    async def set(self, collection: str, doc_id: str, data: dict) -> None:
        await self._ref(collection, doc_id).set(data)

    async def update(self, collection: str, doc_id: str, patch: dict) -> dict | None:
        from google.api_core.exceptions import NotFound

        ref = self._ref(collection, doc_id)
        try:
            await ref.update(patch)
        except NotFound:
            return None
        return (await ref.get()).to_dict()

    async def delete(self, collection: str, doc_id: str) -> bool:
        ref = self._ref(collection, doc_id)
        if not (await ref.get()).exists:
            return False
        await ref.delete()
        return True

    def _query(self, collection: str, filters: Sequence[Filter]):
        query = self.db.collection(collection)
        if filters:
            field, op, value = filters[0]
            query = query.where(filter=self.firestore.FieldFilter(field, op, value))
        return query

    async def list(
        self,
        collection: str,
        filters: Sequence[Filter] = (),
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict]:
        docs = [d.to_dict() async for d in self._query(collection, filters).stream()]
        return _finish(docs, filters, order_by, descending, limit)

    async def delete_where(self, collection: str, filters: Sequence[Filter] = ()) -> int:
        count = 0
        async for snapshot in self._query(collection, filters).stream():
            if matches(snapshot.to_dict(), filters):
                await snapshot.reference.delete()
                count += 1
        return count

    async def modify(
        self, collection: str, doc_id: str, fn: Callable[[dict | None], tuple[dict | None, Any]]
    ) -> Any:
        ref = self._ref(collection, doc_id)

        @self.firestore.async_transactional
        async def run(transaction):
            snapshot = await ref.get(transaction=transaction)
            new, result = fn(snapshot.to_dict() if snapshot.exists else None)
            if new is not None:
                transaction.set(ref, new)
            return result

        return await run(self.db.transaction())


_override: "MemoryDocStore | None" = None


@functools.cache
def _build():
    if os.getenv("STORE_BACKEND", "memory").lower() == "firestore":
        return FirestoreDocStore(
            # Agent Runtime may set GOOGLE_CLOUD_PROJECT to the project number.
            project=os.getenv("STORE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT"),
            database=os.getenv("FIRESTORE_DATABASE"),
        )
    return MemoryDocStore()


def get_docstore():
    """The store every service uses. Import and call this; never keep the result at import time."""
    return _override or _build()


def use_memory_docstore() -> MemoryDocStore:
    """For tests: a fresh empty memory store that get_docstore() returns until reset_docstore()."""
    global _override
    _override = MemoryDocStore()
    return _override


def reset_docstore() -> None:
    global _override
    _override = None
    _build.cache_clear()
