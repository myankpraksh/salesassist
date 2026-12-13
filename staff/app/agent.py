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

It runs on Agent Runtime and does what the staff web app does, with the same roles. The
tools and the instruction are in app/services/agent_tools.py, the same ones the web
assistant uses. scripts/deploy_staff.sh copies app/store, app/systems and app/services into
staff/app/ before deploying (the copies are not committed), and the agent reads and writes
the same Firestore data as the shopper app (STORE_BACKEND=firestore).

People sign in by telling the agent a 6 digit code from the staff web app (Assistant page).
"""

import os

from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.models import Gemini
from google.genai import types

from app.services import agent_tools

MODEL = os.getenv("STAFF_MODEL", "gemini-3.8-flash")

INSTRUCTION = agent_tools.INSTRUCTION_AGENT

root_agent = Agent(
    name="staff",
    model=Gemini(
        model=MODEL,
        client_kwargs={"enterprise": True, "location": "global"},
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    instruction=INSTRUCTION,
    tools=agent_tools.agent_tools(),
)

app = App(
    root_agent=root_agent,
    name="app",
)
