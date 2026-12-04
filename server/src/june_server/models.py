"""The shapes in docs/api.md, as Pydantic models.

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
SourceKind = Literal["mail", "chat", "calendar", "note", "photo", "message", "file", "task", "web", "meeting", "app", "activity"]
ActionKind = Literal["open", "draft", "run", "link", "approve", "server"]
CardKind = Literal[
    "home_lab", "promise", "overnight", "reminder", "people", "travel", "money", "other"
]
Moon = Literal["new", "waxing", "full", "waning"]
Role = Literal["you", "june"]
SkillEvent = Literal["new", "used"]
SetBy = Literal["june", "you"]
Origin = Literal["yours", "your_data", "outside"]  # where a wiki fact came from (0.10)
ItemStatus = Literal["ok", "warn"]
ChangeKind = Literal["habit", "style", "skill", "model", "wiki"]
UndoLabel = Literal["Undo", "Remove", "Roll back"]
Where = Literal["local", "cloud"]
MachineRole = Literal["gpu", "server", "mac"]
TaskStatus = Literal["working", "needs_you", "done", "failed"]
ChatAgent = Literal["auto", "local", "claude"]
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
    url: str | None = None  # web sources carry one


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


class Money(Model):
    amount: str  # a decimal string such as "6.75", never a float
    currency: str


class Transaction(Model):
    id: str
    name: str
    amount: Money  # negative is money out
    date: dt.date
    account_id: str
    category: str | None = None


class BalancePoint(Model):
    date: dt.date
    balance: Money


# --- Proposals: things June does only after you approve ----------------------

ProposalKind = Literal["order", "booking", "purchase", "email", "message", "calendar", "reminder", "payment", "other"]
ProposalStatus = Literal["waiting", "approved", "denied", "done", "failed", "expired"]


class ProposalDetail(Model):
    id: str
    label: str
    value: str
    editable: bool  # only these can be changed with PATCH before you decide
    from_note: str | None = None  # this value is in a note from outside that came up, not in your words: its source (issue 534)


Tier = Literal["tap", "auth"]
Grant = Literal["once", "task", "until"]


class Intent(Model):
    """Exactly what a proposal will do, as the phone signs it (contract 0.10). Made by the server, never taken
    from the app. ``expires_at`` is kept as the text that was signed."""

    v: int
    proposal_id: str
    revision: int
    kind: str  # the gate's name for the action, e.g. mail.send
    tier: Tier
    target: str
    origin: str | None = None
    amount: str | None = None
    currency: str | None = None
    digest: str  # SHA-256 hex of GET /proposals/{id}/content
    expires_at: str
    nonce: str
    trigger: Literal["you", "schedule", "app"] | None = None  # left out: you
    source: str | None = None


class ApprovedBy(Model):
    """Who approved a proposal, and with which of the device's keys (``none``: a device without keys, approving unsigned)."""

    device_id: str | None = None
    name: str | None = None
    signed_with: Literal["tap", "auth", "none"] = "none"
    at: IsoTime


class PaymentCard(Model):
    last4: str
    status: Literal["ready", "used", "closed", "declined"]
    closes_at: IsoTime


class PaymentReceipt(Model):
    status: Literal["waiting", "matched", "differs", "none"]
    total: Money | None = None
    source: SourceRef | None = None


class Payment(Model):
    """What pays for a purchase (contract 0.11, Buying)."""

    method: Literal["one_time_card", "by_hand", "saved_card"]
    merchant: str
    limit: Money | None = None
    issuer: str | None = None
    card: PaymentCard | None = None
    charged: Money | None = None
    receipt: PaymentReceipt | None = None


