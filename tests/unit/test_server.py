"""The web server and message mapping, with the Gemini call replaced."""

import json

import pytest
from fastapi.testclient import TestClient
from fastapi.websockets import WebSocketDisconnect
from google.adk.events import Event
from google.genai import types

from app.fast_api_app import app
from app.live import Meter, to_messages


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("USE_IN_MEMORY_SESSION", "true")
    with TestClient(app) as test_client:
        yield test_client


def fake_run_live(seen):
    async def run_live(*, user_id, session_id, live_request_queue, run_config):
        seen.append(session_id)
        yield Event(
            author="salesassist",
            output_transcription=types.Transcription(text="Namaste!"),
        )
        yield Event(
            author="salesassist",
            content=types.Content(
                parts=[
                    types.Part(
                        inline_data=types.Blob(mime_type="audio/pcm", data=b"\x01\x00")
                    )
                ]
            ),
        )
        yield Event(author="salesassist", turn_complete=True)

    return run_live


def talk(client, url):
    with client.websocket_connect(url) as ws:
        ready = json.loads(ws.receive_text())
        transcript = json.loads(ws.receive_text())
        audio = ws.receive_bytes()
        done = json.loads(ws.receive_text())
    return ready, transcript, audio, done


def test_pages(client):
    assert client.get("/d/34").status_code == 200
    assert client.get("/d/99").status_code == 404
    assert client.get("/api/displays/28").json()["price_inr"] == 58990


def test_voice_session_follows_the_shopper(client):
    seen = []
    client.app.state.runner.run_live = fake_run_live(seen)
    ready, transcript, audio, done = talk(client, "/ws/34?uid=u1")
    assert ready["type"] == "ready"
    assert transcript["text"] == "Namaste!"
    assert audio == b"\x01\x00"
    assert done["type"] == "turn_complete"

    talk(client, f"/ws/28?uid=u1&sid={ready['session_id']}")
    assert seen[0] == seen[1]


def test_another_site_cannot_open_the_socket(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/34?uid=u1", headers={"origin": "https://elsewhere.example"}
        ) as ws:
            ws.receive_text()


def test_cost_uses_list_price():
    meter = Meter()
    usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=1000,
        candidates_token_count=1000,
        prompt_tokens_details=[
            types.ModalityTokenCount(modality="AUDIO", token_count=1000)
        ],
        candidates_tokens_details=[
            types.ModalityTokenCount(modality="AUDIO", token_count=1000)
        ],
    )
    messages = to_messages(Event(author="salesassist", usage_metadata=usage), meter)
    assert messages == [{"type": "usage", "cost_inr": 1.43}]


def test_captions_stream_then_settle():
    def event(text, partial):
        return Event(
            author="salesassist",
            partial=partial,
            output_transcription=types.Transcription(text=text, finished=not partial),
        )

    meter = Meter()
    messages = [
        to_messages(e, meter)[0]
        for e in (event("Nama", True), event("ste", True), event("Namaste", False))
    ]
    assert [(m["text"], m["final"]) for m in messages] == [
        ("Nama", False),
        ("ste", False),
        ("Namaste", True),
    ]


def test_staff_screens_need_the_key(client, monkeypatch):
    monkeypatch.setenv("STAFF_KEY", "k1")
    assert client.get("/rep").status_code == 200
    assert client.get("/api/staff/requests").status_code == 403
    ok = client.get("/api/staff/activity", headers={"X-Staff-Key": "k1"})
    assert ok.status_code == 200
    monkeypatch.delenv("STAFF_KEY")
    monkeypatch.setenv("K_SERVICE", "salesassist")
    assert client.get("/api/staff/requests").status_code == 403


def test_qr_page_has_a_code_per_display():
    with TestClient(app) as client:
        page = client.get("/qr", headers={"x-forwarded-proto": "https"}).text
    assert page.count("<svg") == 3
    assert "Display 34" in page


def test_mcp_server_lists_and_calls_the_read_tools(monkeypatch):
    monkeypatch.setenv("STAFF_KEY", "k1")
    headers = {"X-Staff-Key": "k1", "Accept": "application/json, text/event-stream"}

    def rpc(client, method, params, request_headers=headers):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return client.post("/mcp/", json=body, headers=request_headers)

    with TestClient(app) as client:
        assert rpc(client, "tools/list", {}, {}).status_code == 403
        listed = rpc(client, "tools/list", {}).json()["result"]["tools"]
        called = rpc(
            client,
            "tools/call",
            {"name": "get_offers", "arguments": {"sku": "CB-ASTER14-8"}},
        ).json()
    assert [t["name"] for t in listed] == [
        "search_products",
        "get_product_details",
        "check_stock",
        "get_offers",
    ]
    assert "34990" in json.dumps(called)
