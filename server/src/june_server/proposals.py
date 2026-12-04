"""Proposals and drafts.

A proposal is anything that spends money, sends something as you, books
something, or cannot be undone. The server never does it before you approve.

What keeps an approval honest:

- a proposal is decided once, and an approval runs once;
- details are changed with a separate edit, which leaves the proposal waiting
  and gives it a new ``revision`` (and, where it matters, a new cost);
- your decision names the revision you were looking at. If the proposal has
  changed since, the decision is refused, so the cost you confirmed is the
  cost that is charged;
- since contract 0.10 every proposal carries an intent (``intents.py``) that
  the phone signs, with the SHA-256 of everything it will do. A signature
  counts once (its nonce is kept), and just before an approved action runs its
  content is written out again: if it no longer hashes to what was signed,
  nothing runs and the proposal ends ``failed``.

In this skeleton "doing it" is pretend: after an approval the proposal waits a
moment and then says it is done. Nothing is ordered, booked, sent or paid.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import secrets
import tempfile
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import clock, intents, taint
from .errors import ApiError, not_found
from .intents import Parts
from .models import Action, ApprovedBy, Card, Draft, DraftPatch, DraftSaved, Money, Proposal, ProposalDetail, ProposalEdit
from .signing import Approval

log = logging.getLogger("june.drafts")
MOST_DRAFTS = 50  # June's drafts kept on a real server, the oldest going first: one you edited, opened or sent is never one of them
DRAFT_CARD = "card_draft_"  # a draft's card on Today is DRAFT_CARD + its id


def draft_card(draft: Draft, to: list[str] | None = None) -> Card:
    """The card on Today that opens a draft June wrote ("See the draft"). The body of a card with a ``draft`` action is the draft.
    ``to`` is who it says the draft is to (``Drafts.shown_to``): the draft's own words when it is left out."""
    who = ", ".join((draft.to or []) if to is None else to)
    return Card(
        id=f"{DRAFT_CARD}{draft.id}", kind="other", tag="Draft", pebble="mist",
        title=(f"Draft {draft.kind}" + (f" to {who}" if who else ""))[:100], body=draft.text[:600],
        actions=[Action(id=f"act_draft_{draft.id}", label="See the draft", kind="draft", target=draft.id)],
        sources=[], created_at=draft.updated_at,
    )
DECIDED_AS = {"approve": ("approved", "done", "failed"), "deny": ("denied",)}
MOST_OF_ONE_THING = 20
LIFETIME = dt.timedelta(hours=24)  # how long a proposal can wait, at most
LIFETIME_WITH_COST = dt.timedelta(hours=1)  # and one that spends money
KEEP_DAYS = 7  # days of approved amounts kept; only today's count against the cap
REMOVED = "The phone that approved this was removed before it started, so nothing ran."
NOT_DECIDED = "June restarted before this was decided. Ask again."
NOT_FINISHED = "June restarted while this was running. It may or may not have happened. Check before you try again."
CHANGED = "Not done: what it would do changed after you approved it. Ask again to see the new version."
MOST_NONCES = 10_000  # nonces of accepted signatures kept; the oldest go first


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


@dataclass(frozen=True)
class Approver:
    """Who is deciding, as far as the server knows. On a server that doesn't number its devices yet there is only a name."""

    device_id: str | None = None
    name: str | None = None


