"""docs/api.md v0.6, written out a second time for the tests.

This is on purpose not built from the server's models: the tests compare what
the server sends with what the contract says, so a mistake in the models
cannot hide. When docs/api.md changes, change this file to match it.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

VERSION = "0.13"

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


ERROR_CODES = ("unauthorized", "invalid_code", "forbidden", "not_found", "method_not_allowed", "conflict", "invalid_request", "expired", "unavailable",
               # Contract 0.10 (PR 124), served ahead of the doc.
               "wrong_scope", "signature_required", "bad_signature", "over_limit", "paused", "switched_off",
               # New in the next contract version: a device that waits for your approval, or was turned down.
               "not_approved")


def code(value, path):
    assert value in ERROR_CODES, f"{path}: {value!r} is not one of the contract's error codes"


def size(value, path):
    integer(value, path)
    assert value > 0, f"{path}: expected a size in pixels, got {value!r}"


_SCREEN = re.compile(r"^june://(today|days|chat|map|learned|activity|settings/notifications|apps|days/\d{4}-\d{2}-\d{2}|map/[^/]+|meetings/mtg_[^/]+|apps/app_[0-9a-f]{8}|connect/[a-z0-9_]+|jobs|jobs/job_[0-9a-f]+)$")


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
    elif kind == "approve":
        assert target.startswith("prop_"), f"{where}: `approve` needs a proposal id, got {target!r}"
    elif kind == "server":
        assert target == "", f"{where}: `server` has an empty target, got {target!r}"
    else:  # draft: a draft id; run: a task id
        assert target, f"{where}: `{kind}` needs an id"


_DECIMAL = re.compile(r"^-?\d+\.\d{2}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def decimal(value, path):
    assert isinstance(value, str) and _DECIMAL.match(value), f"{path}: expected a decimal string like 6.75, got {value!r}"


def currency(value, path):
    assert isinstance(value, str) and _CURRENCY.match(value), f"{path}: expected a currency like USD, got {value!r}"


def https(value, path):
    assert isinstance(value, str) and value.startswith("https://"), f"{path}: expected an https address, got {value!r}"


def number(value, path):
    assert isinstance(value, (int, float)) and not isinstance(value, bool), f"{path}: expected a number, got {value!r}"


def card_view(value, path):
    """A CardView: the shape depends on its `type`."""
    assert isinstance(value, dict) and value.get("type") in _VIEWS, f"{path}: unknown view {value!r}"
    check(value, _VIEWS[value["type"]], path)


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


# --- notifications and What June did (0.9) ------------------------------------

NOTIFICATION_SETTINGS = {
    "on": boolean,
    "kinds": {"needs_you": boolean, "reminders": boolean, "done": boolean, "suggestions": boolean, "recap": boolean},
    "quiet": Opt({"from": clock, "to": clock}),
    "private": Opt(boolean),  # 0.10: pushes with no words (PR 124)
}
ACTIVITY = {
    "id": prefixed("atv_"),
    "at": iso_time,
    "kind": OneOf("made", "changed", "removed", "sent", "filed", "scheduled", "connected", "remembered", "ran", "bought", "other"),
    "title": text,
    "detail": Opt(text),
    "why": Opt(text),
    "on_her_own": boolean,
    "link": Opt(text),
    "undo": Opt({"label": text, "until": Opt(iso_time)}),
    "undone_at": Opt(iso_time),
}
ACTIVITY_PAGE = {"items": [ACTIVITY], "more": Opt(boolean)}

# --- shared types -----------------------------------------------------------

PEBBLE = OneOf("clay", "ochre", "sage", "mist", "lilac")

SOURCE_REF = {
    "kind": OneOf("mail", "chat", "calendar", "note", "photo", "message", "file", "task", "web", "meeting", "app", "activity"),
    "id": ident,  # "src_…", except a reminder card's (kind "task"): the reminder's own id on the phone, its external_id
    "title": text,
    "at": iso_time,
    "url": Opt(https),
}
IMAGE_REF = {"id": prefixed("img_"), "width": size, "height": size, "alt": Opt(text)}
MEMORY_REF = {"page_id": prefixed("pg_"), "title": text, "date": date}
_ACTION = {
    "id": prefixed("act_"),
    "label": text,
    "kind": OneOf("open", "draft", "run", "link", "approve", "server"),
    "target": text,
}
ACTION = action

PHONE_TASK = {
    "id": prefixed("ptk_"),
    "kind": OneOf("reminder_add", "reminder_done", "reminder_remove"),
    "created_at": iso_time,
    "reminder": {
        "title": text,
        "list": Opt(text),
        "due": Opt(text),  # "2026-12-03", or "2026-12-03T09:00:00-05:00"
        "notes": Opt(text),
        "priority": Opt(OneOf("none", "low", "medium", "high")),
        "external_id": Opt(ident),
    },
}

MONEY = {"amount": decimal, "currency": currency}
TRANSACTION = {
    "id": ident,
    "name": text,
    "amount": MONEY,
    "date": date,
    "account_id": ident,
    "category": Opt(text),
}
BALANCE_POINT = {"date": date, "balance": MONEY}

def digest_hex(value, path):
    assert isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), f"{path}: not a SHA-256 in hex: {value!r}"


def base64url(value, path):
    assert isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value), f"{path}: not base64url: {value!r}"


INTENT = {
    "v": size, "proposal_id": prefixed("prop_"), "revision": size, "kind": text, "tier": OneOf("tap", "auth"),
    "target": text, "origin": Opt(text), "amount": Opt(decimal), "currency": Opt(currency), "digest": digest_hex,
    "expires_at": iso_time, "nonce": base64url, "trigger": Opt(OneOf("you", "schedule", "app")), "source": Opt(text),
}

PROPOSAL = {
    "id": prefixed("prop_"),
    "kind": OneOf("order", "booking", "purchase", "email", "message", "calendar", "reminder", "payment", "other"),
    "title": text,
    "summary": text,
    "details": [{"id": ident, "label": text, "value": text, "editable": boolean,
                 "from_note": Opt(OneOf("mail", "messages", "calendar", "web", "claude", "reminders", "notes", "photos", "meetings", "files", "apps"))}],  # new in the next contract version
    "revision": size,
    "cost": Opt(MONEY),
    "pays_from": Opt(text),
    "can_undo": boolean,
    "expires_at": Opt(iso_time),
    "image": Opt(IMAGE_REF),
    "status": OneOf("waiting", "approved", "denied", "done", "failed", "expired"),
    "result": Opt(text),
    # Contract 0.10 (PR 124), served ahead of the doc.
    "tier": Opt(OneOf("tap", "auth")),
    "intent": Opt(INTENT),
    "grant_options": Opt([OneOf("once", "task", "until")]),
    "read_outside": Opt(boolean),
    "outside_note": Opt(OneOf("mail", "messages", "calendar", "web", "claude", "reminders", "notes", "photos", "meetings", "files", "apps")),  # new in the next contract version
    "approved_by": Opt({"device_id": Opt(ident), "name": Opt(text), "signed_with": OneOf("tap", "auth", "none"), "at": iso_time}),
}

_VIEWS = {
    "media": {
        "type": text,
        "title": text,
        "artist": text,
        "image": Opt(IMAGE_REF),
        "playing": boolean,
        "position_s": integer,
        "position_at": iso_time,
        "length_s": integer,
    },
    "ticket": {
        "type": text,
        "event": text,
        "when": iso_time,
        "location": text,
        "seat": Opt(text),
        "code": text,
        "code_kind": OneOf("qr", "barcode"),
    },
    "order": {"type": text, "merchant": text, "items": [text], "steps": [text], "step": integer, "eta": Opt(iso_time)},
    "money": {"type": text, "account": text, "balance": MONEY, "series": [BALANCE_POINT], "recent": [TRANSACTION]},
    "docs": {
        "type": text,
        "files": [{"title": text, "kind": OneOf("doc", "sheet", "slides", "pdf", "image", "other"), "source": SOURCE_REF}],
    },
    "place": {
        "type": text,
        "name": text,
        "address": text,
        "rating": Opt(number),
        "price": Opt(text),
        "image": Opt(IMAGE_REF),
        "url": Opt(https),
    },
    "photos": {"type": text, "images": [IMAGE_REF]},
}

ERROR = {"error": {"code": code, "message": text, "field": Opt(ident)}}

# --- pairing and status -----------------------------------------------------

PAIR = {
    "token": ident, "device_id": prefixed("dev_"), "scope": OneOf("app", "mcp", "read"), "can_approve": boolean, "proposal_id": Opt(prefixed("prop_")),
    "waiting": Opt(boolean),  # new in the next contract version
}
# GET /pair, the calling device's own status: four things and nothing else (new in the next contract version)
PAIR_STATUS = {"state": OneOf("waiting", "approved", "denied", "expired"), "ends_at": iso_time, "name": text, "check_code": Opt(text)}
DEVICE = {
    "id": prefixed("dev_"), "name": text, "scope": OneOf("app", "mcp", "read"), "paired_at": iso_time, "last_seen_at": Opt(iso_time),
    "signs": boolean, "can_approve": boolean, "this_device": Opt(boolean), "proposal_id": Opt(prefixed("prop_")),
    "waiting": Opt(boolean),  # new in the next contract version
}
STATUS = {
    "version": text,
    "contract": Opt(text),  # new in 0.10
    "brain": {"where": OneOf("local", "cloud"), "model": text},
    "machines": [
        {
            "role": OneOf("gpu", "server", "mac"),
            "online": boolean,
            "detail": text,
            "asleep": Opt(boolean),
            "since": Opt(iso_time),
            "fix": Opt(text),
        }
    ],
    "models": [
        {
            "id": ident,
            "where": OneOf("local", "cloud"),
            "ready": boolean,
            "role": Opt(OneOf("main", "fast", "reader")),
            "speed": Opt({"first_word_s": number, "tasks_done": size, "tasks_tried": size, "days": size}),
        }
    ],
}

# --- today ------------------------------------------------------------------

STREAM = {  # new in 0.11 (docs/contract-0.11)
    "from": OneOf("check_in", "recap", "suggestion", "app", "follow_up", "overnight", "job"),
    "priority": OneOf("low", "normal", "high"),
    "checked": boolean,
    "app": Opt({"id": text, "title": text, "pebble": PEBBLE}),
    "note_id": Opt(text),
    "job_id": Opt(text),
    "kept": Opt(boolean),
}
CARD = {
    "id": ident,
    "kind": OneOf("home_lab", "promise", "overnight", "reminder", "people", "travel", "money", "other"),
    "tag": text,
    "pebble": PEBBLE,
    "title": text,
    "body": Opt(text),
    "actions": [ACTION],
    "image": Opt(IMAGE_REF),
    "view": Opt(card_view),
    "proposal_id": Opt(prefixed("prop_")),
    "sources": [SOURCE_REF],
    "stream": Opt(STREAM),
    "created_at": iso_time,
    "thread_id": Opt(prefixed("thr_")),  # 0.11
}
TODAY = {"date": date, "greeting": text, "summary": text, "cards": [CARD]}
TODAY_EVENTS = {"card": CARD, "remove": {"id": ident}, "proposal": PROPOSAL, "ready": {}}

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
    "where": Opt(OneOf("local", "cloud")),
    "sources": Opt([SOURCE_REF]),
    "proposals": Opt([PROPOSAL]),
    "images": Opt([IMAGE_REF]),
    "memory": [MEMORY_REF],
    "tools": [{"summary": text}],
    "skills": [{"name": text, "event": OneOf("new", "used")}],
    "model": text,
    # 0.11: threads, queue and steer
    "thread": Opt(ident),
    "threads": Opt([{"id": prefixed("thr_"), "title": text, "count": integer}]),
    "steer": Opt(boolean),
}
STEER = {
    "id": prefixed("stn_"),
    "text": text,
    "status": OneOf("waiting", "read", "sent", "missed"),
    "at": iso_time,
    "message_id": Opt(ident),
}
THREAD = {
    "id": prefixed("thr_"),
    "title": text,
    "from": {"kind": OneOf("message", "card"), "id": ident, "title": text},
    "created_at": iso_time,
    "updated_at": iso_time,
    "count": integer,
    "archived": Opt(boolean),
}
QUEUE = {
    "thread": ident,
    "working": boolean,
    "reply_to": Opt(ident),
    "items": [{"id": ident, "text": text, "images": Opt([IMAGE_REF]), "created_at": iso_time, "position": integer}],
}
CHAT_EVENTS = {
    "delta": {"text": text},
    "memory": MEMORY_REF,
    "tool": {"summary": text},
    "skill": {"name": text, "event": OneOf("new", "used")},
    "proposal": PROPOSAL,
    "consent": {"id": ident, "agent": ident, "reason": text, "shares": [text]},
    "done": MESSAGE,
    "error": {"code": code, "message": text},
    "queued": {"id": ident, "position": integer},  # 0.11
    "steer": STEER,  # 0.11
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
            "origin": Opt(OneOf("yours", "your_data", "outside")),  # 0.10, optional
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
            "on_map": Opt(boolean),  # 0.12
            "x": unit,
            "y": unit,
        }
    ],
    "links": [{"from": prefixed("pg_"), "to": prefixed("pg_")}],
    "notes": [{"text": text, "x": unit, "y": unit}],
}
MAP = {"boards": [BOARD]}


def latitude(value, path):
    assert isinstance(value, (int, float)) and not isinstance(value, bool), f"{path}: expected a number, got {value!r}"
    assert -90 <= value <= 90, f"{path}: expected -90 to 90, got {value!r}"


def longitude(value, path):
    assert isinstance(value, (int, float)) and not isinstance(value, bool), f"{path}: expected a number, got {value!r}"
    assert -180 <= value <= 180, f"{path}: expected -180 to 180, got {value!r}"


PLACE = {  # new in 0.12
    "id": prefixed("plc_"),
    "name": text,
    "lat": latitude,
    "lon": longitude,
    "count": integer,
    "last_seen": iso_time,
    "page_id": prefixed("pg_"),
}
PLACES = {"places": [PLACE]}

# --- learned ----------------------------------------------------------------

NIGHT = {
    "date": date,
    "pebble": PEBBLE,
    "note": text,
    "signals": Opt({"edits": integer, "ratings": integer, "chats": integer, "approvals": integer}),
    "changes": [
        {
            "id": ident,
            "kind": OneOf("habit", "style", "skill", "model", "wiki"),
            "text": text,
            "undo_label": OneOf("Undo", "Remove", "Roll back"),
        }
    ],
    "score": Opt({"before": integer, "after": integer, "questions": integer}),
    "draft_edit_score": Opt({"percent": integer, "drafts": integer}),
    "voice": Opt(
        {
            "checked": integer,
            "flagged": integer,
            "rewritten": integer,
            "test_flagged": Opt(integer),
            "test_questions": Opt(integer),
        }
    ),
}

# --- desk -------------------------------------------------------------------

TASK_STATUS = OneOf("working", "needs_you", "done", "failed")
AGENT = {"id": ident, "name": text, "model": text, "where": OneOf("local", "cloud"), "ready": boolean}
TASK = {
    "id": ident, "title": text, "agent_id": ident, "status": TASK_STATUS, "updated_at": iso_time,
    "waiting_for": Opt(OneOf("browser")), "until": Opt(iso_time),  # next contract version: a task waiting for you in the browser
}
TASK_EVENTS = {
    "step": {"summary": text},
    "message": MESSAGE,
    "approval": {"id": ident, "title": text, "command": text, "explain": text, "proposal_id": Opt(prefixed("prop_"))},
    "change": {"label": text, "before": text, "after": text},
    "status": {"status": TASK_STATUS, "waiting_for": Opt(OneOf("browser")), "until": Opt(iso_time)},  # next contract version: the two waiting fields
    "steer": STEER,  # 0.11
}

# --- browser (next contract version: site, host, help and pointer; the rest since 0.5) -


def only_true(value, path):
    assert value is True, f"{path}: expected true (left out otherwise), got {value!r}"


BROWSER_STATES = OneOf("idle", "working", "needs_you", "yours")
BROWSER_HELP = {
    "reason": OneOf("person_check", "one_time_code", "sign_in", "payment", "other"), "site": Opt(text), "host": Opt(text),
    "done": Opt(only_true), "warning": Opt(OneOf("password_field", "card_field")),
}
BROWSER_STATUS = {
    "state": BROWSER_STATES, "url": Opt(text), "title": Opt(text), "site": Opt(text), "host": Opt(text), "note": Opt(text),
    "help": Opt(BROWSER_HELP),
}
BROWSER_LIVE_DOWN = {  # the messages /browser/live sends, by type
    "frame": {"type": OneOf("frame"), "image": text, "width": integer, "height": integer},
    "page": {"type": OneOf("page"), "url": text, "title": text, "site": Opt(text), "host": Opt(text)},
    "state": {"type": OneOf("state"), "state": BROWSER_STATES, "note": Opt(text), "help": Opt(BROWSER_HELP)},
}
BROWSER_POINTER = {"type": OneOf("pointer"), "phase": OneOf("down", "move", "up"), "x": number, "y": number}

# --- setup ------------------------------------------------------------------

CONNECTOR_ACCOUNT = {
    "id": ident,
    "label": text,
    "mode": OneOf("read_only", "ask"),
    "status": OneOf("on", "connecting", "needs_sign_in", "error"),
    "detail": Opt(text),
    "token_can_write": Opt(boolean),
}
SOURCE = {
    "id": ident,
    "name": text,
    "where": OneOf("server", "phone", "mac"),
    "status": OneOf("off", "connecting", "on", "error"),
    "detail": Opt(text),
    "items": Opt(integer),
    "kind": Opt(OneOf("meetings", "connector")),
    "space": Opt(OneOf("work")),
    "suggested": Opt(boolean),
    "why": Opt(text),
    "does": Opt(text),
    "mode": Opt(OneOf("read_only", "ask")),
    "accounts": Opt([CONNECTOR_ACCOUNT]),
}
SETUP = {
    "stage": OneOf("connect", "reading", "review", "done"),
    "sources": [SOURCE],
    "phases": [
        {"id": OneOf("recent", "history", "ongoing", "forgetting"), "label": text, "status": OneOf("waiting", "running", "done")}
    ],
    "progress": {"items_read": integer, "items_total": Opt(integer), "pages_made": integer, "eta_minutes": Opt(integer)},
}
CONNECT = {"next": OneOf("done", "open_url", "on_phone", "on_mac"), "url": Opt(https)}
INGEST = {"accepted": integer, "refused": Opt([{"id": text, "reason": OneOf("invalid", "too_big", "unknown_image")}])}
QUESTION = {"id": ident, "text": text, "choices": Opt([text])}
PROFILE_ITEM = {
    "id": ident,
    "text": text,
    "kind": OneOf("person", "place", "routine", "preference", "project", "other"),
    "source": Opt(SOURCE_REF),
    "page_id": Opt(prefixed("pg_")),
    "status": OneOf("new", "confirmed", "fixed", "hidden"),
}

# --- drafts, privacy, meetings, money -----------------------------------------

DRAFT = {
    "id": ident,
    "kind": OneOf("email", "message", "post", "note"),
    "to": Opt([text]),
    "subject": Opt(text),
    "text": text,
    "updated_at": iso_time,
    "style_note": Opt(text),
    "saved": Opt({"folder": text, "at": iso_time}),  # 0.11: a copy is in the Drafts folder
    "can_send": Opt(boolean),  # 0.11: whether Send works for this draft now
}
PRIVACY = {
    "cloud": OneOf("never", "ask", "allowed"),
    "never_send": [text],
    "remembered": [{"id": prefixed("cns_"), "agent": ident, "shares": [text], "at": iso_time}],
    "spaces": Opt([{
        "id": OneOf("work"),
        "label": text,
        "cloud": OneOf("never", "ask", "allowed"),
        "keep_action_items": boolean,
        "sources": [prefixed("svc_")],
    }]),
    "proposal": Opt(PROPOSAL),
}
MEETING = {
    "id": ident,
    "title": text,
    "starts_at": iso_time,
    "ends_at": iso_time,
    "location": Opt(text),
    "people": [{"name": text, "page_id": Opt(prefixed("pg_"))}],
    "prep": Opt({"summary": text, "docs": [{"title": text, "source": SOURCE_REF}], "open_items": [text]}),
    "notes": Opt({
        "summary": text,
        "decisions": [text],
        "action_items": [text],
        "owed": Opt([{"text": text, "due": Opt(date), "to": Opt(text)}]),
        # since 0.11
        "items": Opt([{
            "kind": OneOf("decision", "action", "owed", "point"),
            "text": text,
            "at_s": Opt(integer),
            "who": Opt(text),
            "quote": Opt(text),
        }]),
    }),
    "recording": OneOf("none", "processing", "done"),
    "space": Opt(OneOf("work")),
    "service": Opt({"source_id": prefixed("svc_"), "name": text, "url": Opt(https)}),
    "progress": Opt({"stage": OneOf("uploading", "transcribing", "writing", "done", "failed"), "percent": Opt(integer), "detail": Opt(text)}),
}
UPLOAD = {"id": prefixed("upl_"), "part_size": integer, "parts": [integer], "bytes": integer, "expires_at": iso_time}
TRANSCRIPT = {
    "meeting_id": prefixed("mtg_"),
    "segments": [{"at_s": integer, "until_s": integer, "who": Opt(text), "text": text}],
}
ACCOUNT = {
    "id": ident,
    "name": text,
    "kind": OneOf("checking", "savings", "card", "other"),
    "balance": MONEY,
    "as_of": iso_time,
}
MONEY_OVERVIEW = {"accounts": [ACCOUNT], "series": [BALANCE_POINT], "recent": [TRANSACTION]}

# --- call -------------------------------------------------------------------

CALL_DOWN = {
    "state": {"type": text, "state": OneOf("listening", "thinking", "speaking")},
    "words": {"type": text, "turn": text, "text": text},
    "said": {"type": text, "turn": text, "text": text, "interrupted": boolean},
    "card": {"type": text, "card": CARD},
    "error": {"type": text, "code": code, "message": text},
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
    row = re.compile(r"^\|\s*(GET|POST|PATCH|PUT|DELETE)\s*\|\s*`([^`]+)`(.*)$", re.MULTILINE)
    found = set()
    for method, path, rest in row.findall(API_DOC.read_text()):
        if "WebSocket" not in rest:  # a socket is listed with the routes, but isn't one
            found.add((method, normal_path(path)))
    return found


# Routes the server serves before docs/api.md lists them. Remove each once the doc lists it.
AHEAD_OF_DOC: set[tuple[str, str]] = set()


def documented_sockets() -> set[str]:
    text = API_DOC.read_text()
    found = re.findall(r"`GET (/[^`]*)` upgrades to a WebSocket", text)
    found += re.findall(r"^\|\s*GET\s*\|\s*`([^`]+)`.*WebSocket", text, re.MULTILINE)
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


# --- apps (new in 0.9) --------------------------------------------------------

TONE = OneOf("neutral", "good", "warn", "bad")
_FIELD = {
    "id": ident,
    "label": text,
    "kind": OneOf("text", "number", "money", "date", "choice", "toggle"),
    "choices": Opt([text]),
    "value": Opt(text),
    "required": Opt(boolean),
}
_BLOCKS = {
    "heading": {"type": text, "text": text},
    "text": {"type": text, "text": text, "style": Opt(OneOf("body", "caption"))},
    "stats": {"type": text, "items": [{"label": text, "value": text, "detail": Opt(text), "tone": Opt(TONE)}]},
    "progress": {"type": text, "label": text, "value": number, "max": number, "detail": Opt(text), "tone": Opt(TONE)},
    "list": {
        "type": text,
        "items": [{"title": text, "detail": Opt(text), "value": Opt(text), "tone": Opt(TONE), "action_id": Opt(ident)}],
        "empty": Opt(text),
    },
    "table": {"type": text, "columns": [text], "rows": [[text]]},
    "chart": {"type": text, "kind": OneOf("bar", "line"), "points": [{"label": text, "value": number}], "unit": Opt(text)},
    "form": {"type": text, "id": ident, "fields": [_FIELD], "submit": {"action_id": ident, "label": text}},
    "buttons": {
        "type": text,
        "items": [{"action_id": ident, "label": text, "style": Opt(OneOf("primary", "plain", "destructive"))}],
    },
    "divider": {"type": text},
}


def block(value, path):
    """A Block: the shape depends on its `type`. (A client skips a type it doesn't know; a server never sends one.)"""
    assert isinstance(value, dict) and value.get("type") in _BLOCKS, f"{path}: unknown block {value!r}"
    check(value, _BLOCKS[value["type"]], path)
    if value["type"] == "stats":
        assert 1 <= len(value["items"]) <= 3, f"{path}: stats holds 1 to 3 items"
    if value["type"] == "progress":
        assert value["max"] > 0, f"{path}: progress needs a max above zero"
    if value["type"] == "form":
        for index, field in enumerate(value["fields"]):
            assert (field["kind"] == "choice") == ("choices" in field), f"{path}.fields[{index}]: choices go with the choice kind"


def blocks(value, path):
    assert isinstance(value, list) and len(value) <= 200, f"{path}: at most 200 blocks"
    for index, item in enumerate(value):
        block(item, f"{path}[{index}]")


# 0.11 adds the last four, and the package fields below (App packages).
APP_STATUS = OneOf("ready", "suggested", "needs_sign_in", "paused", "withdrawn", "needs_workroom")
APP_FROM = OneOf("june", "catalog", "outside")
APP_PARTS = [OneOf("view", "tools", "background", "skill")]
MODE = OneOf("read_only", "ask")


def grant(value, path):
    """A Grant (0.10): its own routes check its shape; here only that it is one."""
    assert isinstance(value, dict) and isinstance(value.get("id"), str) and isinstance(value.get("kind"), str), f"{path}: not a grant {value!r}"


APP_ACCOUNT = {
    "id": ident, "kind": ident, "label": text, "mode": MODE, "status": OneOf("on", "connecting", "needs_sign_in", "error"),
    "detail": Opt(text), "token_can_write": Opt(boolean),
}
APP_TOOL = {
    "name": ident, "does": text, "class": OneOf("read", "change"), "spends": Opt({"payee": text}), "sends_as_you": Opt(boolean),
    "undo": Opt(ident), "held": Opt(boolean),
}
NOTE_LINK = {
    "id": prefixed("lnk_"), "from": prefixed("app_"), "account": Opt(ident), "to": text, "label": text,
    "carries_data_out": Opt(boolean), "spends": Opt(boolean), "paused": Opt(boolean), "made_at": iso_time, "proposal_id": prefixed("prop_"),
}
APP_ABOUT = {
    "package_id": text, "publisher": text, "version": text, "from": APP_FROM, "reviewed": Opt(date), "digest": prefixed("sha256:"),
    "does": text, "parts": APP_PARTS, "license": Opt(text), "source_url": Opt(https), "mode": MODE, "paused": boolean,
    "paused_by": Opt(OneOf("you", "june")), "paused_why": Opt(text), "notes_muted": boolean,
    "reads": [{"kind": OneOf("money", "calendar", "reminders", "parcels", "places"), "why": Opt(text)}],
    "hosts": [{"host": text, "why": text}],
    "account_kinds": [{"kind": ident, "label": text, "many": Opt(boolean), "sign_in": OneOf("oauth", "key")}],
    "accounts": [APP_ACCOUNT], "tools": [APP_TOOL], "schedule": Opt(text), "links": [NOTE_LINK], "grants": [grant],
    "settings": Opt([_FIELD]),
}
APP_SUMMARY = {
    "id": prefixed("app_"), "title": text, "pebble": PEBBLE, "status": APP_STATUS, "summary": Opt(text), "why": Opt(text),
    "proposal_id": Opt(prefixed("prop_")), "updated_at": iso_time,
    "parts": Opt(APP_PARTS), "publisher": Opt(text), "version": Opt(text), "from": Opt(APP_FROM),
}
def sha256_hex(value, path):
    assert isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), f"{path}: not a SHA-256 in hex: {value!r}"


PACKAGE_FILE = {"path": text, "size": integer, "sha256": sha256_hex, "text": boolean, "change": Opt(OneOf("added", "changed", "removed"))}  # 0.11
APP_VIEW = {
    "id": prefixed("app_"), "title": text, "pebble": PEBBLE, "status": APP_STATUS, "updated_at": iso_time, "blocks": blocks,
    "problem": Opt(text), "why": Opt(text), "proposal_id": Opt(prefixed("prop_")), "about": Opt(APP_ABOUT),
}
ACTION_RESULT = {"view": APP_VIEW, "message": Opt(text), "proposal": Opt(PROPOSAL)}
