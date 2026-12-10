"""Store data behind one interface: Firestore in the cloud, memory for local runs."""

import asyncio
import copy
import functools
import hashlib
import json
import os
import time
import weakref
from pathlib import Path

SEED_PATH = Path(__file__).with_name("seed.json")
HOLD_SECONDS = 2 * 60 * 60


def load_seed() -> dict:
    return json.loads(SEED_PATH.read_text(encoding="utf-8"))


def reservation_code(key: str) -> str:
    return "SA-" + hashlib.sha256(key.encode()).hexdigest()[:4].upper()


def _newest(items: list[dict], key: str, limit: int = 200) -> list[dict]:
    return sorted(items, key=lambda x: x.get(key, 0), reverse=True)[:limit]


def active_holds(inventory: dict, now: float) -> dict:
    return {k: v for k, v in inventory.get("holds", {}).items() if v > now}


def apply_hold(inventory: dict, key: str, now: float) -> tuple[dict, dict | None]:
    """Hold one unit for `key`. Returns (new inventory, reservation or None).

    Holding twice with the same key keeps one unit, so a repeated tool call
    never reserves twice.
    """
    holds = active_holds(inventory, now)
    if key not in holds:
        if inventory["shelf"] + inventory["stockroom"] - len(holds) <= 0:
            return {**inventory, "holds": holds}, None
        holds[key] = now + HOLD_SECONDS
    reservation = {"code": reservation_code(key), "expires_at": holds[key]}
    return {**inventory, "holds": holds}, reservation


class MemoryRepo:
    def __init__(self, seed: dict | None = None):
        seed = copy.deepcopy(seed or load_seed())
        self.products = {p["sku"]: p for p in seed["products"]}
        self.displays = {d["id"]: d for d in seed["displays"]}
        self.inventory = seed["inventory"]
        self.offers = seed["offers"]
        self.emi = seed["emi"]
        self.reps = seed["reps"]
        self.map = seed["map"]
        self.tasks: dict[str, dict] = {}
        self.reservations: dict[str, dict] = {}
        self.events: list[dict] = []

    async def ensure_seeded(self) -> None:
        return None

    async def get_products(self) -> dict:
        return self.products

    async def get_product(self, sku: str) -> dict | None:
        return self.products.get(sku)

    async def get_displays(self) -> dict:
        return self.displays

    async def get_inventory(self, sku: str) -> dict | None:
        return self.inventory.get(sku)

    async def get_offers(self) -> tuple[list, list]:
        return self.offers, self.emi

    async def get_map(self) -> dict:
        return self.map

    async def reserve(self, sku: str, key: str, details: dict) -> dict | None:
        self.inventory[sku], reservation = apply_hold(
            self.inventory[sku], key, time.time()
        )
        if reservation:
            self.reservations[reservation["code"]] = {
                "sku": sku,
                "created_at": time.time(),
                **details,
                **reservation,
            }
        return reservation

    async def create_task(self, task: dict) -> str:
        task_id = f"task-{len(self.tasks) + 1}"
        self.tasks[task_id] = dict(task)
        return task_id

    async def list_tasks(self) -> list[dict]:
        return _newest([{"id": i, **t} for i, t in self.tasks.items()], "created_at")

    async def accept_task(self, task_id: str, rep: str) -> dict | None:
        task = self.tasks.get(task_id)
        if not task:
            return None
        if task["status"] == "open":
            task.update(status="on_the_way", rep=rep, accepted_at=time.time())
        return {"id": task_id, **task}

    async def list_events(self) -> list[dict]:
        return _newest(list(self.events), "at")

    async def list_reservations(self) -> list[dict]:
        return _newest(list(self.reservations.values()), "created_at")

    async def log_event(self, event: dict) -> None:
        self.events.append(event)


