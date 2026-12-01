"""Call (phase 3, shape may change): a scripted voice turn over a WebSocket.

Up: binary frames of 16 kHz mono PCM16, ``{"type":"mute","on":true}``, and
``{"type":"image","id":"img_…"}`` for a photo taken during the call.
Down: binary audio, plus ``state``, ``caption`` and ``card`` JSON messages.

The skeleton does not listen to the audio. It counts it, and after every few
seconds of sound it plays one invented turn, so the app can show each state.
"""

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..errors import ApiError

from .. import clock, sample
from ..deps import bearer_token, token_is_known
from ..models import Card, ImageRef, dump

router = APIRouter()

BYTES_PER_SECOND = 16_000 * 2  # 16 kHz, 16-bit, mono
TURN_AFTER_BYTES = 3 * BYTES_PER_SECOND
SILENCE = bytes(BYTES_PER_SECOND // 5)  # 0.2 s of quiet PCM16


async def _turn(socket: WebSocket, pause: float) -> None:
    async def say(message: dict) -> None:
        await socket.send_text(json.dumps(message, ensure_ascii=False))
        await asyncio.sleep(pause)

    await say({"type": "caption", "who": "you", "text": "What's on the", "final": False})
    await say({"type": "caption", "who": "you", "text": "What's on the Mac mini page?", "final": True})
    await say({"type": "state", "state": "thinking"})
    await say({"type": "state", "state": "speaking"})
    await say({"type": "caption", "who": "june", "text": "It still needs", "final": False})
    await socket.send_bytes(SILENCE)
    await say(
        {
            "type": "caption",
            "who": "june",
            "text": "It still needs Ethernet. The longer cable arrives Thursday.",
            "final": True,
        }
    )
    await say({"type": "card", "card": dump(sample.cards()[2])})
    await say({"type": "state", "state": "listening"})


async def _image_turn(socket: WebSocket, pause: float, image: ImageRef) -> None:
    """June talks about a photo and shows it back on a card."""

    async def say(message: dict) -> None:
        await socket.send_text(json.dumps(message, ensure_ascii=False))
        await asyncio.sleep(pause)

    card = Card(
        id=f"card_call_{image.id}",
        kind="other",
        tag="From this call",
        pebble="mist",
        title="The photo you just showed me",
        actions=[],
        image=image,
        sources=[],
        created_at=clock.now(),
    )
    await say({"type": "state", "state": "thinking"})
    await say({"type": "state", "state": "speaking"})
    await socket.send_bytes(SILENCE)
    await say({"type": "caption", "who": "june", "text": "Got it. I can see the photo.", "final": True})
    await say({"type": "card", "card": dump(card)})
    await say({"type": "state", "state": "listening"})


@router.websocket("/call")
async def call(socket: WebSocket) -> None:
    if not token_is_known(socket, bearer_token(socket.headers.get("authorization"))):
        # Refused before the upgrade, so the client sees a failed handshake.
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    pause = socket.app.state.settings.sample_delay
    muted = False
    heard = 0
    try:
        await socket.send_text(json.dumps({"type": "state", "state": "listening"}))
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                if not muted:
                    heard += len(message["bytes"])
            elif message.get("text") is not None:
                try:
                    control = json.loads(message["text"])
                except ValueError:
                    continue
                if isinstance(control, dict) and control.get("type") == "mute":
                    muted = bool(control.get("on"))
                elif isinstance(control, dict) and control.get("type") == "image":
                    try:
                        image = socket.app.state.uploads.get(str(control.get("id")))
                    except ApiError:
                        continue  # an id the server does not know: nothing to say
                    await _image_turn(socket, pause, image)
            if heard >= TURN_AFTER_BYTES:
                heard = 0
                await _turn(socket, pause)
    except WebSocketDisconnect:
        return
