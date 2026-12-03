"""The blocks an app is drawn from (contract 0.9, "Apps"), and the checks on what an app sends.

An app's code is written by a model, so nothing it prints is trusted: every block is checked against
the contract here, one at a time. A block that doesn't fit is dropped (the others still show), there
are at most 200, and all text is plain. ``stats`` holds 1 to 3 items, a ``progress`` has a ``max``
above zero, a ``choice`` field has choices, and so on.

Forms are checked again when one is sent: the phone sends strings as typed, and the server decides
whether they fit the field (``money`` as a decimal, ``date`` as YYYY-MM-DD, ``toggle`` as "true" or
"false", ``choice`` as one of the choices). A bad value is a 422 that names the field.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, field_validator, model_validator

from .errors import ApiError
from .models import IsoTime, Model, Pebble, Proposal

log = logging.getLogger("june.apps")

MOST_BLOCKS = 200
MOST_LIST_ITEMS = 100
MOST_TABLE_ROWS = 100
MOST_POINTS = 200
MOST_FIELDS = 12
MOST_CHOICES = 40

Tone = Literal["neutral", "good", "warn", "bad"]
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁠﻿]")


def plain(value: Any) -> str:
    """Plain text: numbers become text, control and direction-changing characters go, ends are trimmed."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("expected text")
    if isinstance(value, float) and value != value:  # NaN
        raise ValueError("expected text")
    text = unicodedata.normalize("NFC", str(value))
    return _CONTROL.sub("", text).strip()


def _plain_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = plain(value)
    return text or None


def text_of(most: int, least: int = 1):
    return Annotated[str, BeforeValidator(plain), StringConstraints(min_length=least, max_length=most)]


def maybe_text(most: int):
    """Optional text: left out, null or empty all mean nothing."""

    def short(value: str | None) -> str | None:
        if value is not None and len(value) > most:
            raise ValueError(f"at most {most} characters")
        return value

    return Annotated[str | None, BeforeValidator(_plain_or_none), AfterValidator(short)]


Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
# Ids end up in a URL path (an action) or in a form (a field), so they stay short and plain.
Ident = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]


class _Block(BaseModel):
    # Unknown keys are ignored: a block holds what the contract names and nothing else.
    model_config = ConfigDict(extra="ignore")


class Heading(_Block):
    type: Literal["heading"]
    text: text_of(200)


class Para(_Block):
    type: Literal["text"]
    text: text_of(2000)
    style: Literal["body", "caption"] | None = None


class Stat(_Block):
    label: text_of(60)
    value: text_of(60)
    detail: maybe_text(80) = None
    tone: Tone | None = None


class Stats(_Block):
    type: Literal["stats"]
    items: Annotated[list[Stat], Field(min_length=1, max_length=3)]


class Progress(_Block):
    type: Literal["progress"]
    label: text_of(80)
    value: Number
    max: Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]
    detail: maybe_text(120) = None
    tone: Tone | None = None


class Row(_Block):
    title: text_of(120)
    detail: maybe_text(200) = None
    value: maybe_text(60) = None
    tone: Tone | None = None
    action_id: Ident | None = None


class Rows(_Block):
    type: Literal["list"]
    items: Annotated[list[Row], Field(max_length=MOST_LIST_ITEMS)]
    empty: maybe_text(120) = None


class Table(_Block):
    type: Literal["table"]
    columns: Annotated[list[text_of(60)], Field(min_length=1, max_length=8)]
    rows: Annotated[list[list[text_of(120, least=0)]], Field(max_length=MOST_TABLE_ROWS)]

    @model_validator(mode="after")
    def _rows_fit_the_columns(self) -> Table:
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("every row needs one cell per column")
        return self


class Point(_Block):
    label: text_of(40)
    value: Number


class Chart(_Block):
    type: Literal["chart"]
    kind: Literal["bar", "line"]
    points: Annotated[list[Point], Field(min_length=1, max_length=MOST_POINTS)]
    unit: maybe_text(8) = None


FieldKind = Literal["text", "number", "money", "date", "choice", "toggle"]


