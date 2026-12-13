"""Pushes every knowledge document to the Gemini Enterprise data store (run once, safe to repeat).

Usage (from the app folder, signed in with `gcloud auth application-default login`):
    $env:STORE_BACKEND='firestore'; uv run python scripts/sync_knowledge.py PROJECT_ID

It seeds the knowledge documents when there are none, sends every document to the data
store `salesassist-knowledge` (env KNOWLEDGE_DATA_STORE overrides the path), and DELETES
documents in the data store whose id is not a knowledge document (the old spec-*.html and
offer-*.html import). It needs STORE_BACKEND=firestore (also read from .env) so that it syncs the real knowledge
base; on the memory store it stops unless --allow-memory is given.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STORE_NAME = "salesassist-knowledge"


async def run() -> dict:
    from app.services import knowledge
    from app.services.common import system_actor

    await knowledge.ensure_seeded()
    return await knowledge.reindex_all(system_actor("sync_knowledge"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync the knowledge base to the data store.")
    parser.add_argument("project", help="Google Cloud project id")
    parser.add_argument(
        "--allow-memory",
        action="store_true",
        help="run on the memory store (only the seed documents) instead of Firestore",
    )
    args = parser.parse_args()
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)
    os.environ.setdefault(
        "KNOWLEDGE_DATA_STORE",
        f"projects/{args.project}/locations/global/collections/default_collection/dataStores/{STORE_NAME}",
    )
    backend = os.getenv("STORE_BACKEND", "memory").lower()
    print(f"Data store : {os.environ['KNOWLEDGE_DATA_STORE']}")
    print(f"Document store backend: {backend}")
    if backend != "firestore" and not args.allow_memory:
        print("Stopped: STORE_BACKEND is not firestore. This script would sync only the seed "
              "documents (not the real knowledge base) and delete every other document in the "
              "data store. Set STORE_BACKEND=firestore, or add --allow-memory if that is what "
              "you want (for example the first import).")
        return 2
    try:
        result = asyncio.run(run())
    except Exception as error:
        print(f"FAILED: {type(error).__name__}: {str(error)[:300]}")
        print("Check that you are signed in (gcloud auth application-default login) and that the "
              "Discovery Engine API is on for the project.")
        return 1
    print(f"Documents  : {result['docs']}")
    print(f"Indexed    : {result['indexed']}")
    print(f"Errors     : {len(result['errors'])}")
    print(f"Removed    : {result['removed']} documents that were not in the knowledge base")
    for message in result["messages"] + result["errors"]:
        print(f"  - {message}")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
