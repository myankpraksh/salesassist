"""Staff agent tools, the web assistant endpoint (/staff/api/assistant) and staff/app/agent.py."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google.adk.events import Event
from google.adk.tools import FunctionTool
from google.genai import types

from app.api import assistant
from app.fast_api_app import app
from app.services import agent_tools, knowledge, planogram, team
from app.store.docstore import reset_docstore, use_memory_docstore

CSRF = {"X-Requested-With": "sa"}


@pytest.fixture(autouse=True)
def store(monkeypatch):
    for name in ("STAFF_DEV_EMAIL", "STAFF_DEV_ROLE", "K_SERVICE", "BOOTSTRAP_MANAGERS", "KNOWLEDGE_DATA_STORE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USE_IN_MEMORY_SESSION", "true")
    monkeypatch.setenv("BOOTSTRAP_MANAGERS", "boss@shop.test")
    found = use_memory_docstore()
    assistant.forget_sessions()
    yield found
    assistant.forget_sessions()
    reset_docstore()


def _ctx(state=None):
    return SimpleNamespace(state=state if state is not None else {})


def test_every_staff_tool_declares_cleanly_without_tool_context():
    for fn in agent_tools.agent_tools():
        declaration = FunctionTool(fn)._get_declaration()
        assert declaration is not None, fn.__name__
        props = (declaration.parameters.properties if declaration.parameters else {}) or {}
        assert "tool_context" not in props, fn.__name__
    assert "authenticate_staff" not in {f.__name__ for f in agent_tools.web_tools()}


async def test_agent_code_sign_in_and_lockout():
    await team.ensure_seeded()
    issued = await team.issue_agent_code({"email": "boss@shop.test", "name": "Boss", "role": "manager", "via": "web"})
    ctx = _ctx()

    # Protected call before sign-in asks for a code.
    blocked = await agent_tools.get_settings(tool_context=ctx)
    assert blocked["status"] == "auth_required"

    # Bad codes count down and lock out after MAX_BAD_CODES.
    bad_ctx = _ctx()
    for _ in range(agent_tools.MAX_BAD_CODES):
        res = await agent_tools.authenticate_staff("000000", tool_context=bad_ctx)
        assert res["status"] == "error" and res["code"] == "invalid_code"
    locked = await agent_tools.authenticate_staff(issued["code"], tool_context=bad_ctx)
    assert locked["status"] == "error" and locked["code"] == "too_many_tries"

    # Valid code signs the manager in and unlocks settings + confirmation-gated writes.
    signed = await agent_tools.authenticate_staff(issued["code"], tool_context=ctx)
    assert signed["status"] == "ok" and signed["role"] == "manager"
    assert (await agent_tools.whoami(tool_context=ctx))["signed_in"] is True
    assert (await agent_tools.get_settings(tool_context=ctx))["status"] == "ok"


async def test_rep_cannot_run_manager_tool_and_destructive_tools_confirm():
    await team.ensure_seeded()
    await knowledge.ensure_seeded()
    await planogram.ensure_seeded()

    rep_ctx = _ctx({agent_tools.STATE_KEY: {"email": "rep@shop.test", "name": "Rep", "role": "rep", "via": "web"}})
    denied = await agent_tools.create_knowledge_doc("Test", "faq", "Body", tool_context=rep_ctx)
    assert denied["status"] == "error" and denied["code"] == "forbidden"

    mgr_ctx = _ctx({agent_tools.STATE_KEY: {"email": "boss@shop.test", "name": "Boss", "role": "manager", "via": "web"}})
    doc = await agent_tools.create_knowledge_doc("Return test", "faq", "7 day returns.", tool_context=mgr_ctx)
    assert doc["status"] == "ok"
    doc_id = doc["doc"]["id"]

    ask = await agent_tools.delete_knowledge_doc(doc_id, confirmed=False, tool_context=mgr_ctx)
    assert ask["status"] == "needs_confirmation"
    deleted = await agent_tools.delete_knowledge_doc(doc_id, confirmed=True, tool_context=mgr_ctx)
    assert deleted["status"] == "ok"
    assert await knowledge.get_doc(doc_id) is None


def test_assistant_endpoint_is_mounted_and_enforces_auth_and_validation(monkeypatch):
    with TestClient(app) as client:
        assert client.post("/staff/api/assistant", headers=CSRF, json={"message": "hi"}).status_code == 401

        monkeypatch.setenv("STAFF_DEV_EMAIL", "boss@shop.test")
        assert client.post("/staff/api/assistant", json={"message": "hi"}).status_code == 403
        assert client.post("/staff/api/assistant", headers=CSRF, json={"message": "   "}).status_code == 422
        assert client.post("/staff/api/assistant", headers=CSRF, json={"message": "x" * 2001}).status_code == 422


def test_assistant_endpoint_runs_and_reports_actions(monkeypatch):
    from google.adk.sessions import InMemorySessionService

    monkeypatch.setenv("STAFF_DEV_EMAIL", "boss@shop.test")
    sessions = InMemorySessionService()
    seen = {}

    class FakeRunner:
        session_service = sessions

        async def run_async(self, *, user_id, session_id, new_message, state_delta):
            seen["user_id"] = user_id
            seen["actor"] = state_delta[agent_tools.STATE_KEY]
            seen["text"] = new_message.parts[0].text
            call = types.Part.from_function_call(name="create_knowledge_doc", args={"title": "T"})
            resp = types.Part.from_function_response(
                name="create_knowledge_doc",
                response={"status": "ok", "summary": "Added document T."},
            )
            yield Event(author="staff_assistant", content=types.Content(role="model", parts=[call]))
            yield Event(author="staff_assistant", content=types.Content(role="user", parts=[resp]))
            yield Event(
                author="staff_assistant",
                content=types.Content(role="model", parts=[types.Part(text="Done, added T.")]),
            )

    monkeypatch.setattr(assistant, "get_runner", lambda: FakeRunner())

    with TestClient(app) as client:
        res = client.post("/staff/api/assistant", headers=CSRF, json={"message": "Add doc T"})
        assert res.status_code == 200
        body = res.json()
        assert body["reply"] == "Done, added T."
        assert body["actions"] == [{"tool": "create_knowledge_doc", "summary": "Added document T."}]
        assert seen["user_id"] == "boss@shop.test"
        assert seen["actor"]["via"] == "web"
        assert seen["actor"]["role"] == "manager"

        # Errors from the runner become a clean 503 without leaking details.
        def broken():
            raise RuntimeError("vertex down")

        monkeypatch.setattr(assistant, "get_runner", broken)
        err = client.post("/staff/api/assistant", headers=CSRF, json={"message": "Hello"})
        assert err.status_code == 503
        assert err.json()["detail"] == assistant.UNAVAILABLE
