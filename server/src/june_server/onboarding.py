"""Setup: the sources June reads, items sent from the phone, the first-run
questions, and the review of what June learned about you.

With sample data (no config file), nothing is read for real: connecting a
source changes its status, and the questions and profile items are invented.

On a real home server (a config file was loaded), every source starts off,
except phone sources whose items were already imported. Those come back on
with their real count. Sources the server can't read yet say so instead of
pretending to connect, and there are no invented questions or profile items.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time

from pydantic import ValidationError

from . import sample_life
from .config import Settings
from .errors import ApiError, not_found
from collections.abc import Callable

from .models import (
    ConnectResult,
    IngestBody,
    IngestItem,
    Phase,
    ProfileItem,
    Progress,
    Refused,
    Question,
    Setup,
    Source,
)
from .uploads import Uploads

log = logging.getLogger("june.setup")

# The server's config can turn a source off for good: source id -> its switch.
CONFIG_SWITCH = {"mail": "mail", "calendar": "calendar", "messages": "messages", "notes": "notes", "photos": "photos_metadata"}

# What kind of SourceRef a source leaves on the things learned from it.
LEAVES = {"mail": "mail", "messages": "message", "notes": "note", "photos": "photo", "calendar": "calendar"}


MOST_ITEM_BYTES = 64_000

# What each phone source sends (the ``kind`` of its items), the kinds that sit in time and so need an ``at``, and the
# years an ``at`` may be in. A time outside them is "no date" in disguise (Apple's distantPast is the year 1) or a
# mistake, and one that near the edge of what a date can hold can't even be shown in the server's time zone.
SOURCE_KINDS = {
    "calendar": "event", "contacts": "contact", "photos": "photo", "health": "workout", "location": "visit", "reminders": "reminder",
}  # fmt: skip
DATED_KINDS = ("event", "photo", "workout", "visit")
EARLIEST = dt.datetime(1900, 1, 1, tzinfo=dt.timezone.utc)
LATEST = dt.datetime(2200, 1, 1, tzinfo=dt.timezone.utc)


def usable(source: str, item: IngestItem) -> bool:
    """Whether June can do anything with this item: it is the kind its source sends, it has a time when it sits in time,
    and the time is in the years above. Not asked of a deletion: that is always taken, for what it removes may have been
    kept before these rules."""
    if item.kind != SOURCE_KINDS.get(source):
        return False
    if item.at is None:
        return item.kind not in DATED_KINDS
    moment = item.at if item.at.tzinfo is not None else item.at.replace(tzinfo=dt.timezone.utc)
    return EARLIEST <= moment < LATEST


class _Refuse(Exception):
    """One item of a batch is not kept; the argument is the reason."""


NOT_BUILT = "Not built yet"
# Sources the server and the Mac read themselves (see inbox/), when a reader is given.
READ_BY_JUNE = ("mail", "messages")


class Onboarding:
    def __init__(
        self,
        settings: Settings,
        uploads: Uploads,
        imported: Callable[[str], int] | None = None,
        pages_made: Callable[[], int] | None = None,
        style_source: Callable[[str], bool] | None = None,
        style_enabled: Callable[[str], bool] | None = None,
        style_connect: Callable[[str], None] | None = None,
        more_sources: Callable[[], list[Source]] | None = None,
        suggested_sources: Callable[[], list[Source]] | None = None,
        connector_sources: Callable[[], list[Source]] | None = None,
        reader=None,
        offer_style: bool = True,
    ) -> None:
        self._imported = imported  # how many items of a phone source are kept (the importer's own count)
        self._more_sources = more_sources or list
        self._suggested_sources = suggested_sources or list  # connectors June suggests: first in Setup
        self._connector_sources = connector_sources or list  # connectors that are on or connecting: last
        self._delay = settings.sample_delay
        self._uploads = uploads
        # A config file means a real home server: real sources, no invented ones.
        self.real = settings.source is not None
        self._pages_made = pages_made or (lambda: 0)
        self._reader = reader if self.real else None
        self._sources = sample_life.sources()
        self._not_built: set[str] = set()
        self._style_source = style_source or (lambda source: False)
        self._style_enabled = style_enabled or (lambda source: False)
        self._style_connect = style_connect
        self._hidden_sources: set[str] = set()
        if self.real:
            for source_id, name in (("docs", "Documents"), ("chat", "Chats with June")):
                self._sources[source_id] = Source(id=source_id, name=name, where="server", status="off")
                if not offer_style:
                    self._hidden_sources.add(source_id)
            for source in self._sources.values():
                if source.where == "phone":
                    count = imported(source.id) if imported else 0
                    source.status, source.detail, source.items = ("on", None, count) if count else ("off", None, None)
                elif self._reader is not None and source.id in READ_BY_JUNE:
                    self._turn_off(source)  # its real status comes from the reader
                else:
                    self._not_built.add(source.id)
                    if self._style_enabled(source.id):
                        source.status, source.detail = "on", None
                    else:
                        self._turn_off(source, None if self._style_source(source.id) else NOT_BUILT)
        self._blocked = {
            source_id for source_id, switch in CONFIG_SWITCH.items() if not getattr(settings.privacy, switch)
        }
        for source_id in self._blocked:
            self._turn_off(self._sources[source_id], "Turned off in the server's config")
        self._items: dict[str, dict[str, IngestItem]] = {}
        self._connecting_since: dict[str, float] = {}
        self._reading_until = 0.0
        self._forgetting: tuple[str, float] | None = None  # (source name, until)
        self._questions = [] if self.real else sample_life.questions()
        self.answers: dict[str, str] = {}
        self._profile = {} if self.real else {item.id: item for item in sample_life.profile()}

    # --- sources ---

    def _source(self, source_id: str) -> Source:
        source = self._sources.get(source_id)
        if source is None:
            raise not_found("Source")
        return source

    @staticmethod
    def _turn_off(source: Source, detail: str | None = None) -> None:
        source.status, source.detail, source.items = "off", detail, None

    def _turn_on(self, source: Source) -> None:
        source.status = "on"
        self._connecting_since.pop(source.id, None)
        self._reading_until = time.monotonic() + self._delay * 12

    def _settle(self) -> None:
        """Sources read by the server or the Mac finish connecting after a moment."""
        for source_id, since in list(self._connecting_since.items()):
            source = self._sources[source_id]
            if source.where != "phone" and time.monotonic() - since >= self._delay * 8:
                source.items = source.items or 0
                self._turn_on(source)

    def _reads(self, source_id: str) -> bool:
        return self._reader is not None and source_id in READ_BY_JUNE and source_id not in self._blocked

    def _refresh(self, source: Source) -> None:
        """A source the server reads itself says for itself how it is doing."""
        source.status, source.detail, source.items = self._reader.view(source.id)
        if source.id == "mail" and source.status == "off" and self._style_enabled("mail"):
            source.status = "connecting"
            source.detail = "Writing style is on. No mail account is connected."

    def connect(self, source_id: str, base: str = "") -> ConnectResult:
        if source_id in self._hidden_sources:
            raise not_found("Source")
        source = self._source(source_id)
        if source_id in self._blocked:
            raise ApiError(409, "conflict", f"{source.name} is turned off in the server's config")
        reads = self._reads(source_id)
        if self._style_source(source_id):
            if self._style_connect is not None:
                try:
                    self._style_connect(source_id)
                except ApiError as error:
                    if not reads or error.status != 409:
                        raise
                    log.warning("Could not import writing for %s", source_id)
            if not reads:
                self._turn_on(source)
                source.detail = None
                return ConnectResult(next="done")
        if source_id in self._not_built:
            raise ApiError(409, "conflict", f"June can't read {source.name} yet")
        if reads:
            self._refresh(source)
            if source.status == "on" and source_id != "mail":  # mail can always take another account
                return ConnectResult(next="done")
            result = self._reader.connect(source_id, base)
            self._refresh(source)
            if source.status == "off":
                source.status = "connecting"
            return result
        self._settle()
        if source.status == "on":
            return ConnectResult(next="done")
        source.status, source.detail = "connecting", None
        self._connecting_since.setdefault(source_id, time.monotonic())
        if source.where == "server":
            # A real server sends its own sign-in page. This one is a stand-in.
            return ConnectResult(next="open_url", url=f"https://example.com/june/connect/{source_id}")
        return ConnectResult(next="on_phone" if source.where == "phone" else "on_mac")

    def disconnect(self, source_id: str, forget: bool) -> None:
        source = self._source(source_id)
        detail = "Turned off in the server's config" if source_id in self._blocked else None
        if self._reads(source_id):
            self._reader.disconnect(source_id)
        self._turn_off(source, NOT_BUILT if source_id in self._not_built and not self._style_source(source_id) else detail)
        self._connecting_since.pop(source_id, None)
        if forget:
            # Here there is little to forget, so it is quick. The real thing
            # takes the facts out of the wiki and its history, which takes time;
            # GET /setup shows it as a phase while it runs.
            self._forgetting = (source.name, time.monotonic() + self._delay * 8)
            self._items.pop(source_id, None)
            leaves = LEAVES.get(source_id)
            for item in list(self._profile.values()):
                if item.source is not None and item.source.kind == leaves:
                    del self._profile[item.id]

    def ingest(self, body: IngestBody) -> tuple[int, list[Refused], list[IngestItem]]:
        """Keep a batch of items from the phone. Returns how many were kept, which
        were refused and why, and the items kept (deletions included). One bad item
        does not sink the batch."""
        source = self._source(body.source)
        if source.status not in ("connecting", "on"):
            raise ApiError(409, "conflict", f"Connect {source.name} before sending its items")
        kept = self._items.setdefault(body.source, {})
        accepted, refused, taken = 0, [], []
        for raw in body.items:
            item_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
            try:
                if len(json.dumps(raw)) > MOST_ITEM_BYTES:
                    raise _Refuse("too_big")
                try:
                    item = IngestItem.model_validate(raw)
                except ValidationError:
                    raise _Refuse("invalid") from None
                if item.deleted:
                    kept.pop(item.id, None)  # gone on the phone, gone here
                    taken.append(item)
                else:
                    if not usable(body.source, item):
                        raise _Refuse("invalid")  # the phone is told, and the count is not made larger by what can't be used
                    if item.image_id:
                        try:
                            self._uploads.get(item.image_id)
                        except ApiError:
                            raise _Refuse("unknown_image") from None
                    kept[item.id] = item  # the same id again replaces the item
                taken.append(item)
                accepted += 1
            except _Refuse as why:
                refused.append(Refused(id=item_id, reason=why.args[0]))
        source.items = len(kept)
        if source.status != "on":
            self._turn_on(source)
        return accepted, refused, taken

    def counted(self, source_id: str) -> None:
        """What a phone source holds, counted again from what is kept, once a batch has been taken in. After a restart a batch sent
        again holds ids that were kept before, so counting only what this run was sent would make the number fall."""
        source = self._sources.get(source_id)
        if self.real and self._imported is not None and source is not None and source.where == "phone" and source.status == "on":
            source.items = self._imported(source_id)

    def setup(self) -> Setup:
        self._settle()
        sources = [source for source in self._sources.values() if source.id not in self._hidden_sources]
        for source in sources:
            if self._reads(source.id):
                self._refresh(source)
        on = [source for source in sources if source.status == "on"]
        # What was read stays read while a source can't be reached (it is in error): every source that has items counts, not
        # only the ones that are on.
        read = sum(source.items or 0 for source in sources)
        # Listed, but what these read isn't what Setup shows progress for: a notes service, a connector.
        sources = [*self._suggested_sources(), *sources, *self._more_sources(), *self._connector_sources()]
        reading = bool(on) and (time.monotonic() < self._reading_until or (self._reader is not None and self._reader.phase() == "recent"))
        if not on:
            stage, states = "connect", ("waiting", "waiting", "waiting")
        elif reading:
            stage, states = "reading", ("running", "waiting", "waiting")
        else:
            stage = "review" if any(item.status == "new" for item in self._profile.values()) else "done"
            states = ("done", "running", "waiting")
        labels = (("recent", "Last 90 days"), ("history", "Older history"), ("ongoing", "Keeping up"))
        phases = [Phase(id=phase, label=label, status=status) for (phase, label), status in zip(labels, states)]
        if self._forgetting and time.monotonic() < self._forgetting[1]:
            phases.append(Phase(id="forgetting", label=f"Forgetting {self._forgetting[0]}", status="running"))
        return Setup(
            stage=stage,
            sources=sources,
            phases=phases,
            progress=(
                Progress(items_read=read, pages_made=self._pages_made())
                if self.real
                else Progress(
                    items_read=read,
                    items_total=52000 if on else None,
                    pages_made=212 if on else 0,
                    eta_minutes=95 if on else None,
                )
            ),
        )

    # --- first-run questions ---

    def open_questions(self) -> list[Question]:
        return [question for question in self._questions if question.id not in self.answers]

    def ask(self, question: Question) -> None:
        """A new question for you, from June (the background worker). The same id is not asked twice."""
        if all(known.id != question.id for known in self._questions):
            self._questions.append(question)

    def answer(self, question_id: str, answer: str) -> None:
        question = next((question for question in self._questions if question.id == question_id), None)
        if question is None:
            raise not_found("Question")
        if question.choices and answer not in question.choices:
            raise ApiError(422, "invalid_request", "answer: pick one of the choices")
        self.answers[question_id] = answer

    # --- what June learned about you ---

    def profile(self) -> list[ProfileItem]:
        return list(self._profile.values())

    def review(self, item_id: str, decision: str, text: str | None) -> ProfileItem:
        item = self._profile.get(item_id)
        if item is None:
            raise not_found("Profile item")
        if decision == "fix":
            if not (text or "").strip():
                raise ApiError(422, "invalid_request", "text: say what it should be")
            item.text, item.status = text.strip(), "fixed"
        else:
            item.status = "confirmed" if decision == "confirm" else "hidden"
        return item