class Proposals:
    device_here: Callable[[str], bool] | None = None  # whether the device that approved is still paired (set by the app)

    def __init__(
        self, delay: float, on_change: Callable[[Proposal], None] | None = None, path: Path | None = None,
    ) -> None:
        self._delay = delay
        self._on_change = on_change
        self._lock = threading.RLock()  # routes run in worker threads: one save at a time, each of the state as it is then
        self._path = path  # on a real server proposals are kept here, so a restart doesn't lose them
        self._resume: dict[str, dict] = {}  # what could rebuild an action after a restart (kept, not used yet)
        self._items: dict[str, Proposal] = {}
        self._outcomes: dict[str, str] = {}
        # Proposals that do something real: the action runs on approval and says (ok, result).
        self._actions: dict[str, Callable[[], Awaitable[tuple[bool, str]]]] = {}
        self._each: dict[str, Decimal] = {}  # the price of one, where a quantity can change
        self._approved: list[tuple[dt.date, Decimal, str]] = []  # (day, cost, the proposal it came from; "" if kept without one)
        self._spending: set[str] = set()  # approved purchases that came to the step that can move money: their cost stays counted
        self._jobs: set[asyncio.Task] = set()
        self._linked: dict[str, str] = {}  # proposal id -> the Desk task awaiting it, for proposals whose intent doesn't name one (a browser step)
        self._parts: dict[str, Parts] = {}  # how to write each proposal's content again (not kept: it is code)
        self._content: dict[str, str] = {}  # the content the current intent's digest covers
        self._approvals: dict[str, dict] = {}  # the approval as saved: device, key, signature, grant
        self._nonces: dict[str, None] = {}  # nonces of signatures already accepted, oldest first
        self._on_deny: dict[str, Callable[[], None]] = {}
        self._on_changed: dict[str, Callable[[], None]] = {}
        # Told of each first answer once it is saved: (proposal, "approved" or "denied", who answered). The gate's log.
        self.on_decided: Callable[[Proposal, str, ApprovedBy | None], None] | None = None
        self.ended_by_restart: list[str] = []  # ids a restart just ended (waiting -> expired, approved -> failed), for the state to say so
        self._acked: set[str] = set()  # restart notes the owner has closed on Today
        if path is not None:
            self._load()

    # --- keeping them across a restart ---

    def _load(self) -> None:
        """Read what was kept. An action is code and is not kept, so what was waiting on one is over."""
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            entries, days = saved["proposals"], saved.get("approved", [])
            if not isinstance(entries, list) or not isinstance(days, list):
                raise TypeError("not a list")
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as problem:
            log.warning("Couldn't read the saved proposals (%s). Starting with none.", type(problem).__name__)
            return
        skipped = 0
        for entry in entries:
            try:  # one that isn't whole is left out, not all of them
                proposal = Proposal.model_validate(entry["proposal"])
                outcome = entry.get("outcome")
                resume = entry.get("resume")
                each = Decimal(entry["each"]) if entry.get("each") is not None else None
            except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation):
                skipped += 1
                continue
            self._items[proposal.id] = proposal
            self._outcomes[proposal.id] = outcome if isinstance(outcome, str) else "Done"
            if isinstance(resume, dict):
                self._resume[proposal.id] = resume
            if isinstance(entry.get("content"), str):
                self._content[proposal.id] = entry["content"]
            if isinstance(entry.get("approval"), dict):
                self._approvals[proposal.id] = entry["approval"]
            if each is not None:
                self._each[proposal.id] = each
        acked = saved.get("acked", [])
        self._acked = {item for item in acked if isinstance(item, str)} if isinstance(acked, list) else set()
        nonces = saved.get("nonces", [])
        self._nonces = {nonce: None for nonce in nonces if isinstance(nonce, str)} if isinstance(nonces, list) else {}
        for day in days:
            try:
                self._approved.append((dt.date.fromisoformat(day[0]), Decimal(day[1]), day[2] if len(day) > 2 and isinstance(day[2], str) else ""))
            except (ValueError, TypeError, IndexError, KeyError, InvalidOperation):
                skipped += 1
        if skipped:
            log.warning("Left out %s saved proposals or amounts that couldn't be read", skipped)
        if self._end_unfinished():
            self._save()

    def _end_unfinished(self) -> bool:
        """What was waiting can never run now, and what was running may or may not have finished. Nothing is run again."""
        found = False
        for proposal in self._items.values():
            if proposal.status == "waiting":
                late = proposal.expires_at is not None and proposal.expires_at < clock.now()
                proposal.status = "expired"
                proposal.result = None if late else NOT_DECIDED
            elif proposal.status == "approved":
                proposal.status = "failed"
                proposal.result = NOT_FINISHED
            else:
                continue
            self.ended_by_restart.append(proposal.id)
            found = True
        return found

    def _save(self) -> bool:
        """Write everything down. False if it couldn't be written (the memory is still right, the file is behind)."""
        if self._path is None:
            return True
        with self._lock:  # built and written together, so a slower save can never put an older picture over a newer one
            return self._write()

    def _write(self) -> bool:
        first = clock.today() - dt.timedelta(days=KEEP_DAYS)
        self._approved = [entry for entry in self._approved if entry[0] >= first]
        saved = {
            "proposals": [
                {
                    "proposal": proposal.model_dump(mode="json", exclude_none=True),
                    "outcome": self._outcomes.get(proposal.id, "Done"),
                    "each": str(self._each[proposal.id]) if proposal.id in self._each else None,
                    "resume": self._resume.get(proposal.id),
                    "content": self._content.get(proposal.id),
                    "approval": self._approvals.get(proposal.id),
                }
                for proposal in self._items.values()
            ],
            "approved": [[day.isoformat(), str(amount), proposal_id] for day, amount, proposal_id in self._approved],
            "nonces": list(self._nonces),
            "acked": sorted(self._acked & set(self._items)),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # What June asks you about is private: the scratch file is made for its owner only (mode 600), then replaces the old one.
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self._path.parent, delete=False) as scratch:
                scratch.write(json.dumps(saved))
            os.replace(scratch.name, self._path)
        except OSError as problem:
            log.warning("Couldn't keep the proposals: %s", problem.strerror)
            return False
        return True

    def has(self, proposal_id: str) -> bool:
        return proposal_id in self._items

    def add(
        self,
        proposal: Proposal,
        outcome: str = "Done",
        action: Callable[[], Awaitable[tuple[bool, str]]] | None = None,
        resume: dict | None = None,
        *,
        intent: Parts | None = None,
        on_deny: Callable[[], None] | None = None,
        on_changed: Callable[[], None] | None = None,
        read_outside: bool = False,
    ) -> Proposal:
        """Keep a proposal. ``resume`` is a small JSON dict naming what could rebuild the action after a restart (saved, not used yet).

        ``intent`` says what the action is, for the intent the phone signs (``intents.parts``). Without it the
        proposal's own title, details and cost are its content. ``on_deny`` runs when the owner says no; ``on_changed`` when
        the approved action can't run because what it would do changed. ``read_outside`` is the gate's taint for the turn
        that raised it (``Decision.tainted``): the proposal says so, and its tier is ``auth`` (``intents.tier_for``)."""
        if read_outside:
            proposal.read_outside = True
        # Nothing waits for ever: a day at most, an hour if it spends money.
        latest = clock.now() + (LIFETIME_WITH_COST if proposal.cost else LIFETIME)
        if proposal.expires_at is None or proposal.expires_at > latest:
            proposal.expires_at = latest
        self._mark_notes(proposal)
        made = intent or intents.from_proposal(proposal)
        self._parts[proposal.id] = made
        self._sign_up(proposal)
        if on_deny is not None:
            self._on_deny[proposal.id] = on_deny
        if on_changed is not None:
            self._on_changed[proposal.id] = on_changed
        with self._lock:
            self._items[proposal.id] = proposal
        self._outcomes[proposal.id] = outcome
        if resume is not None:
            json.dumps(resume)  # must be something that can be saved
            self._resume[proposal.id] = resume
        if action is not None:
            self._actions[proposal.id] = action
        quantity = next((detail for detail in proposal.details if detail.id == "quantity"), None)
        if proposal.cost and quantity and quantity.value.isdigit() and int(quantity.value) > 0:
            self._each[proposal.id] = Decimal(proposal.cost.amount) / int(quantity.value)
        self._changed(proposal)  # the app hears of it on the Today stream, not only when it looks
        return proposal

    def _sign_up(self, proposal: Proposal) -> None:
        """A new intent for the proposal as it is now: its content written out, a new nonce."""
        made = self._parts[proposal.id]
        content = made.content()
        proposal.intent = intents.make(proposal, made, content)
        proposal.tier = proposal.intent.tier
        proposal.grant_options = intents.grant_options(proposal.intent.kind)
        self._content[proposal.id] = content

    def content(self, proposal_id: str) -> str:
        """What ``intent.digest`` covers, as the phone reads it (``GET /proposals/{id}/content``)."""
        self.get(proposal_id)  # an unknown proposal is a 404
        found = self._content.get(proposal_id)
        if found is None:
            raise not_found("Content")
        return found

    @staticmethod
    def _mark_notes(proposal: Proposal) -> None:
        """A card raised in a turn where notes from outside came up by themselves (issue 534): it says so when they were
        all the outside text the turn had (``outside_note``: approved in the app, never from a notification), and each
        value it would act on that is in such a note and not in the owner's words says where it came from
        (``from_note``). What a card shows is its own; only these two marks are added, outside what the phone signs."""
        turn = taint.RECALLED.get()
        if not turn or not turn.get("notes"):
            return
        kind = taint.note_of(turn)
        if kind:
            # Its only outside text was a note that came up by itself: outside_note says so, with its own line, and its
            # tier goes by what the action is (``intents.tier_for``); read_outside is for a task that read outside text.
            proposal.outside_note = proposal.outside_note or kind
            proposal.read_outside = None
        said = str(turn.get("owner_said", turn.get("asked", "")) or "")
        for detail in proposal.details:
            detail.from_note = detail.from_note or taint.from_note(detail.value, turn["notes"], said)

    def always_signed(self, proposal_id: str) -> bool:
        """Whether every approval of this proposal must be signed, from any device (an outside app's sign-in)."""
        made = self._parts.get(proposal_id)
        return bool(made and made.always_signed)

    def task_of(self, proposal_id: str) -> str | None:
        """The Desk task that asked for this proposal, if one did."""
        made = self._parts.get(proposal_id)
        return made.task if made else None

    def link_task(self, proposal_id: str, task_id: str) -> None:
        """Say which Desk task waits for this proposal, without making it a grant for that task: ``waiting_for_task`` finds it
        (so stopping the task can let it go) and ``task_of`` is as it was."""
        if task_id:
            self._linked[proposal_id] = task_id

    def waiting_for_task(self, task_id: str) -> list[Proposal]:
        """The proposals still waiting that this Desk task asked for or waits on."""
        return [p for p in self.all("waiting") if task_id in (self.task_of(p.id), self._linked.get(p.id))]

    def unfinished_by_restart(self) -> list[Proposal]:
        """Approved, then cut off by a restart, and not yet closed on Today: what may or may not have happened."""
        return [p for p in self.all("failed") if p.result == NOT_FINISHED and p.id not in self._acked]

    def acknowledge(self, proposal_id: str) -> None:
        """The owner has read the restart note: its card on Today goes."""
        with self._lock:
            self._acked.add(proposal_id)
        self._save()

    def approval(self, proposal_id: str) -> dict | None:
        """The approval as saved: the device, the key, the signature and the grant."""
        return self._approvals.get(proposal_id)

    def _changed(self, proposal: Proposal, save: bool = True) -> None:
        if save:
            self._save()
        if self._on_change:
            self._on_change(proposal)

    def announce(self, proposal: Proposal) -> None:
        """Tell the listeners about a proposal that was just added, so the app need not go and look."""
        self._changed(proposal)

    def get(self, proposal_id: str) -> Proposal:
        proposal = self._items.get(proposal_id)
        if proposal is None:
            raise not_found("Proposal")
        if proposal.status == "waiting" and proposal.expires_at and proposal.expires_at < clock.now():
            proposal.status = "expired"
            self._changed(proposal)
        return proposal

    def all(self, status: str | None = None) -> list[Proposal]:
        found = [self.get(proposal_id) for proposal_id in list(self._items)]
        return [proposal for proposal in found if status is None or proposal.status == status]

    def expire(self, proposal_id: str) -> None:
        """Withdraw a proposal that is still waiting. It will never run. Under the lock, so it can never overwrite an
        answer given at the same moment."""
        with self._lock:
            proposal = self._items.get(proposal_id)
            if proposal is None or proposal.status != "waiting":
                return
            proposal.status = "expired"
        self._changed(proposal)

    def spent_today(self) -> Decimal:
        """What today's approvals add up to."""
        today = clock.today()
        return sum((amount for day, amount, _ in tuple(self._approved) if day == today), Decimal(0))  # a snapshot: a give-back may come meanwhile

    def spending(self, proposal_id: str) -> None:
        """An approved purchase has come to the step that can move money (the order button, or the real card going into
        the page). From here its cost stays counted toward the day whatever happens, since no one can say that nothing
        was paid."""
        self._spending.add(proposal_id)

    def not_spent(self, proposal_id: str) -> bool:
        """An approved purchase ended before that step, so no money moved: its cost goes back out of today's total, and the
        same purchase can be asked for again. Does nothing once ``spending`` was said, or for a proposal that isn't running.
        What can't be told (a restart in the middle, an action that failed in a way that may have paid) stays counted."""
        with self._lock:
            proposal = self._items.get(proposal_id)
            if proposal is None or proposal.status != "approved" or proposal_id in self._spending:
                return False
            counted = next((entry for entry in self._approved if entry[2] == proposal_id), None)
            if counted is None:
                return False
            self._approved.remove(counted)
        self._save()  # if that can't be written the file is behind and counts it again after a restart: the strict side
        return True

    # --- changing a detail before you decide ---

    def edit(self, proposal_id: str, edits: list[ProposalEdit]) -> Proposal:
        """Change details. The proposal stays waiting, with a new revision."""
        proposal = self.get(proposal_id)
        if proposal.status != "waiting":
            raise ApiError(409, "conflict", f"This proposal is already {proposal.status}")
        details = {detail.id: detail for detail in proposal.details}
        # Check every edit before making any, so a bad one changes nothing.
        for edit in edits:
            detail = details.get(edit.detail_id)
            if detail is None:
                raise invalid(f"edits: this proposal has no detail {edit.detail_id}")
            if not detail.editable:
                raise invalid(f"edits: {detail.label} cannot be changed")
            if not edit.value.strip():
                raise invalid(f"edits: {detail.label} cannot be empty")
            if edit.detail_id == "quantity" and proposal_id in self._each:
                if not edit.value.isdigit() or not 0 < int(edit.value) <= MOST_OF_ONE_THING:
                    raise invalid(f"edits: Quantity is a whole number from 1 to {MOST_OF_ONE_THING}")
        before = [(detail.id, detail.value) for detail in proposal.details]
        for edit in edits:
            details[edit.detail_id].value = edit.value.strip()
        if [(detail.id, detail.value) for detail in proposal.details] != before:
            if proposal_id in self._each:
                total = self._each[proposal_id] * int(details["quantity"].value)
                proposal.cost = Money(amount=f"{total:.2f}", currency=proposal.cost.currency)
            proposal.revision += 1
            if proposal_id in self._parts:
                self._sign_up(proposal)  # a new revision has a new intent
            self._changed(proposal)
        return proposal

    # --- deciding ---

    def decide(
        self, proposal_id: str, decision: str, revision: int, by: Approver | None = None, *,
        vet: Callable[[Proposal], Approval] | None = None, on_approved: Callable[[Proposal, Approval], None] | None = None,
    ) -> Proposal:
        """Record your answer. It is taken once; an approval then runs once. ``by`` is the device that answered.

        ``vet`` checks a first approval once the revision, the expiry and the status passed (the pause, the
        signature, the grant and the caps, in the contract's order): it raises, or says who approved and how.
        ``on_approved`` hears of a first approval once it is saved (to make its grant).

        The answer comes back at once, with status ``approved`` or ``denied``.
        ``done`` (or ``failed``) follows when the thing has been done.
        """
        proposal = self.get(proposal_id)
        # The checks and the first write are one step: a save from another thread must never see an approval
        # that is about to be undone, and two answers at once must not both pass the check.
        with self._lock:
            if proposal.status != "waiting":
                if proposal.status in DECIDED_AS[decision] and revision == proposal.revision:
                    return proposal  # the same answer again changes nothing, runs nothing and uses no nonce
                if revision != proposal.revision:
                    raise ApiError(409, "conflict", "This proposal has changed since you saw it. Look at it again.")
                if proposal.status == "expired" and decision == "approve":
                    raise ApiError(409, "expired", "This proposal has expired. Ask again.")
                raise ApiError(409, "conflict", f"This proposal is already {proposal.status}")
            if revision != proposal.revision:
                raise ApiError(409, "conflict", "This proposal has changed since you saw it. Look at it again.")
            approval = None
            if decision == "deny":
                proposal.status = "denied"
                denied = True
            else:
                if vet is not None:
                    approval = vet(proposal)
                    if approval.nonce is not None and approval.nonce in self._nonces:
                        raise ApiError(403, "bad_signature", "That signature was already used.")
                elif by is not None:
                    approval = Approval(by.device_id, by.name, "none")
                denied = False
                was_cost = None
                proposal.status = "approved"
                # signed_with says which of the device's keys vouched for it; none for an unsigned approval.
                proposal.approved_by = ApprovedBy(
                    device_id=approval.device_id if approval else None, name=approval.name if approval else None,
                    signed_with=approval.signed_with if approval else "none", at=clock.now(),
                )
                if approval is not None:
                    self._approvals[proposal.id] = _saved(approval, proposal.approved_by)
                    if approval.nonce is not None:
                        self._nonces[approval.nonce] = None
                        while len(self._nonces) > MOST_NONCES:
                            self._nonces.pop(next(iter(self._nonces)))
                if proposal.cost:
                    try:
                        was_cost = (clock.today(), Decimal(proposal.cost.amount), proposal.id)
                        self._approved.append(was_cost)
                    except InvalidOperation:  # pragma: no cover - costs are written by the server
                        pass
                if not self._save():
                    # An approval that can't be written down would be lost in a restart, after the thing was done. Don't do it.
                    proposal.status = "waiting"
                    proposal.approved_by = None
                    self._approvals.pop(proposal.id, None)
                    if approval is not None and approval.nonce is not None:
                        self._nonces.pop(approval.nonce, None)
                    if was_cost is not None:
                        self._approved.remove(was_cost)
                    raise ApiError(503, "unavailable", "June couldn't save your answer. Try again.")
        self._answered(proposal, denied, by)
        if denied:
            self._changed(proposal)
            self._said_no(proposal.id)
            return proposal
        self._changed(proposal, save=False)
        if on_approved is not None and approval is not None:
            try:
                on_approved(proposal, approval)
            except Exception as problem:  # the approval stands; only what it adds (a grant) is missing
                log.warning("After an approval, couldn't finish: %s", type(problem).__name__)
        job = asyncio.create_task(self._do(proposal))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return proposal

    def _answered(self, proposal: Proposal, denied: bool, by: Approver | None) -> None:
        """Tell ``on_decided`` of a first answer, before what was approved starts. It never stops the answer. A no is
        unsigned: it names the device that said it, with no key."""
        if self.on_decided is None:
            return
        who = proposal.approved_by
        if denied and by is not None and (by.device_id or by.name):
            who = ApprovedBy(device_id=by.device_id, name=by.name, signed_with="none", at=clock.now())
        try:
            self.on_decided(proposal, "denied" if denied else "approved", who)
        except Exception as problem:  # the answer stands; only its line in the log is missing
            log.warning("After an answer, couldn't write it down: %s", type(problem).__name__)

    def _said_no(self, proposal_id: str, changed: bool = False) -> None:
        """Run what follows a no: ``on_deny`` when the owner said no, ``on_changed`` when it can't run as approved."""
        turn_away = (self._on_changed if changed else self._on_deny).pop(proposal_id, None)
        self._on_deny.pop(proposal_id, None)
        self._on_changed.pop(proposal_id, None)
        if turn_away is not None:
            try:
                turn_away()
            except Exception as problem:  # the no must stand even if the follow-up fails
                log.warning("After a no, couldn't finish: %s", type(problem).__name__)

    def _still_signed(self, proposal: Proposal) -> bool:
        """Whether what the action will do still hashes to the digest that was approved."""
        made = self._parts.get(proposal.id)
        if made is None or proposal.intent is None:
            return True  # nothing to compare (a proposal kept from before signed approvals)
        try:
            now = made.content()
        except Exception as problem:  # can't say what it would do: don't do it
            log.warning("Couldn't write out %s again: %s", proposal.id, type(problem).__name__)
            return False
        return intents.digest(now) == proposal.intent.digest

    async def _do(self, proposal: Proposal) -> None:
        by = proposal.approved_by.device_id if proposal.approved_by else None
        if by and self.device_here is not None and not await asyncio.to_thread(self.device_here, by):
            proposal.status = "failed"  # the phone that said yes was removed before this started: nothing runs
            proposal.result = REMOVED
            self._changed(proposal)
            self._said_no(proposal.id, changed=True)
            return
        if not await asyncio.to_thread(self._still_signed, proposal):  # reading files: not on the event loop
            # A script edited after you approved it, a cart whose total changed: nothing runs.
            self.not_spent(proposal.id)  # and so nothing was paid
            proposal.status = "failed"
            proposal.result = CHANGED
            self._changed(proposal)
            self._said_no(proposal.id, changed=True)  # whoever waits on the answer hears no
            return
        action = self._actions.get(proposal.id)
        if action is not None:
            try:
                ok, result = await action()
            except Exception as problem:  # the card says what went wrong instead of hanging
                ok, result = False, f"Couldn't do it: {problem}"
            self._spending.discard(proposal.id)
            proposal.status = "done" if ok else "failed"
            proposal.result = result
            self._changed(proposal)
            return
        # The sample proposals: wait, then say it is done.
        await asyncio.sleep(self._delay * 4)
        proposal.status = "done"
        proposal.result = self._outcomes.get(proposal.id, "Done")
        self._changed(proposal)

    async def stop(self) -> None:
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()


