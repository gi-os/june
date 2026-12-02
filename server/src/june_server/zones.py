"""Which of June's zones are on: Keys for the secrets, a reader for Messages (``server/docs/zones.md``).

Off by default: with no ``[zones]`` table, June reads her secrets and Messages in this process, as she
always has. The settings:

    [zones]
    keys_socket = "/var/june/keys/keys.sock"   # Keys holds the secrets; Core asks it
    claude_key = "anthropic"                    # the name Keys holds the Claude key under ("" keeps it here)

    [inbox]
    chat_db = "/var/june/readers/messages.sock" # a path ending in .sock is the Messages reader, not the database

Nothing here is a secret. This module only reads settings and asks the zones how they are.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from june_keys.client import KeysClient, KeysError

__all__ = ["HeldKey", "KeysError", "ZoneState", "Zones", "claude_answers_through_keys", "held_claude_key", "is_reader", "keys_state", "load", "reader_state", "same_account"]

READER_SUFFIX = ".sock"


@dataclass(frozen=True)
class Zones:
    keys_socket: Path | None = None
    claude_key: str = "anthropic"
    messages_socket: Path | None = None

    @property
    def keys_on(self) -> bool:
        return self.keys_socket is not None

    @property
    def messages_on(self) -> bool:
        return self.messages_socket is not None

    @property
    def on(self) -> bool:
        return self.keys_on or self.messages_on

    @classmethod
    def load(cls, config_file: Path | None) -> Zones:
        if config_file is None:
            return cls()
        try:
            stamp = config_file.stat().st_mtime_ns
        except OSError:
            return cls()
        cached = _cache.get(config_file)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            with config_file.open("rb") as handle:
                raw = tomllib.load(handle)
        except (OSError, ValueError):
            return cls()
        table = raw.get("zones") if isinstance(raw.get("zones"), dict) else {}
        inbox = raw.get("inbox") if isinstance(raw.get("inbox"), dict) else {}
        keys = str(table.get("keys_socket") or "").strip()
        claude = str(table.get("claude_key", "anthropic") or "").strip()
        chat_db = str(inbox.get("chat_db") or "").strip()
        found = cls(
            keys_socket=Path(keys).expanduser() if keys else None,
            claude_key=claude,
            messages_socket=Path(chat_db).expanduser() if chat_db.endswith(READER_SUFFIX) else None,
        )
        _cache[config_file] = (stamp, found)
        return found


_cache: dict[Path, tuple[int, Zones]] = {}


def load(settings) -> Zones:
    return Zones.load(getattr(settings, "source", None))


def is_reader(path: Path) -> bool:
    """Whether a ``chat_db`` path names the Messages reader's socket instead of the database."""
    return str(path).endswith(READER_SUFFIX)


class HeldKey(str):
    """Stands in for the Claude key when Keys holds it: not a key, only its name and where to ask.

    ``ClaudeBrain`` sees one and sends its requests through Keys, which puts the real key on them."""

    name: str
    socket: Path

    def __new__(cls, name: str, socket: Path) -> HeldKey:
        made = super().__new__(cls, f"held-by-keys:{name}")
        made.name = name
        made.socket = Path(socket)
        return made

    @property
    def base_url(self) -> str:
        return f"http://june-keys/forward/{self.name}"


def held_claude_key(settings) -> HeldKey | None:
    """The Claude key's stand-in when Keys holds it, else None (and the key is read here, as before)."""
    zones = load(settings)
    if zones.keys_socket is None or not zones.claude_key:
        return None
    return HeldKey(zones.claude_key, zones.keys_socket)


def claude_answers_through_keys(key: HeldKey, model: str, version: str) -> tuple[bool, int, bytes]:
    """A one-token message to ``model`` through Keys: (it answered, the HTTP status, the answer's body)."""
    body = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]}
    status, answer = KeysClient(key.socket, timeout=30).forward(key.name, "POST", "/v1/messages", body, {"anthropic-version": version})
    return status == 200, status, answer


@dataclass(frozen=True)
class ZoneState:
    """How one zone is, for ``june doctor`` and the hardening checks. ``problem`` is "" when it is fine."""

    name: str
    answered: bool
    uid: int | None = None
    status: dict | None = None
    problem: str = ""


def keys_state(zones: Zones) -> ZoneState:
    try:
        status, uid = KeysClient(zones.keys_socket, timeout=5).status()
    except KeysError as problem:
        return ZoneState("Keys", False, problem=str(problem))
    return ZoneState("Keys", True, uid, status)


def reader_state(zones: Zones) -> ZoneState:
    from june_keys import wire

    try:
        code, status, uid = wire.call(zones.messages_socket, "GET", "/status", timeout=5)
    except wire.Unreachable:
        return ZoneState("Messages reader", False, problem="The Messages reader doesn't answer.")
    return ZoneState("Messages reader", code == 200, uid, status if isinstance(status, dict) else {})


def same_account(state: ZoneState) -> bool:
    """A zone that answers as Core's own account fences off nothing."""
    return state.uid is not None and state.uid == os.getuid()