class Proposal(Model):
    id: str
    kind: ProposalKind
    title: str
    summary: str
    details: list[ProposalDetail]
    revision: int  # goes up by one with every change; your decision names the one you saw
    cost: Money | None = None
    pays_from: str | None = None
    can_undo: bool
    expires_at: IsoTime | None = None
    image: ImageRef | None = None
    status: ProposalStatus
    result: str | None = None
    tier: Tier | None = None
    intent: Intent | None = None
    grant_options: list[Grant] | None = None
    # Contract 0.10: June raised it after the task read outside text (the gate's taint). Only ever true; left out otherwise.
    read_outside: bool | None = None
    approved_by: ApprovedBy | None = None
    payment: Payment | None = None  # contract 0.11: a purchase with a one-time card says what pays and what was charged
    # Raised only because a note from outside came up by itself (recalled, or found in June's notes): where it came from.
    # Approved in the app, never from a notification (issue 534).
    outside_note: str | None = None


# --- Card views: what a live card shows beyond text ---------------------------


class MediaView(Model):
    type: Literal["media"] = "media"
    title: str
    artist: str
    image: ImageRef | None = None
    playing: bool
    position_s: int  # where the track was at `position_at`
    position_at: IsoTime
    length_s: int


class TicketView(Model):
    type: Literal["ticket"] = "ticket"
    event: str
    when: IsoTime
    location: str
    seat: str | None = None
    code: str
    code_kind: Literal["qr", "barcode"]


class OrderView(Model):
    type: Literal["order"] = "order"
    merchant: str
    items: list[str]
    steps: list[str]
    step: int  # index into steps
    eta: IsoTime | None = None


class MoneyView(Model):
    type: Literal["money"] = "money"
    account: str
    balance: Money
    series: list[BalancePoint]
    recent: list[Transaction]


class DocFile(Model):
    title: str
    kind: Literal["doc", "sheet", "slides", "pdf", "image", "other"]
    source: SourceRef


class DocsView(Model):
    type: Literal["docs"] = "docs"
    files: list[DocFile]


class PlaceView(Model):
    type: Literal["place"] = "place"
    name: str
    address: str
    rating: float | None = None
    price: str | None = None
    image: ImageRef | None = None
    url: str | None = None


class PhotosView(Model):
    type: Literal["photos"] = "photos"
    images: list[ImageRef]


CardView = Annotated[
    MediaView | TicketView | OrderView | MoneyView | DocsView | PlaceView | PhotosView,
    Field(discriminator="type"),
]


# --- Pairing and status -----------------------------------------------------


Scope = Literal["app", "mcp", "read"]


class DeviceKeys(Body):
    """A device's two public keys: the uncompressed P-256 point, base64url (87 characters)."""

    tap: str = Field(min_length=87, max_length=87, pattern=r"^[A-Za-z0-9_-]+$")
    auth: str = Field(min_length=87, max_length=87, pattern=r"^[A-Za-z0-9_-]+$")


Client = Literal["ios", "web"]


class PairBody(Body):
    code: str = Field(min_length=1, max_length=32)
    device_name: str = Field(min_length=1, max_length=100)
    scope: Scope = "app"
    keys: DeviceKeys | None = None
    client: Client = "ios"  # a browser pairs with "web" and gets a cookie, not a token (contract 0.11)


class PairResult(Model):
    token: str | None = None  # left out for a browser: it gets the session cookie instead
    device_id: str
    scope: Scope
    can_approve: bool
    proposal_id: str | None = None  # the device.add proposal it waits on (never given to a device that waits: it follows nothing)
    waiting: bool | None = None  # true: its token opens nothing but GET /pair until the owner approves it (left out otherwise)


class PairStatus(Model):
    """``GET /pair``: a device's own status, and nothing else (no version, no owner, no other device)."""

    state: Literal["waiting", "approved", "denied", "expired"]
    ends_at: IsoTime  # while it waits, when the wait ends; after, when it ended
    name: str  # as the device sent it
    check_code: str | None = None  # six digits in two groups, made from its own key; a browser has none until it has a passkey


class DevicePasskey(Model):
    """A web device's passkey, as the app shows it: its fingerprint and, when its AAGUID says, where it lives."""

    fingerprint: str
    provider: str | None = None


