"""The notes pipeline's hooks into the rest of June (``State``): the model at home, quiet hours, Today and pushes."""

from __future__ import annotations

import datetime as dt

from .. import clock, stream
from ..models import Action, Card
from .packages import Hooks


def _words(text: str) -> str:
    """A note's words for telling it from another that says the same: case, spacing and a full stop at the end make no
    difference. A sign or a decimal mark does (-50 and 50, 1,000 and 1.000), unlike in a stream title."""
    return " ".join(text.casefold().split()).rstrip(".")


class StateHooks(Hooks):
    def __init__(self, state) -> None:
        self.state = state

    def brain(self):
        """The model at home only: nobody is there to answer a consent question for a cloud model. A server that
        runs on Claude gets no notes turn, so its notes are cards and nothing acts on them."""
        if getattr(self.state, "on_claude", False):
            return None
        return getattr(self.state, "_local", None)

    def quiet(self, now) -> bool:
        worker = getattr(self.state, "worker", None)
        return bool(worker is not None and worker.in_quiet_hours(now))

    def card(self, record, text: str, note=None) -> None:
        """A card on Today that speaks as the app, never as June: its name, its pebble, the note's text and links."""
        try:
            pebble = self.state.packages.store.manifest(record).pebble
        except Exception:  # a card still shows without the app's color
            pebble = "clay"
        actions = [Action(id=f"act_link_{n}", label=link["label"], kind="link", target=link["url"]) for n, link in enumerate(note.links if note else [])]
        card_id = f"card_{note.id}" if note else f"card_{record.install_id}_links"
        if note is None:
            self.state.today.put(Card(id=card_id, kind="other", tag=record.name, pebble=pebble, title=record.name, body=text, actions=actions, sources=[],
                                      created_at=clock.now()))
            return
        # In the stream (contract 0.11): it speaks as the app, rests on the items the note names, and has Keep and Not now.
        # The app's own words are outside text: nothing it says runs, and its links are the ones the notes check let through.
        # Only the note's text is checked against its items: the title is the app's name, which says who speaks (the name
        # the owner approved on the install card), not something the items could hold.
        when = clock.now()
        things = [stream.evidence("app", f"{record.install_id}:{item.id}", item.title, " ".join(item.words()), when, outside=True) for item in note.items]
        # Same words, same card: a note that says again what a card on Today says is that card, whatever key the app gave it. An
        # app whose daily note has the date in its key ("water-fern-2026-12-05") would put a new card up each day.
        same_words = f"{record.install_id}:{note.account}:{_words(text)}"
        raised = self.state.stream.offer(
            from_="app", id=card_id, title=record.name, body=text, check_text=text, evidence=things, priority=note.priority, subject=f"{record.install_id}:{note.account}:{note.key}", exact_subject=True, identity=same_words, update=True,
            kind_key=f"app:{record.install_id}", actions=actions, tag=record.name, pebble=pebble, checked=None if note.checked else False,
            trusted_priority=True, links_vetted=True, app={"id": record.install_id, "title": record.name, "pebble": pebble}, note_id=note.id,
            stale_at=dt.datetime.fromisoformat(note.expires_at),
        )
        if raised.status not in ("raised", "queued"):
            if (self.state.stream.items.get(card_id) or {}).get("kept"):
                return  # a repeat the stream turned away leaves a card you kept as it is, kept state and all
            self.state.today.remove(card_id)  # one that wasn't kept: the card it replaces, shown or waiting, goes too
        if raised.status == "unusable":  # words the stream won't carry (a link in them): it goes up as it did
            self.state.today.put(Card(id=card_id, kind="other", tag=record.name, pebble=pebble, title=record.name, body=text, actions=actions, sources=[],
                                      created_at=when))
        if raised.status not in ("raised", "queued", "unusable"):
            return  # held: Not now was said about it, or it has no source it can name; it stays in the app's notes
        if not note.card_id:
            note.card_id = card_id
            self.state.packages.notebook(record.install_id).update(note, when)

    def uncard(self, card_id: str) -> None:
        self.state.today.remove(card_id)

    def keep_again(self, card_id: str) -> None:
        self.state.stream.keep_again(card_id)
