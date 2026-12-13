"""The staff assistant inside the web app: POST /staff/api/assistant.

It is the same agent as in Gemini Enterprise (same tools, same instruction), run in this
process with ADK's Runner and an in-memory session service. The person is the one signed in
to the web app: their identity goes into the session state on every message, so roles and
audit entries come from the services, exactly as for the screens.

Sessions are kept per (person, session_id), at most 200, least recently used first out.
Nothing here builds a model client at import time.
"""

import asyncio
import logging
import os
import re
import uuid
from collections import OrderedDict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from app.auth import require_staff
from app.services import agent_tools
from app.services.common import Actor

log = logging.getLogger("salesassist")
router = APIRouter(prefix="/staff/api")

APP_NAME = "staff_web"
MAX_SESSIONS = 200
MAX_MESSAGE = 2000
TIMEOUT_SECONDS = 90
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
UNAVAILABLE = "The assistant is not available right now. Please try again in a minute."

Staff = Annotated[Actor, Depends(require_staff)]


class AssistantBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = ""
    session_id: str | None = None


def build_model():
    from google.adk.models import Gemini
    from google.genai import types

    return Gemini(
        model=os.getenv("STAFF_MODEL", "gemini-3.8-flash"),
        client_kwargs={"enterprise": True, "location": "global"},
        retry_options=types.HttpRetryOptions(attempts=2),
    )


def build_runner(model=None):
    """One Runner for the process. `model` is for tests (a fake model)."""
    from google.adk.agents import Agent
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    agent = Agent(
        name="staff_assistant",
        model=model or build_model(),
        instruction=agent_tools.INSTRUCTION_WEB,
        tools=agent_tools.web_tools(),
    )
    return Runner(app_name=APP_NAME, agent=agent, session_service=InMemorySessionService())


_runner = None


def get_runner():
    """Built on first use. Tests replace this function."""
    global _runner
    if _runner is None:
        _runner = build_runner()
    return _runner


# ---- the sessions we know about ------------------------------------------------------

_known: OrderedDict[tuple[str, str], asyncio.Lock] = OrderedDict()


async def _open_session(runner, email: str, session_id: str, actor: Actor) -> asyncio.Lock:
    """Make sure the session exists (and is the newest in the LRU). Returns its lock."""
    key = (email, session_id)
    if key in _known:
        _known.move_to_end(key)
        return _known[key]
    service = runner.session_service
    await service.create_session(
        app_name=APP_NAME, user_id=email, session_id=session_id, state={agent_tools.STATE_KEY: dict(actor)}
    )
    _known[key] = asyncio.Lock()
    while len(_known) > MAX_SESSIONS:
        (old_email, old_id), _ = _known.popitem(last=False)
        try:
            await service.delete_session(app_name=APP_NAME, user_id=old_email, session_id=old_id)
        except Exception:
            log.info("Could not drop an old assistant session", exc_info=True)
    return _known[key]


def forget_sessions() -> None:
    """For tests."""
    _known.clear()


# ---- one message ---------------------------------------------------------------------


async def _run(runner, actor: Actor, session_id: str, message: str) -> tuple[str, list[dict]]:
    from google.genai import types

    content = types.Content(role="user", parts=[types.Part(text=message)])
    calls: dict[str, str] = {}
    actions: list[dict] = []
    reply = ""
    async for event in runner.run_async(
        user_id=actor["email"],
        session_id=session_id,
        new_message=content,
        state_delta={agent_tools.STATE_KEY: dict(actor)},
    ):
        for call in event.get_function_calls() or []:
            calls[call.id or call.name] = call.name
        for response in event.get_function_responses() or []:
            name = calls.get(response.id or response.name, response.name)
            result = response.response if isinstance(response.response, dict) else {}
            if name in agent_tools.WRITE_NAMES and result.get("status") == "ok":
                actions.append({"tool": name, "summary": str(result.get("summary") or name)[:300]})
        if event.is_final_response() and event.content and event.content.parts and not event.partial:
            text = "".join(p.text for p in event.content.parts if getattr(p, "text", None) and not getattr(p, "thought", False))
            if text.strip():
                reply = text.strip()
    return reply, actions


@router.post("/assistant")
async def assistant(body: AssistantBody, actor: Staff):
    """[staff] {message, session_id?} -> {reply, session_id, actions: [{tool, summary}]}.
    `actions` lists the changes made in this message."""
    message = (body.message or "").strip()
    if not message:
        raise HTTPException(422, "Type a message first.")
    if len(message) > MAX_MESSAGE:
        raise HTTPException(422, f"The message is too long. Keep it under {MAX_MESSAGE} characters.")
    session_id = body.session_id if body.session_id and SESSION_ID.match(body.session_id) else uuid.uuid4().hex[:16]
    try:
        runner = get_runner()
        lock = await _open_session(runner, actor["email"], session_id, actor)
        async with lock:
            reply, actions = await asyncio.wait_for(
                _run(runner, actor, session_id, message), TIMEOUT_SECONDS
            )
    except HTTPException:
        raise
    except Exception:
        log.exception("The staff assistant could not answer")
        raise HTTPException(503, UNAVAILABLE) from None
    if not reply:
        reply = "I could not find an answer. Please ask again in other words."
    return {"reply": reply, "session_id": session_id, "actions": actions}
