"""Spec sheets and offer terms in a Gemini Enterprise data store.

Uses ADK's prebuilt Discovery Engine search tool. It is added only when
KNOWLEDGE_DATA_STORE names a data store, so local runs need no cloud setup.
"""

import asyncio
import os

from google.adk.tools import DiscoveryEngineSearchTool


def knowledge_tools() -> list:
    data_store = os.getenv("KNOWLEDGE_DATA_STORE", "")
    if not data_store:
        return []
    search = DiscoveryEngineSearchTool(data_store_id=data_store, max_results=4)

    async def search_store_knowledge(query: str) -> dict:
        """Search the store's spec sheets, offer terms and policies.

        Use it for questions about terms and conditions, eligibility, or a detail
        that is not in the display facts. Results carry a title: name it as your
        source.

        Args:
            query: What to look for, in English.
        """
        # The prebuilt search blocks, so it runs on a thread to keep audio flowing.
        return await asyncio.to_thread(search.discovery_engine_search, query)

    return [search_store_knowledge]
