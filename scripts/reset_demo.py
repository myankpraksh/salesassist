"""Puts the demo store back to its start: full stock, no visits or rep requests.

Run before recording a demo: uv run python scripts/reset_demo.py PROJECT_ID
It deletes every rep request, visit event and reservation.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.store.repo import FirestoreRepo


async def main(project: str) -> None:
    repo = FirestoreRepo(project=project)
    await repo.ensure_seeded(force=True)
    print("Stock and products reset.")
    for name in ("tasks", "events", "reservations"):
        count = 0
        async for document in repo.db.collection(name).stream():
            await document.reference.delete()
            count += 1
        print(f"Deleted {count} {name}.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/reset_demo.py PROJECT_ID")
    asyncio.run(main(sys.argv[1]))