class Device(Model):
    id: str
    name: str
    scope: Scope
    paired_at: IsoTime
    last_seen_at: IsoTime | None = None
    signs: bool
    can_approve: bool
    this_device: bool | None = None
    proposal_id: str | None = None
    waiting: bool | None = None  # waiting for your OK; the app shows Approve (this proposal) and Remove
    client: Client | None = None  # left out: ios (contract 0.11)
    passkey: DevicePasskey | None = None


_B64 = r"^[A-Za-z0-9_-]+$"


class Assertion(Body):
    """A passkey's answer to ``navigator.credentials.get()``, each part in base64url (contract 0.11, Web client)."""

    credential_id: str = Field(min_length=1, max_length=1400, pattern=_B64)
    authenticator_data: str = Field(min_length=1, max_length=4096, pattern=_B64)
    client_data_json: str = Field(min_length=1, max_length=4096, pattern=_B64)
    signature: str = Field(min_length=1, max_length=1400, pattern=_B64)


class PasskeyBody(Body):
    credential: dict  # RegistrationResponseJSON, checked by web/webauthn.py


class SessionBody(Body):
    assertion: Assertion


class Machine(Model):
    role: MachineRole
    online: bool
    detail: str
    # Set only while the machine is quiet and the server thinks it is asleep, not broken (contract 0.11, The box).
    asleep: bool | None = None
    since: str | None = None  # when it stopped answering: the last time it did
    fix: str | None = None  # one plain line on what to do about it


ModelRole = Literal["main", "fast", "reader"]


class ModelSpeed(Model):
    """How a model did on June's own tool tasks over the last ``days`` days (contract 0.11, The box)."""

    first_word_s: float
    tasks_done: int
    tasks_tried: int
    days: int


class ModelInfo(Model):
    id: str
    where: Where
    ready: bool
    role: ModelRole | None = None  # what June uses the model for
    speed: ModelSpeed | None = None  # left out until the model has tried 10 tasks


class Brain(Model):
    where: Where  # "local": the model at home. "cloud": Claude, through the API
    model: str


class Status(Model):
    version: str
    contract: str | None = None  # the version of docs/api.md the server follows (new in 0.10)
    brain: Brain
    machines: list[Machine]
    models: list[ModelInfo]


# --- Today ------------------------------------------------------------------


StreamFrom = Literal["check_in", "recap", "suggestion", "app", "follow_up", "overnight", "job"]
StreamPriority = Literal["low", "normal", "high"]


class StreamInfo(Model):
    """A card June brought up herself (contract 0.11, "The stream"). ``checked`` says every name, number and date in
    its words is in its sources; when it is false the app draws no action but Keep and Not now."""

    from_: StreamFrom = Field(alias="from")
    priority: StreamPriority = "normal"
    checked: bool
    app: dict | None = None
    note_id: str | None = None
    job_id: str | None = None
    kept: bool | None = None


class Card(Model):
    id: str
    kind: CardKind
    tag: str
    pebble: Pebble
    title: str
    body: str | None = None
    actions: list[Action]
    image: ImageRef | None = None
    view: CardView | None = None
    proposal_id: str | None = None
    sources: list[SourceRef]
    stream: StreamInfo | None = None
    created_at: IsoTime
    thread_id: str | None = None  # the side thread opened from it (contract 0.11)


class BrowserHelp(Model):
    """What June asked you for in the browser, from her ask until you hand it back (issue 410)."""

    reason: Literal["person_check", "one_time_code", "sign_in", "payment", "other"]
    site: str | None = None  # the registered domain where June asked
    host: str | None = None  # and the full host
    done: Literal[True] | None = None  # a person check is gone from the page: the app can offer to give it back
    warning: Literal["password_field", "card_field"] | None = None  # a person check never needs either


