"""Web server on Cloud Run: shopper pages and the live voice WebSocket.

Follows ADK's custom live server pattern (Runner.run_live + LiveRequestQueue),
so that the public link exposes only these routes, not ADK's session and
developer APIs.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from google.adk.agents.live_request_queue import LiveRequestQueue
from google.adk.agents.run_config import RunConfig
from google.adk.events import Event, EventActions
from google.adk.runners import Runner
from google.genai import types

load_dotenv()

# The agent reads its settings at import time, so .env must be loaded first.
from app import startup  # noqa: E402
from app.agent import app as adk_app  # noqa: E402
from app.api.admin import router as admin_router  # noqa: E402
from app.api.assistant import router as assistant_router  # noqa: E402
from app.api.auth_routes import router as auth_router  # noqa: E402
from app.api.core import router as core_router  # noqa: E402
from app.app_utils import services  # noqa: E402
from app.live import Meter, to_messages  # noqa: E402
from app.mcp_server import McpGate, build_server  # noqa: E402
from app.services import planogram  # noqa: E402
from app.services.common import new_id  # noqa: E402
from app.services.visits import VisitTracker  # noqa: E402
from app.store.docstore import get_docstore  # noqa: E402
from app.systems import get_systems  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("salesassist")
STATIC = Path(__file__).with_name("static")

# Cost guards for a public link.
MAX_SESSION_SECONDS = int(os.getenv("MAX_SESSION_SECONDS", "600"))
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT_SESSIONS", "8"))
MAX_AUDIO_CHUNK = 64_000
MAX_TEXT = 500
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await startup.ensure_seeded_all()
    app.state.sessions = services.get_session_service()
    app.state.runner = Runner(app=adk_app, session_service=app.state.sessions)
    app.state.active = 0
    server = build_server()
    mcp_gate.app = server.streamable_http_app()
    async with server.session_manager.run():
        yield


app = FastAPI(title="SalesAssist", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(auth_router)
app.include_router(core_router)
app.include_router(admin_router)
app.include_router(assistant_router)
mcp_gate = McpGate()
app.mount("/mcp", mcp_gate)


async def _display_info(display_id: str) -> dict | None:
    display = await planogram.get_display(display_id)  # None when retired or unknown
    if not display:
        return None
    product = (
        await get_systems().catalog.get_product(display["sku"]) if display.get("sku") else None
    )
    return {
        "display_id": display_id,
        "name": product["name"] if product else display.get("name", "this display"),
        "price_inr": product["price_inr"] if product else None,
    }


@app.get("/")
async def home() -> RedirectResponse:
    return RedirectResponse("/d/34")


@app.get("/health")
async def health() -> dict:
    return {"ok": True}


@app.get("/d/{display_id}")
async def display_page(display_id: str) -> FileResponse:
    if not await _display_info(display_id):
        raise HTTPException(404, "No such display. Please ask a store rep.")
    return FileResponse(STATIC / "index.html")


@app.get("/api/displays/{display_id}")
async def display_api(display_id: str) -> dict:
    info = await _display_info(display_id)
    if not info:
        raise HTTPException(404, "No such display")
    return info


def _same_origin(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    return not origin or urlparse(origin).netloc == websocket.headers.get("host")


async def _open_session(sessions, user_id: str, session_id: str, display_id: str):
    """Resume the shopper's session if there is one, so it follows them around."""
    if session_id:
        try:
            session = await sessions.get_session(
                app_name=adk_app.name, user_id=user_id, session_id=session_id
            )
        except Exception:
            log.warning("Could not load session %s", session_id, exc_info=True)
            session = None
        if session:
            moved = session.state.get("display_id") != display_id
            if moved:
                await sessions.append_event(
                    session,
                    Event(
                        author="system",
                        invocation_id="display-change",
                        actions=EventActions(state_delta={"display_id": display_id}),
                    ),
                )
            return session, moved
    session = await sessions.create_session(
        app_name=adk_app.name, user_id=user_id, state={"display_id": display_id}
    )
    return session, True


