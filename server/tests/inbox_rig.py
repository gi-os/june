"""What the mail and Messages tests share: a real home server with no model on the GPU box, a scripted model, an invented mailbox."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import imaplib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from fake_imap import Mailbox, serve
from june_server import clock
from june_server.app import create_app
from june_server.inbox import Inbox
from june_server.inbox.store import InboxStore

PASSWORD = "app-" + "word-" + "for-tests-1"  # invented
NOTHING = {"facts": [], "waiting_on_owner": False, "events": [], "deliveries": [], "promises": []}


class FakeBrain:
    """The local model, scripted: the first rule whose words are in the thread decides the answer."""

    model = "fake-local"

    def __init__(self) -> None:
        self.rules: list[tuple[str, dict]] = []
        self.seen: list[str] = []
        self.system: list[str] = []
        self.tools: list = []
        self.down = False
        self.garbage = False  # answers with something that is not JSON
        self.carry = False  # answers with what the prompt says was already noted: "keep what is still true"
        self.on_call = None  # something to do while the model is "thinking"

    def when(self, words: str, **answer) -> None:
        self.rules.append((words, {**NOTHING, **answer}))

    async def call(self, messages, tools=None, *, choice="auto", max_tokens=1500):
        from june_server.brain import ModelError

        if self.down:
            raise ModelError("could not reach the model server")
        text = messages[-1]["content"]
        self.seen.append(text)
        self.system.append(messages[0]["content"])
        self.tools.append(tools)
        if self.on_call:
            self.on_call()
        if self.garbage:
            return {"content": "I could not make sense of that, sorry"}
        if self.carry and "Already noted" in text:
            noted = next(line for line in text.splitlines() if line.startswith("{"))
            return {"content": json.dumps({**NOTHING, **json.loads(noted)})}
        for words, answer in self.rules:
            if words in text:
                return {"content": json.dumps(answer)}
        return {"content": json.dumps(NOTHING)}


@dataclasses.dataclass
class Rig:
    client: TestClient
    state: object
    inbox: Inbox
    brain: FakeBrain
    tmp: Path
    stops: list

    def cycle(self, until_idle: bool = True, refresh: bool = True) -> int:
        """Run rounds of the reading, as the background loop would. ``refresh`` makes it look for new mail and messages now."""
        rounds = 0
        while True:
            if refresh and rounds == 0:
                self.inbox._next_poll.clear()
            self.inbox._learning = asyncio.Lock()
            busy = asyncio.run(self.inbox.cycle())
            rounds += 1
            if not (busy and until_idle) or rounds > 100:
                return rounds

    def mailbox(self, user: str = "owner-login") -> Mailbox:
        box = Mailbox(user, PASSWORD)
        port, stop = serve(box)
        self.stops.append(stop)
        # The reader asks for IMAP over TLS; in a test it talks to the invented server in the clear, on this machine.
        self.inbox.connect_mail = lambda host, _port: imaplib.IMAP4("127.0.0.1", port)
        return box

    def sources(self) -> dict:
        return {s["id"]: s for s in self.client.get("/v1/setup").json()["sources"]}

    def facts(self, title: str) -> list[str]:
        page = self.state.mine.store.find(title)
        return [] if page is None else [fact.text for fact in page.facts]

    def cards(self) -> list[dict]:
        return self.client.get("/v1/today").json()["cards"]


def use_model(state, model) -> None:
    """Put a model where June keeps the one at home. (A server that can run on Claude keeps it in ``_local``.)"""
    if isinstance(getattr(type(state), "brain", None), property):
        state._local = model
    else:
        state.brain = model


@pytest.fixture
def rig(settings, tmp_path, monkeypatch):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    monkeypatch.setattr(Inbox, "start", lambda self: None)  # the tests run the rounds themselves
    # The invented senders are people the owner knows; test_mail_review_hold.py puts the real check back.
    monkeypatch.setattr(InboxStore, "first_time", lambda self, key: False)
    with TestClient(create_app(dataclasses.replace(settings, source=config)), client=("127.0.0.1", 50000)) as client:
        paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
        client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
        state = client.app.state.june
        use_model(state, FakeBrain())
        inbox = state.inbox
        inbox.cfg = dataclasses.replace(
            inbox.cfg,
            chat_db=tmp_path / "Messages" / "chat.db",
            address_book=tmp_path / "AddressBook",
            history_years=1,
        )
        rig = Rig(client, state, inbox, inbox.model(), tmp_path, [])
        yield rig
        for stop in rig.stops:
            stop()


def when(days: float = 0, hours: float = 0) -> dt.datetime:
    """A time that long ago, in UTC."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days, hours=hours)).replace(microsecond=0)
