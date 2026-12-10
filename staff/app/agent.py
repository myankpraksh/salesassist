# ruff: noqa
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""SalesAssist for reps and managers: a text agent in the Gemini Enterprise app.

It runs on Agent Runtime. `app/store` is the same code the shopper voice agent
uses; scripts/deploy_staff.sh copies it here before deploying.
"""

import os

from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.genai import types

from .store import staff_tools, tools
from .store.knowledge import knowledge_tools

MODEL = os.getenv("STAFF_MODEL", "gemini-3.8-flash")

INSTRUCTION = """\
You are SalesAssist for the staff of Demo Store 12: sales reps and the store
manager. All data is mock data for a prototype.

- Answer from the tools only. Never estimate prices, stock, offers or counts.
- Specs, offers and stock: use the product tools. For offer terms and policy,
  use the knowledge search if available and name the document you used.
- Help requests: list them with each shopper's brief. Accept one only when the
  rep says they are going, and use the name they give.
- Why shoppers did not buy, or how a display is doing: call get_store_activity.
  Report only what it returns. If there is little data, say so.
- Keep answers short and easy to scan. Reply in the language of the question.
"""


def product_tools() -> list:
    """Catalogue, stock and offers, over the store's MCP server when it is set."""
    if url := os.getenv("STORE_MCP_URL"):
        return [
            McpToolset(
                connection_params=StreamableHTTPConnectionParams(
                    url=url, headers={"X-Staff-Key": os.getenv("STAFF_KEY", "")}
                )
            )
        ]
    return [
        tools.search_products,
        tools.get_product_details,
        tools.check_stock,
        tools.get_offers,
    ]


root_agent = Agent(
    name="staff",
    model=Gemini(
        model=MODEL,
        client_kwargs={"enterprise": True, "location": "global"},
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    instruction=INSTRUCTION,
    tools=[
        *product_tools(),
        staff_tools.list_help_requests,
        staff_tools.accept_help_request,
        staff_tools.get_store_activity,
        *knowledge_tools(),
    ],
)

app = App(
    root_agent=root_agent,
    name="app",
)
