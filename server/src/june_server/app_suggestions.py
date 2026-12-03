"""June builds apps on her own, too (contract 0.9, "Apps").

When she sees a use for an app she makes it and offers it, and nothing is kept until you say so:

- the app is made with status ``suggested`` and one line of ``why``, and runs once so it has a view to show;
- a proposal "Keep the Budget app?" (``kind`` ``other``) and a Today card with a ``link`` to
  ``june://apps/<id>`` and an ``approve`` action put the offer in front of you, and the app's own
  ``proposal_id`` points at that proposal;
- approving keeps it (``ready``). Denying it, or deleting the app from the phone, removes it;
- until it's kept it runs only to show its view: its actions are ``409`` and it doesn't refresh by itself.

A change June wants to make to an app you kept comes the same way, as a proposal on that app
(``propose_change``): the app's ``proposal_id`` and ``why`` say so, and nothing changes until you approve.

**Rare, on purpose.** At most one offer is open at a time (a suggested app, or a change waiting), and an
app of one kind is offered once, ever: a denial, a deletion or a keep all count, so she never asks again.

**Local, and the data stays home.** The worker looks for uses in its idle time (``Worker._apps``). The first
trigger (Money is here and there's no budget yet) reads the same numbers an app would and offers the
program that ships with the server: no model is asked anything, so nothing is spent on Claude and nothing
goes anywhere. A trigger that needs a model asks through ``Worker._ask`` with the categories it draws on,
which a cloud brain never gets if they're on the never-send list. Only programs that ship with the server
are offered before you approve: code a model wrote waits for your OK like any other (``make_app``).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path

from . import clock, stream
from . import gate as hands
from .app_tools import lines_of, reads_text
from .activity import Undo
from .apps import AppError, Apps, Meta, revision
from .errors import ApiError
from .models import Action, Card, Proposal, ProposalDetail
from .sample_apps import budget_code

log = logging.getLogger("june.apps")

RUNS = "In June's sandbox: no network, no files"
PREFIX = "prop_sugg_"  # the proposals made here: Today shows them with the card made here, not the generic one


@dataclass(frozen=True)
class Template:
    """A program that ships with the server, and what it takes to offer it."""

    kind: str
    title: str
    pebble: str
    reads: tuple[str, ...]
    code: str
    does: str = ""  # one line for What June Did


def templates() -> dict[str, Template]:
    return {"budget": Template("budget", "Budget", "sage", ("money",), budget_code(), "Spending by category, against limits you set")}


class AppSuggestions:
    def __init__(self, state) -> None:
        self.state = state
        self.apps: Apps = state.apps
        self.apps.on_removed = self.app_removed
        self._file: Path = state.settings.server.data_dir / "apps" / "suggestions.json"
        self._loop: asyncio.AbstractEventLoop | None = None

    # --- What June Did: every app she makes, changes or removes is written down, with an undo where there is one ---

    def attach(self) -> None:
        """Say how to take these back. Called once the activity log exists."""
        self.state.activity.on_undo("app.remove", self._undo_made)
        self.state.activity.on_undo("app.restore", self._undo_changed)

    def made(self, meta: Meta, detail: str = "", why: str = "", on_her_own: bool = False) -> None:
        self.state.activity.record(
            "made", f"Made the {meta.title} app", detail=detail or None, why=why or None, on_her_own=on_her_own,
            link=f"june://apps/{meta.id}", undo=Undo("app.remove", "Remove", {"id": meta.id, "base": self._revision(meta.id)}), key=f"app.made:{meta.id}",
        )

    def changed(self, meta: Meta, detail: str, old: str, now: str, origin: str) -> None:
        """``old`` is the code it had (kept in the undo, so it can be put back), ``now`` the revision of the new code."""
        self.state.activity.record(
            "changed", f"Changed the {meta.title} app", detail=detail or None, link=f"june://apps/{meta.id}",
            undo=Undo("app.restore", "Put back", {"id": meta.id, "code": old, "base": now, "origin": origin}),
        )

    def removed(self, meta: Meta) -> None:
        self.state.activity.record("removed", f"Removed the {meta.title} app")  # no undo: the card said it can't be

    def _revision(self, app_id: str) -> str:
        try:
            return revision(self.apps.code(app_id))
        except ApiError:
            return ""

    async def _undo_made(self, args: dict) -> None:
        """Take a made app away again: only while it is still the code that was made (a later approved edit is theirs to keep)."""
        app_id = str(args.get("id", ""))
        if args.get("base") and self._revision(app_id) not in ("", str(args["base"])):
            raise ApiError(409, "conflict", "The app was changed since, so it isn't removed")

        def work() -> None:
            try:
                self.apps.remove(app_id)
            except ApiError:
                raise ApiError(409, "conflict", "That app is already gone") from None

        await asyncio.to_thread(work)

    async def _undo_changed(self, args: dict) -> None:
        """Put back the code an edit replaced. It runs the program, so it passes the gate as running an app does and waits on a thread."""
        app_id = str(args.get("id", ""))

        def work():
            try:
                return self.apps.change(app_id, str(args.get("code", "")), base=str(args.get("base", "")), origin=str(args.get("origin", "home")))
            except AppError:
                raise ApiError(409, "conflict", "The app was changed since, so it can't be put back") from None
            except ApiError:
                raise ApiError(409, "conflict", "That app is gone") from None

        acted = await self.state.gate.act("app.run", app_id, "", None, hands.app("put back an app", work), says="")
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or "June isn't running apps right now.")
        if not acted.value.ok:
            raise ApiError(409, "conflict", "The old version doesn't run now, so it wasn't put back")

    # --- what has been offered (kept across a restart: she doesn't ask twice) ---

    def _read(self) -> dict:
        try:
            value = json.loads(self._file.read_text())
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _write(self, value: dict) -> None:
        if not self.state.real:
            return
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            scratch = self._file.with_suffix(".tmp")
            scratch.write_text(json.dumps(value, indent=1))
            scratch.replace(self._file)
        except OSError as problem:
            log.warning("Couldn't save what was offered (%s)", type(problem).__name__)

    def offered(self, kind: str) -> bool:
        return kind in (self._read().get("offered") or {})

    def _note(self, section: str, kind: str) -> None:
        value = self._read()
        value.setdefault(section, {})[kind] = clock.today().isoformat()
        self._write(value)

    def open_offer(self) -> bool:
        """An offer is waiting for you: a suggested app, or a change to one you kept."""
        return any(meta.status == "suggested" or meta.proposal_id for meta in self.apps.all())

    def owns(self, proposal_id: str) -> bool:
        return proposal_id.startswith(PREFIX)

    # --- looking for a use (the worker's idle time) ---

    def _wants(self) -> tuple[Template, str] | None:
        """An app she sees a use for now, with the line that says why, or None. Nothing here asks a model."""
        if self.open_offer():
            return None
        found = templates()
        have = {meta.title.lower() for meta in self.apps.all()}
        money = self.state.app_data("money")
        if (
            (money.get("accounts") or money.get("transactions"))
            and not self.offered("budget")
            and found["budget"].title.lower() not in have
        ):
            return found["budget"], "Your spending is in June, and there's no budget yet"
        return None

    async def look(self) -> str | None:
        """Offer an app if there is a use for one. Returns what she did, for the log, or None."""
        wants = self._wants()
        if wants is None:
            return None
        template, why = wants
        ready = getattr(self.apps.runner, "ready", None)
        today = clock.today().isoformat()
        if (ready is not None and not ready()) or (self._read().get("tried") or {}).get(template.kind) == today:
            return None  # the sandbox can't run here, or she already tried today: not again every minute
        if self.state.gate.holds("app.suggest", template.kind) is not None:
            return None  # June is paused, or a limit says not now
        self._note("tried", template.kind)

        def work():
            try:
                return self.apps.create(
                    template.title, template.pebble, template.code, list(template.reads), status="suggested", why=why, origin="shipped"
                )
            except AppError as problem:
                log.warning("Couldn't make the %s app to offer: %s", template.kind, problem)
                return None

        hand = hands.app("offer an app", work, lambda made: "ok" if made is not None and made[1].ok else "not offered")
        acted = await self.state.gate.act("app.suggest", template.kind, why, None, hand)
        made = acted.value if acted.ran else None
        if made is None:
            return None
        meta, ran = made
        if not ran.ok:
            log.warning("The %s app didn't run, so it isn't offered: %s", template.kind, ran.problem)
            return None
        self._note("offered", template.kind)
        self.made(meta, detail=template.does, why=why, on_her_own=True)
        self._offer(meta)
        return f"offered the {meta.title} app"

    # --- the offer: a proposal, and a card on Today ---

    def _offer(self, meta: Meta) -> Proposal:
        self._loop = self._running_loop()
        proposal = Proposal(
            id=PREFIX + secrets.token_hex(5),
            kind="other",
            title=f"Keep the {meta.title} app?",
            summary=meta.why,
            details=[
                ProposalDetail(id="reads", label="Reads", value=reads_text(meta.reads), editable=False),
                ProposalDetail(id="runs", label="Runs", value=RUNS, editable=False),
            ],
            revision=1,
            can_undo=False,
            status="waiting",
        )

        async def keep() -> tuple[bool, str]:
            try:
                await asyncio.to_thread(self.apps.keep, meta.id)
            except Exception:
                return False, f"The {meta.title} app is gone."
            return True, f"Kept the {meta.title} app. It's in Apps."

        self._show(proposal, meta, keep, meta.why)
        return proposal

    def _show(self, proposal: Proposal, meta: Meta, action, why: str) -> None:
        """The card first, so Today doesn't also show the generic "waiting on you" one, then the proposal it belongs to."""
        self.apps.mark(meta.id, proposal.id, why)
        offered = meta.status == "suggested"
        look = Action(id="act_look_app", label="Look", kind="link", target=f"june://apps/{meta.id}")
        keep = Action(id="act_keep_app", label="Keep" if offered else "Approve", kind="approve", target=proposal.id)
        # In the stream (contract 0.11): it rests on its own details, Keep is the approve action on its proposal, and
        # Not now takes the offer back. If the stream holds it back (quiet hours, three already there) the card comes
        # when it can; if it can't be raised at all the old card goes up as it did.
        reads = " ".join(f"{d.label} {d.value}" for d in proposal.details)
        self.state.today.remove("card_app_" + meta.id.removeprefix("app_"))  # one from before a restart points at a proposal that is gone
        raised = self.state.stream.offer(
            from_="suggestion", id="card_app_" + meta.id.removeprefix("app_"), title=proposal.title, body=why or None,
            evidence=[stream.evidence("note", "app-offer:" + meta.id, f"{meta.title} app", f"{proposal.title} {why or ''} {reads}", outside=False)],
            kind_key=f"suggestion:{meta.title.lower()}", subject=meta.id, offer=keep, actions=[look], tag="New app" if offered else "Change",
            pebble=meta.pebble, app={"id": meta.id, "title": meta.title, "pebble": meta.pebble}, stale_at=clock.now() + dt.timedelta(days=30),
        )
        if not raised.raised:
            self.state.today.put(
                Card(
                    id="card_app_" + meta.id.removeprefix("app_"),
                    kind="other",
                    tag="New app" if offered else "Change",
                    pebble=meta.pebble,
                    title=proposal.title,
                    body=why or None,
                    actions=[look, keep],
                    proposal_id=proposal.id,
                    sources=[],
                    created_at=clock.now(),
                )
            )
        self.state.notifier.suggested(proposal.id)  # her push comes under suggestions, not needs_you
        self.state.proposals.add(proposal, action=action)

    @staticmethod
    def _running_loop() -> asyncio.AbstractEventLoop | None:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    # --- a change June wants to make to an app you kept ---

    def propose_change(self, app_id: str, code: str, title: str, why: str, origin: str = "home") -> Proposal | None:
        """Ask for your OK to change an app you kept ("Add a groceries line?"). Returns the proposal, or None when
        she shouldn't ask: another offer is open, or the app isn't yours yet, or the new code is what it already has.
        Raises ``AppError`` for code that can't be an app, and the 404 for an app that isn't there."""
        meta = self.apps.meta(app_id)
        code = Apps.check_code(code)
        if meta.status != "ready" or meta.proposal_id or self.open_offer() or code == self.apps.code(app_id):
            return None
        self._loop = self._running_loop()
        base = revision(self.apps.code(app_id))  # the change is for this source: if the app is edited first, it isn't applied
        title = " ".join(str(title).split())[:80].rstrip("?") or f"Change the {meta.title} app"
        proposal = Proposal(
            id=PREFIX + secrets.token_hex(5),
            kind="other",
            title=f"{title}?",
            summary=" ".join(str(why).split())[:200],
            details=[
                ProposalDetail(id="app", label="App", value=meta.title, editable=False),
                ProposalDetail(id="reads", label="Reads", value=reads_text(meta.reads), editable=False),
                ProposalDetail(
                    id="code", label="Code", value=f"{lines_of(self.apps.code(app_id))} lines become {lines_of(code)} lines of Python", editable=False
                ),
                ProposalDetail(id="runs", label="Runs", value=RUNS, editable=False),
            ],
            revision=1,
            can_undo=False,
            status="waiting",
        )

        async def change() -> tuple[bool, str]:
            try:
                ran = await asyncio.to_thread(lambda: self.apps.change(app_id, code, base=base, origin=origin))
            except Exception as problem:
                return False, f"Not changed: {getattr(problem, 'message', None) or problem}"
            return (True, f"Changed {meta.title}.") if ran.ok else (False, f"Kept the old version: the new one didn't run ({ran.problem}).")

        self._show(proposal, self.apps.meta(app_id), change, proposal.summary)
        return proposal

    # --- what you decided ---

    def proposal_changed(self, proposal: Proposal) -> None:
        """A proposal made here changed. Once it's decided its card goes, and a denied offer takes its app with it."""
        if not self.owns(proposal.id) or proposal.status in ("waiting", "approved"):
            return
        self.state.stream.proposal_decided(proposal)  # taking the offer is Keep
        card = next((card for card in self.state.today.cards.values() if card.proposal_id == proposal.id), None)
        if card is not None:
            self.state.today.remove(card.id)
        meta = next((meta for meta in self.apps.all() if meta.proposal_id == proposal.id), None)
        if meta is None:
            return  # kept already (the keep cleared it), or the app is gone
        if meta.status == "suggested" and proposal.status != "done":
            self.apps.remove(meta.id, tell=False)  # not kept (denied, or it couldn't be): it goes, and is never offered again
        else:
            self.apps.unmark(meta.id, proposal.id)

    def app_removed(self, meta: Meta) -> None:
        """An app was removed (from the phone, or in chat). An offer that was about it is withdrawn. May run on any thread."""
        if not meta.proposal_id:
            return
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self.state.proposals.expire, meta.proposal_id)
        else:
            self.state.proposals.expire(meta.proposal_id)

    def resume(self) -> None:
        """After a restart proposals are gone: an app still offered gets its proposal and card again, and a kept app
        that pointed at a change that never came to a decision stops pointing at it."""
        self._loop = self._running_loop()
        for meta in self.apps.all():
            if meta.status == "suggested":
                self._offer(meta)
            elif meta.proposal_id:
                self.apps.unmark(meta.id)
