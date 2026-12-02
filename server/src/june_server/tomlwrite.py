"""A small TOML writer, so ``june setup`` can change the config file it reads.

Python reads TOML (``tomllib``) but does not write it. This writes what
``tomllib`` produces: strings, numbers, booleans, dates, lists, tables and
lists of tables. A file is read, changed and written back with ``update_file``,
which keeps every section it was not asked to change. Comments are not kept: the
first time June rewrites a file you wrote by hand, the original is saved next to
it with ``.bak`` added.
"""

from __future__ import annotations

import datetime
import math
import re
import tomllib
from pathlib import Path

from .home import write_private

HEADER = "# Written by june setup. You can edit it by hand, and run june setup again any time.\n"

# In a change set, this removes the key.
DELETE = object()

_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")
_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def _quote(text: str) -> str:
    out = []
    for char in text:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _key(name: str) -> str:
    return name if _BARE_KEY.match(name) else _quote(name)


def _value(value) -> str:
    if isinstance(value, bool):  # before int: bool is an int
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, Path):
        return _quote(str(value))
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):  # a table inside a list
        return "{" + ", ".join(f"{_key(name)} = {_value(item)}" for name, item in value.items()) + "}"
    raise TypeError(f"cannot write {type(value).__name__} as TOML")


def _is_table_list(value) -> bool:
    return isinstance(value, (list, tuple)) and bool(value) and all(isinstance(item, dict) for item in value)


def _write_table(lines: list[str], table: dict, path: tuple[str, ...], entry: bool = False) -> None:
    plain = {name: item for name, item in table.items() if not isinstance(item, dict) and not _is_table_list(item)}
    nested = {name: item for name, item in table.items() if isinstance(item, dict) or _is_table_list(item)}
    # A table with only sub-tables ([machines] holding [machines.gpu]) needs no header of its own.
    if path and (entry or plain or not nested):
        if lines:
            lines.append("")
        dotted = ".".join(_key(part) for part in path)
        lines.append(f"[[{dotted}]]" if entry else f"[{dotted}]")
    for name, item in plain.items():
        lines.append(f"{_key(name)} = {_value(item)}")
    for name, item in nested.items():
        if isinstance(item, dict):
            _write_table(lines, item, (*path, name))
        else:
            for each in item:
                _write_table(lines, each, (*path, name), entry=True)


def dumps(data: dict) -> str:
    """TOML text for ``data``: top-level values first, then one section per table."""
    lines: list[str] = []
    _write_table(lines, data, ())
    return "\n".join(lines) + "\n"


def merge(base: dict, changes: dict) -> dict:
    """``base`` with ``changes`` applied. Tables merge, anything else is replaced; ``DELETE`` removes a key."""
    merged = dict(base)
    for name, change in changes.items():
        if change is DELETE:
            merged.pop(name, None)
        elif isinstance(change, dict) and isinstance(merged.get(name), dict):
            merged[name] = merge(merged[name], change)
        elif isinstance(change, dict):
            merged[name] = merge({}, change)
        else:
            merged[name] = change
    return merged


def read(path: Path) -> dict:
    """The file as a dict; empty if there is no file. Raises ``ValueError`` if it is not valid TOML."""
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as problem:
        raise ValueError(f"{path} is not valid TOML: {problem}") from None


def update_file(path: Path, changes: dict) -> dict:
    """Apply ``changes`` to the TOML file at ``path`` (made if it is not there). Returns the new content."""
    before = read(path)
    after = merge(before, changes)
    text = HEADER + "\n" + dumps(after)
    if path.is_file():
        if path.read_text(encoding="utf-8") == text:
            return after
        backup = path.with_name(path.name + ".bak")
        if not backup.exists():
            write_private(backup, path.read_text(encoding="utf-8"))
    write_private(path, text)
    return after
