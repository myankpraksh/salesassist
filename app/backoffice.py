"""Rep and manager screens, and the data behind them."""

import asyncio
import hmac
import html
import json
import logging
import os
from pathlib import Path

import segno
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from google import genai

from app.store import staff_tools
from app.store.repo import get_repo

log = logging.getLogger("salesassist")
STATIC = Path(__file__).with_name("static")
SUMMARY_MODEL = os.getenv("SUMMARY_MODEL", "gemini-3.8-flash")

router = APIRouter()


def staff_only(x_staff_key: str = Header("")) -> None:
    """These screens show shopper briefs, so the deployed app needs a key."""
    expected = os.getenv("STAFF_KEY", "")
    if expected:
        if not hmac.compare_digest(x_staff_key.encode(), expected.encode()):
            raise HTTPException(403, "Wrong or missing staff key")
    elif os.getenv("K_SERVICE"):  # Set by Cloud Run
        raise HTTPException(403, "STAFF_KEY is not set")


@router.get("/rep")
async def rep_page() -> FileResponse:
    return FileResponse(STATIC / "rep.html")


@router.get("/manager")
async def manager_page() -> FileResponse:
    return FileResponse(STATIC / "manager.html")


@router.get("/qr", response_class=HTMLResponse)
async def qr_page(request: Request) -> str:
    """Printable codes, one per demo display."""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    base = f"{scheme}://{request.headers.get('host', request.url.netloc)}"
    repo = get_repo()
    await repo.ensure_seeded()
    displays = await repo.get_displays()
    products = await repo.get_products()
    cards = []
    for display_id, display in sorted(displays.items()):
        url = f"{base}/d/{display_id}"
        code = segno.make(url, error="q").svg_inline(scale=6, border=2)
        name = products[display["sku"]]["name"]
        cards.append(
            f'<section class="qr"><h2>Ask me about this</h2>{code}'
            f"<p>{html.escape(name)}</p>"
            f"<small>Display {html.escape(display_id)} · scan and talk, no app</small>"
            "</section>"
        )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        "<title>Display QR codes</title>"
        '<link rel="stylesheet" href="/static/staff.css"><link rel="icon" href="data:,">'
        f"</head><body><main>{''.join(cards)}</main></body></html>"
    )


@router.get("/api/staff/requests", dependencies=[Depends(staff_only)])
async def requests() -> dict:
    return await staff_tools.list_help_requests(include_accepted=True)


@router.post("/api/staff/requests/{task_id}/accept", dependencies=[Depends(staff_only)])
async def accept(task_id: str, rep: str = "Rep") -> dict:
    result = await staff_tools.accept_help_request(task_id, rep)
    if result["status"] != "ok":
        raise HTTPException(404, "No such request")
    return result


@router.get("/api/staff/activity", dependencies=[Depends(staff_only)])
async def activity() -> dict:
    return await staff_tools.get_store_activity()


def _summarise(data: dict) -> str:
    client = genai.Client(enterprise=True, location="global")
    prompt = (
        "You are helping a store manager. In at most four short bullet points, say "
        "what shoppers wanted, why some did not buy, and one thing to do today. Use "
        "only this data, do not invent numbers, and say if there is too little data."
        "\n\n" + json.dumps(data)
    )
    return client.models.generate_content(model=SUMMARY_MODEL, contents=prompt).text


@router.post("/api/staff/summary", dependencies=[Depends(staff_only)])
async def summary() -> dict:
    data = await staff_tools.get_store_activity()
    if not data["visits"] and not data["conversations"]:
        return {"summary": "No conversations yet today."}
    try:
        return {"summary": await asyncio.to_thread(_summarise, data)}
    except Exception:
        log.exception("Summary failed")
        raise HTTPException(502, "Could not write the summary right now") from None
