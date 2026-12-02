"""Meetings from a notes service you already use, read through its MCP server.

One generic connector, nothing for any particular service: the server's config
names the service, its MCP address and the two read tools to call (one lists
meetings between two dates, one reads a meeting). Results may be JSON text or
structured content, and common field names are understood (``title`` or
``name``, ``attendees`` or ``participants``, ``action_items`` or ``tasks``…).

Links, not copies: June keeps each meeting's id in the service, title, times,
people and link. Summaries and decisions stay in memory only, and transcripts
are never read into June at all. Your own action items are written to disk
only when allowed (a home service, or the work space's ``keep_action_items``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import hashlib
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from . import clock
from .config import MeetingServiceSettings, Settings
from .mcp_client import Link
from .errors import ApiError, not_found
from .models import ConnectResult, Meeting, Notes, Owed, Person, Prep, MeetingDoc, MeetingService, Source, SourceRef

log = logging.getLogger(__name__)

WINDOW_BACK = dt.timedelta(days=60)  # how far back prep looks for earlier meetings
WINDOW_AHEAD = dt.timedelta(days=14)
REFRESH_SECONDS = 600
SIGN_IN_WAIT = 15.0
OWED_DAYS = 14  # owed items from meetings this recent show on Today
CHECK_SECONDS = 20.0  # Connect checks the service answers, no longer
READ_SECONDS = 180.0  # one whole refresh, every meeting's notes included
EMPTY_READS = 3  # a past meeting whose notes stay empty this many times isn't asked again
MOST_TITLE, MOST_TEXT, MOST_SUMMARY = 200, 500, 4000  # characters, as untrusted as a web page
MOST_ENTRIES = 30  # decisions, action items or people of one meeting


# --- reading what a service sends ------------------------------------------------


@dataclass
class Item:
    text: str
    owner: str | None = None
    due: dt.date | None = None
    to: str | None = None


@dataclass
class Found:
    """One meeting as the service described it. Never holds a transcript."""

    ext_id: str
    title: str
    starts_at: dt.datetime
    ends_at: dt.datetime
    people: list[str]
    url: str | None = None
    summary: str | None = None
    decisions: list[str] | None = None
    items: list[Item] | None = None

    @property
    def has_notes(self) -> bool:
        return self.summary is not None or self.decisions is not None or self.items is not None

    @property
    def complete(self) -> bool:
        return self.decisions is not None and self.items is not None

    def with_notes(self, detail: Found | None) -> Found:
        """This meeting with what the service's detail added (a list may leave some out)."""
        if detail is None:
            return self
        added = {name: getattr(detail, name) for name in ("url", "summary", "decisions", "items") if getattr(detail, name) is not None}
        return dataclasses.replace(self, **added)


def _pick(raw: dict, *names: str):
    for name in names:
        value = raw.get(name)
        if value not in (None, "", []):
            return value
    return None


def _time(value) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.astimezone()


def _write_private(path: Path, text: str) -> None:
    """Write a file only the server's user can read, all at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)
    os.replace(partial, path)


def _date(value) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _name(value) -> str | None:
    """A person's name. Email addresses are not kept."""
    if isinstance(value, dict):
        value = _pick(value, "name", "display_name", "full_name")
    if not isinstance(value, str) or "@" in value:
        return None
    return value.strip()[:MOST_TITLE] or None


def _texts(value) -> list[str]:
    out = []
    for entry in value or []:
        text = entry if isinstance(entry, str) else _pick(entry, "text", "title", "description") if isinstance(entry, dict) else None
        if isinstance(text, str) and text.strip():
            out.append(text.strip()[:MOST_TEXT])
    return out[:MOST_ENTRIES]


def _items(value) -> list[Item]:
    out = []
    for entry in value or []:
        if isinstance(entry, str):
            out.append(Item(entry.strip()[:MOST_TEXT]))
        elif isinstance(entry, dict) and (text := _pick(entry, "text", "title", "description")):
            owner = _name(_pick(entry, "owner", "assignee", "assigned_to", "who"))
            to = _name(_pick(entry, "for", "to", "recipient"))
            mine = entry.get("is_mine") is True or entry.get("mine") is True
            out.append(Item(str(text).strip()[:MOST_TEXT], owner or ("you" if mine else None), _date(_pick(entry, "due", "due_date", "due_at")), to))
    return [item for item in out if item.text][:MOST_ENTRIES]


