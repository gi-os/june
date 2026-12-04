"""Messages: reading chat.db (read-only), Full Disk Access, learning, Today, forgetting, and what never goes to a cloud model."""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import os
import sqlite3
from pathlib import Path

import pytest

import june_server.inbox as inbox_module
from inbox_rig import rig, when  # noqa: F401 (the fixture)
from june_server import clock
from june_server.inbox import chatdb, hidden
from june_server.inbox.names import normalize
from june_server.privacy import DEFAULT_NEVER_SEND
from helpers import set_privacy

SCHEMA = """
CREATE TABLE message (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT, text TEXT, attributedBody BLOB, handle_id INTEGER DEFAULT 0,
  date INTEGER, is_from_me INTEGER DEFAULT 0, associated_message_type INTEGER DEFAULT 0, item_type INTEGER DEFAULT 0);
CREATE TABLE handle (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, service TEXT);
CREATE TABLE chat (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT, style INTEGER, chat_identifier TEXT, display_name TEXT);
CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
"""

ROBIN = "+1 555 0100"  # invented numbers: a name for the first, none for the others
STRANGER = "+1 555 0199"
SAM = "+1 555 0101"


def archived(text: str) -> bytes:
    """What Messages keeps in attributedBody for newer messages: an archived NSAttributedString around the text."""
    raw = text.encode()
    size = len(raw)
    length = bytes([size]) if size < 0x80 else b"\x81" + size.to_bytes(2, "little")
    return (
        b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84"
        b"\x08NSString\x01\x94\x84\x01+" + length + raw + b"\x86\x84\x02iI\x01" + bytes([min(size, 255)])
        + b"\x92\x84\x84\x84\x0cNSDictionary\x00\x94\x84\x01i\x01\x92\x84\x96\x96\x1d__kIMMessagePartAttributeName\x86\x86\x86"
    )  # fmt: skip


