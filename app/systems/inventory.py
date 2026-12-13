"""Mock inventory system (WMS/ERP).

Static start data (locations, stock, purchase orders) comes from mock_data/inventory.json.
The only mutable state is stock and holds, kept in docstore collection `sys_stock/{sku}`:
    {sku, floor, backroom, warehouse, holds: {ref: {qty, expires_at, reservation_id}}}
`holds` is an object keyed by ref (never an array). Every change goes through `store.modify`,
so reserve, release and commit are atomic per SKU and safe to repeat for the same ref.

available_to_promise = floor + backroom - active held quantity (never below 0).
The warehouse is not counted; it is shown so the agent can say stock can be brought in.
"""

import functools
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.common import ServiceError, now
from app.store.docstore import get_docstore

DATA_PATH = Path(__file__).with_name("mock_data") / "inventory.json"
COLLECTION = "sys_stock"
DEFAULT_TTL_SECONDS = 2 * 60 * 60
STORE_TZ = ZoneInfo("Asia/Kolkata")
# Maps a location type in the data to the field that holds its quantity.
TYPE_FIELD = {"sales_floor": "floor", "backroom": "backroom", "warehouse": "warehouse"}


@functools.cache
def _data() -> dict:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def _start_doc(sku: str) -> dict | None:
    """The stock document a SKU starts with, or None if the SKU is not in the data."""
    row = _data()["stock"].get(sku)
    if row is None:
        return None
    return {
        "sku": sku,
        "floor": row["floor"],
        "backroom": row["backroom"],
        "warehouse": row["warehouse"],
        "holds": {},
    }


def _today():
    return datetime.fromtimestamp(now(), STORE_TZ).date()


def _active_holds(doc: dict, at: float) -> dict:
    return {r: h for r, h in doc.get("holds", {}).items() if h["expires_at"] > at}


def _held(holds: dict) -> int:
    return sum(h["qty"] for h in holds.values())


def _atp(doc: dict, holds: dict) -> int:
    return max(doc["floor"] + doc["backroom"] - _held(holds), 0)


def _reservation_id(ref: str, sku: str) -> str:
    return "RSV-" + hashlib.sha1(f"{ref}|{sku}".encode()).hexdigest()[:10].upper()


def _reservation(sku: str, ref: str, hold: dict) -> dict:
    return {
        "reservation_id": hold["reservation_id"],
        "sku": sku,
        "ref": ref,
        "qty": hold["qty"],
        "expires_at": hold["expires_at"],
    }


def _changed(current: dict | None, new: dict, result):
    """What store.modify wants: the new document only when it differs from the stored one."""
    return (None if new == current else new), result


