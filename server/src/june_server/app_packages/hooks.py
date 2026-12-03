"""The notes pipeline's hooks into the rest of June (``State``): the model at home, quiet hours, Today and pushes."""

from __future__ import annotations

from .. import clock
from ..models import Action, Card
from .packages import Hooks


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
        actions = [Action(id=f"link_{n}", label=link["label"], kind="link", target=link["url"]) for n, link in enumerate(note.links if note else [])]
        card = Card(
            id=f"card_{note.id}" if note else f"card_{record.install_id}_links", kind="other", tag=record.name, pebble=pebble,
            title=record.name, body=text, actions=actions, sources=[], created_at=clock.now(),
        )  # fmt: skip
        self.state.today.put(card)
        if note is not None and not note.card_id:
            note.card_id = card.id
            self.state.packages.notebook(record.install_id).update(note, clock.now())

    def uncard(self, card_id: str) -> None:
        self.state.today.remove(card_id)
