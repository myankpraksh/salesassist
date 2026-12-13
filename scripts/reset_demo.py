"""Puts the demo store back to its start: full stock, no orders, requests or visits.

Run before recording a demo: uv run python scripts/reset_demo.py PROJECT_ID
It clears orders, stock holds, rep requests, visits and events and restores stock to the
start data. It keeps displays, the floor map, knowledge documents and the team.
Same as Settings > Reset demo data in the staff app.
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def main(project: str) -> None:
    os.environ["STORE_BACKEND"] = "firestore"
    os.environ["STORE_PROJECT"] = project
    from app import startup
    from app.store.docstore import get_docstore
    from app.systems import get_systems

    await startup.ensure_seeded_all()
    await get_systems().orders.reset_state()
    print("Orders deleted and stock restored.")
    store = get_docstore()
    for name in ("requests", "visits", "events"):
        print(f"Deleted {await store.delete_where(name)} {name}.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/reset_demo.py PROJECT_ID")
    asyncio.run(main(sys.argv[1]))
