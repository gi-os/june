"""June's browser (contract 0.5): what it's doing, and the live view you can take over.

``GET /browser`` says who has it. ``/browser/live`` is a WebSocket: frames,
the page and the state go down while you watch; taps, scrolls, typing, keys,
an address or ``back`` go up and make the browser yours until ``hand_back``.
"""

import asyncio
import contextlib
import json
import logging

from anyio import CancelScope
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from ..deps import OUT, bearer_token, get_state, token_is_known
from ..models import BrowserStatus
from ..state import State

log = logging.getLogger("june.browser")

router = APIRouter(tags=["Browser"])
socket_router = APIRouter()
REVOKE_CHECK_SECONDS = 1.0


@router.get("/browser", response_model=BrowserStatus, **OUT)
def browser(state: State = Depends(get_state)) -> BrowserStatus:
    return BrowserStatus(**state.browser.status())


@socket_router.websocket("/browser/live")
async def live(socket: WebSocket) -> None:
    token = bearer_token(socket.headers.get("authorization"))

    def allowed() -> bool:
        return token_is_known(socket, token)

    if not allowed():
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    browser = socket.app.state.june.browser
    try:
        queue = await browser.watch()
    except Exception:
        log.warning("The browser didn't start")
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.send_text(json.dumps({"type": "error", "code": "unavailable", "message": "The browser couldn't start."}))
            await socket.close(code=1011)
        return

    async def send_changes() -> None:
        while True:
            message = await queue.get()
            if not allowed():
                return
            await socket.send_text(json.dumps(message, ensure_ascii=False))

    async def receive_input() -> None:
        while True:
            event = await socket.receive()
            if event["type"] == "websocket.disconnect" or not allowed():
                return
            raw = event.get("text")
            if raw is None:
                continue
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if isinstance(message, dict):
                await browser.your_input(message, allowed)

    async def wait_for_revocation() -> None:
        while allowed():
            await asyncio.sleep(REVOKE_CHECK_SECONDS)

    workers = [asyncio.create_task(work()) for work in (send_changes, receive_input, wait_for_revocation)]
    try:
        await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for worker in workers:
            worker.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(*workers, return_exceptions=True)
            if not allowed():
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await socket.close(code=1008, reason="Unknown device token")
            await browser.unwatch(queue)
