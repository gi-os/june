"""docs/api.md v0.2, written out a second time for the tests.

This is on purpose not built from the server's models: the tests compare what
the server sends with what the contract says, so a mistake in the models
cannot hide. When docs/api.md changes, change this file to match it.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

VERSION = "0.2"

API_DOC = Path(__file__).resolve().parents[2] / "docs" / "api.md"

_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
_ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Opt:
    """A key the contract marks with ``?``: it may be left out."""

    def __init__(self, spec) -> None:
        self.spec = spec


class OneOf:
    def __init__(self, *values: str) -> None:
        self.values = values


# --- leaf checks ------------------------------------------------------------


def text(value, path):
    assert isinstance(value, str), f"{path}: expected a string, got {value!r}"


def ident(value, path):
    assert isinstance(value, str) and value, f"{path}: ids are non-empty strings, got {value!r}"


def prefixed(prefix: str):
    def check_prefix(value, path):
        ident(value, path)
        assert value.startswith(prefix), f"{path}: expected an id like {prefix}…, got {value!r}"

    return check_prefix


def boolean(value, path):
    assert isinstance(value, bool), f"{path}: expected true or false, got {value!r}"


def integer(value, path):
    assert isinstance(value, int) and not isinstance(value, bool), f"{path}: expected a whole number, got {value!r}"


def unit(value, path):
    assert isinstance(value, (int, float)) and not isinstance(value, bool), f"{path}: expected a number"
    assert 0 <= value <= 1, f"{path}: expected 0 to 1, got {value!r}"


def iso_time(value, path):
    """ISO 8601 with an offset, and no fractional seconds."""
    assert isinstance(value, str) and _ISO_TIME.match(value), (
        f"{path}: expected a time like 2026-11-30T07:45:00-05:00, got {value!r}"
    )
    assert dt.datetime.fromisoformat(value).tzinfo is not None, f"{path}: no offset"


def date(value, path):
    assert isinstance(value, str) and _DATE.match(value), f"{path}: expected YYYY-MM-DD, got {value!r}"
    dt.date.fromisoformat(value)


def clock(value, path):
    assert isinstance(value, str) and _CLOCK.match(value), f"{path}: expected HH:MM, got {value!r}"


ERROR_CODES = ("unauthorized", "invalid_code", "not_found", "method_not_allowed", "conflict", "invalid_request")


def code(value, path):
    assert value in ERROR_CODES, f"{path}: {value!r} is not one of the contract's error codes"


def size(value, path):
    integer(value, path)
    assert value > 0, f"{path}: expected a size in pixels, got {value!r}"


_SCREEN = re.compile(r"^june://(today|days|chat|map|learned|days/\d{4}-\d{2}-\d{2}|map/[^/]+)$")


def action(value, path):
    """An Action, with the target its kind calls for."""
    check(value, _ACTION, path)
    kind, target = value["kind"], value["target"]
    where = f"{path}.target"
    if kind == "open":
        assert target.startswith("pg_"), f"{where}: `open` needs a wiki page id, got {target!r}"
    elif kind == "link":
        assert _SCREEN.match(target) or target.startswith("https://"), (
            f"{where}: `link` needs a june:// screen or an https:// address, got {target!r}"
        )
    else:  # draft: a draft id; run: a task id
        assert target, f"{where}: `{kind}` needs an id"


# --- the checker ------------------------------------------------------------


def check(value, spec, path: str = "$") -> None:
    """Assert that ``value`` is exactly the shape ``spec`` describes."""
    if isinstance(spec, dict):
        assert isinstance(value, dict), f"{path}: expected an object, got {value!r}"
        for key in value:
            assert _SNAKE.match(key), f"{path}: key {key!r} is not snake_case"
            assert key in spec, f"{path}: key {key!r} is not in the contract"
        for key, inner in spec.items():
            optional = isinstance(inner, Opt)
            if key not in value:
                assert optional, f"{path}: missing key {key!r}"
                continue
            assert value[key] is not None, f"{path}.{key}: is null (optional keys are left out instead)"
            check(value[key], inner.spec if optional else inner, f"{path}.{key}")
    elif isinstance(spec, list):
        assert isinstance(value, list), f"{path}: expected a list, got {value!r}"
        for index, item in enumerate(value):
            check(item, spec[0], f"{path}[{index}]")
    elif isinstance(spec, OneOf):
        assert value in spec.values, f"{path}: expected one of {spec.values}, got {value!r}"
    else:
        spec(value, path)


# --- shared types -----------------------------------------------------------

PEBBLE = OneOf("clay", "ochre", "sage", "mist", "lilac")

SOURCE_REF = {
    "kind": OneOf("mail", "chat", "calendar", "note", "photo", "message", "file", "task"),
    "id": prefixed("src_"),
    "title": text,
    "at": iso_time,
}
IMAGE_REF = {"id": prefixed("img_"), "width": size, "height": size, "alt": Opt(text)}
MEMORY_REF = {"page_id": prefixed("pg_"), "title": text, "date": date}
_ACTION = {
    "id": prefixed("act_"),
    "label": text,
    "kind": OneOf("open", "draft", "run", "link"),
    "target": text,
}
ACTION = action

ERROR = {"error": {"code": code, "message": text}}

# --- pairing and status -----------------------------------------------------

PAIR = {"token": ident}
STATUS = {
    "version": text,
    "machines": [{"role": OneOf("gpu", "server", "mac"), "online": boolean, "detail": text}],
    "models": [{"id": ident, "where": OneOf("local", "cloud"), "ready": boolean}],
}

# --- today ------------------------------------------------------------------

CARD = {
    "id": ident,
    "kind": OneOf("home_lab", "promise", "overnight", "reminder", "people", "travel", "money", "other"),
    "tag": text,
    "pebble": PEBBLE,
    "title": text,
    "body": Opt(text),
    "actions": [ACTION],
    "image": Opt(IMAGE_REF),
    "sources": [SOURCE_REF],
    "created_at": iso_time,
}
TODAY = {"date": date, "greeting": text, "summary": text, "cards": [CARD]}

# --- days -------------------------------------------------------------------

DAY_PAGE = {
    "date": date,
    "weekday": text,
    "moon": OneOf("new", "waxing", "full", "waning"),
    "entries": [{"time": clock, "text": text, "source": Opt(SOURCE_REF), "ink": PEBBLE}],
    "next": [{"time": Opt(clock), "text": text}],
    "photos": Opt([IMAGE_REF]),
    "mood": Opt({"label": text, "pebble": PEBBLE}),
    "note": text,
}
DAY_SUMMARY = {"date": date, "entry_count": integer, "mood": Opt(PEBBLE)}

# --- chat -------------------------------------------------------------------

MESSAGE = {
    "id": ident,
    "role": OneOf("you", "june"),
    "text": text,
    "created_at": iso_time,
    "images": Opt([IMAGE_REF]),
    "memory": [MEMORY_REF],
    "tools": [{"summary": text}],
    "skills": [{"name": text, "event": OneOf("new", "used")}],
    "model": text,
}
CHAT_EVENTS = {
    "delta": {"text": text},
    "memory": MEMORY_REF,
    "tool": {"summary": text},
    "skill": {"name": text, "event": OneOf("new", "used")},
    "done": MESSAGE,
    "error": {"code": code, "message": text},
}

# --- wiki -------------------------------------------------------------------

PAGE_SUMMARY = {
    "id": prefixed("pg_"),
    "title": text,
    "summary": text,
    "updated_at": iso_time,
    "link_count": integer,
}
PAGE = {
    "id": prefixed("pg_"),
    "title": text,
    "summary": text,
    "images": Opt([IMAGE_REF]),
    "facts": [
        {
            "id": ident,
            "date": date,
            "text": text,
            "image": Opt(IMAGE_REF),
            "source": Opt(SOURCE_REF),
            "set_by": OneOf("june", "you"),
        }
    ],
    "history": [{"date": date, "text": text, "replaced_by": Opt(ident)}],
    "links": [{"id": prefixed("pg_"), "title": text}],
    "updated_at": iso_time,
}

# --- map --------------------------------------------------------------------

BOARD = {
    "id": ident,
    "title": text,
    "pebble": PEBBLE,
    "count": integer,
    "items": [
        {
            "page_id": prefixed("pg_"),
            "title": text,
            "subtitle": text,
            "status": Opt(OneOf("ok", "warn")),
            "image": Opt(IMAGE_REF),
            "x": unit,
            "y": unit,
        }
    ],
    "links": [{"from": prefixed("pg_"), "to": prefixed("pg_")}],
    "notes": [{"text": text, "x": unit, "y": unit}],
}
MAP = {"boards": [BOARD]}

# --- learned ----------------------------------------------------------------

NIGHT = {
    "date": date,
    "pebble": PEBBLE,
    "note": text,
    "changes": [
        {
            "id": ident,
            "kind": OneOf("habit", "style", "skill", "model", "wiki"),
            "text": text,
            "undo_label": OneOf("Undo", "Remove", "Roll back"),
        }
    ],
    "score": Opt({"before": integer, "after": integer, "questions": integer}),
}

# --- desk -------------------------------------------------------------------

TASK_STATUS = OneOf("working", "needs_you", "done", "failed")
AGENT = {"id": ident, "name": text, "model": text, "where": OneOf("local", "cloud"), "ready": boolean}
TASK = {"id": ident, "title": text, "agent_id": ident, "status": TASK_STATUS, "updated_at": iso_time}
TASK_EVENTS = {
    "step": {"summary": text},
    "message": MESSAGE,
    "approval": {"id": ident, "title": text, "command": text, "explain": text},
    "change": {"label": text, "before": text, "after": text},
    "status": {"status": TASK_STATUS},
}

# --- call -------------------------------------------------------------------

CALL_DOWN = {
    "state": {"type": text, "state": OneOf("listening", "thinking", "speaking")},
    "caption": {"type": text, "who": OneOf("you", "june"), "text": text, "final": boolean},
    "card": {"type": text, "card": CARD},
}


# --- reading the document itself --------------------------------------------


def documented_version() -> str:
    found = re.search(r"\*\*Version ([0-9.]+)\*\*", API_DOC.read_text())
    assert found, "docs/api.md has no **Version x.y** line"
    return found.group(1)


def documented_endpoints() -> set[tuple[str, str]]:
    """Every (method, path) in the tables of docs/api.md.

    Path parameters are reduced to ``{}`` and query strings dropped, so
    ``/days?from=…`` becomes ``/days`` and ``/days/{date}`` becomes ``/days/{}``.
    """
    row = re.compile(r"^\|\s*(GET|POST|PATCH|PUT|DELETE)\s*\|\s*`([^`]+)`", re.MULTILINE)
    found = set()
    for method, path in row.findall(API_DOC.read_text()):
        found.add((method, normal_path(path)))
    return found


def documented_sockets() -> set[str]:
    found = re.findall(r"`GET (/[^`]*)` upgrades to a WebSocket", API_DOC.read_text())
    return {normal_path(path) for path in found}


def normal_path(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path.split("?")[0])


# --- streams ----------------------------------------------------------------


def parse_events(body: str) -> list[tuple[str, dict]]:
    """Split a Server-Sent Events body into (event name, data) pairs."""
    events = []
    for block in body.split("\n\n"):
        event = parse_event(block.split("\n"))
        if event:
            events.append(event)
    return events


def parse_event(lines: list[str]) -> tuple[str, dict] | None:
    name, data = None, []
    for line in lines:
        if not line or line.startswith(":"):
            continue  # blank, or a keep-alive comment
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            name = value
        elif field == "data":
            data.append(value)
    if name is None and not data:
        return None
    assert name, f"event without an `event:` name: {lines!r}"
    assert len(data) == 1, f"event {name!r} should have one JSON `data:` line, got {data!r}"
    return name, json.loads(data[0])
