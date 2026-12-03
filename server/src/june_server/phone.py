"""Things only the phone can do, queued for it: add to your Reminders app, complete a reminder, take one away.

The server can't reach the phone's Reminders, so it asks. A task waits here until the app picks it up
(``GET /phone/tasks``), does it with the phone's own Reminders, and reports back (``POST /phone/tasks/{id}``).
Contract 0.9, "On the phone".

- **Per device.** A task belongs to one paired device, and only that device is given it, whoever is newest later. A new
  add goes to the newest paired device that sent Reminders (``/ingest``) *and* has asked for tasks (``GET /phone/tasks``):
  two phones on one iCloud would add the same reminder twice, so one gets it, and an app that never asks can't be given
  work it won't do. Completing a reminder goes to the phone that sent it, whose identifier only it can resolve.
- **Reporting twice is a no-op.** A finished task isn't changed by a later report.
- **A late report after Undo.** Undo calls off an add that is still waiting, but the phone may have fetched it already (reading
  the queue claims nothing). If it then reports the add done, the reminder exists: it is kept (``added``) and one removal is
  queued for the same phone. The same report again changes nothing.
- **A task nobody picks up in 7 days fails** (``sweep``). It is kept a week more, so the report can still find it.
- **What June added.** A reminder's ``external_id``, reported by the phone, is kept (``added``): only those can be
  taken away again (``reminder_remove``). June completes one of yours only when you ask (chat, or Done on a card).
- **Hooks.** ``on_queued(device)`` is where the silent push goes (``{"june": {"tasks": true}}``), so the app wakes
  and looks; ``on_failed(task)`` is where What June Did hears of a task that failed. Both are set by whatever sends
  those, and nothing here fails if they are not.

Kept in ``<data_dir>/phone_tasks.json`` (mode 600): the titles of your reminders are private.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
from collections.abc import Callable

from . import clock
from .checkins import _write_private
from .errors import ApiError, not_found

log = logging.getLogger("june.phone")

KINDS = ("reminder_add", "reminder_done", "reminder_remove")
EXPIRES = dt.timedelta(days=7)
KEEP = dt.timedelta(days=7)  # a finished task is kept this long
SAME_ADD = dt.timedelta(minutes=10)  # the same add twice in a row is one add
MOST_TASKS = 500
MOST_ADDED = 500
MOST_OWNED = 5000  # reminders whose phone is remembered
EXPIRED = "The phone didn't pick this up in 7 days."


class PhoneTasks:
    def __init__(self, state) -> None:
        self.state = state
        self._path = state.settings.server.data_dir / "phone_tasks.json"
        self._lock = threading.RLock()
        self._tasks: list[dict] = []
        self._devices: list[str] = []  # who sends Reminders, least recently seen first
        self._polled: dict[str, str] = {}  # device -> when it last asked for tasks: an app that does is one that does them
        self._owners: dict[str, str] = {}  # a reminder's id on the phone -> the device that sent it (only it can resolve it)
        self._added: dict[str, dict] = {}  # external id of a reminder June added -> {"title", "device"}
        self._no_guessing = False  # set when Reminders was disconnected: a reminder with no owner is nobody's, not the one phone's
        self.devices = None  # the paired devices (set by the app): a task is asked of one that still is paired
        self.on_queued: Callable[[str], None] | None = None
        self.on_failed: Callable[[dict], None] | None = None
        if state.real:
            self._load()

    # --- kept on disk ---

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        skipped = 0
        for task in saved.get("tasks") if isinstance(saved.get("tasks"), list) else []:
            if self._whole(task):
                self._tasks.append(task)
            else:
                skipped += 1
        self._devices = [d for d in saved.get("devices", []) if isinstance(d, str)] if isinstance(saved.get("devices"), list) else []
        added = saved.get("added")
        self._added = {
            str(k): v for k, v in added.items() if isinstance(v, dict) and isinstance(v.get("title"), str) and isinstance(v.get("device"), str)
        } if isinstance(added, dict) else {}
        self._no_guessing = bool(saved.get("no_guessing"))
        for name in ("polled", "owners"):
            kept = saved.get(name)
            setattr(self, f"_{name}", {str(k): str(v) for k, v in kept.items()} if isinstance(kept, dict) else {})
        if skipped:
            log.warning("Left out %s phone tasks that couldn't be read", skipped)

    @staticmethod
    def _whole(task) -> bool:
        try:
            return (
                task["kind"] in KINDS and isinstance(task["id"], str) and isinstance(task["device"], str)
                and isinstance(task["reminder"], dict) and isinstance(task["reminder"].get("title"), str)
                and bool(dt.datetime.fromisoformat(task["created_at"])) and task["status"] in ("pending", "done", "failed", "cancelled")
            )
        except (KeyError, TypeError, ValueError):
            return False

    def _save(self) -> None:
        if not self.state.real:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            _write_private(
                self._path,
                json.dumps({"tasks": self._tasks, "devices": self._devices, "added": self._added, "polled": self._polled, "owners": self._owners, "no_guessing": self._no_guessing}),
            )
        except OSError as problem:
            log.warning("Couldn't keep the phone tasks: %s", problem.strerror)

    # --- who is there to ask ---

    def note_device(self, key: str | None) -> None:
        """A device sent Reminders (a batch, even an empty one, after it was allowed to read them)."""
        if not key:
            return
        with self._lock:
            if self._devices[-1:] != [key]:
                self._devices = [d for d in self._devices if d != key] + [key]
                self._save()

    def note_items(self, key: str | None, kept: list[str], gone: list[str]) -> None:
        """These reminders came from this device (and these were deleted there): its identifiers mean something only to it."""
        if not key:
            return
        with self._lock:
            for item_id in kept:
                self._owners[item_id] = key
            for item_id in gone:
                self._owners.pop(item_id, None)
            for old in list(self._owners)[: max(len(self._owners) - MOST_OWNED, 0)]:
                self._owners.pop(old)
            self._save()

    def polled(self, key: str) -> None:
        """The device asked for its tasks: its app does tasks. (An older app never asks.)"""
        with self._lock:
            if key not in self._polled:
                self._polled[key] = clock.now().isoformat(timespec="seconds")
                self._save()

    def eligible(self, key: str | None) -> bool:
        """Paired, sends Reminders, and asks for tasks."""
        return bool(key) and key in self._devices and key in self._polled and (self.devices is None or self.devices.has_key(key))

    def device(self) -> str | None:
        """The device a new add goes to: the newest that is eligible. Kept across a restart; disconnecting Reminders forgets them."""
        return next((d for d in reversed(self._devices) if self.eligible(d)), None)

    def owner_of(self, item_id: str) -> str | None:
        """The device to ask about a reminder: the one that sent it, if it can still be asked. With one phone that ever sent
        Reminders there is no doubt, so that one, even for what was sent before owners were kept. None otherwise."""
        owner = self._owners.get(item_id) or (self._devices[0] if len(self._devices) == 1 and not self._no_guessing else None)
        return owner if self.eligible(owner) else None

    def state_of(self) -> str:
        """none: no phone sent Reminders. old_app: one did, but its app doesn't ask for tasks. ready: one can be asked."""
        if self.device() is not None:
            return "ready"
        return "old_app" if any(d in self._devices and (self.devices is None or self.devices.has_key(d)) for d in self._devices) else "none"

    def on(self) -> bool:
        return self.device() is not None

    def forget(self) -> None:
        """Reminders was disconnected: what was waiting for it is not wanted any more."""
        with self._lock:
            self._tasks = [t for t in self._tasks if t["status"] != "pending"]
            self._devices, self._owners = [], {}
            self._no_guessing = True  # what was imported before stays, but no phone that connects later is taken to own it
            self._save()

    # --- queueing ---

    def queue(self, kind: str, reminder: dict, *, device: str | None = None, key: str | None = None) -> dict | None:
        """Ask one phone to do one thing. An add goes to the newest eligible device. A completion goes to ``device``, the
        phone that sent the reminder, and a removal to the phone that added it. None when there is no phone to ask."""
        reminder = {k: v for k, v in reminder.items() if v not in (None, "")}
        if kind == "reminder_remove":
            added = self._added.get(reminder.get("external_id", ""))
            if added is None:
                raise ApiError(409, "conflict", "June can only take away a reminder June added.")
            device = added["device"]
        elif kind == "reminder_add":
            device = self.device()
        if device is None or not self.eligible(device):
            return None
        now = clock.now()
        with self._lock:
            if kind == "reminder_add":
                # Any phone's waiting add counts, not only the newest one's: if another phone became the preferred one
                # since, both would add the same reminder to the one shared list.
                twin = next(
                    (
                        t for t in self._tasks
                        if t["kind"] == kind and t["status"] == "pending" and self.eligible(t["device"]) and t["reminder"] == reminder
                        and now - dt.datetime.fromisoformat(t["created_at"]) < SAME_ADD
                    ),
                    None,
                )
                if twin is not None:
                    return {**twin, "reused": True}  # a copy: the caller can tell it was already waiting
            task = {
                "id": f"ptk_{secrets.token_hex(6)}", "device": device, "kind": kind, "created_at": now.isoformat(timespec="seconds"),
                "reminder": reminder, "status": "pending", "key": key,
            }
            self._tasks.append(task)
            over = len(self._tasks) - MOST_TASKS
            if over > 0:  # the oldest that are over make room, but never one the phone has yet to pick up
                kept = []
                for old in self._tasks:
                    if over > 0 and old["status"] != "pending":
                        over -= 1
                        continue
                    kept.append(old)
                self._tasks = kept
            self._save()
        self._tell(device)
        return task

    def _tell(self, device: str) -> None:
        hook = self.on_queued
        if hook is not None:
            try:
                hook(device)
            except Exception as problem:  # a push that didn't go is not a task that failed: the app looks when it opens
                log.warning("Couldn't wake the phone (%s)", type(problem).__name__)

    # --- what the phone does ---

    def waiting(self, device: str) -> list[dict]:
        """The tasks for this device, oldest first."""
        self.sweep()
        with self._lock:
            return [t for t in self._tasks if t["device"] == device and t["status"] == "pending"]

    def report(self, device: str, task_id: str, status: str, external_id: str | None = None, error: str | None = None) -> None:
        with self._lock:
            task = next((t for t in self._tasks if t["id"] == task_id and t["device"] == device), None)
            if task is None:
                raise not_found("Task")
            if task["status"] != "pending":
                # Said twice, or too late: nothing changes. Except one add Undo called off after the phone had already
                # picked it up: the phone did add it, so what it reports is taken away again (once).
                if status == "done" and external_id and task["status"] == "cancelled" and task["kind"] == "reminder_add" and not task.get("external_id"):
                    self._late_add(task, device, external_id[:200])
                    self._save()
                return
            task["finished_at"] = clock.now().isoformat(timespec="seconds")
            if status == "done":
                task["status"] = "done"
                if external_id:
                    task["external_id"] = external_id[:200]
                    if task["kind"] == "reminder_add":
                        self._keep_added(task, device, external_id[:200])
                        self._owners[external_id[:200]] = device  # and the one that added it is the one that can tick it off
            else:
                task["status"] = "failed"
                task["error"] = (error or "The phone couldn't do it.")[:200]
            self._save()
        if task["status"] == "failed":
            self._failed(task)

    def _keep_added(self, task: dict, device: str, external_id: str) -> None:
        self._added[external_id] = {"title": task["reminder"]["title"], "device": device, "task": task["id"]}
        for old in list(self._added)[: max(len(self._added) - MOST_ADDED, 0)]:
            self._added.pop(old)

    def _late_add(self, task: dict, device: str, external_id: str) -> None:
        """The phone added a reminder whose add was already called off (Undo came while it was doing it): keep what it
        gave back and ask it to take that away. A second report finds the id kept and does nothing."""
        task["external_id"] = external_id
        self._keep_added(task, device, external_id)
        if external_id in self._added and self.queue("reminder_remove", {"title": task["reminder"]["title"], "external_id": external_id}) is not None:
            self._added[external_id]["undone"] = True

    def _failed(self, task: dict) -> None:
        hook = self.on_failed
        if hook is not None:
            try:
                hook(task)
            except Exception as problem:
                log.warning("Couldn't say a phone task failed (%s)", type(problem).__name__)

    def sweep(self, now: dt.datetime | None = None) -> None:
        """A task nobody picked up in 7 days fails; one finished more than a week ago goes."""
        now = now or clock.now()
        failed: list[dict] = []
        with self._lock:
            for task in self._tasks:
                if task["status"] == "pending" and now - dt.datetime.fromisoformat(task["created_at"]) > EXPIRES:
                    task["status"], task["error"], task["finished_at"] = "failed", EXPIRED, now.isoformat(timespec="seconds")
                    failed.append(task)
            kept = [t for t in self._tasks if t["status"] == "pending" or now - dt.datetime.fromisoformat(t.get("finished_at") or t["created_at"]) < KEEP]
            if failed or len(kept) != len(self._tasks):
                self._tasks = kept
                self._save()
        for task in failed:
            self._failed(task)

    # --- taking back what June added ---

    def added(self, external_id: str) -> bool:
        return external_id in self._added

    def take_back(self, ids: list[str]) -> int:
        """Undo adds: one still waiting is called off, one the phone did is taken away again (``reminder_remove``).
        Returns how many were undone. ``ApiError`` 409 when none could be."""
        undone = 0
        with self._lock:
            for task_id in ids:
                task = next((t for t in self._tasks if t["id"] == task_id and t["kind"] == "reminder_add"), None)
                if task is None:
                    # The task is gone (finished tasks are kept a week): what was added is still known by the id the phone gave it.
                    external_id, kept = next(((e, a) for e, a in self._added.items() if a.get("task") == task_id), ("", None))
                    if kept is not None and not kept.get("undone") and self.queue("reminder_remove", {"title": kept["title"], "external_id": external_id}) is not None:
                        kept["undone"] = True
                        undone += 1
                    continue
                if task.get("undone"):
                    continue  # taken back already: once is enough
                if task["status"] == "pending":
                    task["status"], task["finished_at"] = "cancelled", clock.now().isoformat(timespec="seconds")
                    task["undone"] = True
                    undone += 1
                elif task["status"] == "done" and task.get("external_id"):
                    if self.queue("reminder_remove", {"title": task["reminder"]["title"], "external_id": task["external_id"]}) is not None:
                        task["undone"] = True
                        if task["external_id"] in self._added:
                            self._added[task["external_id"]]["undone"] = True
                        undone += 1
            self._save()
        if not undone:
            raise ApiError(409, "conflict", "That can't be taken back any more.")
        return undone
