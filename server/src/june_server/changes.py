"""What June changes, written to the activity log with what Undo needs (see activity.py).

State calls these where June writes a file, saves a skill, remembers a fact, finishes a proposal or a Desk
task. Each one records the change and, where it can be taken back, says how: a file is put back as it was
(its old words are kept with the item), a new file is removed, a skill is archived or put back, a fact is
forgotten. Sent and bought things have no undo.
"""

from __future__ import annotations

import hashlib
import logging

from .activity import ActivityLog, Undo
from .commands import MOST_FILE
from .errors import ApiError
from .memory.store import WikiError

log = logging.getLogger("june.activity")

# What a finished proposal is, for the log: by its kind. Nothing here can be undone.
PROPOSAL_KIND = {
    "email": "sent",
    "message": "sent",
    "order": "bought",
    "purchase": "bought",
    "payment": "bought",
    "calendar": "scheduled",
    "reminder": "scheduled",
    "booking": "other",
    "other": "other",
}


def _conflict(message: str) -> ApiError:
    return ApiError(409, "conflict", message)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Changes:
    def __init__(self, state) -> None:
        self.state = state
        self.log: ActivityLog = state.activity
        self.log.on_undo("file", self._undo_file)
        self.log.on_undo("skill", self._undo_skill)
        self.log.on_undo("fact", self._undo_fact)

    # --- files June writes ---

    def file_before(self, name: str) -> tuple[bool, str | None]:
        """Whether the workspace file exists and what it says, before it is written (None: not text, or too big)."""
        path = self.state.commands.folder(name)
        if path is None or not path.is_file():
            return False, None
        try:
            if path.stat().st_size > MOST_FILE:
                return True, None
            return True, path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return True, None

    def file_written(self, name: str, before: tuple[bool, str | None], content: str) -> None:
        existed, old = before
        if existed and old == content:
            return  # nothing changed
        short = name if len(name) <= 70 else "…" + name[-69:]
        undo = None
        if not existed:
            undo = Undo("file", "Remove", {"path": name, "existed": False, "after": _sha(content)})
        elif old is not None:
            undo = Undo("file", "Undo", {"path": name, "existed": True, "before": old, "after": _sha(content)})
        self.log.record(
            "changed" if existed else "made",
            f"{'Changed' if existed else 'Wrote'} {short}",
            detail=f"{len(content)} characters in the workspace",
            undo=undo,
        )

    def _undo_file(self, args: dict) -> None:
        path = self.state.commands.folder(args["path"])
        if path is None or path == self.state.commands.workspace:
            raise _conflict("That file is out of reach")
        try:
            present = path.is_file()
            current = path.read_text(encoding="utf-8") if present else None
        except (OSError, UnicodeDecodeError):
            raise _conflict("That file changed since June wrote it") from None
        if present and _sha(current) != args["after"]:
            raise _conflict("That file changed since June wrote it")
        if args["existed"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["before"], encoding="utf-8")
        elif present:
            path.unlink()

    # --- skills ---

    def skill_saved(self, skill, new: bool, change_id: str) -> None:
        self.log.record(
            "made" if new else "changed",
            f"{'Learned' if new else 'Changed'} the {skill.name} skill",
            detail=skill.description,
            on_her_own=True,
            undo=Undo("skill", "Remove" if new else "Undo", {"change_id": change_id}),
        )

    def _undo_skill(self, args: dict) -> None:
        state = self.state
        if args["change_id"] in state.undone:
            return
        try:
            state.undo(args["change_id"])
        except ApiError as problem:
            raise _conflict("That skill can't be put back any more") if problem.status == 404 else problem
        except Exception:
            raise _conflict("That skill can't be put back any more") from None

    # --- facts ---

    def fact_remembered(self, about: str, page_id: str, fact_id: str, text: str) -> None:
        self.log.record(
            "remembered",
            f"Remembered: {text}"[:200],
            detail=f"On the page for {about}",
            on_her_own=True,
            link=None,
            undo=Undo("fact", "Forget", {"page_id": page_id, "fact_id": fact_id, "text": text}),
        )

    def _undo_fact(self, args: dict) -> None:
        mine = self.state.mine
        try:
            mine.store.remove_fact(args["page_id"], args["fact_id"])
            mine.store.scrub_history(args["page_id"], {args["text"]})
        except WikiError:
            raise _conflict("That fact is already gone, or you changed it") from None
        mine.index.rebuild(mine.store.pages(), mine.store.head())

    # --- proposals and Desk tasks that finished ---

    def proposal_done(self, proposal) -> None:
        kind = PROPOSAL_KIND.get(proposal.kind, "other")
        if proposal.id.startswith("prop_cmd_"):
            kind = "ran"
        self.log.record(
            kind,
            proposal.title,
            detail=proposal.result,
            on_her_own=False,
            key=f"proposal:{proposal.id}",
        )

    def task_done(self, task) -> None:
        self.log.record("ran", f"Finished the task {task.title}"[:200], on_her_own=False, key=f"task:{task.id}")