class FormField(_Block):
    id: Ident
    label: text_of(60)
    kind: FieldKind
    choices: Annotated[list[text_of(60)], Field(min_length=1, max_length=MOST_CHOICES)] | None = None
    value: maybe_text(200) = None
    required: bool | None = None

    @model_validator(mode="after")
    def _a_choice_has_choices(self) -> FormField:
        if (self.kind == "choice") != (self.choices is not None):
            raise ValueError("choices go with the choice kind, and only with it")
        return self


class Submit(_Block):
    action_id: Ident
    label: text_of(30)


class Form(_Block):
    type: Literal["form"]
    id: Ident
    fields: Annotated[list[FormField], Field(min_length=1, max_length=MOST_FIELDS)]
    submit: Submit

    @field_validator("fields")
    @classmethod
    def _field_ids_differ(cls, fields: list[FormField]) -> list[FormField]:
        if len({field.id for field in fields}) != len(fields):
            raise ValueError("two fields share an id")
        return fields


class Button(_Block):
    action_id: Ident
    label: text_of(40)
    style: Literal["primary", "plain", "destructive"] | None = None


class Buttons(_Block):
    type: Literal["buttons"]
    items: Annotated[list[Button], Field(min_length=1, max_length=8)]


class Divider(_Block):
    type: Literal["divider"]


Block = Annotated[
    Heading | Para | Stats | Progress | Rows | Table | Chart | Form | Buttons | Divider,
    Field(discriminator="type"),
]
_BLOCK = TypeAdapter(Block)


def _needs(block) -> dict[str, tuple | None]:
    """What each action a block offers takes: nothing for a tap (a button, a list row), the fields for a form's submit."""
    if isinstance(block, Form):
        fields = tuple((f.id, f.kind, tuple(f.choices or ()), bool(f.required)) for f in block.fields)
        return {block.submit.action_id: fields}
    if isinstance(block, Buttons):
        return {item.action_id: None for item in block.items}
    if isinstance(block, Rows):
        return {item.action_id: None for item in block.items if item.action_id}
    return {}


def clean_blocks(raw: Any) -> tuple[list[dict], int]:
    """The blocks that fit the contract, as plain dicts, and how many were dropped.

    Blocks come out in the order they went in, at most 200. A block of an unknown type, or one
    with a field that doesn't fit, is dropped on its own. One action id takes one kind of input:
    a tap and a form can't share it, and neither can two forms with different fields (or a field
    that is required in one and not in the other), or a button would ask for values it has no way
    to send. The block that comes second is the one dropped. Two forms can't share an id either.
    """
    if not isinstance(raw, list):
        raise ValueError("blocks must be a list")
    kept: list[dict] = []
    dropped = 0
    form_ids: set[str] = set()
    takes: dict[str, tuple | None] = {}
    for item in raw:
        if len(kept) >= MOST_BLOCKS:
            dropped += 1
            continue
        try:
            block = _BLOCK.validate_python(item)
        except ValidationError:
            dropped += 1
            continue
        needs = _needs(block)
        if any(name in takes and takes[name] != need for name, need in needs.items()) or (isinstance(block, Form) and block.id in form_ids):
            dropped += 1
            continue
        if isinstance(block, Form):
            form_ids.add(block.id)
        takes.update(needs)
        kept.append(block.model_dump(mode="json", exclude_none=True))
    if dropped:
        log.warning("Dropped %d block(s) that didn't fit the contract", dropped)
    return kept, dropped


def actions_in(blocks: list[dict]) -> dict[str, dict | None]:
    """The actions a view offers: each action id with the form that sends it (or None for a tap)."""
    found: dict[str, dict | None] = {}
    for block in blocks:
        kind = block.get("type")
        if kind == "form":
            found[block["submit"]["action_id"]] = block
    for block in blocks:
        kind = block.get("type")
        if kind == "list":
            for item in block["items"]:
                if item.get("action_id"):
                    found.setdefault(item["action_id"], None)
        elif kind == "buttons":
            for item in block["items"]:
                found.setdefault(item["action_id"], None)
    return found


# --- what a form sends ---------------------------------------------------------------------------