def _saved(approval: Approval, by: ApprovedBy) -> dict:
    """An approval as it is kept: the device, the key, the signature and the grant."""
    kept = {
        "device_id": approval.device_id, "signed_with": approval.signed_with, "signature": approval.signature,
        "nonce": approval.nonce, "grant": approval.grant, "grant_until": approval.grant_until,
        "grant_cap": approval.grant_cap, "at": by.model_dump(mode="json")["at"],
    }
    return {key: value for key, value in kept.items() if value is not None}


async def _not_sent() -> tuple[bool, str]:
    """What approving a send comes to where nothing delivers yet: it says so, instead of "Sent" for what went nowhere."""
    return False, "Not sent. June can't send email or messages yet: copy the draft and send it yourself."


class Drafts:
    def __init__(
        self, drafts: list[Draft], proposals: Proposals, path: Path | None = None, on_evicted: Callable[[str], None] | None = None,
        sends: bool = True, mail_on: Callable[[], bool] | None = None,
    ) -> None:
        # Whether sending mail is switched on (Autonomy ``send_mail``). Off, an email can't be sent at all (``409 switched_off``).
        self.mail_on: Callable[[], bool] = mail_on or (lambda: True)
        self._copies: dict[str, dict] = {}  # draft id -> where its copy in the owner's Drafts folder is (inbox/drafts_folder.py)
        # draft id -> the mail it answers: the Message-ID of the thread's root, and the address June found for each name in ``to``.
        # Kept apart from the draft, which the app shows with the names June used.
        self._replies: dict[str, dict] = {}
        self._saving: dict[str, str] = {}  # draft id -> the card that asks to save it in the owner's Drafts folder (not kept: a card waits only until a restart)
        self.sends = sends  # False on a real server for now: nothing delivers mail or texts yet, so an approval says so
        self._items = {draft.id: draft for draft in drafts}
        self._originals = {draft.id: draft.text for draft in drafts}
        self._proposals = proposals
        self._sending: dict[str, str] = {}  # draft id -> the proposal to send it
        self._mine: set[str] = set()  # drafts you edited or opened: never put away to make room
        self._count = 0
        self._path = path  # on a real server the drafts June writes are kept here, so a restart doesn't lose them
        self._on_evicted = on_evicted  # told when a draft is put away (its card on Today goes with it)
        if path is not None:
            self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            entries, originals = saved["drafts"], saved.get("originals", {})
            self._mine = {i for i in saved.get("mine", []) if isinstance(i, str)}
            copies = saved.get("copies", {})
            self._copies = {i: c for i, c in copies.items() if isinstance(i, str) and isinstance(c, dict)} if isinstance(copies, dict) else {}
            replies = saved.get("replies", {})
            self._replies = {i: r for i, r in replies.items() if isinstance(i, str) and isinstance(r, dict)} if isinstance(replies, dict) else {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return  # nothing kept yet, or unreadable: no drafts
        skipped = 0
        for entry in entries if isinstance(entries, list) else []:
            try:  # one that isn't whole is left out, not all of them
                draft = Draft.model_validate(entry)
            except ValueError:
                skipped += 1
                continue
            self._items[draft.id] = draft
            # What June wrote, so a restart doesn't lose what you changed in it (the writing-style score reads it).
            self._originals[draft.id] = originals[draft.id] if isinstance(originals, dict) and isinstance(originals.get(draft.id), str) else draft.text
        if skipped:
            log.warning("Left out %s drafts that couldn't be read", skipped)

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # What you write to people is private: the scratch file is made for its owner only (mode 600), then replaces the old one.
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self._path.parent, delete=False) as scratch:
                scratch.write(
                    json.dumps(
                        {
                            "drafts": [draft.model_dump(mode="json") for draft in self._items.values()],
                            "originals": {i: self._originals[i] for i in self._items if i in self._originals},
                            "mine": sorted(self._mine & set(self._items)),
                            "copies": {i: c for i, c in self._copies.items() if i in self._items},
                            "replies": {i: r for i, r in self._replies.items() if i in self._items},
                        }
                    )
                )
            os.replace(scratch.name, self._path)
        except OSError as problem:
            log.warning("Couldn't keep the drafts: %s", problem.strerror)

    def all(self) -> list[Draft]:
        return list(self._items.values())

    def yours(self, draft_id: str) -> bool:
        """You edited or opened this draft, or it is being sent (or was): it is yours now, not June's to put away."""
        return draft_id in self._mine or draft_id in self._sending

    def _kept(self, draft_id: str) -> bool:
        """A draft that must stay: yours, or with a copy in the mailbox (that copy keeps its undo)."""
        return self.yours(draft_id) or draft_id in self._copies

    def offer_save(self, draft_id: str, proposal_id: str) -> None:
        """This card asks to save the draft in the owner's Drafts folder. An edit of the draft, a save by hand or taking the draft
        away withdraws it (``settle_save``), so what they say yes to is what is filed."""
        self._saving[draft_id] = proposal_id

    def saving(self, draft_id: str) -> str | None:
        """The card that asks to save this draft in the Drafts folder, while it is still waiting."""
        card = self._saving.get(draft_id)
        if card is None:
            return None
        try:
            if self._proposals.get(card).status == "waiting":
                return card
        except ApiError:
            pass
        self._saving.pop(draft_id, None)
        return None

    def settle_save(self, draft_id: str) -> None:
        """Withdraw the card that asks to save this draft, if one waits: it was saved another way, or what it showed changed."""
        card = self.saving(draft_id)
        self._saving.pop(draft_id, None)
        if card is not None:
            self._proposals.expire(card)

    def create(self, kind: str, to: list[str] | None, subject: str | None, text: str) -> Draft:
        """A new draft, written by June. It is only a draft: sending it is ``send``, which needs your approval."""
        draft = Draft(
            id=f"drf_{secrets.token_hex(4)}", kind=kind, to=to or None, subject=subject or None, text=text, updated_at=clock.now()
        )
        self._items[draft.id] = draft
        self._originals[draft.id] = text  # what you change in it is measured against this
        loose = [i for i in self._items if not self._kept(i) and self.saving(i) is None]  # oldest first: not one a card waits to save
        for oldest in loose[: max(len(loose) - MOST_DRAFTS, 0)]:
            self._items.pop(oldest)
            self._originals.pop(oldest, None)
            if self._on_evicted:
                self._on_evicted(oldest)
        self._save()
        return draft

    def revise(self, draft_id: str, patch: DraftPatch) -> Draft:
        """June changes a draft she wrote. Like ``patch``, but her new words are the ones your edits are measured
        against: a rewrite by June is not an edit by you."""
        draft = self._edit(draft_id, patch)
        self._originals[draft_id] = draft.text
        self._save()
        return draft

    def discard(self, draft_id: str) -> None:
        """Put away a draft June wrote (the undo of writing it), with its card on Today. Refused (409) for one you
        edited, opened or are sending: it is yours now."""
        self.get(draft_id)
        if self._kept(draft_id):
            raise ApiError(409, "conflict", "This draft is yours now")
        self._items.pop(draft_id)
        self._originals.pop(draft_id, None)
        self.settle_save(draft_id)
        self._save()
        if self._on_evicted:
            self._on_evicted(draft_id)

    def open(self, draft_id: str) -> Draft:
        """You looked at a draft: it stays."""
        draft = self.get(draft_id)
        if draft_id not in self._mine:
            self._mine.add(draft_id)
            self._save()
        return draft

    def answers(self, draft_id: str, thread: str | None, addresses: dict[str, str]) -> None:
        """This draft answers the mail thread whose root has this Message-ID, and each name in ``addresses`` is that address
        (the address alone: a name on a mail is its sender's own claim). Nothing about the draft that the app shows changes."""
        self.get(draft_id)
        if thread or addresses:
            self._replies[draft_id] = {"thread": thread or "", "addresses": dict(addresses)}
        else:
            self._replies.pop(draft_id, None)
        self._save()

    def shown_to(self, draft: Draft) -> list[str]:
        """Who the draft is to, as the owner should see it: the address June found in the mail thread for a name, since the name
        is whatever its sender wrote, and the recipient's own words for the rest."""
        found = (self._replies.get(draft.id) or {}).get("addresses") or {}
        return [found.get(recipient, recipient) for recipient in draft.to or []]

    def card(self, draft: Draft) -> Card:
        """The card on Today for this draft, with who it is to as ``shown_to`` says."""
        return draft_card(draft, self.shown_to(draft))

    def reply_of(self, draft_id: str) -> dict | None:
        """What this draft answers (``thread``, ``addresses``), or None."""
        return self._replies.get(draft_id)

    def copy_of(self, draft_id: str) -> dict | None:
        """Where this draft's copy in the owner's Drafts folder is (``account``, ``folder``, ``message_id``), or None."""
        return self._copies.get(draft_id)

    def saved(self, draft_id: str, copy: dict) -> Draft:
        """A copy of this draft is in the Drafts folder now."""
        draft = self.get(draft_id)
        self._copies[draft_id] = dict(copy)
        draft.saved = DraftSaved(folder=str(copy.get("folder") or "Drafts"), at=clock.now())
        self._save()
        return draft

    def unsaved(self, draft_id: str) -> Draft:
        """The copy was taken out of the Drafts folder."""
        draft = self.get(draft_id)
        self._copies.pop(draft_id, None)
        draft.saved = None
        self._save()
        return draft

    def link(self, draft_id: str, proposal_id: str) -> None:
        """Say that this proposal, already made, is the sending of this draft."""
        self._sending[draft_id] = proposal_id

    def approved(self, proposal_id: str) -> tuple[str, str, str] | None:
        draft_id = next((draft_id for draft_id, sending in self._sending.items() if sending == proposal_id), None)
        if draft_id is not None:
            return draft_id, self._originals.get(draft_id, self.get(draft_id).text), self.get(draft_id).text
        return None

    def get(self, draft_id: str) -> Draft:
        draft = self._items.get(draft_id)
        if draft is None:
            raise not_found("Draft")
        return draft

    def patch(self, draft_id: str, patch: DraftPatch) -> Draft:
        draft = self._edit(draft_id, patch)
        self._mine.add(draft_id)  # your edit: it stays
        self._save()
        return draft

    def _edit(self, draft_id: str, patch: DraftPatch) -> Draft:
        draft = self.get(draft_id)
        if patch.text is not None:
            draft.text = patch.text
        if patch.subject is not None:
            draft.subject = patch.subject or None
        if patch.to is not None:
            draft.to = patch.to or None
        draft.updated_at = clock.now()
        # A proposal to send the old words must not send the new ones unseen, nor a card to save them in the Drafts folder.
        waiting = self._sending.pop(draft_id, None)
        if waiting:
            self._proposals.expire(waiting)
        self.settle_save(draft_id)
        self._save()
        return draft

    def _send_action(self) -> Callable[[], Awaitable[tuple[bool, str]]]:
        """What approving the sending of an email does: look at the switch again (it may have been turned off while the
        card waited), then send, or say plainly that nothing is delivered here yet."""

        async def go() -> tuple[bool, str]:
            if not self.mail_on():
                return False, "Not sent. Sending mail was switched off."
            return await _not_sent() if not self.sends else (True, "Sent")

        return go

    def send(self, draft_id: str) -> Proposal:
        """Sending as you always needs approval, so this only proposes it."""
        draft = self.get(draft_id)
        if not draft.text.strip():
            raise invalid("The draft is empty")
        if draft.kind == "email" and not self.mail_on():
            raise ApiError(409, "switched_off", "Sending mail is switched off. Save the draft to your Drafts folder and send it from your mail app, or turn it on in Autonomy.")
        waiting = self._sending.get(draft_id)
        if waiting and self._proposals.get(waiting).status == "waiting":
            return self._proposals.get(waiting)
        self._count += 1
        while self._proposals.has(f"prop_send_{self._count:04d}"):  # one kept from before a restart is not reused
            self._count += 1
        to = ", ".join(draft.to or [])
        kind = draft.kind if draft.kind in ("email", "message") else "other"
        # To change who it goes to or what it says, edit the draft, not the proposal.
        details = [ProposalDetail(id="to", label="To", value=to, editable=False)] if to else []
        if draft.subject:
            details.append(ProposalDetail(id="subject", label="Subject", value=draft.subject, editable=False))
        # The whole text and every recipient, not cut: what you approve is exactly what goes out, whatever its first line says.
        details.append(ProposalDetail(id="text", label="Message", value=draft.text, editable=False))
        def content() -> str:  # read when it runs too: an edit after you approved stops the send
            lines = [f"To: {', '.join(draft.to or [])}"]
            if draft.subject:
                lines.append(f"Subject: {draft.subject}")
            return "\n".join(lines) + "\n\n" + draft.text + ("" if draft.text.endswith("\n") else "\n")

        proposal = self._proposals.add(
            Proposal(
                id=f"prop_send_{self._count:04d}",
                kind=kind,
                title=f"Send your {draft.kind} to {to}" if to else f"Send your {draft.kind}",
                summary=draft.text if len(draft.text) <= 120 else draft.text[:117] + "...",
                details=details,
                revision=1,
                can_undo=False,
                status="waiting",
            ),
            outcome="Sent",
            action=self._send_action() if draft.kind == "email" else None if self.sends else _not_sent,
            intent=intents.parts(
                "message.send" if draft.kind == "message" else "mail.send" if draft.kind == "email" else "other", to, content,
            ),
        )
        self._sending[draft_id] = proposal.id
        return proposal
