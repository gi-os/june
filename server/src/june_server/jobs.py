"""Jobs: what June will do on her own, and when, as one list you can read and change (contract 0.11, "Jobs").

There is one scheduler, ``schedule.py``. A job is one of its items (a reminder or a Desk task, once or on a repeat)
and, listed beside them, June's check-ins. This module is the layer on top of it: an owner (who made it), a trigger
(when), a prompt, the grants it runs under, and a budget, and every way of making or changing one goes through the
gate (``gate.py``).

- **Making one** is ``job.create``. You, in the app, are watching: it goes ahead. June in a chat that has read outside text
  (a mail, a page), or a run nobody is watching, makes a *proposal* instead and nothing is scheduled until you approve it.
- **Changing one** is ``job.change``. Pause and resume apply at once. A new time, repeat or prompt on a job that
  ``tells`` or ``asks`` applies at once when you ask; on one that ``acts`` (it has grants), or when June asks, it is a
  proposal whose content is the job as it will be, and it applies when you approve it. The tier is ``auth`` when any of
  its grants was signed with ``auth``, ``tap`` otherwise.
- **Stopping** a job pauses it and ends its grants. **Removing** it takes it off the schedule (``job.cancel``) and ends
  its grants. A run in progress isn't cancelled: the Desk has no way to do that yet.
- **A budget** per job: most runs a day (``per_day``) and most in all (``total``). A run over it is skipped and says so;
  the last run allowed by ``total`` pauses the job. Defaults: 24 a day for a reminder, 6 for a task.
- **Runs** are kept 30 days (100 at most per job) in ``jobs.json``: when, how it went, the Desk task it made. A run of a
  Desk task is ``running``, ``done``, ``failed`` or ``asked`` as that task is now.
- **What June Did.** Making, changing, pausing, stopping and removing a job are recorded in What June Did (``state.activity``, as
  ``changes.py`` writes it), with a link to the job; a job made can be cancelled from there, and one removed put back.

- **An app's background part and the nightly work** are listed too, read only (``can_change`` and ``can_delete`` false). An
  app's row follows its install record: its words for when, paused or not. Pausing it is the app's own
  (``PATCH /apps/{id}``, which has its own approval for resuming an app June paused), so a change, stop, run or delete
  here is a 409 that says so. The nightly work runs from the home computer's own scheduler, not from this server, so its
  row says that and has no time, run or pause.

``Jobs.api`` is the contract's ``Job``; ``budget`` and the ``stop`` and create routes are ahead of the contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import re
import secrets
import threading
from dataclasses import dataclass, field
from types import SimpleNamespace

from . import clock, stream
from .checkins import _write_private
from .activity import Undo
from .errors import ApiError, not_found
from .gate import Gate, Hand, Refused, acting
from .models import Action, Proposal, ProposalDetail
from .schedule import (
    HOW_TO_SAY_WHEN,
    MOST_AHEAD,
    MOST_PROMPT,
    MOST_TEXT,
    REPEATS,
    Item,
    Schedule,
    at_wall,
    next_time,
    parse_when,
    wall_of,
    when_words,
)
from . import intents

log = logging.getLogger("june.jobs")

KEEP_DAYS = 30
MOST_RUNS = 100
PER_DAY = {"reminder": 24, "task": 6}
CHECKINS = "job_checkins"
NIGHTLY = "job_nightly"
APP_PREFIX = "job_app_"  # then the app's own id: job_app_<install id>
KINDS = ("reminder", "task")
PERIODS = ("once", *REPEATS)
FAST = "tells"
RESULTS = ("running", "done", "failed", "skipped", "asked")


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def job_id(item_id: str) -> str:
    """The job's id for a scheduler item: ``sch_ab12`` is ``job_ab12``."""
    return "job_" + item_id.removeprefix("sch_")


def item_id(jid: str) -> str:
    return "sch_" + jid.removeprefix("job_")


@dataclass
class Spec:
    """What a new job is, as asked for."""

    kind: str  # reminder | task
    title: str
    at: str  # words for when (parse_when)
    repeat: str = ""
    prompt: str = ""
    budget: dict | None = None
    agent: str = ""  # "" is the first model that is ready


@dataclass
class Made:
    """How ``Jobs.create`` and ``Jobs.change`` went: the job (``job``), and a proposal when something waits for you."""

    job: dict | None = None
    proposal: Proposal | None = None
    why: str = ""
    applied: list[str] = field(default_factory=list)


