"""Push notifications through Apple (contract 0.9, "Notifications").

June reaches you when the app is closed: things that need you, reminders, what she finished, her offers
and the evening recap. A push goes through Apple's servers, so it carries nothing that must stay home:
what comes from a ``never_send`` source, a kept space or Money says only "June has something for you".

The pieces:

- ``PushStore``: the phones' push tokens, the notification settings and quiet hours (``push.json``, mode 600)
  and which cards were already pushed (``push_sent.json``).
- ``Apns``: one HTTP/2 client for Apple, with a token-based sign-in (ES256, refreshed before it expires).
  Its key (a ``.p8`` file), key id, team id and the app's bundle id come from ``[push]`` in the config.
- ``Notifier``: decides what to send and when (settings, quiet hours, one push per card, privacy), and
  hooks into proposals, the browser, Desk tasks, reminders and the activity recap.

With no key configured nothing is sent, quietly. ``june doctor`` says so.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from pydantic import Field, field_validator

from . import clock, gate as hands, signing
from .config import PrivateFileError, Settings, private_text, under_data_dir
from .errors import ApiError
from .models import Body, Model
from .saving import Saver
from .memory.personal import stays_personal

log = logging.getLogger("june.push")

KINDS = ("needs_you", "reminders", "done", "suggestions", "recap")
BROWSER_REMINDER = "card_browser:again"  # the one reminder while a Desk task waits for you in the browser
GENERIC_TITLE = "June has something for you"
SET_REMINDER_CARD = "card_reminder_"  # the key prefix of a reminder June set herself (schedule.CARD_PREFIX, which imports this module)
DESK_PROPOSAL = "prop_apr_"  # the ids of a Desk task's approvals (State._desk_proposal): the model worded them
COMMAND_PROPOSAL = "prop_cmd_"  # the ids of "Run a command" proposals (see State._run_command)
DEVICE_PROPOSAL = "prop_dev_"  # the ids of a new device's request (signing.ask_to_let_in): its name is a stranger's text

# Notification categories. The app registers these same ids (see server/docs/notifications.md).
CATEGORY_APPROVE = "june.needs_you"  # a proposal to approve or deny from the lock screen: Approve, Deny
CATEGORY_OPEN = "june.needs_you.cost"  # a proposal with a cost, or one that is private: opens the app only
CATEGORY_INFO = "june.info"  # reminders, what's done, offers, the recap: tapping opens `link`

# The silent push that wakes the app to fetch what waits for it: content-available and no alert or sound.
WAKE_PAYLOAD = {"aps": {"content-available": 1}, "june": {"tasks": True}}
APNS_HOSTS = {"production": "https://api.push.apple.com", "development": "https://api.sandbox.push.apple.com"}
# Apple wants a provider token refreshed no sooner than 20 minutes and no later than 60 minutes after it was made.
JWT_REFRESH_SECONDS = 50 * 60
SWEEP_SECONDS = 30.0
MOST_TITLE, MOST_BODY = 80, 140
LEDGER_DAYS = 30
MOST_TRIES = 3  # a push that keeps failing for a reason that may pass is tried this many times, then dropped
WORDS_FOR = dt.timedelta(hours=24)  # a private push's words can be fetched this long
MOST_WORDS = 500
HELD_FOR = dt.timedelta(hours=6)  # a push the gate held back is looked at again for this long
BRAIN_HELD_FOR = dt.timedelta(hours=30)  # the model box's news is told once, so it waits out the longest quiet hours (under a day)
RECENT_REMINDER = dt.timedelta(hours=12)  # a reminder that came due longer ago than this isn't pushed late
DATE_ONLY_REMINDER_AT = "09:00"  # a reminder with a day and no time comes through at this hour

_HEX = re.compile(r"^[0-9a-fA-F]{32,200}$")
_TEN = re.compile(r"^[A-Za-z0-9]{10}$")
_BUNDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{2,155}$")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# --- the shapes in docs/api.md -------------------------------------------------------------------------------------


def _hhmm(value: str) -> str:
    if not isinstance(value, str) or not _CLOCK.match(value):
        raise ValueError("Use a time like 22:00")
    return value


class Kinds(Model):
    needs_you: bool = True
    reminders: bool = True
    done: bool = True
    suggestions: bool = True
    recap: bool = True


class Quiet(Model):
    from_: str = Field(alias="from")
    to: str

    _check = field_validator("from_", "to")(_hhmm)


class NotificationSettings(Model):
    on: bool = True
    kinds: Kinds = Field(default_factory=Kinds)
    quiet: Quiet | None = Quiet(**{"from": "22:00", "to": "07:00"})
    # A push with no words: the alert says only "June has something for you", and the phone's notification extension
    # fetches the words from home (GET /notifications/{id}). On for a new setup. A server whose push.json is older than
    # 0.10 keeps its behavior: off (see PushStore).
    private: bool = True


class NotificationPatch(Body):
    on: bool | None = None
    private: bool | None = None
    kinds: dict[str, bool] | None = None
    quiet: Quiet | None = None  # sent as null, it clears the quiet hours


class PushRegistration(Body):
    token: str
    environment: Literal["development", "production"]
    fetches: bool = False  # the app can fetch the words of a private push (a notification extension)

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        value = value.strip()
        if not _HEX.match(value):
            raise ValueError("The push token is the device token as hex")
        return value.lower()


def wait_ends(now: dt.datetime, seconds: float, quiet: Quiet | None) -> dt.datetime:
    """When a Desk task waiting for you in the browser stops waiting: ``seconds`` from ``now``, or, when that falls inside
    your quiet hours, an hour after they end, so the reminder held through them still gives you an hour."""
    ends = now + dt.timedelta(seconds=seconds)
    if quiet is None or quiet.from_ == quiet.to or not in_quiet_hours(NotificationSettings(quiet=quiet), ends):
        return ends
    here = f"{ends.hour:02d}:{ends.minute:02d}"
    day = ends.date() + dt.timedelta(days=1) if quiet.from_ > quiet.to and here >= quiet.from_ else ends.date()
    return clock.at(day, quiet.to) + dt.timedelta(hours=1)


def remind_at(now: dt.datetime, ends: dt.datetime) -> dt.datetime:
    """The one reminder: an hour before the wait ends, or halfway through a wait shorter than two hours."""
    return ends - dt.timedelta(hours=1) if ends - now >= dt.timedelta(hours=2) else now + (ends - now) / 2


def in_quiet_hours(settings: NotificationSettings, now: dt.datetime) -> bool:
    quiet = settings.quiet
    if quiet is None or quiet.from_ == quiet.to:
        return False
    here = f"{now.hour:02d}:{now.minute:02d}"
    if quiet.from_ < quiet.to:
        return quiet.from_ <= here < quiet.to
    return here >= quiet.from_ or here < quiet.to  # across midnight


# --- what is kept ------------------------------------------------------------------------------------------------------


def _owner(bearer: str) -> str:
    """A device's key: the same SHA-256 of its token that devices.json uses. The token itself is never kept."""
    return hashlib.sha256(bearer.encode()).hexdigest()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, scratch = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:  # mkstemp makes it mode 600
            handle.write(text)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