class BrowserStatus(Model):
    state: Literal["idle", "working", "needs_you", "yours"]
    url: str | None = None
    title: str | None = None
    site: str | None = None  # the page's registered domain
    host: str | None = None  # and its full host: both shown all the time you have the browser
    note: str | None = None
    help: BrowserHelp | None = None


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


class ThreadLink(Model):
    """A side thread that started from a message, shown under it ("3 replies")."""

    id: str
    title: str
    count: int


class Message(Model):
    id: str
    role: Role
    text: str
    created_at: IsoTime
    where: Where | None = None  # where June's answer ran
    sources: list[SourceRef] | None = None
    report: bool | None = None  # a research task's report (contract 0.11): outside text, with its sources
    proposals: list[Proposal] | None = None
    images: list[ImageRef] | None = None
    memory: list[MemoryRef]
    tools: list[ToolLine]
    skills: list[SkillChip]
    model: str
    # Contract 0.11 (threads.py). Main's messages leave ``thread`` out; ``threads`` is filled in when they're read.
    thread: str | None = None
    threads: list[ThreadLink] | None = None
    steer: bool | None = None  # a steer note June read in the middle of a reply


class ChatBody(Body):
    text: str = ""  # may be empty when there are images
    agent: ChatAgent | None = None
    images: list[str] | None = None  # image ids from POST /uploads
    thread: str | None = None  # left out (or "main"): main (contract 0.11)

    @model_validator(mode="after")
    def _has_something_to_send(self) -> ChatBody:
        if not self.text.strip() and not self.images:
            raise ValueError("Send some text or at least one image")
        return self


# --- Threads, queue and steer (contract 0.11) ---------------------------------

ThreadFromKind = Literal["message", "card"]
SteerStatus = Literal["waiting", "read", "sent", "missed"]


class ThreadFrom(Model):
    kind: ThreadFromKind
    id: str
    title: str


class Thread(Model):
    id: str
    title: str
    from_: ThreadFrom = Field(alias="from")
    created_at: IsoTime
    updated_at: IsoTime
    count: int
    archived: bool | None = None  # left out unless it is


class QueueItem(Model):
    id: str
    text: str
    images: list[ImageRef] | None = None
    created_at: IsoTime
    position: int


class Queue(Model):
    thread: str
    working: bool
    reply_to: str | None = None
    items: list[QueueItem]


class Steer(Model):
    id: str
    text: str
    status: SteerStatus
    at: IsoTime
    message_id: str | None = None


class ThreadFromBody(Body):
    kind: ThreadFromKind
    id: str = Field(min_length=1)


class ThreadBody(Body):
    from_: ThreadFromBody = Field(alias="from")


class ThreadPatch(Body):
    title: str | None = Field(None, min_length=1, max_length=120)
    archived: bool | None = None

    @model_validator(mode="after")
    def _not_blank(self) -> ThreadPatch:
        if self.title is not None and not self.title.strip():
            raise ValueError("title: write a title, or leave it out")
        return self


class SteerBody(Body):
    text: str = Field(min_length=1, max_length=2000)
    thread: str | None = None  # left out: main

    @model_validator(mode="after")
    def _not_blank(self) -> SteerBody:
        if not self.text.strip():
            raise ValueError("text: write the note")
        return self


class TaskSteerBody(Body):
    text: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _not_blank(self) -> TaskSteerBody:
        if not self.text.strip():
            raise ValueError("text: write the note")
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
    origin: Origin | None = None  # left out for a fact from before June kept track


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
    on_map: bool | None = None  # true: the page is also a Place (0.12), so a map doesn't draw it twice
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


class Place(Model):
    """A place with a page and a spot on the map (0.12). Coordinates are rounded to three decimals and stay home."""

    id: str
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    count: int
    last_seen: IsoTime
    page_id: str


class Places(Model):
    places: list[Place]


# --- Learned ----------------------------------------------------------------


class Change(Model):
    id: str
    kind: ChangeKind
    text: str
    undo_label: UndoLabel


# --- Profile and instructions (0.11) ----------------------------------------


