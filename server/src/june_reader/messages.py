"""The Messages reader: the one program with Full Disk Access, handing Core redacted texts only.

It runs under an account of its own (``server/docs/zones.md``), reads the Messages database the way
``chatdb`` does, takes codes, sign-in links, card numbers, keys and passwords out of every text with
June's redactor, and answers on a Unix socket that only Core's account can reach:

- ``GET /status``: whether the database can be read, and which program needs Full Disk Access;
- ``POST /read``: the texts in a time window (``since``, ``before``), from one chat if ``chat`` is given;
- ``POST /ids``: the ids of the texts in a window, to tell which were deleted;
- ``GET /oldest``: the time of the oldest text.

Nothing else: no query, no file, no attachment. Run it with
``june-reader --socket PATH --core-user NAME [--chat-db PATH]``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import pwd
import sys
from pathlib import Path

from june_keys import wire
from june_server.redact_text import redact_all

from . import chatdb

log = logging.getLogger("june.reader")

DEFAULT_DB = Path("~/Library/Messages/chat.db")


def clean(text: str) -> str:
    """A text as it may leave the reader."""
    return redact_all(text or "")


def _when(value) -> dt.datetime | None:
    if value in (None, ""):
        return None
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except ValueError:
        raise ValueError("not a time") from None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def text_item(text: chatdb.Text) -> dict:
    return {
        "guid": text.guid,
        "chat": text.chat,
        "chat_name": clean(text.chat_name),
        "group": text.group,
        "handle": text.handle,
        "me": text.me,
        "at": text.at.isoformat(),
        "text": clean(text.text),
        "others": list(text.others),
    }


class ReaderHandler(wire.Handler):
    db: Path  # set on the class made for a server

    def _problem(self, problem: chatdb.ChatDbError) -> None:
        self.send_json(503, {"error": str(problem), "kind": problem.kind, "program": chatdb.responsible_program()})

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/status":
            self.send_json(200, {"messages": chatdb.probe(self.db), "program": chatdb.responsible_program(), "uid": os.getuid()})
        elif self.path == "/oldest":
            try:
                found = chatdb.oldest(self.db)
            except chatdb.ChatDbError as problem:
                self._problem(problem)
                return
            self.send_json(200, {"at": found.isoformat() if found else None})
        else:
            self.send_json(404, {"error": "No such request."})

    def do_POST(self) -> None:  # noqa: N802
        body = self.read_json()
        if body is None or self.path not in ("/read", "/ids"):
            self.send_json(400 if body is None else 404, {"error": "No such request."})
            return
        try:
            since, before = _when(body.get("since")), _when(body.get("before"))
        except ValueError:
            self.send_json(400, {"error": "since and before are times."})
            return
        if since is None:
            self.send_json(400, {"error": "since is needed."})
            return
        chat = body.get("chat")
        try:
            if self.path == "/read":
                found = chatdb.read(self.db, since, before, str(chat) if chat else None)
                self.send_json(200, {"texts": [text_item(text) for text in found]})
            else:
                self.send_json(200, {"ids": sorted(chatdb.ids_between(self.db, since, before))})
        except chatdb.ChatDbError as problem:
            self._problem(problem)


def serve(socket_path: Path, db: Path, allowed: set[int]) -> wire.Server:
    handler = type("Handler", (ReaderHandler,), {"db": db})

    class ReaderServer(wire.Server):
        def refused(self, uid: int | None) -> None:
            log.warning("refused a connection from user id %s", uid)

    return ReaderServer(socket_path, handler, allowed)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="june-reader", description="Read Messages for June and hand over redacted texts only.")
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--core-user", action="append", default=[], help="the account June's server runs as (the only one let in)")
    parser.add_argument("--core-uid", action="append", type=int, default=[])
    parser.add_argument("--chat-db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    allowed = set(args.core_uid) | {pwd.getpwnam(name).pw_uid for name in args.core_user}
    if not allowed:
        sys.exit("Name the account June's server runs as: --core-user.")
    if os.getuid() in allowed:
        sys.exit("The reader won't start as Core's own account: it would fence off nothing.")
    server = serve(args.socket, args.chat_db.expanduser(), allowed)
    log.info("The Messages reader is listening")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