_MONEY = re.compile(r"^-?\d{1,12}(\.\d{1,2})?$")
_NUMBER = re.compile(r"^-?\d{1,15}(\.\d{1,10})?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MOST_TEXT_VALUE = 500


def _invalid(message: str, field: str) -> ApiError:
    return ApiError(422, "invalid_request", message, field=field)


def _missing(kind: str, label: str) -> str:
    return {"money": "Enter an amount", "number": "Enter a number", "date": "Enter a date", "choice": f"Choose {label}"}.get(
        kind, f"Enter {label}"
    )


def check_values(form: dict | None, values: dict[str, Any] | None) -> dict[str, str]:
    """What the phone sent for a form, checked against its fields. Returns the values to give the app.

    A tap with no form takes no values. Every field of the form that has a value is checked by its
    kind; a required field that is empty, or a value for a field the form doesn't have, is a 422
    that names the field."""
    values = values or {}
    if form is None:
        for name in values:
            raise _invalid("This takes no values", name)
        return {}
    fields = {field["id"]: field for field in form["fields"]}
    for name, raw in values.items():
        if name not in fields:
            raise _invalid("This form has no such field", name)
        if not isinstance(raw, str):  # a form sends text, as typed: a number or a true here is a mistake, and it names the field
            raise _invalid("Send this as text", name)
    checked: dict[str, str] = {}
    for field in form["fields"]:
        name, label, kind = field["id"], field["label"].lower(), field["kind"]
        raw = values.get(name)
        value = plain(raw) if raw is not None else ""
        if not value:
            if field.get("required"):
                raise _invalid(_missing(kind, label), name)
            if raw is not None:
                checked[name] = ""
            continue
        if kind == "text":
            if len(value) > MOST_TEXT_VALUE:
                raise _invalid(f"{field['label']} is too long", name)
        elif kind == "money":
            if not _MONEY.match(value):
                raise _invalid("Enter an amount like 12.50", name)
        elif kind == "number":
            if not _NUMBER.match(value):
                raise _invalid(f"{field['label']} must be a number", name)
        elif kind == "date":
            if not _DATE.match(value):
                raise _invalid("Enter a date like 2026-12-31", name)
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                raise _invalid("Enter a real date like 2026-12-31", name) from None
        elif kind == "choice":
            if value not in field["choices"]:
                raise _invalid("Choose one of the options", name)
        elif kind == "toggle":
            if value not in ("true", "false"):
                raise _invalid(f"{field['label']} must be on or off", name)
        checked[name] = value
    return checked


def money_of(value: str) -> Decimal | None:
    """A decimal from a string, or None. For the tests and for code that reads a checked ``money`` value."""
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


# --- what the routes send ------------------------------------------------------------------------


# 0.11 adds the last four, for installed packages (``app_packages``): see Packages.status.
AppStatus = Literal["ready", "suggested", "needs_sign_in", "paused", "withdrawn", "needs_workroom"]


class AppSummary(Model):
    id: str
    title: str
    pebble: Pebble
    status: AppStatus = "ready"  # `suggested`: June made it and offers it; it isn't yours until you keep it
    summary: str | None = None
    why: str | None = None  # one line: why June made it, or what she wants to change
    proposal_id: str | None = None  # the proposal that keeps it (or makes the change) when you approve
    updated_at: IsoTime
    # 0.11, an installed package's (Packages.summary); a 0.9 app leaves them out.
    parts: list[str] | None = None
    publisher: str | None = None
    version: str | None = None
    from_: Literal["june", "catalog", "outside"] | None = Field(default=None, alias="from")


class AppView(Model):
    id: str
    title: str
    pebble: Pebble
    status: AppStatus = "ready"
    updated_at: IsoTime
    blocks: list[dict]  # already checked by ``clean_blocks``
    problem: str | None = None  # the app couldn't run: these blocks are the last good ones
    why: str | None = None
    proposal_id: str | None = None
    about: dict | None = None  # 0.11: an installed package's AppAbout (Packages.about); a 0.9 app has none


class ActionResult(Model):
    view: AppView
    message: str | None = None
    proposal: Proposal | None = None  # kept for later: an app can't propose anything yet


class ActionBody(BaseModel):
    """The body of an action. Unknown keys are ignored, like every request body."""

    model_config = ConfigDict(extra="ignore")
    values: dict[str, Any] | None = None  # strings, as typed; checked against the form so a bad one names its field
