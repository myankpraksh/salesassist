"""Mock orders and billing system (POS / OMS).

Only the orders are stored, in docstore collection `sys_orders/{order_id}`. Prices come from
the promotions engine, stock holds from the inventory system. A shopper (voice agent) starts a
checkout and gets a short code; payment is taken at the billing counter by a rep (`mark_paid`).

Status: pending_payment -> paid | cancelled | expired. A pending order expires 2 hours after it
was created; its stock hold is released then, on cancel, and committed when it is paid.
"""

import functools
import inspect
import secrets
import uuid

from app.services import audit
from app.services.common import Actor, ServiceError, now, require_role
from app.store.docstore import get_docstore

COLLECTION = "sys_orders"
EXPIRY_SECONDS = 2 * 60 * 60
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
MAX_LINES = 6
MAX_QTY = 5
METHODS = ("card", "upi", "cash")
STATUSES = ("pending_payment", "paid", "cancelled", "expired")


def _systems():
    """Looked up at call time so tests can swap a system."""
    from app.systems.catalog import get_catalog
    from app.systems.inventory import get_inventory
    from app.systems.promotions import get_promotions

    return get_catalog(), get_inventory(), get_promotions()


def _inventory():
    from app.systems.inventory import get_inventory

    return get_inventory()


def _clean_lines(lines) -> list[dict]:
    if not isinstance(lines, list) or not lines:
        raise ServiceError("invalid", "Add at least one product.")
    merged: dict[str, int] = {}
    for line in lines:
        sku = str((line or {}).get("sku") or "").strip()
        qty = (line or {}).get("qty", 1)
        if not sku:
            raise ServiceError("invalid", "Every line needs a product code.")
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QTY:
            raise ServiceError("invalid", f"Quantity must be from 1 to {MAX_QTY} for each product.")
        merged[sku] = merged.get(sku, 0) + qty
    if len(merged) > MAX_LINES:
        raise ServiceError("invalid", f"One order can have at most {MAX_LINES} different products.")
    if any(qty > MAX_QTY for qty in merged.values()):
        raise ServiceError("invalid", f"Quantity must be from 1 to {MAX_QTY} for each product.")
    return [{"sku": sku, "qty": qty} for sku, qty in merged.items()]


def _clean_payment(payment) -> dict | None:
    if not payment:
        return None
    bank = str(payment.get("bank") or "").strip()
    instrument = str(payment.get("instrument") or "").strip().lower()
    if not bank and not instrument:
        return None
    return {"bank": bank, "instrument": instrument or "credit_card"}


def _short(order: dict) -> str:
    return f"order {order['checkout_code']}"