class FirestoreRepo:
    def __init__(self, project: str | None = None, database: str | None = None):
        from google.cloud import firestore

        self.firestore = firestore
        kwargs = {}
        if project:
            kwargs["project"] = project
        if database:
            kwargs["database"] = database
        self._kwargs = kwargs
        self._clients = weakref.WeakKeyDictionary()

    @property
    def db(self):
        """One client per event loop: a Firestore async client only works on the
        loop that made it, and a host may call in from more than one."""
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            client = self._clients[loop] = self.firestore.AsyncClient(**self._kwargs)
        return client

    async def ensure_seeded(self, force: bool = False) -> None:
        """Write the demo store once. Existing data is left alone unless forced."""
        marker = self.db.document("meta/seed")
        if not force and (await marker.get()).exists:
            return
        seed = load_seed()
        batch = self.db.batch()
        for product in seed["products"]:
            batch.set(self.db.document(f"products/{product['sku']}"), product)
        for display in seed["displays"]:
            batch.set(self.db.document(f"displays/{display['id']}"), display)
        for sku, inventory in seed["inventory"].items():
            batch.set(self.db.document(f"inventory/{sku}"), inventory)
        for rep in seed["reps"]:
            batch.set(self.db.document(f"reps/{rep['id']}"), rep)
        batch.set(
            self.db.document("config/offers"),
            {"offers": seed["offers"], "emi": seed["emi"]},
        )
        # Firestore cannot store nested arrays, so the map is kept as JSON text.
        batch.set(self.db.document("config/map"), {"json": json.dumps(seed["map"])})
        batch.set(marker, {"at": time.time()})
        await batch.commit()

    async def _collection(self, name: str) -> dict:
        return {d.id: d.to_dict() async for d in self.db.collection(name).stream()}

    async def _document(self, path: str) -> dict | None:
        snapshot = await self.db.document(path).get()
        return snapshot.to_dict() if snapshot.exists else None

    async def get_products(self) -> dict:
        return await self._collection("products")

    async def get_product(self, sku: str) -> dict | None:
        if not sku or "/" in sku:
            return None
        return await self._document(f"products/{sku}")

    async def get_displays(self) -> dict:
        return await self._collection("displays")

    async def get_inventory(self, sku: str) -> dict | None:
        return await self._document(f"inventory/{sku}")

    async def get_offers(self) -> tuple[list, list]:
        data = await self._document("config/offers") or {}
        return data.get("offers", []), data.get("emi", [])

    async def get_map(self) -> dict:
        data = await self._document("config/map")
        return json.loads(data["json"])

    async def reserve(self, sku: str, key: str, details: dict) -> dict | None:
        inventory_ref = self.db.document(f"inventory/{sku}")
        reservation_ref = self.db.document(f"reservations/{reservation_code(key)}")

        @self.firestore.async_transactional
        async def hold(transaction):
            snapshot = await inventory_ref.get(transaction=transaction)
            inventory, reservation = apply_hold(snapshot.to_dict(), key, time.time())
            if reservation:
                transaction.set(inventory_ref, inventory)
                record = {
                    "sku": sku,
                    "created_at": time.time(),
                    **details,
                    **reservation,
                }
                transaction.set(reservation_ref, record)
            return reservation

        return await hold(self.db.transaction())

    async def create_task(self, task: dict) -> str:
        _, ref = await self.db.collection("tasks").add(task)
        return ref.id

    async def list_tasks(self) -> list[dict]:
        tasks = await self._collection("tasks")
        return _newest([{"id": i, **t} for i, t in tasks.items()], "created_at")

    async def accept_task(self, task_id: str, rep: str) -> dict | None:
        if not task_id or "/" in task_id:
            return None
        ref = self.db.document(f"tasks/{task_id}")

        @self.firestore.async_transactional
        async def accept(transaction):
            snapshot = await ref.get(transaction=transaction)
            if not snapshot.exists:
                return None
            task = snapshot.to_dict()
            if task["status"] == "open":
                task.update(status="on_the_way", rep=rep, accepted_at=time.time())
                transaction.set(ref, task)
            return {"id": task_id, **task}

        return await accept(self.db.transaction())

    async def list_events(self) -> list[dict]:
        return _newest(list((await self._collection("events")).values()), "at")

    async def list_reservations(self) -> list[dict]:
        found = await self._collection("reservations")
        return _newest(list(found.values()), "created_at")

    async def log_event(self, event: dict) -> None:
        await self.db.collection("events").add(event)


@functools.cache
def get_repo():
    if os.getenv("STORE_BACKEND", "memory").lower() == "firestore":
        return FirestoreRepo(
            # Agent Runtime may set GOOGLE_CLOUD_PROJECT to the project number.
            project=os.getenv("STORE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT"),
            database=os.getenv("FIRESTORE_DATABASE"),
        )
    return MemoryRepo()
