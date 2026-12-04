"""June's browser (contract 0.5): what it's doing, and the live view you can take over.

``GET /browser`` says who has it. ``/browser/live`` is a WebSocket: frames,
the page and the state go down while you watch; taps, scrolls, typing, keys,
a finger pressed, moved and let go (``pointer``), an address or ``back`` go up
and make the browser yours until ``hand_back``.
"""

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from ..browser import BrowserMissing
from ..deps import OUT, bearer_token, get_state, token_is_known
from ..models import BrowserStatus
from ..state import State
from ..streams import send_text, watch
from .proposals import came_privately

log = logging.getLogger("june.browser")

router = APIRouter(tags=["Browser"])
socket_router = APIRouter()


@router.get("/browser", response_model=BrowserStatus, **OUT)
def browser(state: State = Depends(get_state)) -> BrowserStatus:
    return BrowserStatus(**state.browser.status())


TOKEN_CHECK = 10.0  # seconds between checks that this device is still paired


@socket_router.websocket("/browser/live")
async def live(socket: WebSocket) -> None:
    # The live view shows and types into signed-in pages: never over plain http on the network.
    if not came_privately(socket):
        await socket.close(code=1008, reason="The live browser needs Tailscale or a secure connection")
        return
    token = bearer_token(socket.headers.get("authorization"))
    # A token only. The live view types into signed-in pages, past every approval, and a browser's session cookie
    # alone mustn't do that: a copied cookie may read and chat, never act (contract 0.11, Web client). The web client
    # gets the live view once it can ask for the passkey to open it.
    if not token_is_known(socket, token):
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    browser = socket.app.state.june.browser

    def still_paired() -> bool:
        # "Forget this phone" ends a live view that's already open, too.
        return token_is_known(socket, token)

    try:
        queue = await browser.watch()
    except Exception as problem:
        log.warning("The browser didn't start: %s", problem)
        words = "The browser isn't installed on the home server." if isinstance(problem, BrowserMissing) else "The browser couldn't start."
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await send_text(socket, json.dumps({"type": "error", "code": "unavailable", "message": words}))
            await socket.close(code=1011)
        return

    async def signed_out() -> None:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.close(code=1008, reason="This device was signed out")

    async def send_changes() -> None:
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), TOKEN_CHECK)
            except TimeoutError:
                message = None
            if not still_paired():
                await signed_out()
                return
            if message is not None:
                await send_text(socket, json.dumps(message, ensure_ascii=False))

    sender = asyncio.create_task(send_changes())
    leaving = await watch(socket, signed_out, apps_only=True)  # and a removed device's view ends at once
    try:
        while True:
            raw = await socket.receive_text()
            if not still_paired():
                await signed_out()
                break
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if isinstance(message, dict):
                await browser.your_input(message, queue)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        leaving.cancel()
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        await browser.unwatch(queue)