class Jobs:
    def __init__(self, state) -> None:
        self.state = state
        self._path = state.settings.server.data_dir / "jobs.json"
        self._lock = threading.RLock()
        self.runs: dict[str, list[dict]] = {}
        self.days: dict[str, dict] = {}  # item id -> {"day", "n", "total"}
        self.paused: set[str] = set()  # virtual jobs (check-ins) that are paused
        self._number = 0
        self._waiting: dict[str, str] = {}  # job id -> its waiting change proposal
        if state.real:
            self._load()
        # Undo from What June Did goes through the gate like the rest, and restores what the job was (runs, budget).
        state.activity.on_undo("job.cancel", self._undo_cancel)
        state.activity.on_undo("job.restore", self._undo_restore)

    # --- on disk ---

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        runs, days = saved.get("runs"), saved.get("days")
        self.runs = {k: [r for r in v if isinstance(r, dict) and "id" in r and "at" in r] for k, v in runs.items() if isinstance(v, list)} if isinstance(runs, dict) else {}
        self.days = {k: v for k, v in days.items() if isinstance(v, dict)} if isinstance(days, dict) else {}
        self.paused = {str(p) for p in saved.get("paused", []) if isinstance(p, str)}

    def _save(self) -> None:
        if not self.state.real:
            return
        try:
            _write_private(self._path, json.dumps({"runs": self.runs, "days": self.days, "paused": sorted(self.paused)}))
        except OSError as problem:
            log.warning("Couldn't keep the jobs: %s", problem.strerror)

    # --- reading ---

    @property
    def schedule(self) -> Schedule:
        return self.state.schedule

    def _item(self, jid: str) -> Item:
        found = next((i for i in self.schedule.items if i.id == item_id(jid)), None)
        if found is None:
            raise not_found("Job")
        return found

    def is_paused(self, jid: str) -> bool:
        return jid in self.paused

    def _grants(self, item: Item):
        grants = getattr(self.state, "grants", None)
        return [g for g in grants.active() if g.source == item.id] if grants is not None else []

    def acts(self, item: Item) -> str:
        if item.kind == "reminder":
            return "tells"
        return "acts" if self._grants(item) else "asks"

    def _recent(self, item_key: str, now: dt.datetime | None = None) -> list[dict]:
        since = (now or clock.now()) - dt.timedelta(days=KEEP_DAYS)
        return [r for r in self.runs.get(item_key, []) if dt.datetime.fromisoformat(r["at"]) > since]

    def _run_api(self, run: dict) -> dict:
        """A run as the contract's ``JobRun``. A Desk task's run is how that task is now."""
        out = {"id": run["id"], "at": run["at"], "result": run["result"]}
        for name in ("summary", "task_id", "activity_ids", "proposal_ids"):
            if run.get(name):
                out[name] = run[name]
        task_id = run.get("task_id")
        if task_id and (found := self.state.activity.id_for(f"task:{task_id}")):
            out["activity_ids"] = [found]  # what the Desk task did, in What June Did
        if task_id and run["result"] in ("running", "done", "failed", "asked"):
            with contextlib.suppress(ApiError):
                status = self.state.tasks.get(task_id).task.status
                out["result"] = {"working": "running", "needs_you": "asked", "done": "done", "failed": "failed"}.get(status, out["result"])
        return out

    def when_words(self, item: Item) -> str:
        wall = f"{item.wall_time() or wall_of(item.at):%-H:%M}"
        if item.repeat == "daily":
            return f"Every day at {wall}"
        if item.repeat == "weekdays":
            return f"Weekdays at {wall}"
        if item.repeat == "weekly":
            return f"Every {item.at.astimezone():%A} at {wall}"
        return when_words(item.at, clock.now()).capitalize()

    def budget_of(self, item: Item) -> dict:
        budget = {"per_day": PER_DAY.get(item.kind, 6), **{k: v for k, v in (item.budget or {}).items() if isinstance(v, int) and v > 0}}
        counts = self.days.get(item.id, {})
        today = clock.now().date().isoformat()
        budget["used_today"] = counts.get("n", 0) if counts.get("day") == today else 0
        budget["runs"] = counts.get("total", 0)
        return budget

    def api(self, item: Item) -> dict:
        now = clock.now()
        runs = self._recent(item.id, now)
        last = self._run_api(runs[-1]) if runs else None
        jid = job_id(item.id)
        out: dict = {
            "id": jid, "kind": item.kind, "title": item.title, "when": self.when_words(item),
            "at": item.at.isoformat(), "repeat": item.repeat or "once", "paused": item.paused,
            "acts": self.acts(item), "by": item.by, "can_change": True, "can_delete": True,
            "created_at": (item.made or item.at).isoformat(), "budget": self.budget_of(item),
        }
        if item.prompt:
            out["prompt"] = item.prompt
        if not item.paused:
            out["next_at"] = item.at.isoformat()
        if last is not None:
            out["last"] = last
            if last["result"] == "running":
                out["running"] = True
        if grants := self._grants(item):
            out["grant_ids"] = [g.id for g in grants]
        if jid in self._waiting:
            out["proposal_id"] = self._waiting[jid]
        return out

    def _checkins(self, always: bool = False) -> dict | None:
        c = self.state.checkins
        if not always and not c.active and CHECKINS not in self.paused:
            return None
        s = c.settings
        return {
            "id": CHECKINS, "kind": "check_in", "title": "Check-ins", "when": f"Looks every {s.every_minutes} minutes, {s.start} to {s.end}",
            "paused": CHECKINS in self.paused, "acts": "tells", "by": "june", "can_change": False, "can_delete": False,
            "created_at": clock.now().replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
        }

    def _app_rows(self) -> dict[str, dict]:
        """One row for each installed app that has a background part, by job id. Read only: pausing is the app's."""
        store = self.state.packages.store
        rows: dict[str, dict] = {}
        for record in store.all():
            try:
                manifest = store.manifest(record)
            except Exception:  # a package that can't be read has no row; its own page says why
                continue
            if not manifest.background:
                continue
            jid = APP_PREFIX + record.install_id
            rows[jid] = {
                "id": jid, "kind": "app", "title": record.name,
                "when": manifest.schedule.words() if manifest.schedule else "On its own schedule",
                "paused": record.paused, "acts": "tells", "app_id": record.install_id, "by": "you",
                "can_change": False, "can_delete": False, "created_at": record.installed_at,
            }
        return rows

    def _nightly(self) -> dict | None:
        """The nightly work, once one night has run. It is set up on the home computer, so it has no time or pause here."""
        if not self.state.nights:
            return None
        return {
            "id": NIGHTLY, "kind": "nightly", "title": "Nightly learning", "when": "Runs at night, set up on the home server",
            "paused": False, "acts": "acts", "by": "june", "can_change": False, "can_delete": False,
            "created_at": dt.datetime.combine(min(night.date for night in self.state.nights), dt.time(), tzinfo=clock.now().tzinfo).isoformat(),
        }

    def _read_only(self, jid: str) -> None:
        """Say where to do it, for a job that is listed here but kept elsewhere."""
        if jid.startswith(APP_PREFIX) and jid in self._app_rows():
            raise ApiError(409, "conflict", "An app's background part is paused and resumed on the app's own page.")
        if jid == NIGHTLY and self._nightly() is not None:
            raise ApiError(409, "conflict", "The nightly work is set up on the home server. Change it there.")

    def list(self) -> list[dict]:
        """Soonest first, paused ones last."""
        items = sorted(self.schedule.items, key=lambda i: (i.paused, i.at))
        jobs = [self.api(i) for i in items]
        extra = self._checkins()
        if extra is not None:
            jobs.insert(len([j for j in jobs if not j["paused"]]) if not extra["paused"] else len(jobs), extra)
        jobs += sorted(self._app_rows().values(), key=lambda j: (j["paused"], j["title"].lower()))
        if (nightly := self._nightly()) is not None:
            jobs.append(nightly)
        return jobs

    def get(self, jid: str) -> dict:
        if jid == CHECKINS:
            found = self._checkins()
            if found is None:
                raise not_found("Job")
            return found
        if jid.startswith(APP_PREFIX) and (row := self._app_rows().get(jid)):
            return row
        if jid == NIGHTLY and (nightly := self._nightly()) is not None:
            return nightly
        return self.api(self._item(jid))

    def runs_of(self, jid: str, before: str | None = None, limit: int = 20) -> dict:
        if jid == CHECKINS or jid == NIGHTLY or jid.startswith(APP_PREFIX):
            self.get(jid)  # these keep no runs here: an app's are in its own log
            return {"items": []}
        key = item_id(jid)
        if key not in self.runs and not any(i.id == key for i in self.schedule.items):
            raise not_found("Job")  # a one-time job that has fired is off the schedule, and its runs are still here
        found = [self._run_api(r) for r in reversed(self._recent(key))]
        if before:
            ids = [r["id"] for r in found]
            if before not in ids:
                raise not_found("Run")
            found = found[ids.index(before) + 1:]
        limit = max(1, min(int(limit or 20), 100))
        page = {"items": found[:limit]}
        if len(found) > limit:
            page["more"] = True
        return page

    # --- what the scheduler tells us ---

    def over_budget(self, item: Item, now: dt.datetime) -> str:
        """Why this run must not happen now, or ''."""
        budget = self.budget_of(item)
        if budget["used_today"] >= budget["per_day"]:
            return f"Over its budget for today ({budget['per_day']} a day)"
        if "total" in (item.budget or {}) and budget["runs"] >= budget["total"]:
            return f"Over its budget ({budget['total']} runs in all)"
        return ""

    def ran(self, item: Item, result: str, summary: str = "", task_id: str | None = None, proposal_ids: list[str] | None = None) -> dict:
        """One run of ``item`` happened (or was skipped). A run counts against the budget unless it was skipped."""
        now = clock.now()
        with self._lock:
            run = {"id": "run_" + secrets.token_hex(4), "at": now.isoformat(), "result": result, "title": item.title[:70]}
            if summary:
                run["summary"] = summary[:200]
            if task_id:
                run["task_id"] = task_id
            if proposal_ids:
                run["proposal_ids"] = proposal_ids
            kept = [r for r in self._recent(item.id, now)] + [run]
            self.runs[item.id] = kept[-MOST_RUNS:]
            if result != "skipped":
                counts = self.days.get(item.id, {})
                today = now.date().isoformat()
                counts = {"day": today, "n": (counts.get("n", 0) if counts.get("day") == today else 0) + 1, "total": counts.get("total", 0) + 1}
                self.days[item.id] = counts
                total = (item.budget or {}).get("total")
                if total and counts["total"] >= total and item in self.schedule.items and not item.paused:
                    item.paused = True  # the last run its budget allows
                    self.schedule._save()
                    self._record("changed", f"Paused “{item.title[:60]}”", "It used its whole budget", item)
                    self._tell(item, run, "paused", f"It used its whole budget of {total} runs")
            self._save()
        self._tell(item, run, result, summary)
        return run

    def task_ended(self, task) -> None:
        """A Desk task changed status. If it is a run of a job and it failed after it started, the job tells you (the run was
        recorded as running when it began; this adds no second run and charges no budget)."""
        if task.status != "failed":
            return
        for key, runs in self.runs.items():
            for run in runs:
                if run.get("task_id") == task.id and not run.get("told"):
                    item = next((i for i in self.schedule.items if i.id == key), None)
                    run["told"] = True
                    self._save()
                    if item is not None:
                        self._tell(item, run, "failed", "The task failed after it started")
                    else:
                        self._tell_gone(key, run)
                    return

    def _tell_gone(self, key: str, run: dict) -> None:
        """The job was a one-time one, off the schedule now: it still has a run, and a task that failed."""
        title = run.get("title") or "A scheduled task"
        self._tell(Item(key, "task", title, clock.now()), run, "failed", "The task failed after it started")

    def _tell(self, item: Item, run: dict, result: str, summary: str) -> None:
        """What a job wants you to see goes in the stream (``from: job``), resting on the run: one that failed, one skipped
        for its budget, or a job its budget just paused. Not a run that went well, and not one skipped because June was off."""
        jid = job_id(item.id)
        if result == "failed":
            what = "didn't run"
        elif result == "skipped" and "budget" in summary:
            what = "skipped a run"
        elif result == "paused":
            what = "is paused"
        else:
            return
        text = f"{item.title}. {summary}".strip()
        try:
            self.state.stream.offer(
                from_="job", title=f"{item.title[:70]} {what}", body=summary or None,
                evidence=[stream.evidence("task", "job-run:" + run["id"], item.title[:70], text, outside=False)],
                job_id=jid, kind_key=f"job:{jid}", subject=f"{jid}:{what}:{clock.now().date()}",
                # Open goes to the job, which is only there while it is on the schedule: a one-time job that has run has no screen
                # (the scheduler takes it off as it is due, so a one-time job's card never has an Open that would lead nowhere).
                actions=[Action(id="act_job", label="Open", kind="link", target=f"june://jobs/{jid}")] if item in self.schedule.items and (item.repeat or result == "paused") else [],
                check_text=f"{item.title[:70]} {what}\n{summary}",
            )
        except Exception:  # a card must never stop a job
            log.warning("Couldn't raise a job in the stream", exc_info=True)

    # --- the gate ---

    def _watched(self, turn: dict | None, by: str) -> bool:
        """Whether someone is watching: you in the app or in a chat that read nothing from outside. A run nobody is
        watching, and a chat that has read outside text, are not."""
        who = acting(turn) if turn else None
        if turn is not None and Gate.tainted(turn):
            return False
        return by == "you" and (who is None or who.trigger == "you")

    async def _through(self, kind: str, target: str, detail: str, hand: Hand, *, turn: dict | None, ask: bool, says=None, tap: bool = False):
        """The gate for something that is done when it is allowed. Returns ``("done", value)``, or
        ``("ask", decision)`` when it needs your OK and nobody is here to give it. ``ask`` forces an ask. ``tap`` is
        you in the app: your own tap answers an ask that policy made (never one forced with ``ask``). Raises ``ApiError``
        if it is never allowed."""
        decision = await self.state.gate.check(kind, target, detail, turn=turn, ask_anyway=ask, says=says if says is not None else "")
        if decision.denied:
            raise ApiError(409, "conflict", decision.reason)
        approval = "owner tap" if decision.needs_approval and tap and not ask else None
        if decision.needs_approval and approval is None:
            return "ask", decision
        try:
            return "done", await self.state.gate.do(decision, hand, target=target, approval=approval)
        except Refused as stop:
            raise ApiError(409, "conflict", str(stop)) from None

    @staticmethod
    def _needs_ok(found) -> ApiError:
        """A control that has no proposal of its own (pause, stop, remove) and was asked to wait for an OK: it says so, and does nothing."""
        return ApiError(409, "conflict", f"This needs your OK first: {found.reason}")

    def _proposal(self, kind: str, jid: str, title: str, summary: str, details: list[tuple[str, str]], content, action, *, turn, tier_auth: bool = False) -> Proposal:
        self._number += 1
        while self.state.proposals.has(f"prop_job_{self._number:04d}"):
            self._number += 1
        who = acting(turn) if turn else None
        proposal = Proposal(
            id=f"prop_job_{self._number:04d}", kind="other", title=title, summary=summary[:160],
            details=[ProposalDetail(id=f"d{n}", label=label, value=value[:500], editable=False) for n, (label, value) in enumerate(details)],
            revision=1, can_undo=kind == "job.create", status="waiting",
        )
        return self.state.proposals.add(
            proposal, outcome="Done", action=action, read_outside=self.state.gate.tainted(turn),  # the gate's taint for that turn
            intent=intents.parts(
                kind, jid, content, at_least="auth" if tier_auth else None,
                trigger=who.trigger if who and who.trigger in ("schedule", "app") else None, source=who.source or None if who else None,
            ),
        )

    def _record(self, kind: str, title: str, why: str, item: Item | None = None, *, on_her_own: bool = False, undo: tuple | None = None,
                key: str | None = None) -> None:
        link = f"june://jobs/{job_id(item.id)}" if item is not None else None
        # What June Did (activity.py, as changes.py writes it). A job made is undone by cancelling it and a job removed
        # is put back, with the handlers changes.py already has for the schedule.
        try:
            self.state.activity.record(kind, title, why=why, on_her_own=on_her_own, link=link, undo=Undo(*undo) if undo else None, key=key)
        except Exception:  # What June Did must never stop a job
            log.warning("Couldn't write a job to What June Did", exc_info=True)

    # --- making one ---

    def _build(self, spec: Spec, by: str, turn: dict | None) -> Item:
        if spec.kind not in KINDS:
            raise invalid("kind is reminder or task")
        title = " ".join(str(spec.title or "").split())[: MOST_TEXT if spec.kind == "reminder" else 100]
        if not title:
            raise invalid("Say what it is")
        if spec.kind == "task" and not str(spec.prompt or "").strip():
            raise invalid("A task needs its instructions")
        if len(spec.prompt or "") > MOST_PROMPT:
            raise invalid(f"The instructions are too long. Keep them under {MOST_PROMPT} characters.")
        now = clock.now()
        at = self._when(spec.at, now)
        repeat = self._repeat(spec.repeat)
        if repeat == "weekdays":
            wall = wall_of(at)
            while at.astimezone().weekday() >= 5:
                at = at_wall(at.astimezone().date() + dt.timedelta(days=1), wall)
        budget = self._budget(spec.budget)
        agent = self._agent(spec.agent) if spec.kind == "task" else ""
        item = Item(Schedule.new_id(), spec.kind, title, at, repeat, str(spec.prompt or "").strip() if spec.kind == "task" else "", agent,
                    by="you" if by == "you" else "june", budget=budget)
        if turn is not None and turn.get("brain") is not None:
            where, model, kept = self.state.agent_tools._made_by(turn)
            item.where, item.model, item.kept = where, model, kept
        elif agent.startswith("claude"):
            # Made by hand for Claude: what is kept home from Claude now is what the scheduler holds it to later.
            # Whether a Claude client can be built yet doesn't matter: the exclusions are Claude's own.
            item.where, item.kept = "cloud", sorted(self.state.withheld_for(SimpleNamespace(where="cloud")))
        return item

    def _agent(self, wanted: str) -> str:
        """The model a task runs on: the one asked for if the server has it, else the first that is ready (a Claude-only
        server has no ``local``). With none ready it is ``local``, and the scheduler waits for a model."""
        agents = self.state.agents()
        if wanted:
            if wanted not in {a.id for a in agents}:
                raise invalid("That model isn't one of this server's: " + ", ".join(a.id for a in agents))
            return wanted
        return next((a.id for a in agents if a.ready), "local")

    @staticmethod
    def _when(text, now: dt.datetime) -> dt.datetime:
        at = parse_when(str(text or ""), now)
        if at is None:
            raise invalid(HOW_TO_SAY_WHEN)
        if at <= now:
            raise invalid(f"That time has passed. It is {now:%Y-%m-%d %H:%M} now.")
        if at > now + MOST_AHEAD:
            raise invalid("That is more than a year away.")
        return at

    @staticmethod
    def _repeat(text) -> str:
        said = str(text or "").strip().lower()
        if said in ("", "once"):
            return ""
        if said not in REPEATS:
            raise invalid("repeat is once, daily, weekdays or weekly")
        return said

    @staticmethod
    def _budget(value) -> dict | None:
        if value in (None, {}):
            return None
        if not isinstance(value, dict) or set(value) - {"per_day", "total"}:
            raise invalid("budget is per_day and total")
        out = {}
        for name, number in value.items():
            if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 10_000:
                raise invalid(f"budget {name} is a whole number from 1 to 10000")
            out[name] = number
        return out

    async def create(self, spec: Spec, *, by: str = "you", turn: dict | None = None) -> Made:
        """Make a job. Goes ahead when someone is watching, else a proposal waits for you (``Made.proposal``)."""
        item = self._build(spec, by, turn)
        watched = self._watched(turn, by)
        tainted = Gate.tainted(turn)

        hand = Hand("schedule a job", _sync(self.schedule.add, item))
        what = f"{item.kind}: {item.title}"
        says = [item.title, item.prompt]
        how, found = await self._through("job.create", item.title[:80], what, hand, turn=turn, ask=tainted, says=says, tap=watched)  # a run nobody watches does what Just do it allows
        if how == "done":
            self._record("scheduled", f"Scheduled “{item.title[:60]}”", "You asked" if watched else "June set it up", item, on_her_own=not watched,
                         undo=("job.cancel", "Cancel", {"id": item.id}))
            return Made(self.api(found))
        return Made(None, self.propose_create(item, turn), why=found.reason)

    def propose_create(self, item: Item, turn: dict | None = None) -> Proposal:
        """A proposal to schedule ``item``. Nothing is scheduled until it is approved; then the gate is asked again."""
        tainted = Gate.tainted(turn)
        what = f"{item.kind}: {item.title}"
        says = [item.title, item.prompt]
        details = [("What", what), ("When", self.when_words(item)), ("Repeats", item.repeat or "once")]
        if item.prompt:
            details.append(("Instructions", item.prompt))
        if tainted:
            details.append(("Why it asks", "June had read outside text when she was asked to make it"))

        def content() -> str:
            return "\n".join(f"{label}: {value}" for label, value in details) + "\n"

        def add() -> Item:
            made = self.schedule.add(item)
            if tainted:
                self.state.outside.mark_job(made.id, str(turn.get("tainted") or "outside"))  # it carries the taint to when it fires
            return made

        async def action() -> tuple[bool, str]:
            again = await self.state.gate.check("job.create", item.title[:80], what, turn=turn, ask_anyway=True, says=says)
            if again.denied:
                return False, again.reason
            try:
                made = await self.state.gate.do(again, Hand("schedule a job", _sync(add)), target=item.title[:80], approval=proposal.id)
            except (Refused, ApiError) as problem:
                return False, f"Couldn't schedule it: {getattr(problem, 'message', problem)}"
            self._record("scheduled", f"Scheduled “{item.title[:60]}”", "You approved it", made, undo=("job.cancel", "Cancel", {"id": made.id}),
                         key=f"proposal:{proposal.id}")  # the key changes.py uses: the finished proposal isn't written again beside it
            return True, f"Scheduled for {self.when_words(made).lower()}"

        proposal = self._proposal("job.create", job_id(item.id), f"Schedule “{item.title[:60]}”", self.when_words(item), details, content, action, turn=turn)
        return proposal

    # --- changing one ---

    async def change(self, jid: str, patch: dict, *, by: str = "you", turn: dict | None = None) -> Made:
        """Pause, resume, or change when, how often, what it says or its budget. See the module notes for what waits."""
        unknown = set(patch) - {"paused", "at", "repeat", "prompt", "budget"}
        if unknown:
            raise invalid("Only paused, at, repeat, prompt and budget can change")
        if jid == CHECKINS:
            return await self._change_checkins(patch, turn)
        self._read_only(jid)
        item = self._item(jid)
        applied: list[str] = []
        watched = self._watched(turn, by)
        # What would change, checked before anything is done.
        later = {}
        if "at" in patch:
            later["at"] = self._when(patch["at"], clock.now())
        if "repeat" in patch:
            later["repeat"] = self._repeat(patch["repeat"])
        if "prompt" in patch:
            if item.kind != "task":
                raise invalid("Only a task has a prompt")
            prompt = str(patch["prompt"] or "").strip()
            if not prompt or len(prompt) > MOST_PROMPT:
                raise invalid(f"A task needs instructions, up to {MOST_PROMPT} characters")
            later["prompt"] = prompt
        if "budget" in patch:
            later["budget"] = self._budget(patch["budget"])
        if "paused" in patch and not isinstance(patch["paused"], bool):
            raise invalid("paused is true or false")
        if "at" in later or "repeat" in later:  # one schedule, worked out once: the content, the display and the saved job all use it
            at, repeat = later.get("at", item.at), later.get("repeat", item.repeat)
            if repeat == "weekdays":
                wall = wall_of(at)
                while at.astimezone().weekday() >= 5:
                    at = at_wall(at.astimezone().date() + dt.timedelta(days=1), wall)
            if "at" in later or at != item.at:
                later["at"] = at
        proposal = None
        if "paused" in patch and patch["paused"] != item.paused:
            how, found = await self._through("job.change", job_id(item.id), "pause" if patch["paused"] else "resume",
                                             Hand("pause a job", _sync(self._set_paused, item, patch["paused"], by, watched)), turn=turn, ask=False, tap=watched)
            if how != "done":
                raise self._needs_ok(found)
            applied.append("paused" if patch["paused"] else "resumed")
        if later:
            acts = self.acts(item) == "acts"
            ask = acts or not watched
            hand = Hand("change a job", _sync(self._apply, item, later))
            how, found = await self._through("job.change", job_id(item.id), ", ".join(sorted(later)), hand, turn=turn, ask=ask,
                                             says=[later.get("prompt", ""), str(later.get("at", ""))], tap=watched)
            if how == "done":
                applied.append("changed")
                self._record("changed", f"Changed “{item.title[:60]}”", "You asked", item)
            else:
                proposal = self._change_proposal(item, later, found, turn)
        return Made(self.api(item), proposal, applied=applied)

    def _set_paused(self, item: Item, paused: bool, by: str, watched: bool) -> None:
        item.paused = paused
        if paused is False:
            item.retry_at = None
        self.schedule._save()
        self._record("changed", f"{'Paused' if paused else 'Resumed'} “{item.title[:60]}”", "You asked" if watched else "June asked", item, on_her_own=not watched)

    def _apply(self, item: Item, later: dict) -> None:
        if "repeat" in later:
            item.repeat = later["repeat"]
        if "at" in later:
            item.at = later["at"]
            item.retry_at, item.tries = None, 0
        if "at" in later or "repeat" in later:
            item.wall = f"{wall_of(item.at):%H:%M}" if item.repeat else ""
        if "prompt" in later:
            item.prompt = later["prompt"]
        if "budget" in later:
            item.budget = later["budget"]
        self.schedule._save()

    def _change_proposal(self, item: Item, later: dict, decision, turn: dict | None) -> Proposal:
        jid = job_id(item.id)
        before = (item.at, item.repeat, item.prompt, item.budget)
        grants_then = frozenset(g.id for g in self._grants(item))

        def as_it_will_be() -> list[str]:
            at, repeat = later.get("at", item.at), later.get("repeat", item.repeat)
            lines = [f"Job: {jid}", f"Kind: {item.kind}", f"Title: {item.title}", f"At: {at.isoformat()}", f"Repeat: {repeat or 'once'}"]
            if item.kind == "task":
                lines.append(f"Prompt: {later.get('prompt', item.prompt)}")
            lines.append(f"Budget: {json.dumps(later.get('budget', item.budget) or {}, sort_keys=True)}")
            lines.append(f"Grants: {', '.join(sorted(g.id for g in self._grants(item)))}")
            return lines

        # The job as it will be: fixed now, so what is approved is what is applied.
        content = "\n".join(as_it_will_be()) + "\n"
        auth = any(g.signed_with == "auth" for g in self._grants(item))
        details = [("Job", item.title), *[(k, v) for k, v in (
            ("New time", self.when_words(Item(item.id, item.kind, item.title, later["at"], later.get("repeat", item.repeat), wall=f"{wall_of(later['at']):%H:%M}")) if "at" in later else ""),
            ("Repeat", (later["repeat"] or "once") if "repeat" in later else ""),
            ("Instructions", later.get("prompt", "")),
            ("Budget", json.dumps(later["budget"] or {}) if "budget" in later else ""),
        ) if v]]

        async def action() -> tuple[bool, str]:
            if item not in self.schedule.items or (item.at, item.repeat, item.prompt, item.budget) != before:
                return False, "The job changed since, so this didn't apply. Ask again."
            if frozenset(g.id for g in self._grants(item)) != grants_then:
                return False, "Its grants changed since, so this didn't apply. Ask again."  # what you approved was signed for the grants it had
            again = await self.state.gate.check("job.change", jid, ", ".join(sorted(later)), turn=turn, ask_anyway=True)
            if again.denied:
                return False, again.reason
            try:
                await self.state.gate.do(again, Hand("change a job", _sync(self._apply, item, later)), target=jid, approval=proposal.id)
            except Refused as stop:
                return False, str(stop)
            self._record("changed", f"Changed “{item.title[:60]}”", "You approved it", item, key=f"proposal:{proposal.id}")
            self._waiting.pop(jid, None)
            return True, "Changed"

        proposal = self._proposal("job.change", jid, f"Change “{item.title[:60]}”", ", ".join(v for _, v in details[1:]) or "A change", details, lambda: content, action,
                                  turn=turn, tier_auth=auth)
        self._waiting[jid] = proposal.id
        return proposal

    async def _change_checkins(self, patch: dict, turn: dict | None) -> Made:
        if set(patch) - {"paused"}:
            raise ApiError(409, "conflict", "Check-ins change in the server's config, not here")
        if "paused" in patch:
            if not isinstance(patch["paused"], bool):
                raise invalid("paused is true or false")
            paused = patch["paused"]
            how, found = await self._through("job.change", CHECKINS, "pause" if paused else "resume",
                                             Hand("pause check-ins", _sync(self._set_checkins, paused)), turn=turn, ask=False, tap=self._watched(turn, "you"))
            if how != "done":
                raise self._needs_ok(found)
        return Made(self._checkins(always=True))

    def _set_checkins(self, paused: bool) -> None:
        (self.paused.add if paused else self.paused.discard)(CHECKINS)
        self._save()
        self._record("changed", "Paused check-ins" if paused else "Resumed check-ins", "You asked")

    # --- stop, remove, run now ---

    async def stop(self, jid: str, *, turn: dict | None = None) -> dict:
        """No more runs, and its grants end. It stays on the list, paused, and you can resume it."""
        self._read_only(jid)
        item = self._item(jid)

        def hand() -> None:
            item.paused = True
            self.schedule._save()
            self._stop_running(item, "stopped because its job was stopped")
            self._end_grants(item, "stopped")
            self._record("changed", f"Stopped “{item.title[:60]}”", "You asked", item)

        how, found = await self._through("job.change", jid, "stop", Hand("stop a job", _sync(hand)), turn=turn, ask=False, tap=self._watched(turn, "you"))
        if how != "done":
            raise self._needs_ok(found)
        return self.api(item)

    def _stop_running(self, item: Item, why: str) -> None:
        """A Desk task this job started that is still going is stopped, and an approval it waits for is let go."""
        for run in self.runs.get(item.id, []):
            task_id = run.get("task_id")
            if not task_id or not self._active(run):
                continue
            for proposal in self.state.proposals.waiting_for_task(task_id):  # a command's OK, or a browser step's (a purchase)
                self.state.proposals.expire(proposal.id)
            was = run.get("told")
            run["told"] = True  # a stop you asked for is not news: the task ending as failed puts no card on Today
            if self.state.tasks.cancel(task_id, why + ". A step already running may still finish."):
                run["summary"] = "Stopped with its job"
                run["result"] = "failed"
            elif was is None:
                run.pop("told", None)

    def _end_grants(self, item: Item, why: str) -> None:
        grants = getattr(self.state, "grants", None)
        for grant in self._grants(item):
            grants.revoke(grant.id, by=why)

    async def remove(self, jid: str, *, turn: dict | None = None) -> None:
        if jid == CHECKINS:
            raise ApiError(409, "conflict", "Check-ins can't be deleted: pause them")
        self._read_only(jid)
        await self._remove_item(self._item(jid), turn=turn, why="You asked")

    async def _remove_item(self, item: Item, *, turn: dict | None, why: str) -> None:
        jid = job_id(item.id)

        def hand() -> None:
            self._stop_running(item, "stopped because its job was removed")
            runs, days = self.runs.pop(item.id, []), self.days.pop(item.id, {})  # kept with the undo, so Put back doesn't reset the budget
            self.schedule.cancel(item.id)
            self._end_grants(item, "removed")
            self._waiting.pop(jid, None)
            self._save()
            self._record("removed", f"Removed “{item.title[:60]}”", why, item,
                         undo=("job.restore", "Put back", {"item": item.line(), "runs": runs, "days": days}))

        how, found = await self._through("job.cancel", item.id, item.title[:80], Hand("remove a job", _sync(hand)), turn=turn, ask=False, tap=self._watched(turn, "you"))
        if how != "done":
            raise self._needs_ok(found)

    async def _undo_cancel(self, args: dict) -> None:
        """Undo a job that was made: it goes the way a removal does, through the gate, and its grants end."""
        item = next((i for i in self.schedule.items if i.id == args.get("id")), None)
        if item is None:
            raise ApiError(409, "conflict", "That is not scheduled any more")
        await self._remove_item(item, turn=None, why="You undid it")

    async def _undo_restore(self, args: dict) -> None:
        """Undo a removal: the job comes back through the gate, with the runs and budget it had. Its grants don't."""
        item = Item.read(args["item"])
        if any(other.id == item.id for other in self.schedule.items):
            return
        now = clock.now()
        if item.at <= now:
            if not item.repeat:
                raise ApiError(409, "conflict", "That time has passed")
            item.at = next_time(item.at, item.repeat, now, item.wall_time())  # a repeat goes on from its next time

        def back() -> None:
            self.schedule.add(item)
            if isinstance(args.get("runs"), list):
                self.runs[item.id] = [r for r in args["runs"] if isinstance(r, dict) and "id" in r and "at" in r]
            if isinstance(args.get("days"), dict):
                self.days[item.id] = args["days"]
            self._save()

        how, found = await self._through("job.create", item.title[:80], f"{item.kind}: {item.title}", Hand("put a job back", _sync(back)), turn=None, ask=False, tap=True)
        if how != "done":
            raise self._needs_ok(found)

    def _active(self, run: dict) -> bool:
        """Whether this run is still going: its task is working, or it is waiting for an OK that can still be given (an approval
        that ran out can't be answered, so it doesn't hold up a rerun)."""
        result = self._run_api(run)["result"]
        if result == "running":
            return True
        if result != "asked":
            return False
        task_id = run.get("task_id")
        return task_id is None or bool(self.state.proposals.waiting_for_task(task_id))

    async def run_now(self, jid: str) -> dict:
        self._read_only(jid)
        item = self._item(jid)
        now = clock.now()
        last = self._recent(item.id, now)[-1:] or [None]
        if last[0] is not None and self._active(last[0]):
            raise ApiError(409, "conflict", "It is running now, or waiting for your OK")
        if why := self.over_budget(item, now):
            raise ApiError(409, "conflict", why)
        if self.state.gate.paused:
            raise ApiError(409, "conflict", "June is paused")
        if item.kind == "task" and self.schedule.tightened(item):  # the scheduler holds a task back too (a reminder is said at home either way)
            raise ApiError(409, "conflict", "Your privacy settings changed since this was written, so it doesn't run")
        if item.kind == "reminder":
            self.schedule._remind(item, now)
            self.ran(item, "done", "Said it, run now")
        else:
            agent = next((a for a in self.state.agents() if a.id == item.agent), None)
            if agent is None or not agent.ready:
                raise ApiError(409, "conflict", "The model for this task isn't ready")
            task = self.state.start_task(item.title, agent, item.prompt, trigger="schedule", source=item.id)
            self.ran(item, "running", "Run now", task_id=task.id)
            self.schedule._say(item, f"started a task you scheduled: {item.title[:100]}")
        return self.api(item)


def _sync(function, *args):
    async def go():
        return function(*args)

    return go
