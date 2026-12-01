"""The shapes in docs/api.md v0.2, as Pydantic models.

Rules that hold for every response:

- keys are snake_case, ids are strings;
- times are ISO 8601 with a numeric offset and no fractional seconds
  (``2026-11-30T07:45:00-05:00``), so strict ISO parsers accept them;
- a field the contract marks optional (``?``) is left out when it has no value.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator


def iso(moment: dt.datetime) -> str:
    """ISO 8601 with offset, to the second."""
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.replace(microsecond=0).isoformat()


IsoTime = Annotated[dt.datetime, PlainSerializer(iso, return_type=str)]

Pebble = Literal["clay", "ochre", "sage", "mist", "lilac"]
SourceKind = Literal["mail", "chat", "calendar", "note", "photo", "message", "file", "task"]
ActionKind = Literal["open", "draft", "run", "link"]
CardKind = Literal[
    "home_lab", "promise", "overnight", "reminder", "people", "travel", "money", "other"
]
Moon = Literal["new", "waxing", "full", "waning"]
Role = Literal["you", "june"]
SkillEvent = Literal["new", "used"]
SetBy = Literal["june", "you"]
ItemStatus = Literal["ok", "warn"]
ChangeKind = Literal["habit", "style", "skill", "model", "wiki"]
UndoLabel = Literal["Undo", "Remove", "Roll back"]
Where = Literal["local", "cloud"]
MachineRole = Literal["gpu", "server", "mac"]
TaskStatus = Literal["working", "needs_you", "done", "failed"]
ChatAgent = Literal["local", "claude"]
Rating = Literal["up", "down"]


class Model(BaseModel):
    """Base for responses."""

    model_config = ConfigDict(populate_by_name=True)


class Body(BaseModel):
    """Base for request bodies. Unknown keys are ignored, so a newer app
    can talk to an older server."""

    model_config = ConfigDict(extra="ignore")


# --- Shared types -----------------------------------------------------------


class SourceRef(Model):
    kind: SourceKind
    id: str
    title: str
    at: IsoTime


class ImageRef(Model):
    id: str
    width: int  # of the full image, in pixels
    height: int
    alt: str | None = None  # left out until June has described the image


class MemoryRef(Model):
    page_id: str
    title: str
    date: dt.date


class Action(Model):
    id: str
    label: str
    kind: ActionKind
    target: str


# --- Pairing and status -----------------------------------------------------


class PairBody(Body):
    code: str = Field(min_length=1, max_length=32)
    device_name: str = Field(min_length=1, max_length=100)


class PairResult(Model):
    token: str


class Machine(Model):
    role: MachineRole
    online: bool
    detail: str


class ModelInfo(Model):
    id: str
    where: Where
    ready: bool


class Status(Model):
    version: str
    machines: list[Machine]
    models: list[ModelInfo]


# --- Today ------------------------------------------------------------------


class Card(Model):
    id: str
    kind: CardKind
    tag: str
    pebble: Pebble
    title: str
    body: str | None = None
    actions: list[Action]
    image: ImageRef | None = None
    sources: list[SourceRef]
    created_at: IsoTime


class Today(Model):
    date: dt.date
    greeting: str
    summary: str
    cards: list[Card]


class FeedbackBody(Body):
    target_type: Literal["card", "message"]
    target_id: str = Field(min_length=1)
    rating: Rating | None  # required key; null clears the rating


# --- Days -------------------------------------------------------------------


class DayEntry(Model):
    time: str  # "07:45"
    text: str
    source: SourceRef | None = None
    ink: Pebble


class DayNext(Model):
    time: str | None = None
    text: str


class Mood(Model):
    label: str
    pebble: Pebble


class DayPage(Model):
    date: dt.date
    weekday: str
    moon: Moon
    entries: list[DayEntry]
    next: list[DayNext]
    photos: list[ImageRef] | None = None
    mood: Mood | None = None
    note: str


class DaySummary(Model):
    date: dt.date
    entry_count: int
    mood: Pebble | None = None


# --- Chat -------------------------------------------------------------------


class ToolLine(Model):
    summary: str


class SkillChip(Model):
    name: str
    event: SkillEvent


class Message(Model):
    id: str
    role: Role
    text: str
    created_at: IsoTime
    images: list[ImageRef] | None = None
    memory: list[MemoryRef]
    tools: list[ToolLine]
    skills: list[SkillChip]
    model: str


class ChatBody(Body):
    text: str = ""  # may be empty when there are images
    agent: ChatAgent | None = None
    images: list[str] | None = None  # image ids from POST /uploads

    @model_validator(mode="after")
    def _has_something_to_send(self) -> ChatBody:
        if not self.text.strip() and not self.images:
            raise ValueError("Send some text or at least one image")
        return self


# --- Wiki -------------------------------------------------------------------


class PageSummary(Model):
    id: str
    title: str
    summary: str
    updated_at: IsoTime
    link_count: int


class Fact(Model):
    id: str
    date: dt.date
    text: str
    image: ImageRef | None = None
    source: SourceRef | None = None
    set_by: SetBy


class HistoryItem(Model):
    date: dt.date
    text: str
    replaced_by: str | None = None  # id of the fact that replaced this one


class PageLink(Model):
    id: str
    title: str


class Page(Model):
    id: str
    title: str
    summary: str
    images: list[ImageRef] | None = None
    facts: list[Fact]
    history: list[HistoryItem]
    links: list[PageLink]
    updated_at: IsoTime


class NewFact(Body):
    text: str = Field(min_length=1)
    date: dt.date | None = None
    image_id: str | None = None


class PagePatch(Body):
    summary: str | None = None
    add_facts: list[NewFact] | None = None
    remove_fact_ids: list[str] | None = None
    add_image_ids: list[str] | None = None
    remove_image_ids: list[str] | None = None


# --- Map --------------------------------------------------------------------

Unit = Annotated[float, Field(ge=0.0, le=1.0)]


class BoardItem(Model):
    page_id: str
    title: str
    subtitle: str
    status: ItemStatus | None = None
    image: ImageRef | None = None
    x: Unit
    y: Unit


class BoardLink(Model):
    from_: str = Field(alias="from")
    to: str


class BoardNote(Model):
    text: str
    x: Unit
    y: Unit


class Board(Model):
    id: str
    title: str
    pebble: Pebble
    count: int
    items: list[BoardItem]
    links: list[BoardLink]
    notes: list[BoardNote]


class Map(Model):
    boards: list[Board]


# --- Learned ----------------------------------------------------------------


class Change(Model):
    id: str
    kind: ChangeKind
    text: str
    undo_label: UndoLabel


class Score(Model):
    before: int
    after: int
    questions: int


class Night(Model):
    date: dt.date
    pebble: Pebble
    note: str
    changes: list[Change]
    score: Score | None = None


# --- Desk -------------------------------------------------------------------


class Agent(Model):
    id: str
    name: str
    model: str
    where: Where
    ready: bool


class Task(Model):
    id: str
    title: str
    agent_id: str
    status: TaskStatus
    updated_at: IsoTime


class TaskBody(Body):
    title: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    images: list[str] | None = None  # image ids from POST /uploads


class DecisionBody(Body):
    decision: Literal["approve", "deny"]


def dump(model: BaseModel) -> dict:
    """A model as the JSON the contract describes."""
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)