def found(raw: dict) -> Found | None:
    """One meeting from a service, or None when it lacks an id, title or time."""
    ext_id, title = _pick(raw, "id", "meeting_id", "uuid"), _pick(raw, "title", "name", "subject")
    starts_at = _time(_pick(raw, "starts_at", "start_time", "start", "started_at", "date"))
    if ext_id is None or not isinstance(title, str) or starts_at is None:
        return None
    ends_at = _time(_pick(raw, "ends_at", "end_time", "end", "ended_at")) or starts_at + dt.timedelta(minutes=30)
    people = [name for name in map(_name, _pick(raw, "attendees", "participants", "people") or []) if name][:MOST_ENTRIES]
    url = _pick(raw, "url", "link", "web_url")
    summary = _pick(raw, "summary", "overview")
    decisions = raw.get("decisions", raw.get("key_decisions"))
    items = _pick(raw, "action_items", "actions", "tasks", "next_steps")
    return Found(
        ext_id=str(ext_id),
        title=title.strip()[:MOST_TITLE],
        starts_at=starts_at,
        ends_at=ends_at,
        people=people,
        url=url if isinstance(url, str) and url.startswith("https://") else None,
        summary=summary[:MOST_SUMMARY] if isinstance(summary, str) else None,
        decisions=_texts(decisions) if isinstance(decisions, list) else None,
        items=_items(items) if items is not None else ([] if "action_items" in raw else None),
    )


def payload(result) -> object:
    """What a tool call returned: structured content, else the JSON in its text."""
    if result.is_error:
        raise RuntimeError("the service's tool returned an error")
    if result.structured_content is not None:
        content = result.structured_content
        return content.get("result", content) if isinstance(content, dict) and set(content) == {"result"} else content
    for part in result.content:
        text = getattr(part, "text", None)
        if text:
            try:
                return json.loads(text)
            except ValueError:
                continue
    return None


def listed(data) -> list[dict]:
    if isinstance(data, dict):
        data = _pick(data, "meetings", "items", "results", "data") or []
    return [entry for entry in data if isinstance(entry, dict)] if isinstance(data, list) else []


# --- signing in -------------------------------------------------------------------


