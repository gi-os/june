"""Today's cards, kept live.

A card can change after it is sent: an order moves through its steps, music
changes track, a choice you make rewrites the card. Whoever has
``GET /today/stream`` open hears about every change.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

from . import clock, sample_life
from .errors import ApiError, not_found
from .models import Action, Card, Proposal, dump

KEEP_ALIVE_SECONDS = 15.0
POLL_SECONDS = 1.0  # how often a quiet stream checks whether the server is stopping
GATE_LOOK_SECONDS = 15.0  # how often an open stream looks at the gate, for what the terminal or the gate herself changed
# What a change of the gate is, for the stream: not how much was spent or how long the log is (those move all the time).
GATE_KEYS = ("paused", "since", "why", "by", "caps", "signed_only", "unsigned_approvers", "problem")

Event = tuple[str, dict]


def _gate_key(gate: dict) -> tuple:
    """The part of a ``Gate`` whose change is news (see ``GATE_KEYS``)."""
    return tuple(repr(gate.get(name)) for name in GATE_KEYS)


class TodayCards:
    def __init__(self, cards: list[Card], delay: float, review: Callable[[str, str], object] | None = None) -> None:
        self._review = review  # looks at a card's words before they go out
        self.cards: dict[str, Card] = {}
        for card in cards:
            self._look_over(card)
            self.cards[card.id] = card
        self.closing = False  # set when the server is asked to stop
        self._watchers: set[asyncio.Queue] = set()
        self._delay = delay
        self._jobs: set[asyncio.Task] = set()
        self.stream = None  # stream.Stream: Keep and Not now on the cards June brings up herself
        self.gate_look: Callable[[], dict] | None = None  # the gate as ``GET /gate`` shows it, for the ``gate`` event
        self._loop: asyncio.AbstractEventLoop | None = None
        self._track = 0
        self._place = 0

    # --- reading and changing ---

    def get(self, card_id: str) -> Card:
        card = self.cards.get(card_id)
        if card is None:
            raise not_found("Card")
        return card

    def _look_over(self, card: Card) -> None:
        if self._review:
            for words in (card.title, card.body):
                if words:
                    self._review(words, "card")

    def put(self, card: Card) -> Card:
        """Add a card or replace the one with the same id, and tell everyone."""
        self._look_over(card)
        self.cards[card.id] = card
        self._tell(("card", dump(card)))
        return card

    def remove(self, card_id: str) -> None:
        if self.cards.pop(card_id, None) is not None:
            self._tell(("remove", {"id": card_id}))
        if self.stream is not None:
            self.stream.dropped(card_id)

    def _tell(self, event: Event) -> None:
        for watcher in self._watchers:
            watcher.put_nowait(event)

    def gate_changed(self, gate: dict | None = None) -> None:
        """Tell every open stream the gate changed (a pause, a resume, a cap): ``gate`` is the gate as ``GET /gate`` shows it. Safe
        from any thread: what comes from a thread goes to the loop the streams run on."""
        if not self._watchers:
            return
        try:
            gate = gate if gate is not None else self.gate_look() if self.gate_look is not None else None
        except Exception:  # noqa: BLE001 - telling is a bonus
            return
        if gate is None:
            return
        try:
            on_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_loop = False
        if on_loop or self._loop is None:
            self._tell(("gate", gate))
        else:
            self._loop.call_soon_threadsafe(self._tell, ("gate", gate))

    def show(self, card: Card) -> None:
        """Send a card that lives elsewhere (Today's own, like "Waiting on you") to the app, without keeping it."""
        self._tell(("card", dump(card)))

    def hide(self, card_id: str) -> None:
        self._tell(("remove", {"id": card_id}))

    async def follow(self, first: list[Card] | None = None) -> AsyncIterator[Event | None]:
        """Every card as it is now (``first``, or the live cards), then `ready`, then each change. Yields None
        as a keep-alive.

        The stream has no end of its own; it stops when the reader leaves or
        the server shuts down.
        """
        mine: asyncio.Queue = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        # Listen before sending the current cards, so no change slips between.
        self._watchers.add(mine)
        try:
            opened = await self._gate_now()  # what the gate was when this stream opened: only a change after it is news
            known = _gate_key(opened) if opened is not None else None
            for card in list(self.cards.values()) if first is None else first:
                yield "card", dump(card)
            # Everything before this is Today as it stands; everything after is news.
            yield "ready", {}
            quiet = looked = 0.0
            while not self.closing:
                try:
                    event = await asyncio.wait_for(mine.get(), POLL_SECONDS)
                except TimeoutError:
                    quiet += POLL_SECONDS
                    looked += POLL_SECONDS
                    if looked >= GATE_LOOK_SECONDS:
                        looked = 0.0
                        found = await self._gate_now()
                        if found is not None and _gate_key(found) != known:
                            known = _gate_key(found)
                            quiet = 0.0
                            yield "gate", found
                            continue
                    if quiet >= KEEP_ALIVE_SECONDS:
                        quiet = 0.0
                        yield None
                    continue
                quiet = 0.0
                if event[0] == "gate":
                    if _gate_key(event[1]) == known:
                        continue  # the look got there first: this stream was told already
                    known = _gate_key(event[1])  # and now the look doesn't tell it again
                yield event
        finally:
            self._watchers.discard(mine)

    async def _gate_now(self) -> dict | None:
        """The gate as ``GET /gate`` shows it now, or None when there is nothing to look at."""
        if self.gate_look is None:
            return None
        try:
            return await asyncio.to_thread(self.gate_look)
        except Exception:  # noqa: BLE001 - a stream that can't look still carries everything else
            return None

    async def stop(self) -> None:
        self.closing = True
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()

    # --- `server` actions: the sample buttons ---

    def press(self, card_id: str, action_id: str) -> Card:
        """Do a `server` action and return the card as it is afterwards."""
        card = self.get(card_id)
        action = next((action for action in card.actions if action.id == action_id), None)
        if action is None:
            raise not_found("Action")
        if action.kind != "server":
            raise ApiError(422, "invalid_request", f"A `{action.kind}` action is not done by the server")
        if card.stream is not None and action_id in ("act_keep", "act_not_now") and self.stream is not None:
            return self.stream.press(card_id, action_id)
        changed = card.model_copy(deep=True)
        if action_id == "act_play_pause":
            # The bar stood somewhere when the button was pressed: say where, and when.
            moved = (clock.now() - changed.view.position_at).total_seconds() if changed.view.playing else 0
            changed.view.position_s = min(changed.view.length_s, changed.view.position_s + int(moved))
            changed.view.position_at = clock.now()
            changed.view.playing = not changed.view.playing
            changed.actions[0].label = "Pause" if changed.view.playing else "Play"
        elif action_id == "act_next":
            self._track += 1
            changed.view = sample_life.media_view(self._track, playing=True)
            changed.actions[0].label = "Pause"
        elif action_id == "act_something_else":
            self._place += 1
            changed.view = sample_life.place_view(self._place)
        elif action_id == "act_sounds_good":
            # A choice can lead to something that needs your yes: booking the table.
            changed.body = f"I can book a table for two at {changed.view.name}, tonight at 19:30."
            changed.actions = [Action(id="act_approve_table", label="Book it", kind="approve", target="prop_table")]
            changed.proposal_id = "prop_table"
        return self.put(changed)

    # --- what a decided proposal does to its card ---

    def proposal_changed(self, proposal: Proposal) -> None:
        # Every proposal's changes go out on the stream, with or without a card.
        self._tell(("proposal", dump(proposal)))
        card = next((card for card in self.cards.values() if card.proposal_id == proposal.id), None)
        if card is None:
            return
        if proposal.status in ("denied", "expired", "failed"):
            self.remove(card.id)
            return
        if proposal.status != "done":
            return
        if card.stream is not None and self.stream is not None:
            self.stream.proposal_done(card)  # taking what a card offered is Keep
        changed = card.model_copy(deep=True)
        changed.actions = []
        changed.body = proposal.result
        if proposal.id == "prop_latte":
            changed.title = "Your latte is ordered"
            changed.view = sample_life.order_view(0)
            self.put(changed)
            job = asyncio.create_task(self._order_moves_on(changed.id))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)
        else:
            changed.title = "Done: " + proposal.title[0].lower() + proposal.title[1:]
            self.put(changed)

    async def _order_moves_on(self, card_id: str) -> None:
        for step in range(1, len(sample_life.ORDER_STEPS)):
            await asyncio.sleep(self._delay * 6)
            card = self.cards.get(card_id)
            if card is None:
                return
            changed = card.model_copy(deep=True)
            changed.view = sample_life.order_view(step)
            if step == len(sample_life.ORDER_STEPS) - 1:
                changed.title = "Your latte is ready"
            self.put(changed)
