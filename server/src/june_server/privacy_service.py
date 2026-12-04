"""Changing the privacy settings, for one server (contract 0.10, "Loosening needs your OK").

What only keeps more at home applies at once. What lets more through (``cloud`` toward ``allowed``, a source taken out of
``never_send``, a space's ``cloud`` loosened, ``keep_action_items`` turned on, and a "don't ask again" on a consent) is a
``policy.change`` the owner approves with the key (tier ``auth``): it applies only then. A change that does both applies
the stricter part now and waits on the rest, and the answer carries it as ``proposal``. One request waits at a time, so
approving it can never undo a later, stricter choice.

``PrivacyStore.patch`` applies exactly what it is given and asks nobody. The routes don't call it: they come here.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
from typing import Any

from . import intents
from .errors import ApiError
from .models import Privacy, PrivacyPatch, Proposal, ProposalDetail, Remembered, Space
from .privacy import CLOUD_AGENT, LET_OUT_WORDS, PrivacyStore
from .sentinel import Sentinel

USE_WORDS = {"never": "never", "ask": "ask me first", "allowed": "allowed"}
RANK = {"never": 0, "ask": 1, "allowed": 2}


class PrivacyService:
    """``PATCH /settings/privacy`` and the answer to a consent question: the logic of who may loosen what."""

    def __init__(self, store: PrivacyStore, proposals, sentinel: Sentinel | None) -> None:
        self.store = store
        self.proposals = proposals
        self.sentinel = sentinel
        self._lock = threading.RLock()
        self._pending: tuple[str, dict[str, Any]] | None = None  # the waiting request's id and what it holds

    # --- what is looser -------------------------------------------------------------------------------------------

    @staticmethod
    def _space(settings: Privacy, space_id: str) -> Space | None:
        return next((space for space in settings.spaces or [] if space.id == space_id), None)

    def _loose(self, old: Privacy, new: Privacy) -> dict[str, Any]:
        """What ``new`` lets through that ``old`` doesn't, one key for each thing."""
        found: dict[str, Any] = {}
        if RANK[new.cloud] > RANK[old.cloud]:
            found["cloud"] = new.cloud
        for category in old.never_send:
            if category not in new.never_send:
                found[f"never_send:{category}"] = True
        for space in new.spaces or []:
            was = self._space(old, space.id)
            if was is None:
                continue
            if RANK[space.cloud] > RANK[was.cloud]:
                found[f"space:{space.id}:cloud"] = space.cloud
            if space.keep_action_items and not was.keep_action_items:
                found[f"space:{space.id}:keep_action_items"] = True
        return found

    def _stricter_part(self, old: Privacy, new: Privacy, loose: dict[str, Any]) -> Privacy:
        """``new`` with every looser thing left as it is in ``old``: what applies at once."""
        keep = new.model_copy(deep=True)
        if "cloud" in loose:
            keep.cloud = old.cloud
            keep.remembered = list(old.remembered)  # the rule hasn't changed yet, so its "don't ask again" entries stay
        out = [key.split(":", 1)[1] for key in loose if key.startswith("never_send:")]
        if out:
            keep.never_send = self.store._ordered([*keep.never_send, *out])
        for space in keep.spaces or []:
            was = self._space(old, space.id)
            if was is None:
                continue
            if f"space:{space.id}:cloud" in loose:
                space.cloud = was.cloud
            if f"space:{space.id}:keep_action_items" in loose:
                space.keep_action_items = was.keep_action_items
        return keep

    def _touched(self, body: PrivacyPatch, old: Privacy) -> set[str]:
        """The things this patch says something about: a wait on any of them ends, or is replaced by what it asks now."""
        keys: set[str] = set()
        if body.cloud is not None:
            keys.add("cloud")
            if body.cloud != old.cloud and self._pending is not None:  # a new rule replaces every "don't ask again", the waiting ones too
                keys.update(key for key in self._pending[1] if key.startswith("remember:"))
        if body.never_send is not None:
            keys.update(f"never_send:{category}" for category in {*self.store.categories(), *old.never_send})
        for change in body.spaces or []:
            if change.cloud is not None:
                keys.add(f"space:{change.id}:cloud")
            if change.keep_action_items is not None:
                keys.add(f"space:{change.id}:keep_action_items")
        return keys

    # --- the owner's words ----------------------------------------------------------------------------------------

    def _label(self, category: str) -> str:
        return self.store.label_of(category)  # the server names a connector or an app

    def _lines(self, changes: dict[str, Any]) -> list[tuple[str, str, str]]:
        """What each change is, in the owner's words: (key, label, what it becomes), as the settings are now."""
        now = self.store.settings
        lines = []
        for key, value in changes.items():
            if key == "cloud":
                lines.append((key, "Cloud models", f"{USE_WORDS[now.cloud]} to {USE_WORDS[value]}"))
            elif key.startswith("never_send:"):
                category = key.split(":", 1)[1]
                lines.append((key, self._label(category), LET_OUT_WORDS.get(category, "no longer kept at home")))
            elif key.startswith("remember:"):
                lines.append((key, "Cloud models", "don't ask again"))
            else:
                _, space_id, field = key.split(":")
                space = self._space(now, space_id)
                name = f"{space.label if space else space_id} space"
                if field == "cloud":
                    lines.append((key, name, f"cloud models: {USE_WORDS[space.cloud if space else 'never']} to {USE_WORDS[value]}"))
                else:
                    lines.append((key, name, "keeps your action items: off to on"))
        return lines

    @staticmethod
    def _content(lines: list[tuple[str, str, str]]) -> str:
        """What the key signs: the change as JSON, in the same order every time."""
        shown = [{"setting": key, "label": label, "change": value} for key, label, value in sorted(lines)]
        return json.dumps({"policy": "privacy", "loosen": shown}, sort_keys=True, ensure_ascii=False, indent=1) + "\n"

    # --- the routes' logic ----------------------------------------------------------------------------------------

    def patch(self, body: PrivacyPatch, by: str = "app", device: str = "") -> Privacy:
        """Apply what only keeps more at home, and put what lets more through on a ``policy.change``."""
        with self._lock, self.store._lock:
            old = self.store.settings.model_copy(deep=True)
            new = self.store.plan(body)  # checked: 409 and 422 are answered here, before anything is applied or asked
            loose = self._loose(old, new)
            strict = self._stricter_part(old, new, loose)
            touched = self._touched(body, old)
            changed = self._differences(old, strict)
            if changed:
                saved = False
                try:
                    self.store.commit(strict, spaces=bool(body.spaces))
                    saved = True
                finally:  # in effect whether or not it could be written yet (saving.py): in the log either way, and the line says which
                    for key, shown in changed:
                        self._log(key, f"stricter: {shown}" + ("" if saved else ", not saved yet"), by, device)
            return self._answer(self._wait_on(loose, touched))

    def answer(self, consent_id: str, allow: bool, remember: bool) -> None:
        """Your answer to a question, for this once. A "don't ask again" lets more through for good, so it waits for your key."""
        entry = self.store.answer(consent_id, allow, remember)
        if entry is None:
            return
        with self._lock:
            held = {"id": entry.id, "agent": entry.agent, "shares": list(entry.shares), "at": entry.at.isoformat(), "cloud": self.store.settings.cloud}
            self._wait_on({f"remember:{entry.id}": held}, set())

    def ask_to_send(self, category: str) -> Proposal | None:
        """Ask the owner's key to take ``category`` out of never_send, as that change made on the phone would, and leave
        everything else that waits as it is: the way out on the card about meetings asks here (issue 763). Asked again,
        it is the same request. None when the category isn't kept at home."""
        with self._lock, self.store._lock:
            if category not in self.store.settings.never_send:
                return None
            return self._wait_on({f"never_send:{category}": True}, set())

    def _answer(self, proposal: Proposal | None) -> Privacy:
        shown = self.store.settings.model_copy(deep=True)
        shown.proposal = proposal
        return shown

    def _differences(self, old: Privacy, new: Privacy) -> list[tuple[str, str]]:
        """What differs between two settings, as (key, in the owner's words), for the log."""
        found: list[tuple[str, str]] = []
        if new.cloud != old.cloud:
            found.append(("cloud", f"{USE_WORDS[old.cloud]} to {USE_WORDS[new.cloud]}"))
        for category in sorted(set(new.never_send) - set(old.never_send)):
            found.append((f"never_send:{category}", f"{self._label(category)} kept at home"))
        for category in sorted(set(old.never_send) - set(new.never_send)):
            found.append((f"never_send:{category}", f"{self._label(category)} no longer kept at home"))
        for space in new.spaces or []:
            was = self._space(old, space.id)
            if was is None:
                continue
            if space.cloud != was.cloud:
                found.append((f"space:{space.id}:cloud", f"{space.label} space, cloud models: {USE_WORDS[was.cloud]} to {USE_WORDS[space.cloud]}"))
            if space.keep_action_items != was.keep_action_items:
                found.append((f"space:{space.id}:keep_action_items", f"{space.label} space keeps your action items: {'off to on' if space.keep_action_items else 'on to off'}"))
        return found

    def _log(self, key: str, detail: str, by: str, device: str = "") -> None:
        """A line in the gate's log, with the device that made the change (its name, and its id when it has one). Never raises."""
        if self.sentinel is not None:
            self.sentinel.admin("privacy", key, detail, by=by, device=device)

    # --- what waits for the key -----------------------------------------------------------------------------------

    def _waiting(self, proposal_id: str) -> bool:
        try:
            return self.proposals.get(proposal_id).status == "waiting"
        except ApiError:
            return False

    def _wait_on(self, loose: dict[str, Any], touched: set[str]) -> Proposal | None:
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

    def _propose(self, changes: dict[str, Any]) -> Proposal:
        lines = self._lines(changes)
        details = [ProposalDetail(id=key.replace(":", "_"), label=label, value=value, editable=False) for key, label, value in lines]
        count = len(lines)
        proposal = Proposal(
            id=f"prop_policy_{secrets.token_hex(5)}",
            kind="other",
            title="Let June share more",
            summary=(f"{lines[0][1]}: {lines[0][2]}" if count == 1 else f"{count} settings that send more to cloud models.")[:200],
            details=details,
            revision=1,
            can_undo=True,
            status="waiting",
        )
        content = self._content(lines)
        stored = changes  # the live changes: a later change takes keys out of them before an approval applies them

        async def approved() -> tuple[bool, str]:
            return await asyncio.to_thread(self._approved, proposal.id, stored)

        return self.proposals.add(
            proposal, action=approved, intent=intents.parts("policy.change", "privacy", lambda text=content: text, at_least="auth"),
        )

    def _still_looser(self, now: Privacy, key: str, value: Any) -> bool:
        """Whether applying this would still let more through than the settings do now."""
        if key == "cloud":
            return RANK[value] > RANK[now.cloud] and not self.store.on_claude
        if key.startswith("never_send:"):
            return key.split(":", 1)[1] in now.never_send
        if key.startswith("remember:"):
            return not any(entry.id == value["id"] for entry in now.remembered) and now.cloud == value["cloud"] and not self.store.on_claude
        _, space_id, field = key.split(":")
        space = self._space(now, space_id)
        if space is None:
            return False
        return RANK[value] > RANK[space.cloud] if field == "cloud" else bool(value) and not space.keep_action_items

    @staticmethod
    def _apply(new: Privacy, key: str, value: Any) -> None:
        if key == "cloud":
            new.cloud = value
            new.remembered = []  # a new rule replaces every "don't ask again"
        elif key.startswith("never_send:"):
            category = key.split(":", 1)[1]
            new.never_send = [found for found in new.never_send if found != category]
        elif key.startswith("remember:"):
            new.remembered.append(Remembered(id=value["id"], agent=value.get("agent", CLOUD_AGENT), shares=list(value["shares"]), at=value["at"]))
        else:
            _, space_id, field = key.split(":")
            space = next(space for space in new.spaces or [] if space.id == space_id)
            if field == "cloud":
                space.cloud = value
            else:
                space.keep_action_items = bool(value)

    def _approver(self, proposal_id: str) -> tuple[str, str]:
        """The name and the id of the device that approved it, for the log."""
        try:
            who = self.proposals.get(proposal_id).approved_by
        except ApiError:
            return "app", ""
        return (who.name if who and who.name else "app"), (who.device_id if who and who.device_id else "")

    def _approved(self, proposal_id: str, changes: dict[str, Any]) -> tuple[bool, str]:
        """The owner approved with the key: make the changes that still let more through than the settings do now."""
        by, device = self._approver(proposal_id)
        with self._lock, self.store._lock:
            if self._pending is not None and self._pending[0] == proposal_id:
                self._pending = None
            now = self.store.settings
            still = {key: value for key, value in changes.items() if self._still_looser(now, key, value)}
            if not still:
                return True, "Nothing was left to change: those settings already hold."
            new = now.model_copy(deep=True)
            lines = {key: shown for key, _label, shown in self._lines(still)}
            for key in sorted(still, key=lambda key: key != "cloud"):  # the rule first: it clears the "don't ask again" entries
                self._apply(new, key, still[key])
            try:
                self.store.commit(new, spaces=any(key.startswith("space:") for key in still))  # lets more through: written first
            except ApiError as problem:
                return False, problem.message
            for key in still:
                self._log(key, f"approved: {lines[key]}", by, device)
            return True, "Done. June's privacy settings are changed."