class TokenFile:
    """The service's tokens, in the server's data folder (never the repo)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, key: str, value: dict) -> None:
        _write_private(self.path, json.dumps(self._read() | {key: value}))

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client", client_info.model_dump(mode="json", exclude_none=True))

    def signed_in(self) -> bool:
        return bool(self._read().get("tokens"))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


# --- one service --------------------------------------------------------------------


@dataclass
class Service:
    settings: MeetingServiceSettings
    folder: Path
    base: Settings
    callback_url: str = "http://127.0.0.1/connectors/callback"  # set to the phone's address at Connect
    status: str = "off"
    detail: str | None = None
    found: dict[str, Found] = field(default_factory=dict)  # ext id -> meeting
    _sign_in: asyncio.Task | None = None
    _code: asyncio.Future | None = None
    _state: str | None = None
    signed_out: int = 0  # times signed out: a read that started before one is stale
    empty: dict[str, int] = field(default_factory=dict)  # ext id -> reads that found no notes
    _link: Link | None = None

    def __post_init__(self) -> None:
        self.tokens = TokenFile(self.folder / "connectors" / f"{self.settings.id}.json")
        self.turned_off = self.folder / "connectors" / f"{self.settings.id}.off"
        if not self.turned_off.exists() and (self._configured() or self.tokens.signed_in()):
            self.status = "on"

    def _configured(self) -> bool:
        """Signed in from the server's config (a headers file) rather than the service's page."""
        return bool(self.settings.headers_file)

    def link(self) -> Link:
        """The connection, through main's MCP client (its timeouts and its private headers file)."""
        if self._link is None:
            self._link = Link(self.settings.tool_server(), self.base, auth=None if self._configured() else self._oauth())
        return self._link

    async def drop_link(self) -> None:
        """Close the connection: the next call starts afresh (new sign-in, new address, no wait after a failure)."""
        link, self._link = self._link, None
        if link is not None:
            await link.stop()

    def _oauth(self, redirect=None, callback=None) -> OAuthClientProvider:
        async def no_browser(_url: str) -> None:
            raise RuntimeError("signed out")

        metadata = OAuthClientMetadata(
            client_name="June", redirect_uris=[self.callback_url], grant_types=["authorization_code", "refresh_token"],
            response_types=["code"], token_endpoint_auth_method="none",
        )
        return OAuthClientProvider(self.settings.url, metadata, self.tokens, redirect or no_browser, callback)

    async def call(self, tool: str, arguments: dict) -> object:
        return payload(await self.link().result(tool, arguments))

    async def read_list(self, start: dt.date, end: dt.date) -> list[Found]:
        names = self.settings.list_args
        data = await self.call(self.settings.list_tool, {names[0]: start.isoformat(), names[1]: end.isoformat()})
        return [meeting for meeting in map(found, listed(data)) if meeting]

    async def read_one(self, ext_id: str) -> Found | None:
        data = await self.call(self.settings.get_tool, {self.settings.get_arg: ext_id})
        if isinstance(data, dict) and isinstance(data.get("meeting"), dict):
            data = data["meeting"]
        return found(data) if isinstance(data, dict) else None

    # signing in with the service's own page (MCP OAuth)

    async def begin_sign_in(self) -> ConnectResult:
        if self._configured():
            self.status = "on"
            return ConnectResult(next="done")
        loop = asyncio.get_running_loop()
        address: asyncio.Future[str] = loop.create_future()
        self._code = loop.create_future()

        async def redirect(url: str) -> None:
            self._state = httpx2.URL(url).params.get("state")
            if not address.done():
                address.set_result(url)

        async def callback() -> AuthorizationCodeResult:
            return await asyncio.wait_for(asyncio.shield(self._code), 600)

        async def sign_in() -> None:
            async with httpx2.AsyncClient(auth=self._oauth(redirect, callback), timeout=30) as http:
                async with Client(streamable_http_client(self.settings.url, http_client=http)):
                    pass

        if self._sign_in:
            self._sign_in.cancel()
        self._sign_in = asyncio.create_task(sign_in())
        self.status, self.detail = "connecting", None
        done, _ = await asyncio.wait({self._sign_in, address}, timeout=SIGN_IN_WAIT, return_when=asyncio.FIRST_COMPLETED)
        if address.done():
            self._sign_in.add_done_callback(self._signed_in)
            return ConnectResult(next="open_url", url=address.result())
        if self._sign_in in done and self._sign_in.exception() is None:
            self.status = "on"  # the tokens June already had still work
            return ConnectResult(next="done")
        self._sign_in.cancel()
        self.status, self.detail = "error", f"Couldn't reach {self.settings.name}"
        raise ApiError(503, "unavailable", f"Couldn't reach {self.settings.name}'s sign-in")

    def _signed_in(self, task: asyncio.Task) -> None:
        if task.cancelled() or task.exception() is not None:
            self.status, self.detail = "error", "Sign-in didn't finish"
        else:
            self.status, self.detail = "on", None

    def finish_sign_in(self, code: str, state: str | None) -> bool:
        if self._code is None or self._code.done() or not self._state or state != self._state:
            return False
        self._code.set_result(AuthorizationCodeResult(code=code, state=state))
        return True

    def sign_out(self) -> None:
        if self._sign_in:
            self._sign_in.cancel()
        self.signed_out += 1
        _write_private(self.turned_off, "")  # stays off after a restart, even with a token in the config
        self.tokens.clear()
        self.found.clear()
        self.status, self.detail = "off", ("Signed in from the server's config" if self._configured() else None)


# --- all of them ----------------------------------------------------------------------


def meeting_id(source_id: str, ext_id: str) -> str:
    return "mtg_" + hashlib.sha256(f"{source_id}:{ext_id}".encode()).hexdigest()[:12]


