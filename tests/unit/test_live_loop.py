"""The real ADK live loop and tools, with only the Gemini connection faked."""

import asyncio
import contextlib
import json

import pytest
from fastapi.testclient import TestClient
from google.adk.models import Gemini
from google.adk.models.base_llm_connection import BaseLlmConnection
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from app.fast_api_app import app
from app.store.repo import get_repo

seen: dict = {}


def call(name, args, call_id):
    part = types.Part.from_function_call(name=name, args=args)
    part.function_call.id = call_id
    return LlmResponse(content=types.Content(role="model", parts=[part]))


class FakeConnection(BaseLlmConnection):
    """Plays a shopper turn: offers, then a confirmed reservation."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()

    async def send_history(self, history):
        seen["history"] = history

    async def send_content(self, content):
        await self.inbox.put(content)

    async def send_realtime(self, blob):
        seen["audio_bytes"] = len(blob.data)

    async def receive(self):
        yield call("get_offers", {"sku": "CB-ASTER14-8", "bank": "HDFC"}, "c1")
        await self._response()
        yield call(
            "reserve_product",
            {"sku": "CB-ASTER14-16", "customer_confirmed": True},
            "c2",
        )
        await self._response()
        yield LlmResponse(turn_complete=True)
        await asyncio.Event().wait()

    async def _response(self):
        while True:
            content = await self.inbox.get()
            for part in content.parts or []:
                if part.function_response:
                    return

    async def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    @contextlib.asynccontextmanager
    async def connect(self, llm_request):
        seen["request"] = llm_request
        yield FakeConnection()

    monkeypatch.setenv("USE_IN_MEMORY_SESSION", "true")
    monkeypatch.setattr(Gemini, "connect", connect)
    with TestClient(app) as test_client:
        yield test_client


def test_offers_and_reservation_reach_the_screen(client):
    cards = {}
    with client.websocket_connect("/ws/34?uid=u-loop") as ws:
        while True:
            message = json.loads(ws.receive_text())
            if message["type"] == "card":
                cards[message["name"]] = message["data"]
            if message["type"] == "turn_complete":
                break

    assert cards["get_offers"]["cards"][0]["effective_price_inr"] == 34990
    assert cards["reserve_product"]["reservation_code"].startswith("SA-")
    assert cards["reserve_product"]["reservation_code"] in get_repo().reservations

    config = seen["request"].config
    assert "display" in str(config.system_instruction)
    assert "CB-ASTER14-16" in str(config.system_instruction)
    declared = {f.name: f for t in config.tools for f in t.function_declarations}
    assert declared["get_offers"].behavior == types.Behavior.BLOCKING
    assert "tool_context" not in str(declared["reserve_product"])