class Inventory:
    """Stock by location, holds, and inbound purchase orders."""

    # ---------- seeding ----------
    async def ensure_seeded(self) -> None:
        """Write start stock for every SKU that has no document yet (all of them when the
        collection is empty). Existing documents, and their holds, are left alone."""
        store = get_docstore()
        have = {d.get("sku") for d in await store.list(COLLECTION)}
        for sku in _data()["stock"]:
            if sku not in have:
                await store.set(COLLECTION, sku, _start_doc(sku))

    async def reset_state(self) -> None:
        """Restore all stock to the start data and clear every hold."""
        store = get_docstore()
        await store.delete_where(COLLECTION)
        for sku in _data()["stock"]:
            await store.set(COLLECTION, sku, _start_doc(sku))

    # ---------- reads ----------
    def _inbound(self, sku: str) -> list[dict]:
        today = _today()
        lines = []
        for po in _data()["purchase_orders"]:
            for line in po["lines"]:
                if line["sku"] == sku:
                    lines.append(
                        {
                            "po_number": po["po_number"],
                            "supplier": po["supplier"],
                            "qty": line["qty"],
                            "status": po["status"],
                            "expected_date": (
                                today + timedelta(days=po["expected_in_days"])
                            ).isoformat(),
                            "destination": po["destination"],
                        }
                    )
        lines.sort(key=lambda x: (x["expected_date"], x["po_number"]))
        return lines

    def _build(self, doc: dict) -> dict:
        sku = doc["sku"]
        holds = _active_holds(doc, now())
        inbound = self._inbound(sku)
        next_arrival = None
        if inbound:
            first = inbound[0]["expected_date"]
            next_arrival = {
                "date": first,
                "qty": sum(i["qty"] for i in inbound if i["expected_date"] == first),
            }
        locations = [
            {
                "location": loc["location"],
                "name": loc["name"],
                "type": loc["type"],
                "on_hand": doc[TYPE_FIELD[loc["type"]]],
            }
            for loc in _data()["locations"]
        ]
        return {
            "sku": sku,
            "locations": locations,
            "reserved": _held(holds),
            "available_to_promise": _atp(doc, holds),
            "inbound": inbound,
            "next_arrival": next_arrival,
            "reorder_point": _data()["stock"][sku]["reorder_point"],
        }

    async def get_stock(self, sku: str) -> dict | None:
        """Stock of one SKU, or None when the SKU is not known to the inventory system."""
        if sku not in _data()["stock"]:
            return None
        doc = await get_docstore().get(COLLECTION, sku) or _start_doc(sku)
        return self._build(doc)

    async def get_stock_many(self, skus: list[str]) -> dict[str, dict]:
        """{sku: stock} for the known SKUs in `skus` (unknown ones are left out)."""
        wanted = [s for s in dict.fromkeys(skus) if s in _data()["stock"]]
        if not wanted:
            return {}
        docs = {d["sku"]: d for d in await get_docstore().list(COLLECTION)}
        return {s: self._build(docs.get(s) or _start_doc(s)) for s in wanted}

    async def list_purchase_orders(self, status: str = "") -> list[dict]:
        """Open purchase orders to this store, with expected_date, soonest first."""
        today = _today()
        orders = []
        for po in _data()["purchase_orders"]:
            if status and po["status"] != status:
                continue
            orders.append(
                {
                    **po,
                    "lines": [dict(line) for line in po["lines"]],
                    "expected_date": (
                        today + timedelta(days=po["expected_in_days"])
                    ).isoformat(),
                }
            )
        orders.sort(key=lambda o: (o["expected_date"], o["po_number"]))
        return orders

    # ---------- holds ----------
    async def reserve(
        self, sku: str, qty: int, ref: str, ttl_seconds: int = DEFAULT_TTL_SECONDS
    ) -> dict | None:
        """Hold `qty` units for `ref`. Idempotent per (ref, sku): the same call again returns
        the same hold; a different qty for the same ref replaces it. Returns
        {reservation_id, sku, ref, qty, expires_at} or None when there is not enough stock
        (or the SKU is unknown)."""
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            raise ServiceError("invalid", "Quantity must be a whole number of 1 or more.")
        if sku not in _data()["stock"]:
            return None

        def fn(current: dict | None):
            doc = current or _start_doc(sku)
            at = now()
            holds = _active_holds(doc, at)
            existing = holds.get(ref)
            if existing and existing["qty"] == qty:
                return _changed(current, {**doc, "holds": holds}, _reservation(sku, ref, existing))
            others = _held({r: h for r, h in holds.items() if r != ref})
            if doc["floor"] + doc["backroom"] - others < qty:
                # Not enough. Still drop expired holds; if the doc was missing, store it.
                return _changed(current, {**doc, "holds": holds}, None)
            hold = {
                "qty": qty,
                "expires_at": at + ttl_seconds,
                "reservation_id": _reservation_id(ref, sku),
            }
            holds[ref] = hold
            return _changed(current, {**doc, "holds": holds}, _reservation(sku, ref, hold))

        return await get_docstore().modify(COLLECTION, sku, fn)

    async def _skus_held_by(self, ref: str) -> list[str]:
        docs = await get_docstore().list(COLLECTION)
        return sorted(d["sku"] for d in docs if ref in d.get("holds", {}))

    async def release(self, ref: str) -> list[dict]:
        """Drop every hold of `ref` (all SKUs). Returns [{sku, qty}] for the active holds
        that were released. Safe to call again."""
        released = []
        for sku in await self._skus_held_by(ref):

            def fn(current: dict | None, sku=sku):
                if current is None:
                    return None, None
                at = now()
                holds = _active_holds(current, at)
                hold = holds.pop(ref, None)
                result = {"sku": sku, "qty": hold["qty"]} if hold else None
                return _changed(current, {**current, "holds": holds}, result)

            item = await get_docstore().modify(COLLECTION, sku, fn)
            if item:
                released.append(item)
        return released

    async def commit(self, ref: str) -> list[dict]:
        """The sale is done: take the held units out of stock (floor first, then backroom)
        and drop the holds of `ref`. Returns [{sku, qty, from_floor, from_backroom}].
        A hold that has already expired is not committed. Safe to call again (returns [])."""
        committed = []
        for sku in await self._skus_held_by(ref):

            def fn(current: dict | None, sku=sku):
                if current is None:
                    return None, None
                at = now()
                holds = _active_holds(current, at)
                hold = holds.pop(ref, None)
                if not hold:
                    return _changed(current, {**current, "holds": holds}, None)
                qty = min(hold["qty"], current["floor"] + current["backroom"])
                from_floor = min(qty, current["floor"])
                from_backroom = qty - from_floor
                new = {
                    **current,
                    "floor": current["floor"] - from_floor,
                    "backroom": current["backroom"] - from_backroom,
                    "holds": holds,
                }
                result = {
                    "sku": sku,
                    "qty": qty,
                    "from_floor": from_floor,
                    "from_backroom": from_backroom,
                }
                return _changed(current, new, result)

            item = await get_docstore().modify(COLLECTION, sku, fn)
            if item:
                committed.append(item)
        return committed


@functools.cache
def get_inventory() -> Inventory:
    return Inventory()