class MeetingServices:
    def __init__(
        self,
        services: tuple[MeetingServiceSettings, ...],
        folder: Path,
        base: Settings,
        me: Callable[[], list[str]],
        keep_work_items: Callable[[], bool],
        work_allowed: bool = True,
    ) -> None:
        self.services = {s.id: Service(s, folder, base) for s in services}
        self._blocked = set() if work_allowed else {s.id for s in services if s.space == "work"}
        for source_id in self._blocked:
            self.services[source_id].status, self.services[source_id].detail = "off", "Work accounts are off in the server's config"
        self._folder = folder
        self._me = me
        self._keep_work_items = keep_work_items
        self._index: dict[str, tuple[str, str]] = {}  # June's meeting id -> (source id, ext id)
        self._task: asyncio.Task | None = None
        self._soon: set[asyncio.Task] = set()  # refreshes started by Connect

    def __contains__(self, source_id: str) -> bool:
        return source_id in self.services

    def _service(self, source_id: str) -> Service:
        if source_id not in self.services:
            raise not_found("Source")
        return self.services[source_id]

    # setup

    def sources(self) -> list[Source]:
        return [
            Source(
                id=s.settings.id, name=s.settings.name, where="server", status=s.status, detail=s.detail,
                items=len(s.found) if s.status == "on" else None, kind="meetings",
                space="work" if s.settings.space == "work" else None,
            )
            for s in self.services.values()
        ]

    def work_sources(self) -> list[str]:
        return [s.settings.id for s in self.services.values() if s.settings.space == "work"]

    async def connect(self, source_id: str, base: str) -> ConnectResult:
        """``base`` is an address the phone reaches this server at; the sign-in page comes back there."""
        service = self._service(source_id)
        name = service.settings.name
        if source_id in self._blocked:
            raise ApiError(409, "conflict", f"{name} is a work account, and those are off in the server's config")
        service.callback_url = base + "/connectors/callback"
        await asyncio.to_thread(service.turned_off.unlink, missing_ok=True)
        await service.drop_link()
        if service.status == "on" and await self._answers(service):
            self._refresh_soon(source_id)
            return ConnectResult(next="done")
        # Signed out, or the service turned June's sign-in down: sign in again.
        await service.drop_link()
        result = await service.begin_sign_in()
        if result.next == "done":
            if not await self._answers(service):
                service.status, service.detail = "error", f"{name} didn't let June in"
                raise ApiError(503, "unavailable", f"Couldn't read meetings from {name}")
            self._refresh_soon(source_id)
        return result

    async def _answers(self, service: Service) -> bool:
        """Whether the service lists meetings for June now: one short call, so Connect never hangs."""
        today = clock.now().date()
        try:
            await asyncio.wait_for(service.read_list(today, today + dt.timedelta(days=1)), CHECK_SECONDS)
        except Exception as error:  # noqa: BLE001 - turned down, or down
            log.warning("%s didn't answer June: %s", service.settings.name, type(error).__name__)
            return False
        return True

    def _refresh_soon(self, source_id: str) -> None:
        """The whole read (notes of every past meeting) goes on after Connect has answered."""
        task = asyncio.create_task(self.refresh(source_id))
        self._soon.add(task)
        task.add_done_callback(self._soon.discard)

    def finish_sign_in(self, code: str, state: str | None) -> bool:
        return any(s.finish_sign_in(code, state) for s in self.services.values())

    async def _notes_of(self, service: Service, meeting: Found, known: Found | None) -> Found:
        """The meeting with its notes; what June had before if the service can't say now."""
        try:
            detail = await service.read_one(meeting.ext_id)
        except Exception as error:  # noqa: BLE001 - one meeting must not stop the rest
            log.warning("couldn't read a meeting's notes from %s: %s", service.settings.name, type(error).__name__)
            return known or meeting
        return meeting.with_notes(detail)

    def _forget_index(self, source_id: str) -> None:
        self._index = {june_id: where for june_id, where in self._index.items() if where[0] != source_id}

    def disconnect(self, source_id: str, forget: bool) -> None:
        service = self._service(source_id)
        service.sign_out()
        self._forget_index(source_id)
        if forget:
            self._owed_file(source_id).unlink(missing_ok=True)

    # keeping up

    def start(self) -> None:
        if self.services and self._task is None:
            self._task = asyncio.create_task(self._keep_up())

    async def stop(self) -> None:
        for task in [self._task, *self._soon]:
            if task:
                task.cancel()
        self._task = None
        for service in self.services.values():
            await service.drop_link()

    async def _keep_up(self) -> None:
        while True:
            for source_id in self.services:
                try:
                    await self.refresh(source_id)
                except Exception as error:  # noqa: BLE001 - one bad round must not end keeping up
                    log.warning("couldn't refresh %s: %s", self.services[source_id].settings.name, type(error).__name__)
            await asyncio.sleep(REFRESH_SECONDS)

    async def refresh(self, source_id: str) -> bool:
        """Read the service's meetings around today, with notes for the past ones. False if it couldn't."""
        service = self.services[source_id]
        if service.status != "on":
            return False
        now, signed_out = clock.now(), service.signed_out
        try:
            fresh = await asyncio.wait_for(self._read(service, now), READ_SECONDS)
        except Exception as error:  # noqa: BLE001 - a service being down must not take June down
            log.warning("couldn't read meetings from %s: %s", service.settings.name, type(error).__name__)
            service.detail = f"Couldn't reach {service.settings.name}"
            return False
        if service.signed_out != signed_out or service.status != "on":
            return False  # signed out while reading: keep nothing of it
        # A meeting gone from the service is gone here too.
        service.found = fresh
        self._forget_index(source_id)
        for ext_id in fresh:
            self._index[meeting_id(source_id, ext_id)] = (source_id, ext_id)
        service.detail = None
        try:
            self._keep_owed(service, since=now - WINDOW_BACK)
        except OSError as error:  # a full disk: what you owe still shows, it just isn't saved this time
            log.warning("couldn't save what you owe from %s: %s", service.settings.name, type(error).__name__)
        return True

    async def _read(self, service: Service, now: dt.datetime) -> dict[str, Found]:
        meetings = await service.read_list(now.date() - WINDOW_BACK, now.date() + WINDOW_AHEAD)
        fresh: dict[str, Found] = {}
        for meeting in meetings:
            ext_id, known = meeting.ext_id, service.found.get(meeting.ext_id)
            if not meeting.complete and meeting.starts_at <= now:
                # Past meetings' notes feed prep and what you owe. Recent ones are read every time
                # (notes still change); older ones once, and one whose notes stay empty a few times.
                old = meeting.starts_at < now - dt.timedelta(days=OWED_DAYS)
                empty = service.empty.get(ext_id, 0) >= EMPTY_READS and meeting.starts_at < now - dt.timedelta(days=1)
                if known and ((known.has_notes and old) or empty):
                    meeting = known
                else:
                    meeting = await self._notes_of(service, meeting, known)
                    service.empty[ext_id] = 0 if meeting.complete else service.empty.get(ext_id, 0) + 1
            fresh[ext_id] = meeting
        service.empty = {ext_id: count for ext_id, count in service.empty.items() if ext_id in fresh}
        return fresh

    # your own action items

    def _mine(self, item: Item) -> bool:
        owner = (item.owner or "").casefold()
        return owner in {"you", "me"} or owner in {name.casefold() for name in self._me() if name}

    def _keeps(self, service: Service) -> bool:
        return service.settings.space != "work" or self._keep_work_items()

    def drop_unkept(self) -> None:
        """Delete saved action items you no longer allow June to keep, signed in or not."""
        for service in self.services.values():
            if not self._keeps(service):
                self._owed_file(service.settings.id).unlink(missing_ok=True)

    def _owed_file(self, source_id: str) -> Path:
        return self._folder / "connectors" / f"{source_id}.owed.json"

    def _keep_owed(self, service: Service, since: dt.datetime) -> None:
        path = self._owed_file(service.settings.id)
        if not self._keeps(service):
            path.unlink(missing_ok=True)
            return
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            saved = {}
        # Items from meetings older than the window June reads stay saved.
        kept = {key: entry for key, entry in saved.items() if (_time(entry.get("at")) or since) < since}
        for meeting in service.found.values():
            owed = [item for item in meeting.items or [] if self._mine(item)]
            if owed:
                kept[meeting.ext_id] = {
                    "title": meeting.title, "at": meeting.starts_at.isoformat(), "url": meeting.url,
                    "owed": [{"text": i.text, "due": i.due.isoformat() if i.due else None, "to": i.to} for i in owed],
                }
        _write_private(path, json.dumps(kept))

    def owed(self, meeting: Found) -> list[Owed]:
        return [Owed(text=i.text, due=i.due, to=i.to) for i in meeting.items or [] if self._mine(i)]

    # meetings as the contract describes them

    def _ref(self, service: Service, meeting: Found) -> SourceRef:
        return SourceRef(kind="meeting", id="src_" + meeting_id(service.settings.id, meeting.ext_id).removeprefix("mtg_"), title=meeting.title, at=meeting.starts_at, url=meeting.url)

    def _prep(self, service: Service, meeting: Found) -> Prep | None:
        people = {p.casefold() for p in meeting.people} - {n.casefold() for n in self._me() if n}
        now = clock.now()  # only meetings that happened: another one still ahead has no notes to prep from
        earlier = sorted(
            (m for m in service.found.values() if m.starts_at < min(meeting.starts_at, now) and people & {p.casefold() for p in m.people}),
            key=lambda m: m.starts_at,
            reverse=True,
        )[:3]
        if not earlier:
            return None
        last = earlier[0]
        summary = f"Last met {last.starts_at:%b %-d} ({last.title})."
        if last.summary:
            summary += f" {last.summary}"
        decided = [d for m in earlier for d in m.decisions or []][:3]
        if decided:
            summary += " Decided: " + "; ".join(decided) + "."
        open_items = [f"{i.owner or 'Someone'}: {i.text}" if not self._mine(i) else f"You: {i.text}" for m in earlier for i in m.items or []]
        return Prep(summary=summary, docs=[MeetingDoc(title=m.title, source=self._ref(service, m)) for m in earlier], open_items=open_items[:6])

    def _meeting(self, service: Service, meeting: Found, with_notes: bool) -> Meeting:
        notes = None
        if with_notes and meeting.has_notes:
            notes = Notes(
                summary=meeting.summary or "", decisions=meeting.decisions or [],
                action_items=[i.text for i in meeting.items or []], owed=self.owed(meeting),
            )
        return Meeting(
            id=meeting_id(service.settings.id, meeting.ext_id), title=meeting.title, starts_at=meeting.starts_at,
            ends_at=meeting.ends_at, people=[Person(name=p) for p in meeting.people],
            prep=self._prep(service, meeting) if meeting.starts_at > clock.now() else None,
            notes=notes, recording="none", space="work" if service.settings.space == "work" else None,
            service=MeetingService(source_id=service.settings.id, name=service.settings.name, url=meeting.url),
        )

    def on(self, day: dt.date) -> list[Meeting]:
        return [
            self._meeting(service, meeting, with_notes=False)
            for service in self.services.values() if service.status == "on"
            for meeting in service.found.values() if meeting.starts_at.astimezone().date() == day
        ]

    def knows(self, june_id: str) -> bool:
        where = self._index.get(june_id)
        return where is not None and self.services[where[0]].status == "on"

    async def get(self, june_id: str) -> Meeting:
        source_id, ext_id = self._index[june_id]
        service = self.services[source_id]
        if service.status != "on":
            raise not_found("Meeting")
        try:
            fresh = await service.read_one(ext_id)
            if fresh and ext_id in service.found:
                service.found[ext_id] = service.found[ext_id].with_notes(fresh)
            elif fresh:
                service.found[ext_id] = fresh
        except Exception as error:  # noqa: BLE001 - show what June last read
            log.warning("couldn't read a meeting from %s: %s", service.settings.name, type(error).__name__)
        if ext_id not in service.found:
            raise not_found("Meeting")
        return self._meeting(service, service.found[ext_id], with_notes=True)

    def recent(self, now: dt.datetime) -> list[tuple[Service, Found]]:
        """Meetings that already happened in the last two weeks, newest first."""
        since = now - dt.timedelta(days=OWED_DAYS)
        found = [(s, m) for s in self.services.values() if s.status == "on" for m in s.found.values() if since <= m.starts_at <= now]
        return sorted(found, key=lambda pair: pair[1].starts_at, reverse=True)

    def upcoming(self, now: dt.datetime, within: dt.timedelta) -> list[tuple[Service, Meeting]]:
        soon = [(s, m) for s in self.services.values() if s.status == "on" for m in s.found.values() if now <= m.starts_at <= now + within]
        return [(s, self._meeting(s, m, with_notes=False)) for s, m in sorted(soon, key=lambda pair: pair[1].starts_at)]
