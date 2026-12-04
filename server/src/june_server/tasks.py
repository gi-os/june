"""Desk tasks for the skeleton: an event log per task, plus a scripted "agent".

Each task keeps every event it has sent. A client that opens
``GET /tasks/{id}/events`` gets the log from the start and then new events as
they happen, until the task is done or failed. The real agents will plug in
where the scripted steps are now.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import logging

from . import clock
from .errors import ApiError, not_found
from .models import Message, Steer, Task, ToolLine, dump

log = logging.getLogger("june.desk")
TERMINAL = {"done", "failed"}
STEERABLE = {"working", "needs_you"}
MOST_STEERS = 5  # notes waiting at once (contract 0.11)
KEEP_ALIVE_SECONDS = 15.0
POLL_SECONDS = 1.0  # how often a quiet stream checks whether the server is stopping

Event = tuple[str, dict]


class TaskRun:
    def __init__(self, task: Task, model: str) -> None:
        self.task = task
        self.model = model
        self.events: list[Event] = []
        self.approvals: dict[str, str | None] = {}  # id -> decision, None while waiting
        self.waiting: dict[str, asyncio.Future] = {}  # a real agent waiting on an approval
        self.on_change: Callable[[TaskRun], None] | None = None  # saves the run on a real server
        self.on_status: Callable[[Task], None] | None = None  # told when the task's status changes (push, What June Did)
        # Makes each approval a proposal (contract 0.10): adds its proposal_id before the event goes out.
        self.on_approval: Callable[[TaskRun, dict], None] | None = None
        self.tick = asyncio.Event()
        self.halted = ""  # why the task must stop at its next step, said from outside its own loop (an order nothing had held)
        self.steers: list[Steer] = []  # the owner's notes the agent hasn't read yet
        self.gave_up = ""  # what the task stopped waiting for ("you in the browser", "your OK"): it ends failed, not done

    def emit(self, name: str, data: dict, when: dt.datetime | None = None) -> None:
        if name == "status" and data.get("status") in TERMINAL and self.steers:
            # The task ended before the agent read them: they're missed, and say so before the task's last word.
            notes, self.steers = self.steers, []
            for note in notes:
                note.status = "missed"
                self.emit("steer", dump(note), when)
        self.events.append((name, data))
        self.task.updated_at = when or clock.now()
        if name == "status":
            self.task.status = data["status"]
            # What a waiting task waits for, and until when; any other status clears it.
            self.task.waiting_for = data.get("waiting_for")
            self.task.until = dt.datetime.fromisoformat(data["until"]) if data.get("until") else None
            if self.on_status:
                try:
                    self.on_status(self.task)
                except Exception as problem:  # a listener that fails never stops a task
                    log.warning("A status listener failed (%s)", type(problem).__name__)
        if name == "approval":
            self.approvals[data["id"]] = None
            if self.on_approval is not None and "proposal_id" not in data:
                self.on_approval(self, data)
        if self.on_change:
            try:
                self.on_change(self)
            except OSError as problem:  # a full disk mustn't leave the task and its followers hanging
                log.warning("Couldn't save %s: %s", self.task.id, problem)
        tick, self.tick = self.tick, asyncio.Event()
        tick.set()

    # --- steer notes (contract 0.11): the owner's words to the task while it works ---

    def steer(self, text: str) -> Steer:
        """A note for the agent, read before its next round as the owner's own words. It answers no approval: a task
        that waits on one keeps waiting."""
        if self.task.status not in STEERABLE:
            raise ApiError(409, "conflict", "This task isn't working. Start a new one, or send a message instead.")
        if len(self.steers) >= MOST_STEERS:
            raise ApiError(409, "conflict", f"{MOST_STEERS} notes are already waiting for this task.")
        note = Steer(id=f"stn_{secrets.token_hex(8)}", text=text.strip(), status="waiting", at=clock.now())
        self.steers.append(note)
        self.emit("steer", dump(note))
        return note

    def read_steers(self) -> list[str]:
        """The notes waiting, in order, marked read. The task loop calls it before each round."""
        notes, self.steers = self.steers, []
        for note in notes:
            note.status = "read"
            self.emit("steer", dump(note))
        return [note.text for note in notes]

    def _waiting_steers(self) -> list[Steer]:
        """The notes still waiting, from the event log (after a restart)."""
        latest: dict[str, dict] = {}
        for name, data in self.events:
            if name == "steer" and isinstance(data, dict) and data.get("id"):
                latest[data["id"]] = data
        return [Steer.model_validate(data) for data in latest.values() if data.get("status") == "waiting"]

    async def ask(self, approval: dict) -> str:
        """Pause for your decision on an approval: needs_you until it comes, then working again."""
        future = asyncio.get_running_loop().create_future()
        self.waiting[approval["id"]] = future
        self.emit("approval", approval)
        self.emit("status", {"status": "needs_you"})
        try:
            decision = await future
        finally:
            self.waiting.pop(approval["id"], None)
        self.emit("status", {"status": "working"})
        return decision


def _approval(run: TaskRun) -> dict:
    return {
        "id": f"apr_{run.task.id.removeprefix('task_')}_1",
        "title": "Remove old container images",
        "command": "docker image prune --all --filter until=720h",
        "explain": "Deletes images no container has used in 30 days. "
        "Frees about 6 GB. Nothing that is running is touched.",
    }


def _message(run: TaskRun, text: str, tools: list[str], when: dt.datetime | None = None) -> dict:
    number = sum(1 for name, _ in run.events if name == "message") + 1
    return dump(
        Message(
            id=f"msg_{run.task.id}_{number}",
            role="june",
            text=text,
            created_at=when or clock.now(),
            memory=[],
            tools=[ToolLine(summary=summary) for summary in tools],
            skills=[],
            model=run.model,
        )
    )


FIRST_STEPS = [
    "Read the request and made a plan",
    "Looked through the wiki for related pages",
    "Checked free space on the home server",
]


class TaskStore:
    def __init__(self, delay: float, folder: Path | None = None) -> None:
        self._delay = delay
        self._runs: dict[str, TaskRun] = {}
        self._jobs: set[asyncio.Task] = set()
        self._running: dict[str, asyncio.Task] = {}  # the real tasks, by id, so one can be stopped
        self._count = 0
        self._to_start: list[TaskRun] = []
        self.ended_by_restart: list[str] = []  # tasks a restart cut off, for the state to say so
        self.on_approval: Callable[[TaskRun, dict], None] | None = None  # see TaskRun.on_approval
        self.closing = False  # set when the server is asked to stop
        self.on_status: Callable[[Task], None] | None = None  # given to each task made from now on
        # On a real server tasks are kept in `folder`, one file each, and come back after a restart.
        self._folder = folder
        if folder is not None:
            self._load()

    # --- kept on disk (real server) ---

    def _save(self, run: TaskRun) -> None:
        if self._folder is None:
            return
        self._folder.mkdir(parents=True, exist_ok=True)
        path = self._folder / f"{run.task.id}.json"
        scratch = path.with_suffix(".tmp")
        scratch.write_text(json.dumps({"task": dump(run.task), "model": run.model, "events": run.events}))
        scratch.replace(path)

    def _load(self) -> None:
        for path in sorted(self._folder.glob("task_*.json")) if self._folder.is_dir() else []:
            try:
                saved = json.loads(path.read_text())
                run = TaskRun(Task.model_validate(saved["task"]), saved.get("model", ""))
                run.events = [tuple(event) for event in saved.get("events", [])]
            except (OSError, ValueError, KeyError):
                continue
            self._runs[run.task.id] = run
            self._count = max(self._count, int(run.task.id.removeprefix("task_")))
            run.on_change = self._save
            run.steers = run._waiting_steers()
            if run.task.status not in TERMINAL:
                # Whatever it was doing stopped with the server; say so rather than hang.
                run.emit("message", _message(run, "This stopped when June restarted. Start it again if you still need it.", []))
                run.emit("status", {"status": "failed"})
                self.ended_by_restart.append(run.task.id)

    # --- reading ---

    def all(self) -> list[Task]:
        return [run.task for run in self._runs.values()]

    def get(self, task_id: str) -> TaskRun:
        run = self._runs.get(task_id)
        if run is None:
            raise not_found("Task")
        return run

    async def follow(self, task_id: str) -> AsyncIterator[Event | None]:
        """Every event of a task so far, then new ones as they happen.

        Ends after the last event of a finished task, or when the server is
        stopping. Yields None now and then as a keep-alive.
        """
        run = self.get(task_id)
        sent, quiet = 0, 0.0
        while not self.closing:
            while sent < len(run.events):
                yield run.events[sent]
                sent, quiet = sent + 1, 0.0
            if run.task.status in TERMINAL:
                return
            tick = run.tick
            try:
                await asyncio.wait_for(tick.wait(), POLL_SECONDS)
            except TimeoutError:
                quiet += POLL_SECONDS
                if quiet >= KEEP_ALIVE_SECONDS:
                    quiet = 0.0
                    yield None

    # --- creating ---

    def _new(self, title: str, agent_id: str, model: str, when: dt.datetime | None = None) -> TaskRun:
        self._count += 1
        task = Task(
            id=f"task_{self._count:04d}",
            title=title,
            agent_id=agent_id,
            status="working",
            updated_at=when or clock.now(),
        )
        run = TaskRun(task, model)
        run.on_status = self.on_status
        run.on_approval = self._approval
        self._runs[task.id] = run
        return run

    def _approval(self, run: TaskRun, data: dict) -> None:
        if self.on_approval is not None:
            self.on_approval(run, data)

    def unanswered(self) -> list[tuple[TaskRun, dict]]:
        """Approvals still waiting for an answer, with their events, for those made before ``on_approval`` was set."""
        found = []
        for run in self._runs.values():
            for name, data in run.events:
                if name == "approval" and "proposal_id" not in data and data.get("id") in run.approvals and run.approvals[data["id"]] is None:
                    found.append((run, data))
        return found

    def proposal_of(self, task_id: str, approval_id: str) -> str | None:
        """The proposal an approval is, if it has one."""
        run = self.get(task_id)
        return next((data.get("proposal_id") for name, data in run.events if name == "approval" and data.get("id") == approval_id), None)

    def create_real(self, title: str, agent_id: str, model: str, work: Callable[[TaskRun], Awaitable[None]]) -> Task:
        """A new task for a real agent: ``work`` runs it, emitting its events."""
        run = self._new(title, agent_id, model)
        run.on_change = self._save
        run.emit("status", {"status": "working"})

        async def guarded() -> None:
            try:
                await work(run)
            except asyncio.CancelledError:
                raise
            except Exception as problem:  # a task never hangs at "working"
                run.emit("message", _message(run, f"couldn't finish this: {problem}", []))
                run.emit("status", {"status": "failed"})

        job = self._spawn(guarded())
        self._running[run.task.id] = job
        job.add_done_callback(lambda _, task_id=run.task.id: self._running.pop(task_id, None))
        return run.task

    def cancel(self, task_id: str, why: str = "stopped") -> bool:
        """Stop a real task that is still going (working, or waiting for an OK). It ends as failed, with ``why`` as its last
        message. False when there is nothing running to stop."""
        run, job = self._runs.get(task_id), self._running.get(task_id)
        if run is None or job is None or job.done() or run.task.status in TERMINAL:
            return False
        job.cancel()
        run.emit("message", _message(run, why, []))
        run.emit("status", {"status": "failed"})
        return True

    def stop_task(self, task_id: str, why: str = "You stopped this.") -> TaskRun:
        """The owner stops a task before its next step. It ends as failed, with a last step that says so. A task that has
        already ended is returned as it is."""
        run = self.get(task_id)
        if run.task.status in TERMINAL:
            return run
        job = self._running.get(task_id)
        if job is not None and not job.done():
            job.cancel()
        run.emit("step", {"summary": why})
        run.emit("status", {"status": "failed"})
        return run

    def create(self, title: str, agent_id: str, model: str) -> Task:
        """A new task. The scripted agent starts on it right away."""
        run = self._new(title, agent_id, model)
        run.emit("status", {"status": "working"})
        job = self._spawn(self._work(run))
        self._running[run.task.id] = job
        job.add_done_callback(lambda _, task_id=run.task.id: self._running.pop(task_id, None))
        return run.task

    def seed(self, model: str) -> None:
        """Four sample tasks, one in each status."""
        today = clock.today()
        yesterday = today - dt.timedelta(days=1)

        done = self._new("Sort last month's photos into albums", "local", model)
        when = clock.at(yesterday, "22:40")
        done.emit("status", {"status": "working"}, when)
        done.emit("step", {"summary": "Grouped 212 photos by place and day"}, when)
        done.emit("change", {"label": "Albums", "before": "3", "after": "7"}, when)
        done.emit("message", _message(done, "sorted. four new albums, nothing deleted", ["Read photo dates and places"], when), when)
        done.emit("status", {"status": "done"}, when)

        waiting = self._new("Free up space on the home server", "local", model)
        when = clock.at(today, "03:12")
        waiting.emit("status", {"status": "working"}, when)
        for summary in FIRST_STEPS:
            waiting.emit("step", {"summary": summary}, when)
        waiting.emit("approval", _approval(waiting), when)
        waiting.emit("status", {"status": "needs_you"}, when)

        failed = self._new("Download the cabin's offline map", "local", model)
        when = clock.at(yesterday, "18:05")
        failed.emit("status", {"status": "working"}, when)
        failed.emit("step", {"summary": "Asked the map service for the area"}, when)
        failed.emit("message", _message(failed, "the map service timed out three times, so i stopped", [], when), when)
        failed.emit("status", {"status": "failed"}, when)

        working = self._new("Summarize this week's reading notes", "local", model)
        working.emit("status", {"status": "working"})
        self._to_start.append(working)

    # --- the scripted agent ---

    def start(self) -> None:
        """Begin work on seeded tasks. Needs a running event loop."""
        for run in self._to_start:
            job = self._spawn(self._work(run, slow=True))
            self._running[run.task.id] = job
            job.add_done_callback(lambda _, task_id=run.task.id: self._running.pop(task_id, None))
        self._to_start.clear()

    async def stop(self) -> None:
        self.closing = True
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()

    def _spawn(self, work) -> asyncio.Task:
        job = asyncio.create_task(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return job

    async def _work(self, run: TaskRun, slow: bool = False) -> None:
        pause = self._delay * (6 if slow else 2)
        for summary in FIRST_STEPS:
            await asyncio.sleep(pause)
            run.emit("step", {"summary": summary})
        await asyncio.sleep(pause)
        run.emit("approval", _approval(run))
        run.emit("status", {"status": "needs_you"})

    async def _finish(self, run: TaskRun, decision: str) -> None:
        pause = self._delay * 2
        run.emit("status", {"status": "working"})
        await asyncio.sleep(pause)
        if decision == "approve":
            run.emit("step", {"summary": "Ran the command"})
            await asyncio.sleep(pause)
            run.emit("change", {"label": "Disk used on the home server", "before": "81%", "after": "74%"})
            text = "done. the home server has 6 GB more room"
        else:
            run.emit("step", {"summary": "Skipped the command"})
            text = "left everything as it was"
        await asyncio.sleep(pause)
        run.emit("message", _message(run, text, ["Checked free space again"]))
        run.emit("status", {"status": "done"})

    def decide(self, task_id: str, approval_id: str, decision: str) -> None:
        run = self.get(task_id)
        if approval_id not in run.approvals:
            raise not_found("Approval")
        earlier = run.approvals[approval_id]
        if earlier == decision:
            return  # the same answer twice is fine
        if earlier is not None:
            raise ApiError(409, "conflict", "This approval was already answered")
        run.approvals[approval_id] = decision
        waiting = run.waiting.get(approval_id)
        if waiting is not None:
            if not waiting.done():
                waiting.set_result(decision)  # a real agent picks it up from here
            return
        self._spawn(self._finish(run, decision))
