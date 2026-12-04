"""Autonomy (contract 0.10): how much June does on her own, per group of actions.

The owner picks Ask me, Just do it or Never for each group. Two things in this module:

- ``Autonomy``, the choices themselves, kept in ``<data_dir>/autonomy.json``. The Sentinel reads them when it
  decides (``Sentinel._decide``), so a group's choice is what its kinds do, under their floors and under the taint
  rule (a Just do it that has read outside text still asks, for the kinds that can carry something out or leave
  something behind).
- ``AutonomyService``, the routes' logic: what ``GET`` shows, and ``PATCH``. A change that makes June do less
  applies at once. A change that makes her do more waits for a ``policy.change`` the owner approves on the phone
  (tier ``auth``, signed). Nothing June can call reaches either: she has no tool for it, and the kinds
  ``policy.change`` and ``device.add`` are ones the Sentinel always denies her.

How this fits the Sentinel's policy file (``sentinel.json``)
-------------------------------------------------------------
The settings are the owner's word on a group, and the policy file can only add caution to it. For a kind in a group,
a verdict, a profile or a rule in the file counts only when it is stricter than the group's choice, and a looser one
is ignored. Caps work the same way: the cap in Settings (else the config's) stands, and the file may lower it.
Kinds that belong to no group (reading, ``command.safe``, ``browser.search``, limits, the pause) are still the
file's, as before.

A server that already has a policy file keeps what it had: the first time the settings are opened, each group takes
the strictest of what its kinds were set to (and a strict profile), the caps and the Just do it limit move over,
those entries are taken out of the file, and a copy of the file as it was stays next to it as
``sentinel.json.before-autonomy``. Rules and limits stay in the file. After that, changing a group through the
settings also takes that group's entries out of the file, so a change you make always shows. ``june doctor`` lists
anything in the file that the settings override or that makes them stricter.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from . import clock, intents
from .errors import ApiError
from .home import write_private
from .models import Money, Proposal, ProposalDetail, iso
from .saving import NotSaved, Saver
from .sentinel import KINDS, ORDER, PROFILES, Sentinel

log = logging.getLogger("june.autonomy")

FILE = "autonomy.json"
CHOICES = ("allow", "ask", "deny")
SHOWN_AS = {"allow": "Just do it", "ask": "Ask me", "deny": "Never"}
MONEY_NAMES = ("per_day", "per_purchase", "just_do_it")
MONEY_LABELS = {"per_day": "Most to spend in a day", "per_purchase": "Most for one purchase", "just_do_it": "Most grants may spend in a day without asking"}


@dataclass(frozen=True)
class Group:
    """One group of kinds of action the owner sets together."""

    id: str
    label: str
    detail: str
    kinds: tuple[str, ...]
    start: str  # where it starts: what its kinds did before there were settings
    stays_home: bool = False  # its actions stay on the owner's own devices and accounts, and can be undone
    loosest: str = "allow"  # a floor of the group's own, on top of its kinds' (commands: the Sentinel lets a file set ``command.run`` loose)

    @property
    def floor(self) -> str:
        """The loosest choice allowed: the strictest of the group's own and its kinds' floors (``allow`` when none has one)."""
        return max((self.loosest, *(KINDS[kind].floor for kind in self.kinds)), key=ORDER.__getitem__)


# The groups in contract 0.10 and 0.11, in the contract's order. Only kinds the server has are listed: the 0.11
# additions that need something this server doesn't have yet (research, app install, jobs that change) are left out.
#
# ``jobs`` starts at Just do it here, where the contract's table says Ask me: today ``schedule_task`` runs at once
# (and refuses itself after outside text), and an ask on an agent tool has no card to answer it. See the pull request.
GROUPS: tuple[Group, ...] = (
    Group("memory", "Remember things", "Note facts and skills for later", ("memory.write", "skill.write"), "allow"),
    Group("files", "Change her own files", "Write files in her own workspace", ("file.write",), "allow"),
    Group("browsing", "Browse and click", "Open pages, follow links and click", ("net.fetch", "browser.navigate", "browser.click", "research.run"), "allow"),
    # ``reminders.add`` and ``reminders.done`` are the phone's own Reminders app (a phone task): the same group as June's own
    # reminders, so Never for Reminders stops both.
    Group("reminders", "Reminders", "Add and complete reminders", ("reminder.write", "reminders.add", "reminders.done"), "allow", stays_home=True),
    Group("mail_filing", "File and label mail", "Move and label mail in your inbox", ("mail.file",), "ask", stays_home=True),
    Group("drafts", "Save drafts to your mail", "Put a draft in your own Drafts folder", ("mail.draft",), "allow", stays_home=True),
    Group("calendar", "Calendar", "Add and change events", ("calendar.write",), "ask"),
    Group("apps", "Make and change her apps", "Build and edit her own small apps", ("app.write",), "ask"),
    Group("jobs", "Plan work for later", "Schedule tasks that start on their own", ("job.create",), "allow"),
    Group("connectors", "Use connected services", "Call tools on services you connected", ("mcp.call",), "ask"),
    Group("forms", "Type and submit on sites", "Fill in forms, submit them and download files", ("browser.type", "browser.submit", "browser.download"), "ask"),
    Group("commands", "Run commands", "Run commands in her workspace", ("command.run",), "ask", loosest="ask"),
    Group("sending", "Send as you", "Send mail and messages in your name", ("mail.send", "message.send"), "ask"),
    Group("money", "Spend money", "Buy things and pay", ("purchase", "payment", "browser.checkout"), "ask"),
    Group("signins", "Sign in to sites", "Use your saved sign-ins and secrets", ("browser.signin", "secret.read"), "ask"),
    Group("trust", "New connectors, skills and apps", "Add connectors and skills from outside", ("mcp.connect", "skill.install", "app.install"), "ask"),
)
BY_ID = {group.id: group for group in GROUPS}
BY_KIND = {kind: group for group in GROUPS for kind in group.kinds}


def group_of(kind: str) -> Group | None:
    return BY_KIND.get(str(kind or "").strip().lower())


def strictest(*choices: str) -> str:
    return max(choices, key=ORDER.__getitem__)


MOST_DIGITS, MOST_DECIMALS = 12, 6  # a sum of money is never bigger than this, or finer: nothing is ever expanded past it


def amount_of(value: Any, *, kept: bool = False) -> Decimal | None:
    """A sum of money from text: a plain amount of 0 or more. An exponent that would make it huge ("1e99999999") is
    refused before anything is written out. ``kept`` is for what is already in a file (the settings' own, or a cap a
    policy file had): it may have more places than a new amount may, so a long old cap is never lost, but nothing
    absurd is expanded."""
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    exponent = amount.as_tuple().exponent
    most, finest = (40, 40) if kept else (MOST_DIGITS, MOST_DECIMALS)
    if amount.adjusted() >= most or (isinstance(exponent, int) and exponent < -finest):
        return None
    return amount


def plain(amount: Decimal) -> str:
    """An amount as the contract writes one: a decimal string with no exponent ("100", "6.75")."""
    text = format(amount, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# --- the choices -----------------------------------------------------------------------------------------


class Autonomy:
    """The owner's choice for each group and their own spending amounts, kept in ``autonomy.json``.

    A group with no choice kept is at its start. A choice is never looser than its group's floor, whatever the file
    says. A file that can't be read is not a reason to let more through: every group that would be Just do it asks
    until it is fixed (``problem`` says so), and nothing is saved over it."""

    def __init__(self, path: Path | None = None, currency: str = "USD") -> None:
        self.path = path
        self.currency = currency
        self.problem = ""
        self.adopted = ""  # when the settings took over what the policy file held, if they did
        self._choices: dict[str, str] = {}
        self._money: dict[str, Decimal] = {}
        self._send_mail = False  # sending mail is its own switch, off until the owner turns it on (a policy.change)
        self._lock = threading.RLock()
        self.saver = Saver(path.parent if path is not None else None)  # saving.py: the server gives every store the same one
        self.exists = False
        self._load()

    @classmethod
    def open(cls, data_dir: Path, sentinel: Sentinel | None = None, *, currency: str = "USD") -> Autonomy:
        """The settings of a server. The first time on a server that has a policy file, they take over what it
        held for the groups (see the module's notes)."""
        store = cls(Path(data_dir) / FILE, currency)
        if not store.exists and sentinel is not None and not store.problem:
            try:
                store._adopt(sentinel)
            except (OSError, ValueError) as problem:
                log.warning("Couldn't carry the policy file over to the autonomy settings (%s). It stays as it was.", type(problem).__name__)
        return store

    # --- keeping them ---

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as problem:
            self._unreadable(type(problem).__name__)
            return
        self.exists = True
        try:
            groups, money = raw.get("groups", {}), raw.get("money", {})
            if not isinstance(raw, dict) or not isinstance(groups, dict) or not isinstance(money, dict):
                raise ValueError("wrong shape")
            for name, choice in groups.items():
                if name not in BY_ID or choice not in ORDER:
                    raise ValueError(f"{name}: {choice!r}")
                self._choices[name] = choice
            for name, value in money.items():
                amount = amount_of(value, kept=True)
                if name not in MONEY_NAMES or amount is None:
                    raise ValueError(f"money: {name}")
                self._money[name] = amount
            if not isinstance(raw.get("send_mail", False), bool):
                raise ValueError("send_mail")
            self._send_mail = raw.get("send_mail", False)
            self.adopted = str(raw.get("adopted") or "")
        except (ValueError, TypeError, AttributeError) as problem:
            self._choices, self._money = {}, {}
            self._unreadable(str(problem)[:60])

    def _unreadable(self, why: str) -> None:
        self.exists = True
        self.problem = f"{FILE} can't be read ({why})"
        log.warning("%s. Every group that was Just do it asks until it is fixed.", self.problem)

    def _save(self, takes: bool = False) -> None:
        """Write the settings (saving.py): ``NotSaved``, a 503, if they can't be. ``takes``: they only make June do less, so
        they are in effect already, and are kept and tried again."""
        if self.path is None:
            return
        if self.problem:
            raise ApiError(503, "unavailable", "June can't read her autonomy settings, so she can't change them. Fix or delete autonomy.json first.")
        saved = {"groups": dict(sorted(self._choices.items())), "money": {name: plain(amount) for name, amount in sorted(self._money.items())}}
        if self._send_mail:
            saved["send_mail"] = True
        if self.adopted:
            saved["adopted"] = self.adopted
        self.saver.write(self.path, json.dumps(saved, indent=2, sort_keys=True) + "\n", takes=takes)
        self.exists = True

    # --- reading them ---

    def choice(self, group_id: str) -> str:
        """The choice for a group, never looser than its floor."""
        group = BY_ID[group_id]
        with self._lock:
            chosen = self._choices.get(group_id, group.start)
            if self.problem:
                chosen = strictest(chosen, "ask") if group.start != "deny" else chosen
        return strictest(chosen, group.floor)

    def choice_for(self, kind: str) -> str | None:
        """What the owner chose for the group ``kind`` is in, or None for a kind in no group."""
        group = group_of(kind)
        return self.choice(group.id) if group is not None else None

    @property
    def send_mail(self) -> bool:
        """Whether June may send mail at all. Off unless the owner turned it on; an unreadable file leaves it off."""
        with self._lock:
            return self._send_mail and not self.problem

    def money(self, name: str) -> Decimal | None:
        """The owner's own amount for ``per_day``, ``per_purchase`` or ``just_do_it``, or None when not set here."""
        with self._lock:
            return self._money.get(name)

    # --- changing them (the service decides whether it may) ---

    def set(
        self, choices: dict[str, str] | None = None, money: dict[str, Decimal | None] | None = None, send_mail: bool | None = None,
        *, takes: bool = False,
    ) -> None:
        """Keep these choices and amounts (None clears an amount). All or nothing: a failed save changes nothing, unless they
        only make June do less (``takes``): then they stay in effect, and the answer is a 503 that says they are not saved
        yet (saving.py), until they are."""
        with self._lock:
            was = (dict(self._choices), dict(self._money), self._send_mail)
            try:
                if send_mail is not None:
                    self._send_mail = bool(send_mail)
                for name, choice in (choices or {}).items():
                    self._choices[name] = choice
                for name, amount in (money or {}).items():
                    if amount is None:
                        self._money.pop(name, None)
                    else:
                        self._money[name] = amount
                self._save(takes=takes)
            except BaseException as problem:
                if not (takes and isinstance(problem, NotSaved)):
                    self._choices, self._money, self._send_mail = was
                raise

    # --- taking over a policy file ---

    def _adopt(self, sentinel: Sentinel) -> None:
        """First time on a server with a policy file: carry its verdicts, profile and caps for the groups over."""
        with sentinel._lock:
            sentinel._load_policy()
            policy = sentinel._policy
            if policy.broken:
                return  # the file can't be read: nothing is moved, and the Sentinel does nothing until it is fixed
        if not sentinel.policy_path.is_file():
            self._save()  # nothing to carry over: mark the settings as begun
            return
        for group in GROUPS:
            # Reminders used to pass the gate as ``job.create``: what the file said about that still holds for them.
            kinds = (*group.kinds, "job.create") if group.id == "reminders" else group.kinds
            said = strictest(*(self._file_verdict(policy, kind) or KINDS[kind].default for kind in kinds))
            said = strictest(said, group.floor)
            if said != group.start:
                self._choices[group.id] = said
        for name, found in (("per_day", policy.cap), ("per_purchase", policy.per_purchase), ("just_do_it", policy.just_do_it)):
            if found is not None:
                self._money[name] = found
        self.adopted = iso(clock.now())
        self._save()  # the settings hold it all before the file lets go of it
        backup = sentinel.policy_path.with_name(sentinel.policy_path.name + ".before-autonomy")
        if not backup.exists():
            write_private(backup, sentinel.policy_path.read_text(encoding="utf-8"))
        moved = sentinel.drop_from_file([kind for group in GROUPS for kind in group.kinds], profile=True, caps=True)
        if moved:
            kept = ", ".join(f"{group_id}={choice}" for group_id, choice in sorted(self._choices.items())) or "all at their start"
            sentinel.admin("autonomy", "settings", f"took over the policy file's verdicts, profile and caps ({kept}); a copy is next to the file", by="server")

    @staticmethod
    def _file_verdict(policy, kind: str) -> str | None:
        """What the policy file's profile and verdicts say for ``kind`` (not its rules), or None."""
        said = PROFILES.get(policy.profile, {}).get(kind)
        return policy.verdicts.get(kind, said)

    # --- what disagrees, for ``june doctor`` ---

    def notes(self, sentinel: Sentinel) -> list[str]:
        """Plain sentences for what the policy file says that the settings override or that makes them stricter."""
        with sentinel._lock:
            sentinel._load_policy()
            policy = sentinel._policy
        found: list[str] = []
        if policy.broken:
            return found
        for group in GROUPS:
            mine = self.choice(group.id)
            for kind in group.kinds:
                said = self._file_verdict(policy, kind)
                if said is None or said == mine:
                    continue
                if ORDER[said] > ORDER[mine]:
                    found.append(f"sentinel.json sets {kind} to {SHOWN_AS[said]}, stricter than {group.label} in Settings ({SHOWN_AS[mine]}). The stricter one holds.")
                else:
                    found.append(f"sentinel.json sets {kind} to {SHOWN_AS[said]}, but {group.label} in Settings is {SHOWN_AS[mine]}. Settings win.")
        for rule in policy.rules:
            wild = rule["kind"].endswith(".*")
            kinds = [kind for kind in BY_KIND if (kind.startswith(rule["kind"][:-1]) if wild else kind == rule["kind"])]
            for kind in kinds:
                mine = self.choice(BY_KIND[kind].id)
                if ORDER[rule["verdict"]] < ORDER[mine]:
                    found.append(f"A rule in sentinel.json ({rule['kind']} {rule['target']}: {SHOWN_AS[rule['verdict']]}) is looser than {BY_KIND[kind].label} in Settings ({SHOWN_AS[mine]}), so it is ignored.")
                    break
        theirs = {"per_day": policy.cap, "per_purchase": policy.per_purchase, "just_do_it": policy.just_do_it}
        for name, found_amount in theirs.items():
            mine = sentinel.caps_if()[name]
            own = self.money(name)
            if found_amount is not None and own is not None and found_amount != own:
                found.append(f"sentinel.json has {MONEY_LABELS[name].lower()} at {plain(found_amount)}, Settings at {plain(own)}. The lower one holds.")
        return found


# --- the shapes of the routes ----------------------------------------------------------------------------


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AutonomyGroup(Model):
    id: str
    label: str
    detail: str | None = None
    choice: str
    floor: str | None = None
    kinds: list[str]
    stays_home: bool | None = None


class MoneyLimits(Model):
    per_day: Money | None = None
    per_purchase: Money | None = None
    just_do_it: Money | None = None
    saved_card: bool = False


class AutonomyView(Model):
    groups: list[AutonomyGroup]
    money: MoneyLimits
    signed_only: bool
    send_mail: bool = False


class GroupChoice(Model):
    id: str
    choice: str


class MoneyPatch(Model):
    per_day: Money | None = None
    per_purchase: Money | None = None
    just_do_it: Money | None = None
    saved_card: bool | None = None


class AutonomyPatch(Model):
    groups: list[GroupChoice] | None = None
    money: MoneyPatch | None = None
    signed_only: bool | None = None
    send_mail: bool | None = None


class Changed(Model):
    autonomy: AutonomyView
    proposal: Proposal | None = None


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


# --- the service -----------------------------------------------------------------------------------------


class AutonomyService:
    """``GET`` and ``PATCH /settings/autonomy`` for one server: the choices, the Sentinel that reads them, the signing
    switch, the devices that can sign and the proposals a looser change waits on."""

    def __init__(self, store: Autonomy, sentinel: Sentinel, devices, proposals, settings) -> None:
        self.store = store
        self.sentinel = sentinel
        self.devices = devices
        self.proposals = proposals
        self.settings = settings
        self._lock = threading.RLock()
        self._pending: tuple[str, dict[str, Any]] | None = None  # the policy.change waiting, and the changes it holds

    @property
    def currency(self) -> str:
        return self.store.currency

    # --- what is set now ---

    def effective(self, group: Group) -> str:
        """A group's choice as it holds today: the settings', or the policy file's if that is stricter."""
        said = [self.store.choice(group.id)]
        said += [found for kind in group.kinds if (found := self.sentinel.file_says(kind)) is not None]
        return strictest(*said)

    def view(self) -> AutonomyView:
        caps = self.sentinel.caps_if()

        def money(amount: Decimal | None) -> Money | None:
            return Money(amount=plain(amount), currency=self.currency) if amount is not None else None

        groups = []
        for group in GROUPS:
            floor = group.floor
            groups.append(AutonomyGroup(
                id=group.id, label=group.label, detail=group.detail, choice=self.effective(group),
                floor=floor if floor != "allow" else None, kinds=list(group.kinds), stays_home=True if group.stays_home else None,
            ))
        return AutonomyView(
            groups=groups,
            money=MoneyLimits(
                per_day=money(caps["per_day"]), per_purchase=money(caps["per_purchase"]), just_do_it=money(caps["just_do_it"]),
                saved_card=bool(self.settings.actions.pay_with_saved_card),
            ),
            signed_only=self.devices.moving.signed_only,
            send_mail=self.store.send_mail,
        )

    def _now(self) -> dict[str, Any]:
        """Every setting as it holds today, by key: ``group:<id>``, the three amounts and ``signed_only``."""
        caps = self.sentinel.caps_if()
        found: dict[str, Any] = {f"group:{group.id}": self.effective(group) for group in GROUPS}
        found.update({name: caps[name] for name in MONEY_NAMES})
        found["signed_only"] = self.devices.moving.signed_only
        found["send_mail"] = self.store.send_mail
        return found

    # --- changing them ---

    def _wanted(self, body: AutonomyPatch) -> dict[str, Any]:
        """What the body asks for, by key, checked: ``422`` for anything that isn't allowed."""
        wanted: dict[str, Any] = {}
        for item in body.groups or []:
            group = BY_ID.get(item.id)
            if group is None:
                raise invalid(f"groups: no group called {item.id}")
            if item.choice not in CHOICES:
                raise invalid("groups: choice is allow, ask or deny")
            if f"group:{item.id}" in wanted:
                raise invalid(f"groups: {item.id} twice")
            if ORDER[item.choice] < ORDER[group.floor]:
                raise invalid(f"groups: {group.label} can't be looser than {SHOWN_AS[group.floor]}")
            wanted[f"group:{item.id}"] = item.choice
        if body.money is not None:
            sent = body.money.model_fields_set
            for name in MONEY_NAMES:
                if name not in sent:
                    continue
                given = getattr(body.money, name)
                if given is None:
                    wanted[name] = None
                    continue
                if given.currency.upper() != self.currency:
                    raise invalid(f"money.{name}: this server counts in {self.currency}")
                amount = amount_of(given.amount)
                if amount is None:
                    raise invalid(f"money.{name}: an amount of 0 or more, as a decimal string")
                wanted[name] = amount
            if body.money.saved_card is not None and body.money.saved_card != bool(self.settings.actions.pay_with_saved_card):
                raise invalid("money.saved_card: not something this server can change from here yet. It is set in the config.")
        if body.send_mail is not None:
            wanted["send_mail"] = body.send_mail
        if body.signed_only is not None:
            wanted["signed_only"] = body.signed_only
        return wanted

    def _looser(self, key: str, now: Any, new: Any) -> bool | None:
        """Whether going from ``now`` to ``new`` makes June do more (True), less (False), or changes nothing (None)."""
        if key.startswith("group:"):
            return None if ORDER[new] == ORDER[now] else ORDER[new] < ORDER[now]
        if key in ("signed_only", "send_mail"):
            if bool(new) == bool(now):
                return None
            return bool(new) if key == "send_mail" else not new  # sending on, or signed only off, is June doing more
        # An amount. ``new`` is what the owner's setting becomes; what holds then also depends on the config and the file.
        after = self.sentinel.caps_if(**{key: new})[key]
        if key == "just_do_it":  # a higher limit lets grants spend more; none at all lets them spend nothing
            then, was = after or Decimal(0), now or Decimal(0)
            return None if then == was else then > was
        # A cap: none at all is the loosest of all.
        if after == now:
            return None
        return after is None or (now is not None and after > now)

    def patch(self, body: AutonomyPatch, by: str = "app") -> Changed:
        """Apply what makes June do less, and put what makes her do more on a ``policy.change``."""
        with self._lock:
            wanted = self._wanted(body)
            now = self._now()
            if wanted.get("signed_only") is True and not now["signed_only"] and not self.devices.signers():
                raise ApiError(409, "conflict", "Signed only needs a device that signs. Update June on your phone first.")
            strict: dict[str, Any] = {}
            loose: dict[str, Any] = {}
            for key, new in wanted.items():
                direction = self._looser(key, now[key], new)
                if direction is True:
                    loose[key] = new
                elif direction is False:
                    strict[key] = new
                elif key.startswith("group:") and ORDER[new] > ORDER[self.store.choice(key.removeprefix("group:"))]:
                    # What shows is the strictest of the group's kinds, because the policy file makes one of them stricter.
                    # Asking for that same choice makes the whole group so, and takes the file's entry out.
                    strict[key] = new
                # A stricter value for a key also ends any wait for a looser one on it, and so does asking for what it is already.
            if self.store.problem and (strict or loose):
                raise ApiError(503, "unavailable", "June can't read her autonomy settings, so she can't change them. Fix or delete autonomy.json first.")
            if strict:
                self._apply(strict, by, "stricter")
            proposal = self._wait_on(loose, set(wanted), by)
            return Changed(autonomy=self.view(), proposal=proposal)

    def _apply(self, changes: dict[str, Any], by: str, how: str) -> None:
        """Carry out changes that are already allowed. The signing switch goes last: it is the one that can refuse.

        What makes June do less (``how`` is "stricter") is in effect first: if it can't be saved it stays, the rest is done
        all the same (what the policy file said is left as it is, the log gets its line), and the answer is the 503 that says
        so (saving.py). What makes her do more is saved first, and the first thing that can't be saved stops it, unchanged."""
        choices = {key.removeprefix("group:"): value for key, value in changes.items() if key.startswith("group:")}
        money = {name: changes[name] for name in MONEY_NAMES if name in changes}
        taking = how == "stricter"
        unsaved: NotSaved | None = None

        def keep(work) -> bool:
            """Do it. False when it is in effect but couldn't be saved yet, and the 503 is for later."""
            nonlocal unsaved
            try:
                work()
            except NotSaved as problem:
                if not problem.kept:
                    raise
                unsaved = unsaved or problem
                return False
            return True

        if choices or money:
            # The group's entries in the policy file go, so what is shown and what holds are the same. A strict profile,
            # which names kinds in several groups, is carried into the other groups first. Not while the settings aren't
            # on the disk: the file only ever makes a group stricter, and a restart must not find it looser.
            saved = keep(self._fold_profile)
            saved = keep(lambda: self.store.set(choices, money, takes=taking)) and saved
            if saved:
                try:
                    self.sentinel.drop_from_file([kind for group_id in choices for kind in BY_ID[group_id].kinds], caps=list(money))
                except OSError as problem:
                    log.warning("Couldn't tidy the policy file (%s). It only keeps a group stricter, so it stays as it is.", problem.strerror)
        if "send_mail" in changes:
            keep(lambda: self.store.set(send_mail=bool(changes["send_mail"]), takes=taking))
        if "signed_only" in changes:
            keep(lambda: self.devices.moving.set_signed_only(bool(changes["signed_only"]), self.devices))
        for key, value in changes.items():
            shown = SHOWN_AS.get(value) if key.startswith("group:") else ("on" if value is True else "off" if value is False else "none" if value is None else plain(value))
            self.sentinel.admin("autonomy", key.removeprefix("group:"), f"{how}: {shown}", by=by)
        if money or "signed_only" in changes:
            self.sentinel.changed()  # the gate shows the caps and signed only: its watchers look again
        if unsaved is not None:
            raise unsaved

    def _fold_profile(self) -> None:
        """Move a strict profile's verdicts into the groups that hold the kinds it names, then drop the profile: it
        would otherwise keep a group stricter than the owner just made it."""
        with self.sentinel._lock:
            self.sentinel._load_policy()
            profile = self.sentinel._policy.profile
        named = PROFILES.get(profile, {})
        if not named:
            return
        found: dict[str, str] = {}
        for kind, said in named.items():
            group = group_of(kind)
            if group is not None:
                found[group.id] = strictest(found.get(group.id, "allow"), said)
        self.store.set({group_id: strictest(self.store.choice(group_id), said) for group_id, said in found.items()}, takes=True)
        self.sentinel.drop_from_file([], profile=True)  # only once the groups hold what it said: ``NotSaved`` above skips this

    # --- what waits for the owner ---

    def _wait_on(self, loose: dict[str, Any], touched: set[str], by: str) -> Proposal | None:
        """A ``policy.change`` that holds ``loose``, with what an earlier one still held that this change doesn't touch.
        The older one is withdrawn: one waits at a time, so approving it can never undo a later, stricter choice. One
        that was approved a moment ago and isn't applied yet loses the keys this change touches too: it applies the rest."""
        old = self._pending
        merged = dict(loose)
        if old is not None:
            if self._waiting(old[0]):
                merged = {**{key: value for key, value in old[1].items() if key not in touched}, **loose}
                if merged == old[1]:
                    return self.proposals.get(old[0])  # the same wait: the same proposal
                self.proposals.expire(old[0])
            for key in touched:  # an approval can slip in just before the expiry: it reads these live changes when it runs
                old[1].pop(key, None)
        self._pending = None
        if not merged:
            return None
        proposal = self._propose(merged)
        self._pending = (proposal.id, merged)
        return proposal

    def _waiting(self, proposal_id: str) -> bool:
        try:
            return self.proposals.get(proposal_id).status == "waiting"
        except ApiError:
            return False

    def _lines(self, changes: dict[str, Any]) -> list[tuple[str, str, str]]:
        """What each change is, in the owner's words: (key, label, value after)."""
        now = self._now()
        lines = []
        for key, new in changes.items():
            if key.startswith("group:"):
                group = BY_ID[key.removeprefix("group:")]
                lines.append((key, group.label, f"{SHOWN_AS[now[key]]} to {SHOWN_AS[new]}"))
            elif key == "signed_only":
                lines.append((key, "Signed only", "off"))
            elif key == "send_mail":
                lines.append((key, "Sending mail", "off to on"))
            else:
                was, after = now[key], new
                lines.append((key, MONEY_LABELS[key], f"{plain(was) if was is not None else 'no limit'} to {plain(after) if after is not None else 'no limit'} {self.currency}"))
        return lines

    def _propose(self, changes: dict[str, Any]) -> Proposal:
        lines = self._lines(changes)
        details = [ProposalDetail(id=key.replace(":", "_"), label=label, value=value, editable=False) for key, label, value in lines]
        text = "".join(f"{label}: {value}\n" for _key, label, value in lines)
        count = len(lines)
        proposal = Proposal(
            id=f"prop_policy_{secrets.token_hex(5)}",
            kind="other",
            title="Let June do more on her own",
            summary=(lines[0][1] + ": " + lines[0][2] if count == 1 else f"{count} settings that let June do more without asking you.")[:200],
            details=details,
            revision=1,
            can_undo=True,
            status="waiting",
        )
        stored = changes  # the live changes: a later change takes keys out of them before an approval applies them

        async def approved() -> tuple[bool, str]:
            return await asyncio.to_thread(self._approved, proposal.id, stored)

        return self.proposals.add(
            proposal, action=approved,
            intent=intents.parts("policy.change", "autonomy", lambda text=text: text, at_least="auth"),
        )

    def _approved(self, proposal_id: str, changes: dict[str, Any]) -> tuple[bool, str]:
        """The owner approved: make the changes. A key that already holds what it asks for has nothing left to do."""
        with self._lock:
            if self._pending is not None and self._pending[0] == proposal_id:
                self._pending = None
            try:
                now = self._now()
                still = {key: value for key, value in changes.items() if self._looser(key, now[key], value) is not None}
                for key, value in still.items():  # the floors, once more: a setting a newer server tightened can't be passed
                    if key.startswith("group:") and ORDER[value] < ORDER[BY_ID[key.removeprefix("group:")].floor]:
                        return False, "That is looser than this group is allowed to be."
                who = self.proposals.get(proposal_id).approved_by  # the phone that said yes, by the name it was given
                self._apply(still, (who.name if who and who.name else "app"), "approved")
            except ApiError as problem:
                return False, problem.message
            return True, "Done. June's settings are changed."

