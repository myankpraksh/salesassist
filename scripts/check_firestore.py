"""Calls the Firestore operations the apps use and says which ones work.

Run: uv run python scripts/check_firestore.py PROJECT_ID
It uses its own test documents (collection `zz_check`) and removes them.
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def main(project: str) -> int:
    os.environ["STORE_BACKEND"] = "firestore"
    os.environ["STORE_PROJECT"] = project
    from app import startup
    from app.store.docstore import get_docstore
    from app.systems import get_systems

    store = get_docstore()
    failed: list[str] = []

    async def check(name, call):
        try:
            result = await call()
            print(f"  ok    {name}")
            return result
        except Exception as error:
            failed.append(name)
            print(f"  FAIL  {name}: {type(error).__name__}: {error}")

    await check("seed every module", startup.ensure_seeded_all)
    await check("write", lambda: store.set("zz_check", "a", {"n": 1, "name": "x"}))
    await check("read", lambda: store.get("zz_check", "a"))
    await check("update", lambda: store.update("zz_check", "a", {"n": 2}))
    await check("list with filter", lambda: store.list("zz_check", [("n", ">=", 1)]))
    await check("atomic modify", lambda: store.modify("zz_check", "a", lambda d: ({**d, "n": 3}, d["n"])))
    await check("delete", lambda: store.delete("zz_check", "a"))
    systems = get_systems()
    await check("read catalogue", lambda: systems.catalog.get_product("CB-ASTER14-16"))
    await check("read stock", lambda: systems.inventory.get_stock("CB-ASTER14-16"))
    await check("reserve and release", lambda: _hold(systems))
    await check("list displays", lambda: __import__("app.services.planogram", fromlist=["x"]).list_displays())
    print("\nAll good." if not failed else f"\nFailed: {', '.join(failed)}")
    return 1 if failed else 0


async def _hold(systems):
    held = await systems.inventory.reserve("CB-ASTER14-16", 1, "firestore-check", ttl_seconds=60)
    await systems.inventory.release("firestore-check")
    return held


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/check_firestore.py PROJECT_ID")
    sys.exit(asyncio.run(main(sys.argv[1])))
