"""Server-Sent Events: each event has an ``event:`` name and one JSON ``data:`` line."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi.responses import StreamingResponse

KEEP_ALIVE = ": keep-alive\n\n"


def event(name: str, data: Any) -> str:
    # ASCII only: anything else is written as a \uXXXX escape. Some clients
    # split lines at U+2028, U+2029 or U+0085, which are legal inside a JSON
    # string and would cut an event in two.
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return f"event: {name}\ndata: {payload}\n\n"


def response(stream: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Ask reverse proxies not to hold the stream back.
            "X-Accel-Buffering": "no",
        },
    )