def _run_config() -> RunConfig:
    return RunConfig(
        response_modalities=["AUDIO"],
        session_resumption=types.SessionResumptionConfig(),
        # Every turn re-bills the context, so keep it small.
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=32_000,
            sliding_window=types.SlidingWindow(target_tokens=16_000),
        ),
    )


async def _upstream(websocket: WebSocket, queue: LiveRequestQueue) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if audio := message.get("bytes"):
            if len(audio) <= MAX_AUDIO_CHUNK:
                queue.send_realtime(
                    types.Blob(mime_type="audio/pcm;rate=16000", data=audio)
                )
        elif text := message.get("text"):
            try:
                data = json.loads(text)
                words = str(data["text"])[:MAX_TEXT]
            except (ValueError, KeyError, TypeError):
                continue
            queue.send_content(
                types.Content(role="user", parts=[types.Part(text=words)])
            )


async def _downstream(
    websocket: WebSocket, events, meter: Meter, tracker: VisitTracker | None = None
) -> None:
    async for event in events:
        if tracker:
            tracker.observe(event)  # Never raises, never waits.
        for message in to_messages(event, meter):
            if isinstance(message, bytes):
                await websocket.send_bytes(message)
            else:
                await websocket.send_text(json.dumps(message, default=str))


@app.websocket("/ws/{display_id}")
async def voice(websocket: WebSocket, display_id: str, uid: str, sid: str = "") -> None:
    if (
        not _same_origin(websocket)
        or not ID_PATTERN.match(uid)
        or (sid and not ID_PATTERN.match(sid))
        or not await _display_info(display_id)
    ):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    state = websocket.app.state
    if state.active >= MAX_CONCURRENT:
        await websocket.send_text(
            json.dumps({"type": "error", "message": "Busy right now. Try again soon."})
        )
        await websocket.close(code=1013)
        return

    state.active += 1
    queue = LiveRequestQueue()
    meter = Meter()
    started = time.time()
    session = None
    tracker = None
    try:
        session, greet = await _open_session(state.sessions, uid, sid, display_id)
        tracker = VisitTracker(session.id, uid, display_id, started)
        await websocket.send_text(
            json.dumps({"type": "ready", "session_id": session.id})
        )
        if greet:
            queue.send_content(
                types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            text="(The shopper just opened this display. Greet them in "
                            "one short, warm sentence in simple English naming the product. Use the "
                            "shopper's own language from their first words.)"
                        )
                    ],
                )
            )
        events = state.runner.run_live(
            user_id=uid,
            session_id=session.id,
            live_request_queue=queue,
            run_config=_run_config(),
        )
        tasks = [
            asyncio.create_task(_upstream(websocket, queue)),
            asyncio.create_task(_downstream(websocket, events, meter, tracker)),
        ]
        done, pending = await asyncio.wait(
            tasks, timeout=MAX_SESSION_SECONDS, return_when=asyncio.FIRST_COMPLETED
        )
        queue.close()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("Live session failed")
        with contextlib.suppress(Exception):
            await websocket.send_text(
                json.dumps(
                    {"type": "error", "message": "Voice is not available right now."}
                )
            )
    finally:
        queue.close()
        state.active -= 1
        with contextlib.suppress(Exception):
            await websocket.close()
        # Bookkeeping comes after the shopper is let go, and never raises.
        if session:
            try:
                await asyncio.wait_for(
                    get_docstore().set(
                        "events",
                        new_id("e-"),
                        {
                            "type": "conversation",
                            "display_id": display_id,
                            "session_id": session.id,
                            "seconds": round(time.time() - started),
                            "cost_inr": meter.cost_inr,
                            "at": time.time(),
                        },
                    ),
                    5,
                )
            except Exception:
                log.warning("Could not log the conversation", exc_info=True)
        if tracker:
            await tracker.save(meter.cost_inr)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