class ChatDb:
    """A small chat.db with the real schema's tables, in WAL mode like Messages keeps it."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self._handles: dict[str, int] = {}
        self._chats: dict[str, int] = {}
        self._guids = itertools.count(1)

    def handle(self, number: str) -> int:
        if number not in self._handles:
            self._handles[number] = self.db.execute("INSERT INTO handle (id, service) VALUES (?, 'iMessage')", (number,)).lastrowid
        return self._handles[number]

    def chat(self, guid: str, members: list[str], name: str = "") -> int:
        if guid not in self._chats:
            self._chats[guid] = self.db.execute(
                "INSERT INTO chat (guid, style, chat_identifier, display_name) VALUES (?, ?, ?, ?)", (guid, 43 if len(members) > 1 else 45, guid, name)
            ).lastrowid
            for member in members:
                self.db.execute("INSERT INTO chat_handle_join VALUES (?, ?)", (self._chats[guid], self.handle(member)))
        return self._chats[guid]

    def say(self, guid, members, text, moment, mine=False, sender=None, body=None, reaction=0, item=0, name=""):
        chat = self.chat(guid, members, name)
        who = 0 if mine else self.handle(sender or members[0])
        date = int((moment - chatdb.APPLE_EPOCH).total_seconds() * 1e9)
        row = self.db.execute(
            "INSERT INTO message (guid, text, attributedBody, handle_id, date, is_from_me, associated_message_type, item_type) VALUES (?,?,?,?,?,?,?,?)",
            (f"guid-{next(self._guids)}", text, body, who, date, int(mine), reaction, item),
        ).lastrowid
        self.db.execute("INSERT INTO chat_message_join VALUES (?, ?)", (chat, row))
        self.db.commit()
        return row

    def delete(self, row: int) -> None:
        self.db.execute("DELETE FROM message WHERE ROWID = ?", (row,))
        self.db.execute("DELETE FROM chat_message_join WHERE message_id = ?", (row,))
        self.db.commit()


@pytest.fixture
def chat(rig):
    db = ChatDb(rig.inbox.cfg.chat_db_path)
    yield db
    db.db.close()


def know_robin(rig):
    """Robin's number is on June's page for Robin, so the handle has a name."""
    rig.state.mine.store.create("person", "Robin Vale", summary="In your contacts.", aliases=[ROBIN])


# --- reading chat.db ----------------------------------------------------------------------------


def test_text_is_read_from_attributed_body_too():
    assert chatdb.decode_body(archived("See you at 7")) == "See you at 7"
    long = "x" * 200 + " café"
    assert chatdb.decode_body(archived(long)) == long  # a longer text has a longer length
    assert chatdb.decode_body(b"") == "" and chatdb.decode_body(None) == "" and chatdb.decode_body(b"no string here") == ""


def test_messages_are_read_without_reactions_or_empty_rows(rig, chat):
    now = clock.now().astimezone(dt.timezone.utc)
    chat.say("c1", [ROBIN], "Dinner Saturday?", now - dt.timedelta(days=2))
    chat.say("c1", [ROBIN], None, now - dt.timedelta(days=2), body=archived("From the blob"))
    chat.say("c1", [ROBIN], "Loved “Dinner Saturday?”", now - dt.timedelta(days=2), reaction=2000)  # a tapback
    chat.say("c1", [ROBIN], "joined", now - dt.timedelta(days=2), item=1)  # a group event
    chat.say("c1", [ROBIN], "￼", now - dt.timedelta(days=2))  # only an attachment
    chat.say("c1", [ROBIN], "Yes!", now - dt.timedelta(days=1), mine=True)
    found = chatdb.read(chat.path, now - dt.timedelta(days=10))
    assert [(t.text, t.me) for t in found] == [("Dinner Saturday?", False), ("From the blob", False), ("Yes!", True)]
    assert found[0].others == [ROBIN] and not found[0].group


def test_reading_leaves_the_database_exactly_as_it_was(rig, chat):
    chat.say("c1", [ROBIN], "Hello", clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=1))
    before = (hashlib.sha256(chat.path.read_bytes()).hexdigest(), chat.path.stat().st_mtime_ns)
    chatdb.read(chat.path, clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=5))
    chatdb.ids_between(chat.path, clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=5), None)
    assert (hashlib.sha256(chat.path.read_bytes()).hexdigest(), chat.path.stat().st_mtime_ns) == before


def test_a_database_messages_has_open_is_read_from_a_copy(rig, chat, monkeypatch):
    chat.say("c1", [ROBIN], "Hello from the copy", clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=1))
    real = sqlite3.connect
    opened = []

    def refuse_first(target, *args, **kwargs):
        opened.append(str(target))
        if len(opened) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(chatdb.sqlite3, "connect", refuse_first)
    found = chatdb.read(chat.path, clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=5))
    assert [t.text for t in found] == ["Hello from the copy"]
    assert "june-chat-" in opened[1] and opened[1] != opened[0]  # the second try read a copy in a scratch folder


# --- Full Disk Access ---------------------------------------------------------------------------


def test_without_full_disk_access_the_source_is_an_error_that_says_what_to_do(rig, monkeypatch):
    monkeypatch.setattr(chatdb, "probe", lambda path: "no_access")
    monkeypatch.setattr(inbox_module, "program_for_access", lambda: "/opt/tools/bin/uv")
    assert rig.client.post("/v1/sources/messages/connect", json={}).json() == {"next": "on_mac"}
    messages = rig.sources()["messages"]
    assert messages["status"] == "error"
    assert messages["detail"] == "Needs Full Disk Access. In System Settings, Privacy & Security, add uv, then restart June."
    assert len(messages["detail"]) < 120
    rig.cycle()  # the reading hits the same wall and says the same
    assert rig.sources()["messages"]["status"] == "error"
    assert rig.client.get("/v1/today").json()["cards"] == []


def test_a_real_permission_error_is_told_apart_from_no_messages(rig, tmp_path):
    folder = tmp_path / "Messages"
    folder.mkdir(exist_ok=True)
    assert chatdb.probe(folder / "chat.db") == "missing"
    path = folder / "chat.db"
    path.write_bytes(b"x")
    os.chmod(path, 0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("running as a user that can read anything")
        assert chatdb.probe(path) == "no_access"
        with pytest.raises(chatdb.ChatDbError) as problem:
            chatdb.read(path, clock.now() - dt.timedelta(days=1))
        assert problem.value.kind == "no_access"
    finally:
        os.chmod(path, 0o600)
    rig.client.post("/v1/sources/messages/connect", json={})
    rig.cycle()
    messages = rig.sources()["messages"]  # a file that is not a database is an error too, but not a missing permission
    assert (messages["status"], messages["detail"]) == ("error", "Can't read the Messages database.")


def test_a_mac_with_no_messages_says_so(rig):
    rig.client.post("/v1/sources/messages/connect", json={})
    messages = rig.sources()["messages"]
    assert (messages["status"], messages["detail"]) == ("error", "Messages isn't set up on this Mac.")


def test_the_program_that_needs_access_is_the_top_of_the_chain_under_launchd():
    def chain(*programs):
        """A process tree, innermost first: pid 10 is the server, its parent is pid 11, and so on up to launchd."""
        table = {10 + n: (11 + n if n + 1 < len(programs) else 1, path) for n, path in enumerate(programs)}
        return lambda pid: table.get(pid)

    python = "/data/uv/python/cpython-3.12/bin/python3.12"
    # launchd runs the june-server script: the interpreter is the program that starts.
    assert chatdb.responsible_program(10, chain(python)) == str(Path(python).resolve())
    # launchd runs `uv run june-server`: uv starts, and python is its child.
    assert chatdb.responsible_program(10, chain(python, "/opt/tools/bin/uv")) == str(Path("/opt/tools/bin/uv").resolve())
    # started by hand in a Terminal window: the Terminal app holds the permission.
    terminal = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
    assert chatdb.responsible_program(10, chain(python, "zsh", "login", terminal)) == "/System/Applications/Utilities/Terminal.app"


# --- learning, Today, forgetting ----------------------------------------------------------------


def fill(rig, chat):
    now = clock.now().astimezone(dt.timezone.utc)
    know_robin(rig)
    chat.say("c1", [ROBIN], "Are you around for dinner Saturday?", now - dt.timedelta(days=2))
    chat.say("c2", [SAM], "Thanks for the slides!", now - dt.timedelta(days=3))
    chat.say("c2", [SAM], "I'll send the budget by Friday.", now - dt.timedelta(days=3), mine=True)
    chat.say("c3", [STRANGER], "Your code is 123456. Do not share it.", now - dt.timedelta(days=2))
    chat.say("c3", [STRANGER], "ok", now - dt.timedelta(days=2), mine=True)
    chat.say("g1", [ROBIN, SAM], "Who is bringing the wine?", now - dt.timedelta(days=2), sender=SAM, name="Dinner crew")
    rig.state.mine.store.create("person", "Sam Okafor", summary="In your contacts.", aliases=[SAM])
    rig.brain.when("dinner Saturday", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale invited you to dinner on Saturday."}], waiting_on_owner=True)
    rig.brain.when("the budget", promises=[{"what": "send Sam the budget", "to": "Sam Okafor", "by": (clock.today() + dt.timedelta(days=1)).isoformat()}])
    rig.brain.when("wine", facts=[{"about": "Dinner crew", "kind": "project", "fact": "The dinner crew is sorting out the wine."}], waiting_on_owner=True)
    rig.client.post("/v1/sources/messages/connect", json={})


def test_texts_become_facts_with_their_own_source_kind(rig, chat):
    fill(rig, chat)
    rig.cycle()
    assert rig.sources()["messages"]["status"] == "on"
    robin = rig.state.mine.store.find("Robin Vale")
    assert [f.text for f in robin.facts] == ["Robin Vale invited you to dinner on Saturday."]
    assert (robin.facts[0].source.kind, robin.facts[0].source.title) == ("message", "Messages with Robin Vale")
    assert any(text.startswith("You said you'd send Sam the budget") for text in rig.facts("Sam Okafor"))
    assert rig.facts("Dinner crew") == ["The dinner crew is sorting out the wine."]
    # A number June can't name is neither a page nor read.
    assert rig.state.mine.store.find(STRANGER) is None
    assert not any("123456" in text for text in rig.brain.seen)
    assert all("\nText chat: " in text for text in rig.brain.seen)
    assert rig.sources()["messages"]["items"] == 3  # Robin, Sam and the group; not the stranger


def test_today_has_one_card_for_conversations_waiting_on_you(rig, chat):
    fill(rig, chat)
    rig.cycle()
    replies = [card for card in rig.cards() if card["tag"] == "Reply"]
    assert len(replies) == 1  # a group chat is not waiting on you; Sam's thread ends with your own message
    assert replies[0]["title"] == "Robin Vale is waiting on a reply"
    assert replies[0]["body"] == "By text, 2 days ago"
    assert replies[0]["sources"][0]["kind"] == "message"


def test_new_texts_are_picked_up_and_deleted_ones_forgotten(rig, chat):
    fill(rig, chat)
    rig.cycle()
    assert rig.facts("Robin Vale")
    row = chat.db.execute("SELECT ROWID FROM message WHERE text LIKE 'Are you around%'").fetchone()[0]
    chat.delete(row)
    rig.cycle()
    assert rig.facts("Robin Vale") == []
    assert not any(card["tag"] == "Reply" for card in rig.cards())
    chat.say("c4", [ROBIN], "Parking is free on Sunday", clock.now().astimezone(dt.timezone.utc) - dt.timedelta(hours=3))
    rig.brain.when("Parking", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale says parking is free on Sunday."}])
    rig.cycle()
    assert rig.facts("Robin Vale") == ["Robin Vale says parking is free on Sunday."]


def test_forgetting_messages_takes_out_what_they_taught(rig, chat):
    fill(rig, chat)
    rig.cycle()
    assert rig.client.delete("/v1/sources/messages", params={"forget": "true"}).status_code == 204
    for title in ("Robin Vale", "Sam Okafor", "Dinner crew"):
        page = rig.state.mine.store.find(title)
        assert page is not None and page.facts == [] and page.history == [], title
    assert rig.cards() == []
    assert rig.inbox.store.threads("messages") == []
    assert rig.sources()["messages"]["status"] == "off"
    assert chat.db.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 6  # and Messages itself is untouched


def test_messages_the_source_has_older_than_90_days_are_read_in_the_background(rig, chat):
    know_robin(rig)
    now = clock.now().astimezone(dt.timezone.utc)
    chat.say("c1", [ROBIN], "Recent hello", now - dt.timedelta(days=5))
    chat.say("c1", [ROBIN], "Old hello", now - dt.timedelta(days=150))
    rig.client.post("/v1/sources/messages/connect", json={})
    rig.cycle(until_idle=False)
    assert rig.sources()["messages"]["status"] == "on"
    first = rig.inbox.store.lines("messages:c1", 10)
    assert [line["body"] for line in first] and "Old hello" not in [line["body"] for line in first] + [""]
    rig.cycle()
    assert rig.inbox.store.threads("messages")[0].count == 2


# --- what never goes to a cloud model ----------------------------------------------------------


def test_messages_are_in_never_send_by_default_and_their_facts_say_so(rig, chat):
    assert "messages" in DEFAULT_NEVER_SEND
    assert hidden.hidden_kinds(DEFAULT_NEVER_SEND) == {"message", "mail", "meeting"}  # mail joined the default in 0.11, meetings later
    assert hidden.hidden_kinds(["messages", "health", "money", "location"]) == {"message"}  # what an older setup kept
    assert hidden.hidden_kinds(["messages", "mail"]) == {"message", "mail"}
    fill(rig, chat)
    rig.cycle()
    page = rig.state.mine.store.find("Robin Vale")
    assert hidden.shown(page, {"message"}).facts == []
    assert hidden.shown(page, set()) is page
    # The page itself is not changed: only the copy a cloud path is given.
    assert [f.source.kind for f in rig.state.mine.store.find("Robin Vale").facts] == ["message"]


def test_claude_reading_through_mcp_does_not_see_facts_from_messages(rig, chat):
    from test_mcp import pair, said

    fill(rig, chat)
    rig.cycle()
    rig.state.mine.store.add_fact(rig.state.mine.store.find("Robin Vale").id, "Robin Vale likes tea.", by="you")
    token = pair(rig.client)
    page = said(rig.client, token, "read_page", name="Robin Vale")
    assert "likes tea" in page and "invited you to dinner" not in page
    found = said(rig.client, token, "search_memory", query="dinner Saturday")
    assert "invited you to dinner" not in found
    # Mail is the same once the owner adds it to never_send.
    set_privacy(rig.client, {"never_send": ["messages", "health", "money", "location", "mail", "meetings"]})
    assert hidden.hidden_kinds(rig.state.privacy.settings.never_send) == {"message", "mail", "meeting"}
