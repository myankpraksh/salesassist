"""Calls every Firestore operation the apps use and says which ones work.

Run in Cloud Shell: uv run python scripts/check_firestore.py PROJECT_ID
It removes what it writes and puts the stock back.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.store.repo import FirestoreRepo, reservation_code

SKU = "CB-ASTER14-16"
KEY = "firestore-check"


async def main(project: str) -> int:
    repo = FirestoreRepo(project=project)
    failed = []
    made = {}

    async def check(name, call):
        try:
            result = await call()
            if result is None and name not in ("seed", "log an event"):
                raise ValueError("nothing came back")
            print(f"  ok    {name}")
            return result
        except Exception as error:
            failed.append(name)
            print(f"  FAIL  {name}: {type(error).__name__}: {error}")

    await check("seed", repo.ensure_seeded)
    for name, call in [
        ("read products", repo.get_products),
        ("read one product", lambda: repo.get_product(SKU)),
        ("read displays", repo.get_displays),
        ("read offers", repo.get_offers),
        ("read the store map", repo.get_map),
    ]:
        await check(name, call)

    stock = await check("read stock", lambda: repo.get_inventory(SKU))
    try:
        await check("reserve", lambda: repo.reserve(SKU, KEY, {"session": KEY}))

        async def create():
            made["task"] = await repo.create_task(
                {"status": "open", "brief": KEY, "created_at": 0}
            )
            return made["task"]

        await check("create a help request", create)
        await check("accept it", lambda: repo.accept_task(made["task"], "Check"))
        await check("list help requests", repo.list_tasks)
        await check("log an event", lambda: repo.log_event({"type": KEY, "at": 0}))
        await check("list events", repo.list_events)
        await check("list reservations", repo.list_reservations)
    finally:
        if stock is not None:
            await repo.db.document(f"inventory/{SKU}").set(stock)
        await repo.db.document(f"reservations/{reservation_code(KEY)}").delete()
        if made.get("task"):
            await repo.db.document(f"tasks/{made['task']}").delete()
        async for event in repo.db.collection("events").stream():
            if event.to_dict().get("type") == KEY:
                await event.reference.delete()

    print("Firestore: all good" if not failed else f"Firestore: {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/check_firestore.py PROJECT_ID")
    sys.exit(asyncio.run(main(sys.argv[1])))
