"""Call (contract 0.4): text over a WebSocket. Speech stays on the phone.

Up: ``say`` (what you said, as the phone's speech recognition finished it),
``interrupt`` (you started talking over June) and ``image``.
Down: ``state``, ``words`` (June's answer in pieces, as written), ``said`` (the
answer complete, or stopped), ``card`` and ``error``.

Each ``say`` starts an answer. An ``interrupt``, or a new ``say``, stops the
one in flight; ``said`` then carries what had been sent. On a real server the
fast local model answers; with sample data a canned reply does, so the app can
be tried without a model.

Each turn writes one line to the log with how long each step took, counted from the ``say``.
"""

import asyncio
import contextlib
import json
import logging
import re

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import clock, sample
from ..brain import ModelError
from ..deps import bearer_token, token_is_known
from ..deps_token import still_here
from ..errors import ApiError
from ..models import Card, dump
from ..streams import send_text, watch
from ..voice import chat_tidy

log = logging.getLogger("june.call")
router = APIRouter()

SAMPLE_ANSWER = "it still needs ethernet. the longer cable lands thursday"
CALL_HISTORY = 10  # chat messages a call starts with
WARM_WAIT = 3.0  # most seconds the first turn waits for the warm-up; after that the model server queues it anyway
MOST_CALL_TURNS = 60  # a long call starts dropping its oldest turns after this many messages