class PinnedText(Model):
    text: str
    max: int
    origin: Origin = "yours"  # always: they change only by the owner's hand
    updated_at: IsoTime | None = None


class Pinned(Model):
    profile: PinnedText
    instructions: PinnedText
    proposals: list[Proposal] | None = None  # the pinned.write proposals waiting


class PinnedPatch(Body):
    profile: str | None = None
    instructions: str | None = None


class Score(Model):
    before: int
    after: int
    questions: int


class Signals(Model):
    """How much you taught June that day, by kind."""

    edits: int
    ratings: int
    chats: int
    approvals: int


class VoiceCount(Model):
    """How often June sounded like a bot that day, by the check in voice.py."""

    checked: int  # replies, cards and drafts looked at
    flagged: int  # how many failed
    rewritten: int  # how many were rewritten before sending
    # The same check on the night's test set. Left out until there is one.
    test_flagged: int | None = None
    test_questions: int | None = None


class DraftEditScore(Model):
    percent: int = Field(ge=0, le=100)
    drafts: int = Field(gt=0)


class Night(Model):
    date: dt.date
    pebble: Pebble
    note: str
    signals: Signals | None = None
    voice: VoiceCount | None = None
    changes: list[Change]
    score: Score | None = None
    draft_edit_score: DraftEditScore | None = None


StyleScope = Literal["general", "place", "person"]


class StyleItem(Model):
    id: str
    text: str
    scope: StyleScope
    label: str | None = None
    status: Literal["learned", "fixed", "hidden"] = "learned"


class StyleDecision(Body):
    decision: Literal["fix", "hide"]
    text: str | None = Field(default=None, max_length=240)


class StyleChoice(Model):
    id: str
    text: str


class StyleCheck(Model):
    id: str
    choices: tuple[StyleChoice, StyleChoice]


class StyleAnswer(Body):
    choice_id: str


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
    # While the task waits for you in June's browser (issue 410): what it waits for, and when it stops waiting.
    waiting_for: Literal["browser"] | None = None
    until: IsoTime | None = None


class TaskBody(Body):
    title: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    images: list[str] | None = None  # image ids from POST /uploads


class DecisionBody(Body):
    decision: Literal["approve", "deny"]


# --- Setup ------------------------------------------------------------------

SourceId = Literal["mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes"]
PhoneSource = Literal["calendar", "contacts", "photos", "health", "location", "reminders"]


ConnectorMode = Literal["read_only", "ask"]


class ConnectorAccount(Model):
    """One sign-in of a connector (contract 0.11)."""

    id: str
    label: str
    mode: ConnectorMode
    status: Literal["on", "connecting", "needs_sign_in", "error"]
    detail: str | None = None
    token_can_write: bool | None = None  # its key can write even in read_only: the service has no read-only scopes


class Source(Model):
    id: str
    name: str
    where: Literal["server", "phone", "mac"]
    status: Literal["off", "connecting", "on", "error"]
    detail: str | None = None
    items: int | None = None
    kind: Literal["meetings", "connector"] | None = None
    space: Literal["work"] | None = None
    suggested: bool | None = None  # a connector June suggests (see connector_suggest)
    why: str | None = None  # one line on why
    does: str | None = None  # one line on what June can do with a connector
    mode: ConnectorMode | None = None  # a connector: whether June may change things through it (the stricter of it and its accounts)
    accounts: list[ConnectorAccount] | None = None  # a connector signed in more than once


class Phase(Model):
    id: Literal["recent", "history", "ongoing", "forgetting"]
    label: str
    status: Literal["waiting", "running", "done"]


class Progress(Model):
    items_read: int
    items_total: int | None = None
    pages_made: int
    eta_minutes: int | None = None


class Setup(Model):
    stage: Literal["connect", "reading", "review", "done"]
    sources: list[Source]
    phases: list[Phase]
    progress: Progress


class ConnectResult(Model):
    next: Literal["done", "open_url", "on_phone", "on_mac"]
    url: str | None = None


