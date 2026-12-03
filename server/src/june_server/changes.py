"""What June changes, written to the activity log with what Undo needs (see activity.py).

State calls these where June writes a file, saves a skill, remembers a fact, finishes a proposal or a Desk
task. Each one records the change and, where it can be taken back, says how: a file is put back as it was
(its old words are kept with the item), a new file is removed, a skill is archived or put back, a fact is
forgotten. Sent and bought things have no undo.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from . import clock
from .activity import ActivityLog, Undo
from .commands import MOST_FILE
from .errors import ApiError
from .proposals import draft_card
from .push import DESK_PROPOSAL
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


def _sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


# Whether the owner asked for it, from what they said in the turn. A Desk task is always asked for. Without this
# she only counts as acting on her own when she chose to: they told her a thing, and she noted it by herself.
_ASKED_TO_REMEMBER = re.compile(
    r"\b(remember|memori[sz]e|note (?:that|this|down)|make a note|keep in mind|don'?t forget|write (?:that|this|it) down|save (?:that|this|it)|keep (?:that|this|it))\b",
    re.IGNORECASE,
)
_ASKED_TO_LEARN = re.compile(r"\b(learn|skill|from now on|every time|whenever i|next time|always (?:do|use|make|write))\b", re.IGNORECASE)


def owner_asked(kind: str, asked: str, *, desk: bool = False) -> bool:
    """True when the owner asked for this: a Desk task, or words in their message that ask for it."""
    if desk:
        return True
    return bool((_ASKED_TO_REMEMBER if kind == "fact" else _ASKED_TO_LEARN).search(asked or ""))


class Changes:
    def __init__(self, state) -> None:
        self.state = state
        self.log: ActivityLog = state.activity
        self.log.on_undo("file", self._undo_file)
        self.log.on_undo("skill", self._undo_skill)
        self.log.on_undo("fact", self._undo_fact)
        self.log.on_undo("schedule.cancel", self._undo_schedule)
        self.log.on_undo("schedule.restore", self._undo_unschedule)
        self.log.on_undo("draft.discard", self._undo_draft_made)
        self.log.on_undo("draft.revert", self._undo_draft_changed)

    # --- files June writes ---

    def file_before(self, name: str) -> tuple[bool, str | None]:
        """Whether the workspace file exists and what it says, before it is written (None: not text, or too big).
        The words are decoded without touching line endings, so a CRLF file goes back exactly as it was."""
        path = self.state.commands.folder(name)
        if path is None or not path.is_file():
            return False, None
        try:
            if path.stat().st_size > MOST_FILE:
                return True, None
            return True, path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return True, None

    def file_written(self, name: str, before: tuple[bool, str | None], content: str) -> None:
        existed, old = before
        if existed and old == content:
            return  # nothing changed
        short = name if len(name) <= 70 else "…" + name[-69:]
        after = _sha(content.encode("utf-8"))  # what write_file put on disk, byte for byte
        undo = None
        if not existed:
            undo = Undo("file", "Remove", {"path": name, "existed": False, "after": after})
        elif old is not None:
            undo = Undo("file", "Undo", {"path": name, "existed": True, "before": old, "after": after})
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
            current = path.read_bytes() if present else None
        except OSError:
            raise _conflict("That file changed since June wrote it") from None
        # What June wrote is what must be there. A file that is gone, or was written again, was changed since.
        if present and _sha(current) != args["after"]:
            raise _conflict("That file changed since June wrote it")
        if args["existed"]:
            if not present:
                raise _conflict("That file changed since June wrote it")
            path.write_bytes(args["before"].encode("utf-8"))
        elif present:
            path.unlink()

    # --- skills ---

    def skill_saved(self, skill, new: bool, change_id: str, *, asked: bool = False) -> None:
        self.log.record(
            "made" if new else "changed",
            f"{'Learned' if new else 'Changed'} the {skill.name} skill",
            detail=skill.description,
            on_her_own=not asked,
            undo=Undo(
                "skill",
                "Remove" if new else "Undo",
                {"change_id": change_id, "name": skill.name, "after": self.state.skills.fingerprint(skill.name)},
            ),
        )

    def _undo_skill(self, args: dict) -> None:
        state = self.state
        if args["change_id"] in state.undone:
            return
        # Only while the skill is still what June wrote: a later edit would be thrown away with it.
        current = state.skills.fingerprint(args["name"])  # the file's own bytes: CRLF and all
        if current is None or current != args["after"]:
            raise _conflict("That skill changed since June saved it")
        try:
            state.undo(args["change_id"])
        except ApiError as problem:
            raise _conflict("That skill can't be put back any more") if problem.status == 404 else problem
        except Exception:
            raise _conflict("That skill can't be put back any more") from None

    # --- facts ---

    def fact_remembered(self, about: str, page_id: str, fact_id: str, text: str, *, asked: bool = False) -> None:
        self.log.record(
            "remembered",
            f"Remembered: {text}"[:200],
            detail=f"On the page for {about}",
            on_her_own=not asked,
            link=None,
            undo=Undo("fact", "Forget", {"page_id": page_id, "fact_id": fact_id}),
        )

    def _undo_fact(self, args: dict) -> None:
        mine = self.state.mine
        try:
            mine.store.forget_fact(args["page_id"], args["fact_id"])  # this fact only: the page's history stays as it was
        except WikiError:
            raise _conflict("That fact is already gone, or you changed it") from None
        mine.index.rebuild(mine.store.pages(), mine.store.head())

    # --- reminders and tasks June scheduled (schedule.py) ---

    def scheduled(self, item, when: str) -> None:
        what = "reminder" if item.kind == "reminder" else "task"
        self.log.record(
            "scheduled",
            f"Set a {what}: {item.title}",
            detail=when,
            on_her_own=False,
            undo=Undo("schedule.cancel", "Cancel", {"id": item.id}),
        )

    def unscheduled(self, item) -> None:
        self.log.record(
            "removed",
            f"Cancelled: {item.title}",
            on_her_own=False,
            undo=Undo("schedule.restore", "Put back", {"item": item.line()}),
        )

    def _undo_schedule(self, args: dict) -> None:
        # Gone already (it fired, or was cancelled): there is nothing to cancel any more.
        if self.state.schedule.cancel(args["id"]) is None:
            raise _conflict("That is not scheduled any more")

    def _undo_unschedule(self, args: dict) -> None:
        from .schedule import Item, next_time

        schedule = self.state.schedule
        item = Item.read(args["item"])
        if any(other.id == item.id for other in schedule.items):
            return
        now = clock.now()
        if item.at <= now:
            if not item.repeat:
                raise _conflict("That time has passed")
            # The time that was cancelled has gone by: a repeat goes on from its next time, it doesn't fire that one now.
            item.at = next_time(item.at, item.repeat, now, item.wall_time())
        schedule.add(item)

    # --- drafts June wrote (agent_tools.draft) ---

    @staticmethod
    def draft_state(draft) -> dict:
        return {"text": draft.text, "subject": draft.subject, "to": draft.to}

    @classmethod
    def _draft_sha(cls, draft) -> str:
        return _sha(json.dumps(cls.draft_state(draft), sort_keys=True))

    def draft_made(self, draft) -> None:
        who = ", ".join(draft.to or [])
        self.log.record(
            "made",
            f"Drafted {'an' if draft.kind == 'email' else 'a'} {draft.kind}" + (f" to {who}" if who else ""),
            on_her_own=False,
            undo=Undo("draft.discard", "Remove", {"id": draft.id, "after": self._draft_sha(draft)}),
        )

    def draft_changed(self, before: dict, draft) -> None:
        who = ", ".join(draft.to or [])
        self.log.record(
            "changed",
            f"Changed the draft {draft.kind}" + (f" to {who}" if who else ""),
            on_her_own=False,
            undo=Undo("draft.revert", "Undo", {"id": draft.id, "before": before, "after": self._draft_sha(draft)}),
        )

    def _draft_untouched(self, args: dict):
        try:
            draft = self.state.drafts.get(args["id"])
        except ApiError:
            raise _conflict("That draft is gone") from None
        if self._draft_sha(draft) != args["after"]:
            raise _conflict("That draft changed since June wrote it")  # your words are not thrown away
        return draft

    def _undo_draft_made(self, args: dict) -> None:
        self._draft_untouched(args)
        self.state.drafts.discard(args["id"])

    def _undo_draft_changed(self, args: dict) -> None:
        from .models import DraftPatch

        self._draft_untouched(args)
        before = args["before"]
        draft = self.state.drafts.revise(args["id"], DraftPatch(text=before["text"], subject=before["subject"] or "", to=before["to"] or []))
        self.state.today.put(draft_card(draft))  # the card copies the words: put the restored ones on Today

    # --- proposals and Desk tasks that finished ---

    def proposal_done(self, proposal) -> None:
        if proposal.id.startswith(DESK_PROPOSAL):
            return  # a Desk approval only lets its task go on: the task's own end is what is recorded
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
