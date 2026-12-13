"""Visit tracking on the voice WebSocket: it records the stint and can never break the session."""

import json
import time

import pytest
from fastapi.testclient import TestClient
from google.adk.events import Event
from google.genai import types

from app.fast_api_app import app
from app.services import visits
from app.store.docstore import (
    MemoryDocStore,
    get_docstore,
    reset_docstore,
    use_memory_docstore,
)


@pytest.fixture(autouse=True)
def store(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "K_SERVICE", "BOOTSTRAP_MANAGERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USE_IN_MEMORY_SESSION", "true")
    found = use_memory_docstore()
    yield found
    reset_docstore()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def fake_run_live(seen):
    async def run_live(*, user_id, session_id, live_request_queue, run_config):
        seen.append(session_id)
        call = types.Part.from_function_call(name="check_stock", args={"sku": "CB-ASTER14-8"})
        yield Event(author="user", input_transcription=types.Transcription(text="stock hai?"))
        yield Event(author="salesassist", content=types.Content(role="model", parts=[call]))
        yield Event(author="salesassist", output_transcription=types.Transcription(text="Namaste!"))
        yield Event(author="salesassist", turn_complete=True)

    return run_live


def talk(client, url):
    messages = []
    with client.websocket_connect(url) as ws:
        while True:
            message = json.loads(ws.receive_text())
            messages.append(message)
            if message["type"] == "turn_complete":
                return messages


def test_a_connection_writes_one_stint_and_the_conversation_event(client, store):
    seen = []
    client.app.state.runner.run_live = fake_run_live(seen)
    ready = talk(client, "/ws/34?uid=u-1")[0]
    visit = store.data["visits"][ready["session_id"]]
    assert (visit["uid"], visit["conversations"]) == ("u-1", 1)
    found = visit["stints"][0]
    assert (found["display_id"], found["user_turns"], found["agent_turns"]) == ("34", 1, 1)
    assert found["tools"] == {"check_stock": 1} and found["skus"] == ["CB-ASTER14-8"]
    events = [e for e in store.data["events"].values() if e["type"] == "conversation"]
    assert len(events) == 1 and events[0]["session_id"] == ready["session_id"]

    talk(client, f"/ws/28?uid=u-1&sid={ready['session_id']}")  # the shopper walks to another display
    visit = store.data["visits"][ready["session_id"]]
    assert visit["conversations"] == 2 and [s["display_id"] for s in visit["stints"]] == ["34", "28"]
    assert len(store.data["visits"]) == 1


def test_a_failing_visit_save_does_not_break_the_voice_session(client, monkeypatch):
    client.app.state.runner.run_live = fake_run_live([])
    real = MemoryDocStore.modify

    async def broken(self, collection, doc_id, fn):
        if collection == "visits":
            raise RuntimeError("firestore is down")
        return await real(self, collection, doc_id, fn)

    monkeypatch.setattr(MemoryDocStore, "modify", broken)
    messages = talk(client, "/ws/34?uid=u-1")
    assert messages[-1]["type"] == "turn_complete"
    assert any(m.get("text") == "Namaste!" for m in messages)
    assert "visits" not in get_docstore().data or not get_docstore().data["visits"]


def test_a_slow_save_does_not_hold_the_session(client, monkeypatch):
    import asyncio

    client.app.state.runner.run_live = fake_run_live([])
    monkeypatch.setattr(visits, "SAVE_TIMEOUT_SECONDS", 0.2)

    async def stuck(self, collection, doc_id, fn):
        await asyncio.sleep(30)

    monkeypatch.setattr(MemoryDocStore, "modify", stuck)
    started = time.time()
    talk(client, "/ws/34?uid=u-1")
    assert time.time() - started < 5


def test_a_failing_conversation_event_does_not_break_the_session(client, monkeypatch):
    client.app.state.runner.run_live = fake_run_live([])
    real = MemoryDocStore.set

    async def broken(self, collection, doc_id, data):
        if collection == "events":
            raise RuntimeError("down")
        return await real(self, collection, doc_id, data)

    monkeypatch.setattr(MemoryDocStore, "set", broken)
    talk(client, "/ws/34?uid=u-1")
    assert len(get_docstore().data["visits"]) == 1