class ConnectBody(Body):
    allow_changes: bool = False  # off: the account starts read only and signs in with read scopes alone


class AccountBody(ConnectBody):
    label: str | None = Field(default=None, max_length=40)


class AccountPatch(Body):
    label: str | None = Field(default=None, max_length=40)
    mode: ConnectorMode | None = None


class SourcePatch(Body):
    mode: ConnectorMode


class OAuthCallbackBody(Body):
    state: str = Field(min_length=1, max_length=512)
    code: str | None = Field(default=None, max_length=4096)
    error: str | None = Field(default=None, max_length=200)


class IngestItem(Body):
    id: str = Field(min_length=1)  # stable on the phone; sending it again updates it
    kind: Literal["event", "contact", "photo", "workout", "visit", "reminder"]
    at: dt.datetime | None = None  # when it happened; a contact has no time
    deleted: bool | None = None  # true: it was deleted on the phone
    title: str | None = None
    text: str | None = None
    place: str | None = None
    people: list[str] | None = None
    image_id: str | None = None
    data: dict | None = None


# --- On the phone (contract 0.9) -------------------------------------------

Priority = Literal["none", "low", "medium", "high"]


class PhoneReminder(Model):
    title: str
    list: str | None = None  # a Reminders list by name; without it the default list
    due: str | None = None  # "2026-12-03", or "2026-12-03T09:00:00-05:00"
    notes: str | None = None
    priority: Priority | None = None
    external_id: str | None = None  # the reminder's identifier on the phone (reminder_done, reminder_remove)


class PhoneTask(Model):
    id: str
    kind: Literal["reminder_add", "reminder_done", "reminder_remove"]
    created_at: IsoTime
    reminder: PhoneReminder


class PhoneTaskReport(Body):
    status: Literal["done", "failed"]
    external_id: str | None = Field(default=None, max_length=200)
    error: str | None = Field(default=None, max_length=500)


class IngestBody(Body):
    source: PhoneSource
    # Each item is checked on its own, so one bad item does not sink the batch.
    items: list[dict] = Field(max_length=500)


class Refused(Model):
    id: str
    reason: Literal["invalid", "too_big", "unknown_image"]


class IngestResult(Model):
    accepted: int
    refused: list[Refused] | None = None


class Question(Model):
    id: str
    text: str
    choices: list[str] | None = None


class AnswerBody(Body):
    answer: str = Field(min_length=1)


class ProfileItem(Model):
    id: str
    text: str
    kind: Literal["person", "place", "routine", "preference", "project", "other"]
    source: SourceRef | None = None
    page_id: str | None = None  # the wiki page it came from
    status: Literal["new", "confirmed", "fixed", "hidden"]


class ProfileDecision(Body):
    decision: Literal["confirm", "hide", "fix"]
    text: str | None = None


# --- Proposals and drafts (requests) ------------------------------------------


class ProposalEdit(Body):
    detail_id: str
    value: str


class ProposalEdits(Body):
    edits: list[ProposalEdit] = Field(min_length=1)


class ProposalDecision(Body):
    decision: Literal["approve", "deny"]
    revision: int  # the revision you were looking at
    signature: str | None = Field(default=None, max_length=200)  # r | s over the signed bytes, base64url
    signed_with: Tier | None = None
    grant: Grant | None = None  # left out: once
    grant_until: str | None = Field(default=None, max_length=40)  # kept as sent: it is in the signed bytes
    grant_cap: str | None = Field(default=None, max_length=40)
    assertion: Assertion | None = None  # a web device's passkey, in place of signature (contract 0.11)


class DraftSaved(Model):
    """A copy of an email draft is in the owner's own Drafts folder (contract 0.11)."""

    folder: str
    at: IsoTime