@dataclass(frozen=True)
class Device:
    owner: str
    token: str
    environment: str
    fetches: bool = False


class PushStore:
    def __init__(self, folder: Path) -> None:
        self._path = folder / "push.json"
        self._ledger_path = folder / "push_sent.json"
        self._lock = threading.RLock()
        self.saver = Saver(folder)  # saving.py: the server gives every store the same one. Only a settings change uses it
        self._devices: dict[str, dict] = {}
        self._settings = NotificationSettings()
        self._ledger: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            self._devices = {
                owner: {"token": entry["token"], "environment": entry["environment"], "fetches": entry.get("fetches") is True}
                for owner, entry in (saved.get("devices") or {}).items()
                if _HEX.match(str(entry.get("token", ""))) and entry.get("environment") in APNS_HOSTS
            }
            if saved.get("settings"):
                self._settings = NotificationSettings.model_validate(saved["settings"])
            if "private" not in (saved.get("settings") or {}):
                self._settings.private = False  # set up before 0.10: keeps what it had, pushes with their words
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            log.warning("push.json can't be read, so push starts with the defaults and no devices")
        try:
            ledger = json.loads(self._ledger_path.read_text(encoding="utf-8"))
            cutoff = (clock.now() - dt.timedelta(days=LEDGER_DAYS)).isoformat()
            self._ledger = {key: entry for key, entry in ledger.items() if str(entry.get("at", "")) >= cutoff[:19]}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            log.warning("push_sent.json can't be read, so it starts empty")

    def _text(self, settings: NotificationSettings | None = None) -> str:
        saved = {"devices": self._devices, "settings": (settings or self._settings).model_dump(mode="json", by_alias=True)}
        return json.dumps(saved, indent=2)

    def _save(self) -> None:
        _write_private(self._path, self._text())
        self.saver.cancel(self._path)  # a settings change that was waiting to be written is older than this file

    def _save_ledger(self) -> None:
        _write_private(self._ledger_path, json.dumps(self._ledger))

    # --- phones ---

    def devices(self) -> list[Device]:
        with self._lock:
            return [Device(owner, entry["token"], entry["environment"], entry.get("fetches") is True) for owner, entry in self._devices.items()]

    def register(self, bearer: str, token: str, environment: str, fetches: bool = False) -> None:
        """The push token of the paired device whose bearer token this is. It replaces that device's last one."""
        with self._lock:
            # A phone paired again has a new bearer token but the same push token: keep the newest one only.
            self._devices = {owner: entry for owner, entry in self._devices.items() if entry["token"] != token}
            self._devices[_owner(bearer)] = {"token": token, "environment": environment, "fetches": fetches}
            self._save()

    def registered(self, bearer: str) -> bool:
        """Whether the device with this bearer token has a push registration."""
        with self._lock:
            return _owner(bearer) in self._devices

    def unregister(self, bearer: str) -> None:
        """Forget a device's token: it asked to stop, or it was unpaired."""
        with self._lock:
            if self._devices.pop(_owner(bearer), None) is not None:
                self._save()

    def drop_token(self, token: str) -> None:
        """Apple said this token is no good any more (410, BadDeviceToken)."""
        with self._lock:
            kept = {owner: entry for owner, entry in self._devices.items() if entry["token"] != token}
            if len(kept) != len(self._devices):
                self._devices = kept
                self._save()

    # --- settings ---

    @property
    def settings(self) -> NotificationSettings:
        with self._lock:
            return self._settings.model_copy(deep=True)

    def patch(self, patch: NotificationPatch) -> NotificationSettings:
        with self._lock:
            changed = self._settings.model_copy(deep=True)
            if patch.on is not None:
                changed.on = patch.on
            if patch.private is not None:
                changed.private = patch.private
            if patch.kinds is not None:
                unknown = [name for name in patch.kinds if name not in KINDS]
                if unknown:
                    raise ApiError(422, "invalid_request", f"kinds: unknown kind {unknown[0]}")
                for name, value in patch.kinds.items():
                    setattr(changed.kinds, name, value)
            if "quiet" in patch.model_fields_set:
                changed.quiet = patch.quiet
            if changed == self._settings:
                return changed.model_copy(deep=True)
            if self._loosens(self._settings, changed):
                # More pushes, or more words in them: written first, and not made if it can't be (saving.py).
                self.saver.write(self._path, self._text(changed), takes=False)
                self._settings = changed
            else:
                # Fewer pushes or fewer words: in effect first, and kept if it can't be saved yet, so a restart doesn't undo it.
                self._settings = changed
                self.saver.write(self._path, self._text(), takes=True)
            return changed.model_copy(deep=True)

    @staticmethod
    def _loosens(old: NotificationSettings, new: NotificationSettings) -> bool:
        """Whether ``new`` sends more than ``old``: pushes turned on, a kind turned on, words in a push, or other quiet hours."""
        return bool(
            (new.on and not old.on)
            or (old.private and not new.private)
            or any(getattr(new.kinds, name) and not getattr(old.kinds, name) for name in KINDS)
            or new.quiet != old.quiet
        )

    # --- one push per card ---

    def sent(self, key: str) -> set[str]:
        with self._lock:
            return set((self._ledger.get(key) or {}).get("kinds", []))

    def mark(self, key: str, kind: str) -> None:
        with self._lock:
            entry = self._ledger.setdefault(key, {"kinds": []})
            if kind not in entry["kinds"]:
                entry["kinds"].append(kind)
            entry["at"] = clock.now().replace(microsecond=0).isoformat()
            self._save_ledger()

    def forget(self, key: str) -> None:
        """The card stopped needing you: if it starts needing you again, that is a new push."""
        with self._lock:
            if self._ledger.pop(key, None) is not None:
                self._save_ledger()

    def tidy(self) -> None:
        with self._lock:
            cutoff = (clock.now() - dt.timedelta(days=LEDGER_DAYS)).isoformat()[:19]
            kept = {key: entry for key, entry in self._ledger.items() if str(entry.get("at", "")) >= cutoff}
            if len(kept) != len(self._ledger):
                self._ledger = kept
                self._save_ledger()


