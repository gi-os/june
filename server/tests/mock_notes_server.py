"""A stand-in meeting notes service, reached through its MCP server.

It has the two read tools June's generic connector calls, and invented
meetings around today. Tests start it on a free port; run it by hand to try
the app against it:

    uv run python tests/mock_notes_server.py --port 8790 --token test-token
"""

from __future__ import annotations

import argparse
import datetime as dt
import socket
import threading
import time

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

ME = "Sam"


def meetings(today: dt.date) -> list[dict]:
    """Invented meetings: two in the past week with the same people, one an hour from now."""

    def at(day: dt.date, hour: int, minute: int = 0) -> str:
        return dt.datetime.combine(day, dt.time(hour, minute)).astimezone().isoformat()

    earlier, last = today - dt.timedelta(days=7), today - dt.timedelta(days=1)
    soon = dt.datetime.now().astimezone().replace(second=0, microsecond=0) + dt.timedelta(hours=1)
    return [
        {
            "id": "m-100",
            "title": "Launch planning",
            "start_time": at(earlier, 10),
            "end_time": at(earlier, 10, 45),
            "attendees": [{"name": ME, "email": "sam@notes"}, {"name": "Robin"}, "Alex"],
            "url": "https://notes.example.com/m/100",
            "summary": "Picked a launch week and split the checklist.",
            "decisions": ["Launch the week of the 14th"],
            "action_items": [
                {"text": "Draft the launch checklist", "assignee": "Robin"},
                {"text": "Book the venue", "assignee": ME, "due_date": (today - dt.timedelta(days=2)).isoformat()},
            ],
            "transcript": "Robin: so about the launch… (the whole transcript, which June must not keep)",
        },
        {
            "id": "m-101",
            "title": "Pricing review",
            "start_time": at(last, 15),
            "end_time": at(last, 15, 30),
            "attendees": [ME, "Robin"],
            "url": "https://notes.example.com/m/101",
            "summary": "Agreed on two plans and who sends the quote.",
            "decisions": ["Two plans, not three", "Annual discount stays at 10%"],
            "action_items": [
                {"text": "Send Robin the quote", "owner": ME, "due": (today + dt.timedelta(days=2)).isoformat(), "for": "Robin"},
                {"text": "Update the pricing page", "owner": "Alex"},
            ],
        },
        {
            "id": "m-102",
            "title": "Launch check-in",
            "start_time": soon.isoformat(),
            "end_time": (soon + dt.timedelta(minutes=25)).isoformat(),
            "attendees": [ME, "Robin", "Alex"],
            "url": "https://notes.example.com/m/102",
        },
    ]


def build(today: dt.date | None = None) -> MCPServer:
    notes = MCPServer("Notes")

    def everything() -> list[dict]:
        return meetings(today or dt.date.today())

    def brief(meeting: dict) -> dict:
        return {key: meeting[key] for key in ("id", "title", "start_time", "end_time", "attendees", "url")}

    @notes.tool()
    def list_meetings(start: str, end: str) -> dict:
        """Meetings that start between two ISO dates (end exclusive)."""
        found = [m for m in everything() if start <= m["start_time"][:10] < end]
        return {"meetings": [brief(m) for m in found]}

    @notes.tool()
    def get_meeting(id: str) -> dict:
        """One meeting with its summary, decisions, action items and transcript."""
        return next((m for m in everything() if m["id"] == id), {})

    return notes


class _Bearer:
    """Only requests with the right bearer token get through."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app, self.token = app, token
        self.seen: list[str] = []  # tool names called, for tests

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if headers.get(b"authorization", b"").decode() != f"Bearer {self.token}":
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def app(token: str, today: dt.date | None = None) -> ASGIApp:
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    inner = build(today).streamable_http_app(json_response=True, stateless_http=True, transport_security=security)
    return _Bearer(inner, token)


class Running:
    """The mock on a free local port, in a thread."""

    def __init__(self, token: str = "test-token", today: dt.date | None = None) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        config = uvicorn.Config(app(token, today), host="127.0.0.1", port=self.port, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> Running:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("the mock notes server did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *_) -> None:
        self.server.should_exit = True
        self.thread.join(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--token", default="test-token")
    args = parser.parse_args()
    uvicorn.run(app(args.token), host="127.0.0.1", port=args.port)
