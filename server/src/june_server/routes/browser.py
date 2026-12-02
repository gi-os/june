"""June's browser (contract 0.5): what it's doing, and the live view you can take over.

``GET /browser`` says who has it. ``/browser/live`` is a WebSocket: frames,
the page and the state go down while you watch; taps, scrolls, typing, keys,
an address or ``back`` go up and make the browser yours until ``hand_back``.
"""

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from ..deps import OUT, bearer_token, get_state, token_is_known
from ..models import BrowserStatus
from ..state import State

log = logging.getLogger("june.browser")

router = APIRouter(tags=["Browser"])
socket_router = APIRouter()


@router.get("/browser", response_model=BrowserStatus, **OUT)
def browser(state: State = Depends(get_state)) -> BrowserStatus:
    return BrowserStatus(**state.browser.status())


@socket_router.websocket("/browser/live")
async def live(socket: WebSocket) -> None:
    if not token_is_known(socket, bearer_token(socket.headers.get("authorization"))):
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    browser = socket.app.state.june.browser
    try:
        queue = await browser.watch()
    except Exception as problem:
        log.warning("The browser didn't start: %s", problem)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.send_text(json.dumps({"type": "error", "code": "unavailable", "message": "The browser couldn't start."}))
            await socket.close(code=1011)
        return

    async def send_changes() -> None:
        while True:
            message = await queue.get()
            await socket.send_text(json.dumps(message, ensure_ascii=False))

    sender = asyncio.create_task(send_changes())
    try:
        while True:
            raw = await socket.receive_text()
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if isinstance(message, dict):
                await browser.your_input(message)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        await browser.unwatch(queue)