# --- Apple ---------------------------------------------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(key: ec.EllipticCurvePrivateKey, key_id: str, team_id: str, issued_at: int) -> str:
    """The provider token Apple wants: ES256 over {kid} and {iss: team id, iat}."""
    header = _b64(json.dumps({"alg": "ES256", "kid": key_id}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iss": team_id, "iat": issued_at}, separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    return f"{header}.{claims}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


@dataclass(frozen=True)
class Delivery:
    ok: bool
    status: int | None = None
    reason: str = ""
    drop: bool = False  # the token is dead: forget it
    retry: bool = False  # worth trying again later


class Apns:
    """One HTTP/2 client for all pushes (the deploy machine has few file descriptors), signed in with a key."""

    def __init__(
        self,
        key: ec.EllipticCurvePrivateKey,
        key_id: str,
        team_id: str,
        bundle_id: str,
        *,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self._key, self._key_id, self._team_id = key, key_id, team_id
        self.bundle_id = bundle_id
        self._now, self._sleep = now, sleep
        self._http: httpx2.AsyncClient | None = None
        self._token: str | None = None
        self._token_at = 0.0

    def token(self, *, fresh: bool = False) -> str:
        """The provider token: reused for 50 minutes, then made again before Apple would refuse it."""
        moment = self._now()
        if fresh or self._token is None or moment - self._token_at >= JWT_REFRESH_SECONDS:
            self._token, self._token_at = make_jwt(self._key, self._key_id, self._team_id, int(moment)), moment
        return self._token

    def _client(self) -> httpx2.AsyncClient:
        if self._http is None:
            self._http = httpx2.AsyncClient(
                http1=False,
                http2=True,
                timeout=httpx2.Timeout(10.0),
                limits=httpx2.Limits(max_connections=4, max_keepalive_connections=2),
            )
        return self._http

    async def aclose(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    async def send(
        self, token: str, environment: str, payload: dict, *, topic_expires: int, collapse: str,
        push_type: str = "alert", priority: str = "10",
    ) -> Delivery:
        """One push to one device. Never raises for what Apple answers; says what to do about it."""
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        url = f"{APNS_HOSTS[environment]}/3/device/{token}"
        refreshed = False
        for attempt in range(2):
            headers = {
                "authorization": f"bearer {self.token(fresh=refreshed)}",
                "apns-topic": self.bundle_id,
                "apns-push-type": push_type,
                "apns-priority": priority,
                "apns-expiration": str(topic_expires),
                "apns-collapse-id": collapse,
                "apns-id": str(uuid.uuid4()),
                "content-type": "application/json",
            }
            try:
                response = await self._client().post(url, content=body, headers=headers)
            except httpx2.HTTPError as problem:
                log.warning("Apple can't be reached (%s)", type(problem).__name__)
                return Delivery(False, reason="unreachable", retry=True)
            status = response.status_code
            if status == 200:
                return Delivery(True, 200)
            try:
                reason = str(response.json().get("reason", ""))
            except ValueError:
                reason = ""
            if status == 410 or (status == 400 and reason == "BadDeviceToken"):
                return Delivery(False, status, reason or "Unregistered", drop=True)
            if status == 403 and reason == "ExpiredProviderToken" and not refreshed:
                refreshed = True
                continue
            if status in (429, 500, 502, 503) and attempt == 0:
                await self._sleep(1.0)
                continue
            if status == 403:
                # Never says more than Apple's reason: the key, its id and the team id stay out of the log.
                log.warning("Apple refused June's push key (%s). Check [push] in the config.", reason or status)
            else:
                log.warning("Apple answered %s %s", status, reason)
            return Delivery(False, status, reason, retry=status in (429, 500, 502, 503))
        return Delivery(False, reason="gave up", retry=True)  # pragma: no cover


def load_apns(settings: Settings) -> tuple[Apns | None, str]:
    """The APNs client the config describes, or None and a plain sentence saying why not.

    None with an empty sentence means push isn't set up at all. The key, its id, the team id and the path
    are never in a sentence."""
    push = settings.push
    wanted = ("key_file", "key_id", "team_id", "bundle_id")
    if not any(getattr(push, name).strip() for name in wanted):
        return None, ""
    missing = [name for name in wanted if not getattr(push, name).strip()]
    if missing:
        return None, f"[push] is missing {', '.join(missing)}"
    if not _TEN.match(push.key_id.strip()) or not _TEN.match(push.team_id.strip()):
        return None, "[push] key_id and team_id are 10 letters and digits each"
    if not _BUNDLE.match(push.bundle_id.strip()):
        return None, "[push] bundle_id looks like com.example.june"
    path = under_data_dir(settings, push.key_file)
    try:
        pem = private_text(path, "APNs key file")
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except PrivateFileError as problem:
        return None, str(problem)
    except (ValueError, TypeError):
        return None, f"The APNs key file {path.name} isn't a .p8 key from your Apple Developer account."
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        return None, f"The APNs key file {path.name} isn't a .p8 key from your Apple Developer account."
    return Apns(key, push.key_id.strip(), push.team_id.strip(), push.bundle_id.strip()), ""


# --- deciding what to send -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Wake:
    """A silent push that wakes the app so it can pick something up (tasks for the phone). It shows nothing."""

    owner: str | None = None  # one phone, by its key in the store; None wakes every phone


@dataclass
class Note:
    """One notification, before it is checked and sent."""

    kind: str  # one of KINDS
    key: str  # one push per key: a card's id, or done:<proposal>, or recap:<day>
    title: str
    body: str | None = None
    link: str = "june://today"
    card_id: str | None = None
    proposal_id: str | None = None
    revision: int | None = None
    category: str = CATEGORY_INFO
    expires: dt.datetime | None = None
    private: bool = False  # it comes from what stays home: say only GENERIC_TITLE
    # The privacy categories of what its words were made from (a reminder's facts from memory). When set, it is checked
    # again each time it is looked at, against the settings of that moment: it may wait a while before it is sent.
    categories: tuple[str, ...] = ()
    # A proposal June raised after the task read outside text (contract 0.10): never approved from the notification.
    read_outside: bool = False
    # A card raised only because a note from outside came up (issue 534): where it came from. It opens the app, never Approve.
    outside_note: str | None = None
    check: bool = False  # it asks you about a person check: at most PUSHED_CHECKS of these reach you in an hour


PUSHED_CHECKS = 3  # person-check pushes an hour, across all sites (issue 410); more wait on the Today card


def one_line(text: str | None, most: int) -> str:
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in (text or "")).split())
    return cleaned if len(cleaned) <= most else cleaned[: most - 1].rstrip() + "…"


def plain_payload(note: Note) -> dict:
    """What goes to Apple. A private note carries no words of its own and no revision, so it can't be
    approved from the lock screen without being read."""
    june: dict = {"link": "june://today" if note.private else note.link}
    if note.card_id:
        june["card_id"] = note.card_id
    if note.proposal_id:
        june["proposal_id"] = note.proposal_id
        if note.revision is not None and not note.private:
            june["revision"] = note.revision
    if note.read_outside:
        june["read_outside"] = True
    if note.outside_note:
        june["outside_note"] = note.outside_note
    alert = {"title": GENERIC_TITLE if note.private else one_line(note.title, MOST_TITLE) or GENERIC_TITLE}
    body = None if note.private else one_line(note.body, MOST_BODY)
    if body:
        alert["body"] = body
    category = CATEGORY_OPEN if note.private and note.category == CATEGORY_APPROVE else note.category
    return {"aps": {"alert": alert, "sound": "default", "category": category, "thread-id": note.kind}, "june": june}


def payload_for(note: Note, *, private: bool = False, notification_id: str | None = None) -> dict:
    """What goes to Apple. Plain: the title and line (or the generic words, for what stays home), as ``plain_payload`` says.
    Private (``NotificationSettings.private``): no words at all. The alert says "June has something for you" and the
    ``june`` object has the same ids, with ``notification_id`` for a phone that fetches the words from home (and
    ``mutable-content`` so its notification extension may put them in). Apple sees ids, nothing else, so the link in it
    is the Today screen, and the category only opens the app: the real link, category and revision come with the
    fetched words."""
    plain = plain_payload(note)
    if not private:
        return plain
    # Nothing here may be approved without being read: the push opens the app (never Approve and Deny under a notification
    # that says nothing), and has no revision. The real category and the revision are in the fetched words, for the
    # extension to set once it has them.
    category = CATEGORY_OPEN if plain["aps"]["category"] == CATEGORY_APPROVE else plain["aps"]["category"]
    aps = {"alert": {"title": GENERIC_TITLE}, "sound": "default", "category": category, "thread-id": note.kind}
    june = {key: value for key, value in plain["june"].items() if key != "revision"}
    june["link"] = "june://today"
    if notification_id:
        aps["mutable-content"] = 1
        june["notification_id"] = notification_id
    return {"aps": aps, "june": june}


class Words:
    """What private pushes said, kept at home for the phone to fetch (``GET /notifications/{id}``): in memory only, so a
    restart forgets them (the phone then keeps the plain alert), and for 24 hours at most."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[dt.datetime, dict]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def new_id() -> str:
        return "ntf_" + secrets.token_hex(8)

    def put(self, notification_id: str, plain: dict) -> None:
        alert, june = plain["aps"]["alert"], dict(plain["june"])
        june["notification_id"] = notification_id
        words = {
            "id": notification_id,
            "title": alert["title"],
            **({"body": alert["body"]} if alert.get("body") else {}),
            "category": plain["aps"]["category"],  # the extension sets it with the words: Approve and Deny only once they can be read
            "june": june,
        }
        with self._lock:
            now = clock.now()
            self._items = {key: item for key, item in self._items.items() if item[0] > now}
            while len(self._items) >= MOST_WORDS:
                del self._items[next(iter(self._items))]  # the oldest
            self._items[notification_id] = (now + WORDS_FOR, words)

    def get(self, notification_id: str) -> dict | None:
        with self._lock:
            found = self._items.get(notification_id)
            if found is None or found[0] <= clock.now():
                self._items.pop(notification_id, None)
                return None
            return found[1]


class Notifier:
    def __init__(self, state) -> None:
        self.state = state
        self.store = PushStore(state.settings.server.data_dir)
        self.apns, self.problem = load_apns(state.settings)
        if self.problem:
            log.warning("Push is off: %s", self.problem)
        self.sweep_seconds = SWEEP_SECONDS
        self.words = Words()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[Note | Wake] = asyncio.Queue()
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()  # one note at a time, so one card can't be pushed twice at once
        self._jobs: list[asyncio.Task] = []
        self._tries: Counter[str] = Counter()
        self._suggested: set[str] = set()
        self._reminder: dt.datetime | None = None  # when a Desk task waiting in the browser stops: its one reminder is due
        self._check_pushes: list[dt.datetime] = []  # when person-check pushes reached you, for PUSHED_CHECKS
        # Reminders (and "done" alerts) the gate held back, such as while June was paused: tried again at each sweep, sent
        # when she goes on, dropped when they are too old to be worth it.
        self._parked: dict[str, tuple[Note, dt.datetime]] = {}
        # Whether a phone, by its key in the store, is still paired. Set by the app; a phone that was unpaired, here or
        # with ``june devices revoke``, gets nothing and its token goes.
        self.paired: Callable[[str], bool] = lambda owner: True
        self.digest_of: Callable[[str], str | None] = lambda device_id: None  # a phone's key from its ``dev_…`` id (set by the app)
        # Whether a phone, by its key in the store, signs its approvals (set by the app). One that doesn't (an older app) gets no
        # proposal id for a card raised after outside text, so its notification can only open the app (contract 0.10).
        self.signs: Callable[[str], bool] = lambda owner: False

    @property
    def on(self) -> bool:
        return self.apns is not None

    # --- running ---

    def start(self) -> None:
        if self.apns is None:
            return
        self._loop = asyncio.get_running_loop()
        self._queue, self._wake = asyncio.Queue(), asyncio.Event()
        self._jobs = [asyncio.create_task(self._send_queued()), asyncio.create_task(self._sweep_often())]

    async def stop(self) -> None:
        jobs, self._jobs = self._jobs, []
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        if self.apns is not None:
            await self.apns.aclose()

    async def _send_queued(self) -> None:
        while True:
            note = await self._queue.get()
            try:
                if isinstance(note, Wake):
                    await self.send_wake(note)
                else:
                    await self.process(note)
            except asyncio.CancelledError:
                raise
            except Exception as problem:  # a push that fails never takes June down
                log.warning("A push failed (%s)", type(problem).__name__)

    async def _sweep_often(self) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.sweep_seconds)
            self._wake.clear()
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as problem:
                log.warning("Looking for things to push failed (%s)", type(problem).__name__)

    # --- what other parts of June call ---

    def notify(self, note: Note) -> None:
        """Queue a note from anywhere (an event loop thread or another). It is checked when it is sent."""
        if self.apns is None or self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._queue.put_nowait, note)

    def may_fetch(self, bearer: str | None) -> bool:
        """Who may fetch the words of a private push: a paired device that has a push registration, and nobody else."""
        return bool(bearer) and self.store.registered(bearer) and self.paired(_owner(bearer))

    def wake(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    def wake_device(self, device_key: str | None = None) -> None:
        """Wake the app on a phone with a silent push, so it fetches what waits for it (``GET /phone/tasks``). It shows
        nothing, so quiet hours and the notification settings don't apply. ``device_key`` is the phone's key in
        devices.json (the hash of its token) or its ``dev_…`` id; left out, every phone is woken. Safe from any thread.
        Nothing is sent when no APNs key is set."""
        if self.apns is None or self._loop is None:
            return
        owner = self.digest_of(device_key) if device_key and device_key.startswith("dev_") else device_key
        if device_key and owner is None:
            return  # a phone that isn't there
        self._loop.call_soon_threadsafe(self._queue.put_nowait, Wake(owner))

    async def send_wake(self, wake: Wake) -> int:
        """Send the silent push to the phones it is for, the same way as any push: the same client, provider token
        and 410 handling. Returns how many phones took it."""
        devices = [d for d in self.store.devices() if wake.owner is None or d.owner == wake.owner]
        expires = int((clock.now() + dt.timedelta(hours=1)).timestamp())
        sent = 0
        for device in devices:
            if not self.paired(device.owner):
                self.store.drop_token(device.token)
                continue
            acted = await self.state.gate.act(
                "push.send", "wake", "", None,
                hands.push(self.apns, device.token, device.environment, WAKE_PAYLOAD, topic_expires=expires, collapse="june.tasks", push_type="background", priority="5"),
            )
            if not acted.ran:
                break  # June is paused or at her limit: the app asks for its tasks when it opens
            result = acted.value
            if result.ok:
                sent += 1
            elif result.drop:
                self.store.drop_token(device.token)
                log.info("Dropped a push token Apple no longer knows (%s)", result.reason)
        return sent

    def suggested(self, proposal_id: str) -> None:
        """Say that this proposal is one of June's offers (an app, a connector), not something you asked for:
        its push comes under ``suggestions``. Call it before or right after adding the proposal."""
        self._suggested.add(proposal_id)

    def proposal_changed(self, proposal) -> None:
        if self.apns is None:
            return
        if proposal.status == "waiting":
            self.wake()
        elif proposal.status in ("done", "failed") and not proposal.id.startswith(DESK_PROPOSAL) and proposal.kind != "reminder":
            self.notify(self.done_note(proposal))  # a Desk approval only lets its task go on: the task says when it is done

    def browser_changed(self, state: str, note: str | None) -> None:
        if state != "needs_you":
            self._reminder = None  # what it reminded you of is over
        if self.apns is None:
            return
        if state == "needs_you":
            self.wake()
        else:
            self._forget_later("card_browser")
            self._forget_later(BROWSER_REMINDER)

    def remind_browser(self, ends: dt.datetime) -> None:
        """A Desk task still waits for you in the browser and stops waiting at ``ends``: one more push, now, or when your
        quiet hours end (the sweep builds it again until it goes out or the wait is over)."""
        if self.state.browser.state != "needs_you":
            return
        self._reminder = ends
        self.wake()

    def task_changed(self, task) -> None:
        if self.apns is None:
            return
        if task.status == "needs_you":
            self.wake()
        else:
            self._forget_later(f"task:{task.id}")
            if task.status in ("done", "failed"):
                self.notify(self.task_done_note(task))

    def _forget_later(self, key: str) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self.store.forget, key)

    # --- privacy: nothing that must stay home goes through Apple ---

    def blocked(self) -> frozenset[str]:
        """The privacy categories that never go in a push: never_send, meetings and Money always, and the spaces whose
        content stays home. Meetings stay out of a push even when they may go to Claude: what the owner's key signs to let
        them out names Claude, not the push service (issue 763)."""
        privacy = self.state.privacy
        return frozenset([*privacy.settings.never_send, "meetings", "money", *privacy.kept_spaces()])

    def is_private(self, *, categories: tuple[str, ...] = (), text: str = "") -> bool:
        from .brain import SOURCE_CATEGORY
        from .privacy import _TOUCHES

        privacy = self.state.privacy
        wanted = {SOURCE_CATEGORY.get(kind, kind) for kind in categories}
        return bool(
            wanted & self.blocked()
            or stays_personal(text)  # a push never carries words that stay personal (#457): only June's generic ones
            or privacy.touches(text)
            or privacy.touches_spaces(text)
            or _TOUCHES["money"].search(text)
            or _TOUCHES["meetings"].search(text)  # meeting notes or a transcript in words, whatever the list says
        )

    def categories_of(self, pages, words: list[str] | None = None) -> set[str]:
        """The privacy categories of what these wiki pages hold: where their facts came from (mail, Messages, notes...),
        visits (location) and contacts. Kept with whatever is written from them, so a push of it can be checked later.
        ``words`` are the ones the pages were looked up with: only the facts a prompt shows for them count, since the
        model saw no others (``brain.describe`` chooses a few of a page's facts). A page's summary is shown whole and
        may have been written from any of its facts, so a page with a summary counts for all of them."""
        from .brain import SOURCE_CATEGORY, _chosen
        from .memory.review import summary_held

        importer = self.state.importer
        visits, contacts = set(importer.visit_facts()), set(importer.contact_pages())
        found: set[str] = set()
        for page in pages:
            if page.id in contacts:
                found.add("contacts")
            # A summary shown in the prompt was written from all the page's facts, so all of them count.
            for fact in page.facts if words is None or (page.summary and not summary_held(page)) else _chosen(page, words):
                if fact.source is not None:
                    found.add(SOURCE_CATEGORY.get(fact.source.kind, fact.source.kind))
                if fact.id in visits:
                    found.add("location")
        return found

    def proposal_private(self, proposal) -> bool:
        """A proposal's words may hold what stays home: its kind says what it is about, and a cost is Money."""
        about = {"email": "mail", "message": "messages", "payment": "money", "purchase": "money", "calendar": "calendar", "reminder": "reminders"}
        categories = (about[proposal.kind],) if proposal.kind in about else ()
        if proposal.cost:
            categories += ("money",)
        return self.is_private(categories=categories, text=f"{proposal.title} {proposal.summary}")

    def card_private(self, card) -> bool:
        categories = tuple(source.kind for source in card.sources)
        if card.kind == "money":
            categories += ("money",)
        return self.is_private(categories=categories, text=f"{card.title} {card.body or ''}")

    # --- the notes for each kind ---

    def waiting_note(self, proposal) -> Note:
        card = next((card for card in self.state.today.cards.values() if card.proposal_id == proposal.id), None)
        card_id = card.id if card else self.state.life.waiting_card(proposal).id
        if proposal.id.startswith(DEVICE_PROPOSAL):
            # A new device waits for the owner's OK: fixed words, never the device's name (a stranger's text) and not its
            # code. The owner opens the app to compare the code and approve with Face ID (tier auth: never from the lock screen).
            return Note(
                kind="needs_you", key=card_id, title=signing.REQUEST_TITLE, body="Open June to check its code and approve it.",
                card_id=card_id, proposal_id=proposal.id, revision=None, category=CATEGORY_OPEN, expires=proposal.expires_at,
            )
        suggested = proposal.id in self._suggested
        # A Desk approval is worded by the model, which may have read anything: only the generic words go out. A command's
        # one line is too (it carries no sources to check).
        # A Desk approval is worded by the model; a reminder's words may come from what the turn read, which can be a source
        # that stays home: only the generic words go out for either.
        private = self.proposal_private(proposal) or proposal.id.startswith(DESK_PROPOSAL) or proposal.kind == "reminder"
        # The lock screen can't sign Face ID, and a card raised after outside text, or by a note from outside, is approved
        # in the app: all of them open it.
        by_hand = proposal.cost or proposal.tier == "auth" or proposal.read_outside or proposal.outside_note
        return Note(
            kind="suggestions" if suggested else "needs_you",
            key=card_id,
            title=proposal.title,
            # A command's one line is written by the model while it may have read anything: no words of it go out.
            body=None if proposal.id.startswith(COMMAND_PROPOSAL) else proposal.summary,
            card_id=card_id,
            proposal_id=proposal.id,
            revision=None if by_hand else proposal.revision,
            category=CATEGORY_OPEN if by_hand else CATEGORY_APPROVE,
            expires=proposal.expires_at,
            private=private,
            read_outside=bool(proposal.read_outside),
            outside_note=proposal.outside_note,
        )

    def done_note(self, proposal) -> Note:
        """Fixed words, never what the proposal did or what came out of it: an approved command's last output
        line has no source to check, so nothing but these words goes to Apple. What happened is in What June Did."""
        failed = proposal.status == "failed"
        return Note(
            kind="done",
            key=f"done:{proposal.id}",
            title="Something went wrong" if failed else "Done",
            body="June couldn't finish what you approved" if failed else "June finished what you approved",
            link="june://activity",
            proposal_id=proposal.id,
        )

    def task_done_note(self, task) -> Note:
        failed = task.status == "failed"
        return Note(
            kind="done",
            key=f"done:{task.id}",
            title="Something went wrong" if failed else "Done",
            body="A task didn't finish" if failed else "June finished a task",
            link="june://activity",
        )

    def browser_note(self) -> Note:
        """The browser waiting on you, worded like its Today card: the site and the kind of help, then June's note."""
        from .browser import help_body, help_title

        browser = self.state.browser
        title, body = help_title(browser.help), help_body(browser.help, browser.note)
        return Note(
            kind="needs_you",
            key="card_browser",
            title=title,
            body=body,
            link="june://browser",
            card_id="card_browser",
            private=self.is_private(text=f"{title} {body or ''}"),
            check=(browser.help or {}).get("reason") == "person_check",
        )

    def browser_reminder_note(self, ends: dt.datetime) -> Note:
        """The one reminder for a Desk task waiting in the browser: the same words as the first, then when it stops."""
        from .browser import help_title

        title = help_title(self.state.browser.help)
        at = f"{ends.hour % 12 or 12}:{ends.minute:02d} {'AM' if ends.hour < 12 else 'PM'}"
        body = f"Still waiting. The task stops at {at}."
        return Note(
            kind="needs_you",
            key=BROWSER_REMINDER,
            title=title,
            body=body,
            link="june://browser",
            card_id="card_browser",
            expires=ends,
            private=self.is_private(text=f"{title} {body}"),
            check=(self.state.browser.help or {}).get("reason") == "person_check",  # under the same hourly ceiling
        )

    def _approval_shown(self, task, shown: set[str]) -> bool:
        """Whether the task waits on an approval that is a proposal with its own note (so it isn't told twice)."""
        run = self.state.tasks.get(task.id)
        return run is not None and any(name == "approval" and data.get("proposal_id") in shown for name, data in run.events)

    def task_waiting_note(self, task) -> Note:
        return Note(
            kind="needs_you",
            key=f"task:{task.id}",
            title=f"{task.title} needs your OK",
            link="june://today",
            card_id=None,
            private=self.is_private(text=task.title),
        )

    def reminder_notes(self, now: dt.datetime) -> list[Note]:
        """The reminders you set that have come due, as a note each (a real server reads them from your phone)."""
        from .life import _id

        notes = []
        for moment, item in self.state.life._due_reminders(now):
            # A day and no time comes through in the morning. The phone says so with all_day (true or false). Without
            # it, midnight can't be told from "no time", and is taken as no time: a push at 00:00 would come through
            # the quiet hours.
            all_day = (item.get("data") or {}).get("all_day")
            if all_day is True or (all_day is None and moment.hour == 0 and moment.minute == 0):
                moment = clock.at(moment.date(), DATE_ONLY_REMINDER_AT)
            if not (now - RECENT_REMINDER <= moment <= now):
                continue
            title = (item.get("title") or "Reminder").strip()
            notes.append(
                Note(
                    kind="reminders",
                    key=f"card_{_id('reminder:' + str(item.get('id')))}",
                    title=title,
                    body="Reminder",
                    card_id=f"card_{_id('reminder:' + str(item.get('id')))}",
                    private=self.is_private(categories=("task",), text=title),
                    categories=("task",),
                )
            )
        return notes

    def recap_note(self, now: dt.datetime) -> Note | None:
        from .activity import RECAP_AT

        if f"{now.hour:02d}:{now.minute:02d}" < RECAP_AT:
            return None
        sentence = self.state.activity.recap(now.date())
        if not sentence:
            return None
        return Note(kind="recap", key=f"recap:{now.date()}", title="What June did today", body=sentence, link="june://activity")

    async def sweep(self, now: dt.datetime | None = None) -> None:
        """Look for what needs a push right now: proposals and the browser waiting on you, reminders that came due,
        the evening recap. A note held back for quiet hours is found again here when they end."""
        if self.apns is None:
            return
        now = now or clock.now()
        notes: list[Note] = []
        waiting = self.state.proposals.all("waiting")
        notes += [self.waiting_note(proposal) for proposal in waiting]
        if self.state.browser.state == "needs_you":
            notes.append(self.browser_note())
            if self._reminder is not None:
                notes.append(self.browser_reminder_note(self._reminder))
        shown = {proposal.id for proposal in waiting}
        for task in self.state.tasks.all():
            # A task waiting for you in the browser is told by the browser's own push, never a second one.
            if task.status == "needs_you" and not self._approval_shown(task, shown) and task.id not in getattr(self.state, "browser_waits", ()):
                notes.append(self.task_waiting_note(task))
        for key, (parked, since) in list(self._parked.items()):
            if now - since > (BRAIN_HELD_FOR if key.startswith("brain:") else HELD_FOR) or (parked.expires is not None and parked.expires <= now):
                del self._parked[key]
            else:
                notes.append(parked)
        if self.state.real:
            notes += self.reminder_notes(now)
        if (recap := self.recap_note(now)) is not None:
            notes.append(recap)
        for note in notes:
            await self.process(note, now)
        self.store.tidy()

    # --- checking and sending ---

    def _allowed_again(self, note: Note) -> bool:
        sent = self.store.sent(note.key)
        return not sent or (note.kind == "needs_you" and "needs_you" not in sent)

    async def process(self, note: Note, now: dt.datetime | None = None) -> str:
        """Check one note against the settings, quiet hours and what was already pushed, then send it.
        Says what happened: off, seen, held, dropped, no device, sent or failed."""
        if self.apns is None:
            return "off"
        async with self._lock:
            now = now or clock.now()
            if not self._allowed_again(note):
                return "seen"
            settings = self.store.settings
            if not settings.on or not getattr(settings.kinds, note.kind, False):
                self.store.mark(note.key, note.kind)  # turned off: it doesn't come back when it is turned on
                return "off"
            if note.expires is not None and note.expires <= now:
                return "expired"
            if note.categories and not note.private and self.is_private(categories=note.categories, text=f"{note.title} {note.body or ''}"):
                note = dataclasses.replace(note, private=True)  # kept home by today's settings, whatever they were when it was made
            if in_quiet_hours(settings, now) and note.kind != "reminders":
                if note.kind == "needs_you":
                    if note.key == "brain:back" and self._parked.pop("brain:down", None) is not None:
                        return "dropped"  # it went down and came back while they were asleep: nothing to tell (and the key stays free for the next time)
                    if note.key.startswith("brain:"):
                        self._parked.setdefault(note.key, (note, now))  # told once: nothing else builds it again
                    return "held"  # waits for the end of the quiet hours, unless it expires first
                self.store.mark(note.key, note.kind)
                return "dropped"
            devices = self.store.devices()
            if not devices:
                self.store.mark(note.key, note.kind)
                return "no device"
            if note.check:
                # At most a few an hour ring your phone, across all sites and whenever they were asked: a page that fakes
                # checks can't keep calling you. The rest stay on the Today card, and are not sent later.
                self._check_pushes = [at for at in self._check_pushes if now - at < dt.timedelta(hours=1)]
                if len(self._check_pushes) >= PUSHED_CHECKS:
                    self.store.mark(note.key, note.kind)
                    return "capped"
            result = await self._deliver(note, devices, now)
            if note.check and result == "sent":
                self._check_pushes.append(now)  # one for the alert, however many phones it went to
            # A model-box alert is told once (``brain:``), so a quiet hour must not lose it: it is sent when they end.
            # A reminder June set herself, or a "done": sent when she goes on. A reminder from the phone is not parked: it may
            # be changed or done by then, so the sweep builds it again from what the phone says now.
            if result == "held" and (note.kind == "done" or (note.kind == "reminders" and note.key.startswith(SET_REMINDER_CARD))):
                self._parked.setdefault(note.key, (note, now))
            else:
                self._parked.pop(note.key, None)
            return result

    async def _deliver(self, note: Note, devices: list[Device], now: dt.datetime) -> str:
        expires = note.expires or now + dt.timedelta(hours=6)
        collapse = hashlib.sha256(note.key.encode()).hexdigest()[:32]

        def payload_for_phone(device: Device) -> Callable[[], dict]:
            shown = note
            if (note.read_outside or note.outside_note) and not self.signs(device.owner):  # approved in the app only
                shown = dataclasses.replace(note, proposal_id=None, revision=None)

            def payload() -> dict:
                # Read when this push is really sent, phone by phone: if the owner turns private on while the first one is
                # on its way, the next ones carry no words. A phone that can't fetch gets the plain alert with no words (while
                # private is on), and no notification id.
                private = self.store.settings.private
                notification_id = None
                if private and device.fetches:
                    notification_id = Words.new_id()
                    self.words.put(notification_id, plain_payload(shown))  # what the phone's extension fetches, kept at home
                return payload_for(shown, private=private, notification_id=notification_id)

            return payload

        sent, retry, held = 0, False, False
        for device in devices:
            if not self.paired(device.owner):
                self.store.drop_token(device.token)
                continue
            acted = await self.state.gate.act(
                "push.send", note.kind, "", None, hands.push(self.apns, device.token, device.environment, payload_for_phone(device), topic_expires=int(expires.timestamp()), collapse=collapse),
            )
            if not acted.ran:
                held = True
                break
            result = acted.value
            if result.ok:
                sent += 1
            elif result.drop:
                self.store.drop_token(device.token)
                log.info("Dropped a push token Apple no longer knows (%s)", result.reason)
            retry = retry or result.retry
        if held and not sent:
            return "held"  # paused or at its limit: nothing is marked, so it is looked at again at the next sweep
        if sent == 0 and retry:
            self._tries[note.key] += 1
            if self._tries[note.key] < MOST_TRIES:
                return "failed"  # tried again at the next sweep
        self._tries.pop(note.key, None)
        self.store.mark(note.key, note.kind)
        return "sent" if sent else "failed"
