"""Type checks for the settings: a value of the wrong type is refused, never converted.

A settings class that carries ``@typed("[section]")`` (above ``@dataclass``) checks every value it is given
against the type of its field, before anything else runs: a switch is only ever TOML's own ``true`` or
``false`` (so a quoted ``"false"`` can't switch anything on), an ``int`` is a whole number and a ``float`` a
finite number (neither is text or ``true``), text is text and a list is a list of text. It holds for the config file and for a class built in
code, so a new field is checked the day it is added. ``test_config_switches.py`` fails for a settings class
without the decorator and for a field type nobody wrote a check for.

A refusal is a ``ConfigError``: one plain line that names the section, the key and what it accepts.
"""

from __future__ import annotations

import dataclasses
import functools
import inspect
import math
from pathlib import Path


class ConfigError(ValueError):
    """The settings can't be used. The message is one plain line, safe to show: it never repeats a text value."""


# The field types that are checked. A field of any other type is built by its own class (a list of tables).
CHECKED = ("bool", "int", "float", "str", "Path", "tuple[str, ...]", "tuple[str, str]")

_SPELLED_SWITCH = {"true", "false", "yes", "no", "on", "off", "1", "0"}


def kind_of(annotation) -> str:
    """The field's type as text, whether the module uses ``from __future__ import annotations`` or not."""
    if isinstance(annotation, str):
        return annotation
    return annotation.__name__ if isinstance(annotation, type) else str(annotation)


def _found(value) -> str:
    """What was found, for the message: a switch spelled as text (the usual slip) is shown, no other text is."""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return repr(value) if value.strip().lower() in _SPELLED_SWITCH else "text"
    return "a list" if isinstance(value, (list, tuple)) else "a table" if isinstance(value, dict) else type(value).__name__


def check_value(label: str, key: str, kind: str, value, minimum: int | None = None, maximum: int | None = None) -> None:
    """Raise ``ConfigError`` unless ``value`` is what a field of type ``kind`` takes. Other kinds are not checked."""
    where = f"{label} {key}"
    if kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{where} accepts only true or false, without quotes. Found {_found(value)}.")
    elif kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where} accepts only a whole number, without quotes. Found {_found(value)}.")
        if minimum is not None and value < minimum or maximum is not None and value > maximum:
            if minimum is not None and maximum is not None:
                accepts = f"a whole number from {minimum} to {maximum}"
            elif minimum is not None:
                accepts = f"a whole number of {minimum} or more"
            else:
                accepts = f"a whole number of {maximum} or less"
            raise ConfigError(f"{where} accepts {accepts}. Found {value}.")
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or isinstance(value, float) and not math.isfinite(value):
            raise ConfigError(f"{where} accepts only a number, without quotes. Found {_found(value)}.")
        if minimum is not None and value < minimum or maximum is not None and value > maximum:
            if minimum is not None and maximum is not None:
                accepts = f"a number from {minimum} to {maximum}"
            elif minimum is not None:
                accepts = f"a number of {minimum} or more"
            else:
                accepts = f"a number of {maximum} or less"
            raise ConfigError(f"{where} accepts {accepts}. Found {value}.")
    elif kind == "str":
        if not isinstance(value, str):
            raise ConfigError(f"{where} accepts only text, in quotes. Found {_found(value)}.")
    elif kind == "Path":
        if not isinstance(value, (str, Path)):
            raise ConfigError(f"{where} accepts only a path as text, in quotes. Found {_found(value)}.")
    elif kind in ("tuple[str, ...]", "tuple[str, str]"):
        if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
            raise ConfigError(f'{where} accepts only a list of text, like ["one", "two"]. Found {_found(value)}.')


def specs(cls) -> dict[str, tuple[str, int | None, int | None]]:
    """For each field of a settings class: its checked type and the smallest and largest whole number it takes."""
    return {
        field.name: (kind_of(field.type), field.metadata.get("min"), field.metadata.get("max"))
        for field in dataclasses.fields(cls)
    }


def check_table(cls, values: dict) -> None:
    """Check a table read from the config file against the class that will hold it, before it is converted."""
    for key, (kind, low, high) in specs(cls).items():
        if key in values:
            check_value(cls.__config_label__, key, kind, values[key], low, high)


def typed(label: str):
    """Make a dataclass check each value it is given. ``label`` names it in messages: ``"[privacy]"``."""

    def wrap(cls):
        fields = specs(cls)
        original = cls.__init__
        signature = inspect.signature(original)

        @functools.wraps(original)
        def __init__(self, *args, **kwargs):
            for key, value in list(signature.bind_partial(self, *args, **kwargs).arguments.items())[1:]:
                kind, low, high = fields[key]
                check_value(label, key, kind, value, low, high)
            original(self, *args, **kwargs)

        cls.__init__ = __init__
        cls.__config_label__ = label
        return cls

    return wrap
