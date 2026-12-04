"""What a device holds open, and how it ends when the device is removed.

Every streaming route (an event stream or a socket) is opened through ``guarded`` or ``watch``. Each one is held
under its device here, so removing a device (``Devices.on_removed``, see ``State.device_gone``) ends them all through
one call. As a second line each also checks its token again every ``TOKEN_CHECK`` seconds and before every event it
sends, so a removal that was missed still ends it.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Awaitable, Callable

from starlette.requests import ClientDisconnect, HTTPConnection

from .deps_token import still_here
from .errors import ApiError

TOKEN_CHECK = 10.0  # seconds between checks that a device behind an open stream is still paired


class Hold:
    """One open stream of a device. ``ended`` is set when the device is removed."""

    def __init__(self, holds: Holds, device_id: str | None) -> None:
        self._holds, self.device_id = holds, device_id
        self._loop = asyncio.get_running_loop()
        self.ended = asyncio.Event()

    def end(self) -> None:
        """Safe from any thread: a removal can be noticed in a worker thread."""
        with contextlib.suppress(RuntimeError):  # the loop is already closed: nothing is open
            self._loop.call_soon_threadsafe(self.ended.set)

    def release(self) -> None:
        self._holds._drop(self)


class Holds:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[str, set[Hold]] = {}

    def hold(self, device_id: str | None) -> Hold:
        held = Hold(self, device_id)
        if device_id:
            with self._lock:
                self._open.setdefault(device_id, set()).add(held)
        return held

    def _drop(self, held: Hold) -> None:
        with self._lock:
            found = self._open.get(held.device_id or "")
            if found is not None:
                found.discard(held)
                if not found:
                    del self._open[held.device_id]

    def end_device(self, device_id: str) -> int:
        """End everything this device holds open. How many there were."""
        with self._lock:
            found = list(self._open.get(device_id, ()))
        for held in found:
            held.end()
        return len(found)

    def count(self, device_id: str) -> int:
        with self._lock:
            return len(self._open.get(device_id, ()))


def _device_id(connection: HTTPConnection) -> str | None:
    from .deps import calling_device  # late: deps imports the state

    device = calling_device(connection)  # type: ignore[arg-type]
    return device["id"] if device else None


async def guarded(connection: HTTPConnection, stream: AsyncIterator[str], every: float | None = None) -> AsyncIterator[str]:
    """The pieces of an event stream, for as long as the device that opened it is still paired. Before each piece, and
    every ``every`` seconds (``TOKEN_CHECK``) while there is none, the device is checked; once it is gone the stream ends
    and nothing more is sent."""
    holds: Holds = connection.app.state.streams
    held = holds.hold(_device_id(connection))
    ended = asyncio.ensure_future(held.ended.wait())
    following = asyncio.ensure_future(stream.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({following, ended}, timeout=every or TOKEN_CHECK, return_when=asyncio.FIRST_COMPLETED)
            if ended in done or not still_here(connection):
                return
            if following not in done:
                continue
            try:
                piece = following.result()
            except StopAsyncIteration:
                return
            following = None
            if ended.done() or not still_here(connection):  # removed while it was being made: not sent
                return
            yield piece
            following = asyncio.ensure_future(stream.__anext__())
    finally:
        held.release()
        for job in (following, ended):
            if job is not None:
                job.cancel()
        with contextlib.suppress(Exception):
            await stream.aclose()  # type: ignore[attr-defined]


async def send_text(connection, text: str, *, apps_only: bool = True) -> bool:
    """Send one text message on a socket if the device behind it is still paired, and say whether it was sent. The one way
    a socket sends content: a device removed from another process (the terminal) hears nothing more from the moment the
    server next looks, which is here, before each send. An event stream does the same inside ``guarded``."""
    if not still_here(connection, apps_only=apps_only):
        return False
    await connection.send_text(text)
    return True


async def watch(
    connection: HTTPConnection, end: Callable[[], Awaitable[None]], *, apps_only: bool = False, every: float | None = None,
) -> asyncio.Task:
    """For a socket: a task that calls ``end`` (close the socket) once the device is removed, and returns. Cancel it when
    the socket closes. Checks every ``every`` seconds (``TOKEN_CHECK``) as well as on the removal itself."""
    holds: Holds = connection.app.state.streams
    held = holds.hold(_device_id(connection))

    async def run() -> None:
        try:
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(held.ended.wait(), every or TOKEN_CHECK)
                if held.ended.is_set() or not still_here(connection, apps_only=apps_only):
                    await end()
                    return
        finally:
            held.release()

    return asyncio.create_task(run())


# --- what a device sends: a body read piece by piece ---


class DeviceGone(ApiError):
    """The device sending a body was removed while it sent: reading stops and what was received is dropped."""

    def __init__(self) -> None:
        super().__init__(401, "unauthorized", "Missing or unknown device token")


class ClientGone(Exception):
    """The phone closed the connection in the middle of a body. Nothing to answer; what was received is dropped."""


async def body(request: HTTPConnection) -> AsyncIterator[bytes]:
    """The request's body, a piece at a time, for as long as the device sending it is still paired. Before each piece the
    device is looked at again (the same question as every send above): once it is gone, nothing more is read and the route's
    own clean-up removes the scratch file and any record made for it. A phone that drops the connection raises
    ``ClientGone``, which the app answers quietly."""
    try:
        async for chunk in request.stream():  # type: ignore[attr-defined]
            if not still_here(request):
                raise DeviceGone()
            yield chunk
        if not still_here(request):  # removed as the last piece came in: nothing is kept of it
            raise DeviceGone()
    except ClientDisconnect:
        raise ClientGone() from None