class Orders:
    """Checkouts and orders."""

    async def ensure_seeded(self) -> None:
        """Nothing to seed: the store starts with no orders."""
        return None

    # ---------- reads ----------
    async def _find(self, ref: str) -> dict | None:
        ref = (ref or "").strip()
        if not ref:
            return None
        store = get_docstore()
        doc = await store.get(COLLECTION, ref.upper()) if "/" not in ref else None
        if doc:
            return doc
        found = await store.list(COLLECTION, [("checkout_code", "==", ref.upper())], limit=1)
        return found[0] if found else None

    async def get_order(self, ref: str) -> dict | None:
        """An order by order id or checkout code (any letter case), or None. An overdue
        pending order is expired first, so the status is always current."""
        order = await self._find(ref)
        if order and order["status"] == "pending_payment" and order["expires_at"] <= now():
            await self._expire(order["order_id"])
            order = await self._find(order["order_id"])
        return order

    async def list_orders(
        self,
        status: str = "",
        q: str = "",
        since: float | None = None,
        until: float | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        """Newest first. Returns {"total": n, "orders": [...]} for the page asked for.
        since and until are epoch seconds on created_at; q matches the id, code, customer
        name, display, session or a product in the order."""
        await self.expire_due()
        filters = []
        if status:
            filters.append(("status", "==", status))
        if since is not None:
            filters.append(("created_at", ">=", since))
        if until is not None:
            filters.append(("created_at", "<=", until))
        found = await get_docstore().list(
            COLLECTION, filters, order_by="created_at", descending=True
        )
        needle = (q or "").strip().lower()
        if needle:
            found = [o for o in found if needle in self._haystack(o)]
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        return {"total": len(found), "orders": found[offset : offset + limit]}

    @staticmethod
    def _haystack(order: dict) -> str:
        parts = [
            order["order_id"],
            order["checkout_code"],
            order.get("display_id") or "",
            order.get("session_id") or "",
            (order.get("customer") or {}).get("name") or "",
        ]
        for line in order["lines"]:
            parts += [line["sku"], line["name"]]
        return " ".join(parts).lower()

    # ---------- checkout ----------
    async def _new_code(self) -> str:
        store = get_docstore()
        for _ in range(50):
            code = "SA-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(4))
            if not await store.list(COLLECTION, [("checkout_code", "==", code)], limit=1):
                return code
        raise ServiceError("conflict", "Could not make a checkout code. Please try again.")

    async def create_checkout(
        self,
        lines: list[dict],
        payment: dict | None = None,
        channel: str = "voice",
        display_id: str = "",
        session_id: str = "",
        customer: dict | None = None,
    ) -> dict:
        """Hold the stock of every line (all or none), price the basket and create a pending
        order. Raises ServiceError conflict when a product is short."""
        wanted = _clean_lines(lines)
        payment = _clean_payment(payment)
        catalog, inventory, promotions = _systems()
        products = {}
        for line in wanted:
            product = await catalog.get_product(line["sku"])
            if not product or not product.get("active", True):
                raise ServiceError("not_found", f"I could not find a product with the code {line['sku']}.")
            products[line["sku"]] = product
        wanted = [{"sku": products[line["sku"]]["sku"], "qty": line["qty"]} for line in wanted]

        order_id = "ORD-" + uuid.uuid4().hex[:8].upper()
        try:
            for line in wanted:
                hold = await inventory.reserve(
                    line["sku"], line["qty"], order_id, ttl_seconds=EXPIRY_SECONDS
                )
                if hold is None:
                    stock = await inventory.get_stock(line["sku"])
                    ready = stock["available_to_promise"] if stock else 0
                    name = products[line["sku"]]["name"]
                    detail = "None is ready right now." if ready < 1 else f"Only {ready} ready right now."
                    raise ServiceError(
                        "conflict", f"Sorry, there is not enough stock of {name}. {detail}"
                    )
            quote = await promotions.quote(wanted, payment)
            code = await self._new_code()
        except BaseException:
            await inventory.release(order_id)
            raise

        created = now()
        name = ((customer or {}).get("name") or "").strip()[:80]
        order = {
            "order_id": order_id,
            "checkout_code": code,
            "status": "pending_payment",
            "channel": channel or "voice",
            "display_id": str(display_id or ""),
            "session_id": str(session_id or ""),
            "created_at": created,
            "expires_at": created + EXPIRY_SECONDS,
            "lines": quote["lines"],
            "discounts": quote["discounts"],
            "subtotal_inr": quote["subtotal_inr"],
            "discount_inr": quote["discount_inr"],
            "total_inr": quote["total_inr"],
            "gst": quote["gst"],
            "emi": quote["emi"],
            "payment": payment,
            "paid": None,
            "cancelled": None,
            "customer": {"name": name} if name else None,
        }
        try:
            await get_docstore().set(COLLECTION, order_id, order)
        except BaseException:
            await inventory.release(order_id)
            raise
        return order

    # ---------- staff actions ----------
    async def _expire(self, order_id: str) -> bool:
        """Expire one overdue pending order and release its hold. True when it changed."""

        def fn(current: dict | None):
            if (
                current
                and current["status"] == "pending_payment"
                and current["expires_at"] <= now()
            ):
                return {**current, "status": "expired", "expired_at": now()}, True
            return None, False

        changed = await get_docstore().modify(COLLECTION, order_id, fn)
        if changed:
            await _inventory().release(order_id)
        return changed

    async def expire_due(self) -> int:
        """Expire every pending order that is overdue. Returns how many were expired."""
        pending = await get_docstore().list(COLLECTION, [("status", "==", "pending_payment")])
        count = 0
        for order in pending:
            if order["expires_at"] <= now() and await self._expire(order["order_id"]):
                count += 1
        return count

    async def mark_paid(self, order_id: str, method: str, actor: Actor) -> dict:
        """The shopper paid at the counter. Commits the stock. Paying a paid order returns it;
        a cancelled or expired order cannot be paid."""
        require_role(actor, "rep", "manager")
        method = (method or "").strip().lower()
        if method not in METHODS:
            raise ServiceError("invalid", "The payment method must be card, upi or cash.")
        order = await self._find(order_id)
        if not order:
            raise ServiceError("not_found", "I could not find that order.")
        order_id = order["order_id"]
        at = now()
        paid = {"method": method, "at": at, "ref": "PAY-" + uuid.uuid4().hex[:8].upper()}

        def fn(current: dict | None):
            if current is None:
                return None, ("missing", None)
            if current["status"] == "paid":
                return None, ("already", current)
            if current["status"] == "pending_payment":
                if current["expires_at"] <= at:
                    new = {**current, "status": "expired", "expired_at": at}
                    return new, ("expired", new)
                new = {**current, "status": "paid", "paid": paid}
                return new, ("paid", new)
            return None, ("blocked", current)

        kind, current = await get_docstore().modify(COLLECTION, order_id, fn)
        if kind == "missing":
            raise ServiceError("not_found", "I could not find that order.")
        if kind == "already":
            return current
        if kind == "expired":
            await _inventory().release(order_id)
        if kind in ("expired", "blocked"):
            state = "expired" if current["status"] == "expired" else "cancelled"
            raise ServiceError("conflict", f"This order is {state}, so it cannot be paid.")
        await _inventory().commit(order_id)
        await audit.record(
            actor,
            "update",
            "order",
            order_id,
            f"Marked {_short(current)} as paid by {method}, total {current['total_inr']} rupees.",
            before={"status": "pending_payment"},
            after={"status": "paid", "method": method, "ref": paid["ref"]},
        )
        return current

    async def cancel_order(self, order_id: str, reason: str, actor: Actor) -> dict:
        """Cancel a pending order and release its stock. Cancelling a cancelled order returns
        it; a paid or expired order cannot be cancelled."""
        require_role(actor, "rep", "manager")
        order = await self._find(order_id)
        if not order:
            raise ServiceError("not_found", "I could not find that order.")
        order_id = order["order_id"]
        at = now()
        reason = (reason or "").strip()[:200] or "No reason given"
        cancelled = {"reason": reason, "at": at, "by": actor.get("email", "")}

        def fn(current: dict | None):
            if current is None:
                return None, ("missing", None)
            if current["status"] == "cancelled":
                return None, ("already", current)
            if current["status"] == "pending_payment":
                new = {**current, "status": "cancelled", "cancelled": cancelled}
                return new, ("cancelled", new)
            return None, ("blocked", current)

        kind, current = await get_docstore().modify(COLLECTION, order_id, fn)
        if kind == "missing":
            raise ServiceError("not_found", "I could not find that order.")
        if kind == "already":
            return current
        if kind == "blocked":
            raise ServiceError(
                "conflict",
                f"This order is already {current['status']}, so it cannot be cancelled.",
            )
        await _inventory().release(order_id)
        await audit.record(
            actor,
            "update",
            "order",
            order_id,
            f"Cancelled {_short(current)}: {reason}",
            before={"status": "pending_payment"},
            after={"status": "cancelled", "reason": reason},
        )
        return current

    # ---------- demo reset ----------
    async def reset_state(self) -> None:
        """Delete every order and restore the start stock (clears every hold)."""
        await get_docstore().delete_where(COLLECTION)
        result = _inventory().reset_state()
        if inspect.isawaitable(result):
            await result


@functools.cache
def get_orders() -> Orders:
    return Orders()

