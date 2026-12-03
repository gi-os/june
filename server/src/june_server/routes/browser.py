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
from ..web import access as web
from ..models import BrowserStatus
from ..state import State
from .proposals import came_privately

log = logging.getLogger("june.browser")

router = APIRouter(tags=["Browser"])
socket_router = APIRouter()


@router.get("/browser", response_model=BrowserStatus, **OUT)
def browser(state: State = Depends(get_state)) -> BrowserStatus:
    return BrowserStatus(**state.browser.status())


def _browser_may_watch(socket: WebSocket) -> bool:
    """A signed-in browser paired as ``app``: a ``read`` one only looks, and this view types into pages."""
    device = web.web_device(socket)
    return device is not None and device.get("scope") == "app"


TOKEN_CHECK = 10.0  # seconds between checks that this device is still paired


@socket_router.websocket("/browser/live")
async def live(socket: WebSocket) -> None:
    # The live view shows and types into signed-in pages: never over plain http on the network.
    if not came_privately(socket):
        await socket.close(code=1008, reason="The live browser needs Tailscale or a secure connection")
        return
    token = bearer_token(socket.headers.get("authorization"))
    if token:
        known = token_is_known(socket, token)
    else:
        # A browser (contract 0.11): its session cookie, from the web client's own page and nowhere else.
        known = web.from_the_client_socket(socket) and _browser_may_watch(socket)
    if not known:
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    browser = socket.app.state.june.browser

    def still_paired() -> bool:
        # "Forget this phone" ends a live view that's already open, too.
        if token:
            return token_is_known(socket, token)
        socket.state.web_device = False  # look again: the cookie's device may have been unpaired since
        return _browser_may_watch(socket)

    try:
        queue = await browser.watch()
    except Exception as problem:
        log.warning("The browser didn't start: %s", problem)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.send_text(json.dumps({"type": "error", "code": "unavailable", "message": "The browser couldn't start."}))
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
                await socket.send_text(json.dumps(message, ensure_ascii=False))

    sender = asyncio.create_task(send_changes())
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
                await browser.your_input(message)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        await browser.unwatch(queue)