class Draft(Model):
    id: str
    kind: Literal["email", "message", "post", "note"]
    to: list[str] | None = None
    subject: str | None = None
    text: str
    updated_at: IsoTime
    style_note: str | None = None
    saved: DraftSaved | None = None  # kept with the draft
    can_send: bool | None = None  # set when it is shown (``State.styled_draft``), never kept
    style_thread: str = Field(default="", exclude=True)
    style_place: str = Field(default="", exclude=True)


class DraftPatch(Body):
    text: str | None = None
    subject: str | None = None
    to: list[str] | None = None


# --- Privacy ----------------------------------------------------------------

CloudUse = Literal["never", "ask", "allowed"]


class Remembered(Model):
    """A "don't ask again" you gave. Take it back with DELETE /consents/{id}."""

    id: str
    agent: str
    shares: list[str]
    at: IsoTime


class Space(Model):
    id: Literal["work"]
    label: str
    cloud: CloudUse
    keep_action_items: bool
    sources: list[str]


class Privacy(Model):
    cloud: CloudUse
    never_send: list[str]
    remembered: list[Remembered]
    spaces: list[Space] | None = None
    proposal: Proposal | None = None  # in the answer to a change: the part of it that waits for your key


class SpacePatch(Body):
    id: str
    cloud: CloudUse | None = None
    keep_action_items: bool | None = None


class PrivacyPatch(Body):
    cloud: CloudUse | None = None
    never_send: list[str] | None = None
    spaces: list[SpacePatch] | None = None


class ConsentBody(Body):
    allow: bool
    remember: bool = False


# --- Meetings ---------------------------------------------------------------


class Person(Model):
    name: str
    page_id: str | None = None


class MeetingDoc(Model):
    title: str
    source: SourceRef


class Prep(Model):
    summary: str
    docs: list[MeetingDoc]
    open_items: list[str]


class Owed(Model):
    text: str
    due: dt.date | None = None
    to: str | None = None


class NoteItem(Model):
    """One thing in the notes, with where in the recording it was said (new in 0.11)."""

    kind: Literal["decision", "action", "owed", "point"]
    text: str
    at_s: int | None = None  # seconds from the start of the recording
    who: str | None = None
    quote: str | None = None


class Notes(Model):
    summary: str
    decisions: list[str]
    action_items: list[str]
    owed: list[Owed] | None = None
    items: list[NoteItem] | None = None


class MeetingService(Model):
    source_id: str
    name: str
    url: str | None = None


class MeetingProgress(Model):
    """Where a recording is on its way to notes (new in 0.11)."""

    stage: Literal["uploading", "transcribing", "writing", "done", "failed"]
    percent: int | None = None
    detail: str | None = None


class Upload(Model):
    """A recording sent in parts (new in 0.11)."""

    id: str
    part_size: int
    parts: list[int]  # the numbers of the parts that arrived
    bytes: int
    expires_at: IsoTime


class TranscriptSegment(Model):
    at_s: int
    until_s: int
    who: str | None = None
    text: str


class Transcript(Model):
    meeting_id: str
    segments: list[TranscriptSegment]


class Meeting(Model):
    id: str
    title: str
    starts_at: IsoTime
    ends_at: IsoTime
    location: str | None = None
    people: list[Person]
    prep: Prep | None = None
    notes: Notes | None = None
    recording: Literal["none", "processing", "done"]
    space: Literal["work"] | None = None
    service: MeetingService | None = None
    progress: MeetingProgress | None = None


class NewMeeting(Body):
    title: str | None = None
    starts_at: dt.datetime | None = None


class UploadStart(Body):
    content_type: str


class UploadDone(Body):
    parts: int
    sha256: str


# --- Money (read-only) --------------------------------------------------------


class Account(Model):
    id: str
    name: str
    kind: Literal["checking", "savings", "card", "other"]
    balance: Money
    as_of: IsoTime


class MoneyOverview(Model):
    accounts: list[Account]
    series: list[BalancePoint]
    recent: list[Transaction]


def dump(model: BaseModel) -> dict:
    """A model as the JSON the contract describes."""
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)