def trim(history: list) -> None:
    """A very long call drops its older half in one go, rarely, instead of sliding every turn."""
    if len(history) >= CALL_HISTORY + MOST_CALL_TURNS:
        del history[: len(history) // 2]


@router.websocket("/call")
async def call(socket: WebSocket) -> None:
    if not token_is_known(socket, bearer_token(socket.headers.get("authorization"))):
        # Refused before the upgrade, so the client sees a failed handshake.
        await socket.close(code=1008, reason="Missing or unknown device token")
        return
    await socket.accept()
    state = socket.app.state.june

    async def signed_out() -> None:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.close(code=1008, reason="This device was signed out")

    leaving = await watch(socket, signed_out, apps_only=True)  # a removed device's call ends
    pause = socket.app.state.settings.sample_delay
    current: dict[str, asyncio.Task | None] = {"answer": None}
    turns = 0
    told_to_update = False
    # The call's own history: the last few chat messages when it began, then each turn as it happens.
    history = list(state.messages[-CALL_HISTORY:]) if state.real else []
    # Nothing else uses the model while the call is open, so what it read for the call stays cached between turns.
    held = state.worker.on_call() if state.real else contextlib.nullcontext()
    held.__enter__()
    # The model at home reads the start of the prompt while you talk, so the first turn finds it cached.
    warming = asyncio.create_task(_warm(state, list(history))) if state.real and state.fast_brain is not None else None

    async def send(message: dict) -> None:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # a removed device hears nothing more (send_text checks)
            await send_text(socket, json.dumps(message, ensure_ascii=False))

    async def answer(turn: str, text: str, heard: float) -> None:
        spoken: list[str] = []
        timing: dict = {"heard": heard}
        await send({"type": "state", "state": "thinking"})
        try:
            if state.real:
                if state.fast_brain is None:
                    await send({"type": "error", "code": "unavailable", "message": "June has no model set up yet."})
                    return
                if warming is not None and not warming.done():
                    await asyncio.wait({warming}, timeout=WARM_WAIT)  # one request after the other: the turn reuses what it read
                pieces = state.call_words(text, history, timing)
            else:
                pieces = _sample_words(pause)
            async for piece in pieces:
                if not spoken:
                    timing["first token"] = _now()
                    await send({"type": "state", "state": "speaking"})
                spoken.append(piece)
                await send({"type": "words", "turn": turn, "text": piece})
                timing.setdefault("first words sent", _now())
            said = state.call_checked(chat_tidy("".join(spoken)), timing)
            await send({"type": "said", "turn": turn, "text": said, "interrupted": False})
            if state.real and (kept := state.keep_call_answer(said, timing)):
                history.append(kept)
        except asyncio.CancelledError:
            timing["stopped"] = True
            said = state.call_checked("".join(spoken).strip(), timing)
            await send({"type": "said", "turn": turn, "text": said, "interrupted": True})
            if state.real and said and (kept := state.keep_call_answer(said + "…", timing)):
                history.append(kept)
            raise
        except ModelError as problem:
            said = state.call_checked("".join(spoken).strip(), timing)
            if said:
                await send({"type": "said", "turn": turn, "text": said, "interrupted": True})
                if state.real:
                    state.keep_call_answer(said + "…", timing)  # what the phone already spoke stays in the history
            await send({"type": "error", "code": "unavailable", "message": state.model_down(state.fast_brain, problem)})
        finally:
            timing["said"] = _now()
            if spoken or "asked" in timing:
                # The turn id comes from the phone: only plain characters go in the log, so it can't add lines.
                log.info("call %s: %s", re.sub(r"[^\w.-]", "?", turn[:40]), _timing_line(timing, len("".join(spoken).split())))
            await send({"type": "state", "state": "listening"})

    async def stop() -> None:
        running = current["answer"]
        current["answer"] = None
        if running is not None and not running.done():
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running

    try:
        await send({"type": "state", "state": "listening"})
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if not still_here(socket, apps_only=True):
                # Checked on what comes in, as send_text checks what goes out: a removed device's frame is not acted on
                # (no message kept, no model request), whatever its timing against the close from watch().
                await signed_out()
                return
            if message.get("text") is None:
                # No audio in 0.4: speech stays on the phone. An older app still sends it; say so once.
                if message.get("bytes") is not None and not told_to_update:
                    told_to_update = True
                    await send({"type": "error", "code": "invalid_request", "message": "Update June to talk on calls."})
                continue
            try:
                control = json.loads(message["text"])
            except ValueError:
                continue
            if not isinstance(control, dict):
                continue
            kind = control.get("type")
            if kind == "say":
                text = str(control.get("text") or "").strip()
                if not text:
                    continue
                turns += 1
                heard = _now()
                await stop()  # a new say stops the answer in flight
                if state.real:
                    # Kept at once, whatever happens to the answer; the model gets it as the question.
                    state.add_your_message(text, style=False)  # speech turned into text is not how they write
                    history.append(state.messages[-1])
                    trim(history)
                current["answer"] = asyncio.create_task(answer(str(control.get("id") or f"t{turns}"), text, heard))
            elif kind == "interrupt":
                await stop()
            elif kind == "image":
                await _image(send, socket, str(control.get("id")), state.real)
    except WebSocketDisconnect:
        return
    finally:
        leaving.cancel()
        await stop()
        if warming is not None:
            warming.cancel()
        held.__exit__(None, None, None)


async def _warm(state, history: list) -> None:
    began = _now()
    try:
        await state.warm_call(history)
    except ModelError as problem:
        log.info("call warm-up failed: %s", problem)  # the first turn says so if the model is really down
    except Exception:
        log.exception("call warm-up failed")
    else:
        log.info("call warmed up in %.0f ms", (_now() - began) * 1000)


def _now() -> float:
    return asyncio.get_running_loop().time()


def _timing_line(timing: dict, words: int) -> str:
    """One turn's steps, counted from the ``say``: "asked +3 ms, first token +210 ms, first words sent +211 ms, said +1.84 s, 31 words, prompt 1,402 chars"."""
    heard = timing["heard"]
    steps = [
        f"{name} +{(timing[name] - heard) * 1000:.0f} ms"
        for name in ("asked", "first token", "first words sent")
        if name in timing
    ]
    steps.append(f"{'stopped' if timing.get('stopped') else 'said'} +{timing['said'] - heard:.2f} s")
    steps.append(f"{words} words")
    if "chars" in timing:
        steps.append(f"prompt {timing['chars']:,} chars")
    return ", ".join(steps)


async def _sample_words(pause: float):
    for piece in re.findall(r"\S+\s*", SAMPLE_ANSWER):
        await asyncio.sleep(pause / 5)
        yield piece


async def _image(send, socket: WebSocket, image_id: str, real: bool) -> None:
    try:
        image = socket.app.state.uploads.get(image_id)
    except ApiError:
        return  # an id the server doesn't know: nothing to say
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
    # The models at home don't look at photos yet; it's kept and shown back.
    text = "got it, it's on a card. i can't look at photos on a call yet" if real else "got it. i can see the photo"
    await send({"type": "state", "state": "thinking"})
    await send({"type": "state", "state": "speaking"})
    await send({"type": "said", "turn": f"img_{image.id}", "text": text, "interrupted": False})
    await send({"type": "card", "card": dump(card)})
    await send({"type": "state", "state": "listening"})
