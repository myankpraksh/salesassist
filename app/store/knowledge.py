"""Spec sheets and offer terms in a Gemini Enterprise data store.

Uses ADK's prebuilt Discovery Engine search tool. It is added only when
KNOWLEDGE_DATA_STORE names a data store, so local runs need no cloud setup.
"""

import os

from google.adk.tools import DiscoveryEngineSearchTool


def knowledge_tools() -> list:
    data_store = os.getenv("KNOWLEDGE_DATA_STORE", "")
    if not data_store:
        return []
    return [
        DiscoveryEngineSearchTool(
            data_store_id=data_store,
            max_results=4,
            name="search_store_knowledge",
            description=(
                "Search the store's spec sheets, offer terms and policies. Use it "
                "for questions about terms and conditions, eligibility, or a detail "
                "that is not in the display facts. Results carry a title: name it "
                "as your source. Search in English."
            ),
        )
    ]
