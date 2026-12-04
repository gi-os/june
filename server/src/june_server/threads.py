"""Side threads, the queue and steer notes (contract 0.11, "Chat › Threads, queue and steer").

**Threads.** Main is the one long conversation (``State.messages``, kept in ``chat.jsonl``). A side thread is a short
one about one message or one Today card. It keeps its own messages (``threads/<id>.jsonl``) and a copy of what it
started from (its *seed*: the message and the few before it, or the card), taken when it starts, so the thread keeps
it when the card or message goes. A turn in a side thread has its seed and its own messages in view, never the rest
of main, and main never has a side thread's messages in view.

**Taint is per thread.** It already lives with the conversation (taint.py): a reply June wrote after outside text is
marked, and a later turn whose history holds it starts tainted. Each thread's history is its own, so a page read in a
side thread marks the reply there, and only turns in that thread start tainted. What came from outside never reaches
main's prompt, and main's taint never moves to the thread except through the seed, which is in the thread's prompt
and so counts (a card always does: its words come from mail, the calendar and the like).

**The queue.** June answers one message at a time in each thread, in the order they came. A message sent while she's
working waits (``queue.json``, so it survives a restart), and isn't in the history until its turn. Every turn runs
in the background, apart from the request that sent it: a stream only follows it (``Reply``), so closing a stream
never stops a reply, and ``GET /chat/messages/{id}/reply`` can pick it up again.

**Steer notes.** A word from the owner to the reply in progress. June reads the waiting ones before her next tool
round (``State.think`` asks ``notes`` for them), as the owner's own words, and each stays in the thread as their
message with ``steer: true``. Notes still waiting when the reply ends become their next message, first in the queue.
A note answers no card and approves nothing: approvals stay proposals. Desk tasks keep their notes in ``tasks.py``.

For the later sub-chats work (docs/sub-chats.md): a thread id here (``main`` or ``thr_…``) is what a sub-chat's
``parent.thread`` names, and ``Chat.run`` is how something other than a message of yours (an OK, a wake) takes its
turn in a thread, one at a time with the messages.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import re
import secrets
import tempfile
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from . import clock
from .brain import SCHEDULED, SOURCE_CATEGORY, ModelError
from .errors import ApiError, not_found
from .models import Card, ImageRef, Message, Proposal, Queue, QueueItem, Steer, Thread, ThreadFrom, ThreadLink, dump, iso
from .privacy import Route
from .saving import append_line
from .redact_text import redact_all
from .memory.personal import stays_personal

if TYPE_CHECKING:
    from .state import State

log = logging.getLogger("june.threads")

MAIN = "main"
THREAD_PREFIX = "thr_"
STEER_PREFIX = "stn_"
MOST_WAITING = 10  # messages waiting in one thread
MOST_STEERS = 5  # notes waiting for one reply
SEED_BEFORE = 4  # messages before the one a thread starts from that it keeps in view
SEED_MOST = SEED_BEFORE + 1
SEED_AFTER = 6  # messages after it looked at (never kept) to tell whether Claude answered it
MOST_KEPT = 2000  # messages of one side thread read back after a restart
MOST_REPLIES = 200  # finished replies kept for GET /chat/messages/{id}/reply
MOST_TURNS = 500  # chat turns remembered for what carries on after an OK
TITLE_WORDS = 60  # characters of what a thread started from in its title
POLL_SECONDS = 1.0  # how often a quiet stream checks whether the server is stopping
KEEP_ALIVE_SECONDS = 15.0
LOST = "June stopped before she answered this. Send it again."
LATE_PREFIX = "msg_checkin_late_"  # June's answer to a message the model box missed (brain_watch.py)
STANDALONE = ("msg_checkin_", "msg_say_", SCHEDULED)  # what June says by herself, answering nothing (as in state.py)

Event = tuple[str, dict]


def late_answer_id(message_id: str) -> str:
    """The id of June's late answer to a message of yours: named after it, so its reply finds it, a restart too."""
    return LATE_PREFIX + message_id.removeprefix("msg_")


def _write_atomically(path: Path, text: str) -> None:
    """The whole file in one step, readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(scratch, 0o600)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


# --- one reply, as the streams that follow it see it --------------------------


class Reply:
    """June's reply to one message of yours, as it happens: every event, and the text written so far."""

    def __init__(self, message_id: str, thread: str) -> None:
        self.message_id = message_id
        self.thread = thread
        self.events: list[Event] = []
        self.text = ""
        self.ended = False
        self.asking: dict | None = None  # a consent question waiting for its answer
        self._tick = asyncio.Event()

    def emit(self, name: str, data: dict) -> None:
        if self.ended:
            return
        self.events.append((name, data))
        if name == "delta":
            self.text += str(data.get("text", ""))
        if name in ("done", "error"):
            self.ended = True
        self._wake()

    def end(self) -> None:
        """No more events (a message taken back before its turn)."""
        self.ended = True
        self._wake()

    def _wake(self) -> None:
        tick, self._tick = self._tick, asyncio.Event()
        tick.set()

    async def follow(self, start: int, closing: Callable[[], bool]) -> AsyncIterator[Event | None]:
        """The events from ``start`` on, as they come, until the reply ends or the server stops. None now and then
        is a keep-alive."""
        sent, quiet = start, 0.0
        while True:
            while sent < len(self.events):
                yield self.events[sent]
                sent, quiet = sent + 1, 0.0
            if self.ended or closing():
                return
            tick = self._tick
            try:
                await asyncio.wait_for(tick.wait(), POLL_SECONDS)
            except TimeoutError:
                quiet += POLL_SECONDS
                if quiet >= KEEP_ALIVE_SECONDS:
                    quiet = 0.0
                    yield None


# --- what waits ----------------------------------------------------------------


@dataclass
class Waiting:
    """A message of yours waiting for its turn. It becomes a message in the history when its turn comes."""

    id: str
    thread: str
    text: str
    created_at: dt.datetime
    images: list[ImageRef] | None = None
    agent: str | None = None
    steer: bool = False  # notes still waiting when a reply ended (status ``sent``)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "thread": self.thread,
            "text": self.text,
            "created_at": iso(self.created_at),
            "images": [dump(ref) for ref in self.images] if self.images else None,
            "agent": self.agent,
            "steer": self.steer,
        }

    @classmethod
    def from_json(cls, raw: dict) -> Waiting:
        return cls(
            id=str(raw["id"]),
            thread=str(raw.get("thread") or MAIN),
            text=str(raw.get("text") or ""),
            created_at=dt.datetime.fromisoformat(str(raw["created_at"])),
            images=[ImageRef.model_validate(ref) for ref in raw.get("images") or []] or None,
            agent=raw.get("agent") or None,
            steer=bool(raw.get("steer")),
        )


@dataclass
class Other:
    """A turn in a thread that answers no message of yours: June going on after an OK."""

    work: Callable[[Callable[[], list[str]]], Awaitable[None]]
    done: asyncio.Future


@dataclass
class Lane:
    """One thread's turns: the one running, and what waits, in order."""

    thread: str
    jobs: list[Waiting | Other] = field(default_factory=list)
    current: Waiting | Other | None = None
    steers: list[Steer] = field(default_factory=list)  # notes for the turn running now
    worker: asyncio.Task | None = None

    @property
    def waiting(self) -> list[Waiting]:
        return [job for job in self.jobs if isinstance(job, Waiting)]

    @property
    def working(self) -> bool:
        return self.current is not None


@dataclass
class ThreadRecord:
    """A side thread: what the app sees, and what it started from (its seed)."""

    thread: Thread
    seed: list[Message]  # the message and the few before it; or one message that stands for the card
    card: bool = False
    kinds: list[str] = field(default_factory=list)  # a card's source kinds (for what stays home)
    seed_outside: str | None = None  # the seed held outside text when the thread started
    cloud_ids: list[str] | None = None  # the seed messages Claude took part in (seen with what came after them)
    masked: bool = False  # a card's seed was masked part by part when it was made; one kept from before is masked as it is handed on

    def to_json(self) -> dict:
        return {
            "thread": dump(self.thread),
            "seed": [dump(message) for message in self.seed],
            "card": self.card,
            "kinds": self.kinds,
            "seed_outside": self.seed_outside,
            "cloud_ids": self.cloud_ids,
            "masked": self.masked,
        }

    @classmethod
    def from_json(cls, raw: dict) -> ThreadRecord:
        return cls(
            thread=Thread.model_validate(raw["thread"]),
            seed=[Message.model_validate(message) for message in raw.get("seed") or []],
            card=bool(raw.get("card")),
            kinds=[str(kind) for kind in raw.get("kinds") or []],
            seed_outside=raw.get("seed_outside") or None,
            cloud_ids=[str(i) for i in raw["cloud_ids"]] if isinstance(raw.get("cloud_ids"), list) else None,
            masked=bool(raw.get("masked")),
        )


# --- the chat: threads, queues, replies -------------------------------------------


class Chat:
    """Main and the side threads: who's talking where, what waits, and the replies being written."""

    def __init__(self, state: State, folder: Path | None) -> None:
        self.state = state
        self.folder = folder  # the data folder on a real server; None keeps everything in memory
        self.threads: dict[str, ThreadRecord] = {}
        self.messages: dict[str, list[Message]] = {}  # each side thread's own messages, oldest first
        self.lanes: dict[str, Lane] = {}
        self.replies: OrderedDict[str, Reply] = OrderedDict()
        self.answered: OrderedDict[str, str] = OrderedDict()  # your message id -> June's reply's id
        self._turns: OrderedDict[str, str] = OrderedDict()  # a chat turn's task id -> its thread
        self.closing = False
        self._load()

    # --- kept on disk ---

    @property
    def _threads_file(self) -> Path | None:
        return self.folder / "threads.json" if self.folder else None

    @property
    def _queue_file(self) -> Path | None:
        return self.folder / "queue.json" if self.folder else None

    def _thread_log(self, thread_id: str) -> Path | None:
        return self.folder / "threads" / f"{thread_id}.jsonl" if self.folder else None

    def _load(self) -> None:
        path = self._threads_file
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as problem:
                log.warning("threads.json can't be read (%s); side threads start empty", type(problem).__name__)
                raw = []
            for item in raw if isinstance(raw, list) else []:
                try:
                    record = ThreadRecord.from_json(item)
                except (KeyError, TypeError, ValidationError):
                    continue
                self.threads[record.thread.id] = record
                self.messages[record.thread.id] = self._read_log(record.thread.id)
        path = self._queue_file
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as problem:
                log.warning("queue.json can't be read (%s); nothing is waiting", type(problem).__name__)
                raw = {}
            for thread_id, items in (raw if isinstance(raw, dict) else {}).items():
                if thread_id != MAIN and thread_id not in self.threads:
                    continue
                lane = self.lane(thread_id)
                for item in items if isinstance(items, list) else []:
                    try:
                        waiting = Waiting.from_json(item)
                    except (KeyError, TypeError, ValueError, ValidationError):
                        continue
                    lane.jobs.append(waiting)
                    self.replies[waiting.id] = Reply(waiting.id, thread_id)

    def _read_log(self, thread_id: str) -> list[Message]:
        path = self._thread_log(thread_id)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[-MOST_KEPT:] if path else []
        except OSError:
            return []
        messages = []
        for line in lines:
            try:
                messages.append(Message.model_validate_json(line))
            except ValueError:
                continue
        return messages

    def _save_threads(self) -> None:
        if self._threads_file is None:
            return
        try:
            _write_atomically(self._threads_file, json.dumps([record.to_json() for record in self.threads.values()]))
        except OSError as problem:
            log.warning("Couldn't keep the side threads: %s", type(problem).__name__)

    def _save_queue(self) -> None:
        if self._queue_file is None:
            return
        body = {thread_id: [job.to_json() for job in lane.waiting] for thread_id, lane in self.lanes.items() if lane.waiting}
        try:
            _write_atomically(self._queue_file, json.dumps(body))
        except OSError as problem:
            log.warning("Couldn't keep what waits in chat: %s", type(problem).__name__)

    # --- starting and stopping ---

    def start(self) -> None:
        """Pick up what was waiting when the server stopped. Needs a running event loop."""
        for lane in self.lanes.values():
            if lane.jobs:
                self._kick(lane)

    async def stop(self) -> None:
        self.closing = True
        workers = [lane.worker for lane in self.lanes.values() if lane.worker is not None]
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        for reply in self.replies.values():
            reply.end()

    # --- threads ---

    def known(self, thread_id: str | None) -> str:
        """The thread a request names: main when it names none. An unknown one is a 404."""
        if not thread_id or thread_id == MAIN:
            return MAIN
        if thread_id not in self.threads:
            raise not_found("Thread")
        return thread_id

    def history(self, thread_id: str) -> list[Message]:
        return self.state.messages if thread_id == MAIN else self.messages.get(thread_id, [])

    def seed_outside(self, thread_id: str) -> str | None:
        """Why what the thread started from counts as outside text, or None."""
        record = self.threads.get(thread_id)
        if record is None:
            return None
        if record.card:
            return "earlier"  # a card's words come from mail, the calendar, a task: never only the owner's
        return record.seed_outside or self.state.outside.carried(record.seed)

    def seed_for(self, thread_id: str, withheld) -> list[Message]:
        """What the thread started from that a model may see. All of it at home. For a cloud model: of the messages,
        as in main, only what that cloud model took part in, and never a card's words. A card can hold what the
        model at home read (a check-in) or a detail no word check finds (an event's address), and it doesn't say
        where each word came from, so the cloud model is told it stays home."""
        record = self.threads.get(thread_id)
        if record is None:
            return []
        if not withheld:
            if record.card and not record.masked:  # a card's seed kept from before: only its text is left, so it is masked as one text
                return [message.model_copy(update={"text": redact_all(message.text)}) for message in record.seed]
            return list(record.seed)
        if record.card:
            card = record.seed[0] if record.seed else None
            return [
                Message(
                    id=f"{card.id if card else 'card'}_kept", role="june", where="cloud", created_at=record.thread.created_at,
                    text="(They're asking about a card on their Today screen. It stays at home, so you can't see it. Ask them what you need from it.)",
                    memory=[], tools=[], skills=[], model="",
                )
            ]
        if record.cloud_ids is not None:
            return [message for message in record.seed if message.id in record.cloud_ids]
        return self.state._with_claude(list(record.seed))

    def _private(self, record: ThreadRecord, withheld: set[str] | None = None) -> bool:
        """Whether what the thread started from holds what never leaves home."""
        privacy = self.state.privacy
        never = set(withheld if withheld is not None else privacy.settings.never_send)
        if any(SOURCE_CATEGORY.get(kind) in never for kind in record.kinds):
            return True
        words = "\n".join(message.text for message in record.seed)
        return bool(privacy.touches(words) or privacy.touches_spaces(words))

    def _view(self, record: ThreadRecord) -> Thread:
        messages = self.messages.get(record.thread.id, [])
        return record.thread.model_copy(update={"count": len(messages)})

    def all(self, archived: bool = False) -> list[Thread]:
        """The side threads, the most recently active first. Archived ones only when asked."""
        shown = [self._view(record) for record in self.threads.values() if archived or not record.thread.archived]
        return sorted(shown, key=lambda thread: thread.updated_at, reverse=True)

    def _record(self, thread_id: str) -> ThreadRecord:
        """A side thread by its id. Main isn't one: it can't be renamed or archived."""
        record = self.threads.get(thread_id)
        if record is None:
            raise not_found("Thread")
        return record

    def get(self, thread_id: str) -> Thread:
        return self._view(self._record(thread_id))

    def start_thread(self, kind: str, from_id: str) -> Thread:
        """A side thread about one message (in any thread) or one card. One per message or card: asking again
        gives the one already there."""
        for record in self.threads.values():
            if record.thread.from_.kind == kind and record.thread.from_.id == from_id:
                return self._view(record)
        if kind == "card":
            card = self._card(from_id)
            title = card.title
            seed = [self._card_message(card)]
            record_kinds = sorted({source.kind for source in card.sources})
            is_card = True
        else:
            where, index = self._find(from_id)
            history = self.history(where)
            start = max(0, index - SEED_BEFORE)
            seed = list(history[start : index + 1])
            # Whether Claude took part shows only in what came after (its reply to the last of them), so it's
            # decided here, where that is at hand. Nothing after the seed is kept.
            seen = {message.id for message in self.state._with_claude(list(history[start : index + 1 + SEED_AFTER]))}
            cloud_ids = [message.id for message in seed if message.id in seen]
            title = history[index].text or "a picture"
            record_kinds = []
            is_card = False
        now = clock.now()
        thread = Thread(
            id=f"{THREAD_PREFIX}{secrets.token_hex(8)}",
            title=_title(title),
            from_=ThreadFrom(kind=kind, id=from_id, title=_short(title, 120)),
            created_at=now,
            updated_at=now,
            count=0,
        )
        record = ThreadRecord(thread=thread, seed=seed, card=is_card, kinds=record_kinds, masked=is_card)
        if not is_card:
            record.seed_outside = self.state.outside.carried(seed)
            record.cloud_ids = cloud_ids
        self.threads[thread.id] = record
        self.messages[thread.id] = []
        self._save_threads()
        if is_card:
            self._link_card(from_id, thread.id)
        return self._view(record)

    def patch(self, thread_id: str, title: str | None, archived: bool | None) -> Thread:
        record = self._record(thread_id)
        update: dict = {}
        if title is not None:
            update["title"] = title.strip()
        if archived is not None:
            update["archived"] = True if archived else None
        if update:
            record.thread = record.thread.model_copy(update=update)
            self._save_threads()
        return self._view(record)

    def _bring_back(self, thread_id: str) -> None:
        """Sending to an archived thread brings it back."""
        record = self.threads.get(thread_id)
        if record is not None and record.thread.archived:
            record.thread = record.thread.model_copy(update={"archived": None})
            self._save_threads()

    def _card(self, card_id: str) -> Card:
        state = self.state
        card = state.today.cards.get(card_id)
        if card is None:
            # Every card Today has: on a real server all of them, on the sample server the connectors it suggests too.
            more = state.life.all_cards() if state.real else state.connectors.cards()
            card = next((card for card in more if card.id == card_id), None)
        if card is None:
            raise not_found("Card")
        return card

    @staticmethod
    def _card_message(card: Card) -> Message:
        """The card, as June has it in view: what she showed on Today, said by her. It goes to the model with the owner's
        next message, so it is masked with the rules every text handed on uses (``redact_all``), part by part: the title by
        itself, the body as one text (a rule can need two of its lines), each source's title by itself."""
        lines = [f"(The Today card they're asking about. {card.tag}: {redact_all(card.title)})"]
        if card.body:
            lines.append(redact_all(card.body))
        if card.sources:
            lines.append("From: " + "; ".join(redact_all(source.title) for source in card.sources[:8]))
        return Message(
            id=f"card_{card.id}", role="june", text="\n".join(lines), created_at=card.created_at,
            memory=[], tools=[], skills=[], model="",
        )

    def _link_card(self, card_id: str, thread_id: str) -> None:
        """Tell the app the card now has a thread (a live card is sent again on Today's stream)."""
        today = self.state.today
        card = today.cards.get(card_id)
        if card is not None:
            today.put(card.model_copy(update={"thread_id": thread_id}))

    def with_threads(self, cards: list[Card]) -> list[Card]:
        """Today's cards, each with the thread opened from it, if any."""
        opened = {record.thread.from_.id: record.thread.id for record in self.threads.values() if record.card}
        return [card.model_copy(update={"thread_id": opened[card.id]}) if card.id in opened else card for card in cards]

    def _find(self, message_id: str) -> tuple[str, int]:
        """Where a message is: its thread and its place there. 404 when it's in none."""
        for index, message in enumerate(self.state.messages):
            if message.id == message_id:
                return MAIN, index
        for thread_id, messages in self.messages.items():
            for index, message in enumerate(messages):
                if message.id == message_id:
                    return thread_id, index
        raise not_found("Message")

    def message_ids(self) -> set[str]:
        return {message.id for messages in self.messages.values() for message in messages}

    # --- messages ---

    def keep(self, thread_id: str, message: Message) -> Message:
        """A message in a side thread, kept like main's."""
        if message.thread != thread_id:
            message = message.model_copy(update={"thread": thread_id})
        path = self._thread_log(thread_id)
        if path is not None:
            append_line(path, message.model_dump_json(by_alias=True, exclude_none=True) + "\n")  # first: ``NotSaved`` keeps nothing
        self.messages.setdefault(thread_id, []).append(message)
        record = self.threads.get(thread_id)
        if record is not None:
            record.thread = record.thread.model_copy(update={"updated_at": message.created_at})
            self._save_threads()
        return message

    def page(self, thread_id: str, before: str | None, limit: int) -> list[Message]:
        """Up to ``limit`` messages of a thread older than ``before``, newest last, with their links to threads."""
        messages = self.history(thread_id)
        end = len(messages)
        if before is not None:
            for index, message in enumerate(messages):
                if message.id == before:
                    end = index
                    break
            else:
                raise not_found("Message")
        return self.linked(messages[max(0, end - limit) : end])

    def linked(self, messages: list[Message]) -> list[Message]:
        """Each message that threads started from, with ``threads``, and each card in a message as it is now. A message keeps
        its cards as they were when June wrote it, so what is sent is looked up again: ``GET /proposals/{id}`` says the same."""
        under: dict[str, list[ThreadLink]] = {}
        for record in self.threads.values():
            if record.thread.from_.kind == "message":
                view = self._view(record)
                under.setdefault(view.from_.id, []).append(ThreadLink(id=view.id, title=view.title, count=view.count))
        found = []
        for message in messages:
            update: dict = {}
            if message.id in under:
                update["threads"] = under[message.id]
            if message.proposals:
                update["proposals"] = [self._card_now(card) for card in message.proposals]
            found.append(message.model_copy(update=update) if update else message)
        return found

    def _card_now(self, card: Proposal) -> Proposal:
        """The card as the proposals have it now: its status, result and who approved it. One that isn't kept (it was never
        added, or was put away) stays as it was written."""
        try:
            return self.state.proposals.get(card.id)
        except ApiError:
            return card

    # --- the queue ---

    def lane(self, thread_id: str) -> Lane:
        lane = self.lanes.get(thread_id)
        if lane is None:
            lane = self.lanes[thread_id] = Lane(thread_id)
        return lane

    def send(self, text: str, images: list[ImageRef] | None, agent: str | None, thread_id: str | None) -> tuple[Reply, bool]:
        """A message of yours: answered now if June isn't working in that thread, else it waits its turn. Returns
        the reply to follow, and whether the message waits."""
        state = self.state
        thread_id = self.known(thread_id)
        # Asked now, so a message the privacy settings refuse (Claude while the cloud is off) is never kept.
        state.privacy.route(agent or state.default_agent(), text, len(images or []))
        lane = self.lane(thread_id)
        waits = lane.working or bool(lane.jobs)
        if waits and len(lane.waiting) >= MOST_WAITING:
            raise ApiError(409, "conflict", f"{MOST_WAITING} messages are already waiting here. Wait for June to catch up.")
        item = Waiting(id=state._next_message_id(), thread=thread_id, text=text, created_at=clock.now(), images=images, agent=agent)
        reply = self._reply(item)
        if waits:
            lane.jobs.append(item)
            self._save_queue()
            reply.emit("queued", {"id": item.id, "position": self.position(lane, item.id)})
        else:
            lane.current = item  # started at once: in the history now, as before there was a queue
            try:
                self._take_in(item)
            except ApiError:  # the disk can't take the message (``NotSaved``, a 503): nothing was started, kept or brought back
                lane.current = None
                self.replies.pop(item.id, None)
                raise
        self._bring_back(thread_id)
        self._kick(lane)
        return reply, waits

    def _reply(self, item: Waiting) -> Reply:
        reply = self.replies[item.id] = Reply(item.id, item.thread)
        while len(self.replies) > MOST_REPLIES:
            oldest = next(iter(self.replies))
            if not self.replies[oldest].ended:
                break
            del self.replies[oldest]
        return reply

    @staticmethod
    def position(lane: Lane, message_id: str) -> int:
        for index, job in enumerate(lane.waiting, start=1):
            if job.id == message_id:
                return index
        return 0

    def queue(self, thread_id: str | None) -> Queue:
        thread_id = self.known(thread_id)
        lane = self.lane(thread_id)
        current = lane.current
        return Queue(
            thread=thread_id,
            working=lane.working,
            reply_to=current.id if isinstance(current, Waiting) else None,
            items=[
                QueueItem(id=job.id, text=job.text, images=job.images, created_at=job.created_at, position=index)
                for index, job in enumerate(lane.waiting, start=1)
            ],
        )

    def take_back(self, message_id: str) -> None:
        """A waiting message, taken back before its turn: never sent to a model, and not kept."""
        for lane in self.lanes.values():
            for job in lane.jobs:
                if isinstance(job, Waiting) and job.id == message_id:
                    lane.jobs.remove(job)
                    self._save_queue()
                    reply = self.replies.pop(message_id, None)
                    if reply is not None:
                        reply.end()
                    return
            if isinstance(lane.current, Waiting) and lane.current.id == message_id:
                raise ApiError(409, "conflict", "June has already started on this message")
        thread_id, index = self._find(message_id)
        if self.history(thread_id)[index].role != "you":
            raise not_found("Message")
        raise ApiError(409, "conflict", "June has already answered this message")

    def follow(self, message_id: str) -> tuple[Reply | None, list[Event]]:
        """For GET /chat/messages/{id}/reply: the reply to follow and the events that open the stream, or no reply
        and the one event that ends it."""
        reply = self.replies.get(message_id)
        ending = reply.events[-1] if reply is not None and reply.events and reply.events[-1][0] in ("done", "error") else None
        if ending is not None and ending[0] == "error" and (late := self._late_answer(reply.thread, message_id)) is not None:
            return None, [("done", dump(self.linked([late])[0]))]  # the model box was gone, and it's answered now
        if reply is not None and (ending or not reply.ended):
            lane = self.lane(reply.thread)
            if any(job.id == message_id for job in lane.waiting):
                return reply, [("queued", {"id": message_id, "position": self.position(lane, message_id)})]
            if ending:
                return None, [ending]
            opening: list[Event] = [("consent", reply.asking)] if reply.asking else []
            return reply, opening + ([("delta", {"text": reply.text})] if reply.text else [])
        thread_id, index = self._find(message_id)
        history = self.history(thread_id)
        if history[index].role != "you":
            raise not_found("Message")
        answer_ids = {self.answered.get(message_id), late_answer_id(message_id)} - {None}
        later = history[index + 1 :]
        answer = next((m for m in later if m.id in answer_ids), None)
        if answer is None:
            # After a restart: the next reply of June's in that thread, before your next message.
            for message in later:
                if message.role == "you" and not message.steer:
                    break
                if message.role == "june" and not message.id.startswith(STANDALONE):
                    answer = message
                    break
        if answer is None:
            return None, [("error", {"code": "unavailable", "message": LOST})]
        return None, [("done", dump(self.linked([answer])[0]))]

    def _late_answer(self, thread_id: str, message_id: str) -> Message | None:
        late = late_answer_id(message_id)
        return next((m for m in reversed(self.history(thread_id)) if m.id == late), None)

    def run(self, thread_id: str, work: Callable[[Callable[[], list[str]]], Awaitable[None]]) -> asyncio.Future:
        """A turn in a thread that answers no message of yours (June going on after an OK). It waits for the turns
        ahead of it, and the ones after wait for it. ``work`` gets the reader for steer notes."""
        lane = self.lane(thread_id if thread_id in self.threads else MAIN)
        done = asyncio.get_running_loop().create_future()
        if self.closing:
            done.set_result(None)
            return done
        lane.jobs.append(Other(work, done))
        self._kick(lane)
        return done

    def turn_started(self, task: str, thread_id: str) -> None:
        """A chat turn began in a thread: what carries on after an OK in it goes back there."""
        self._turns[task] = thread_id
        self._turns.move_to_end(task)
        while len(self._turns) > MOST_TURNS:
            self._turns.popitem(last=False)

    def thread_of(self, task: str) -> str:
        return self._turns.get(task, MAIN)

    def _kick(self, lane: Lane) -> None:
        if lane.worker is not None or self.closing:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # not serving yet: start() picks it up
        lane.worker = loop.create_task(self._work(lane))

    async def _work(self, lane: Lane) -> None:
        try:
            while True:
                if lane.current is None:
                    if not lane.jobs:
                        break
                    lane.current = lane.jobs.pop(0)
                    if isinstance(lane.current, Waiting):
                        self._save_queue()
                        try:
                            self._take_in(lane.current)
                        except ApiError as problem:  # the disk can't take it now: its reply says so, and the ones behind it go on
                            self._not_taken(lane, lane.current, problem)
                            continue
                job = lane.current
                try:
                    if isinstance(job, Waiting):
                        await self._answer_one(lane, job)
                    else:
                        await self._other(lane, job)
                finally:
                    lane.current = None
        finally:
            lane.worker = None

    def _not_taken(self, lane: Lane, item: Waiting, problem: ApiError) -> None:
        """A message whose turn came and could not be kept in the history (a full disk): it is not answered, its reply ends with
        the reason in words, and the lane goes on with what waits behind it."""
        log.warning("A message waiting in chat could not be kept: %s", problem.message)
        lane.current = None
        reply = self.replies.get(item.id)
        if reply is not None:
            reply.emit("error", {"code": problem.code, "message": problem.message})

    def _take_in(self, item: Waiting) -> None:
        """A message's turn came: from here it's in the history, at this point in it (and with this time, so the
        history stays in time order)."""
        self.state.add_your_message(item.text, item.images, thread=item.thread, message_id=item.id)

    async def _other(self, lane: Lane, job: Other) -> None:
        try:
            await job.work(self._notes(lane, None, None))
        except asyncio.CancelledError:
            raise
        except Exception as problem:  # one turn going wrong never stops the thread
            log.warning("A turn in chat went wrong: %s", type(problem).__name__)
        finally:
            self._leftover(lane, None, None)
            if not job.done.done():
                job.done.set_result(None)

    async def _answer_one(self, lane: Lane, item: Waiting) -> None:
        reply = self.replies.get(item.id) or self._reply(item)
        try:
            ending = await self._answer(item, reply, self._notes(lane, reply, item.agent))
        except asyncio.CancelledError:
            # The server is stopping: notes she hasn't read yet wait in the queue for after the restart.
            self._leftover(lane, reply, item.agent)
            reply.end()
            raise
        except ApiError as problem:
            ending = ("error", {"code": problem.code, "message": problem.message})
        except Exception:  # one reply going wrong never stops the thread
            log.exception("A chat reply went wrong")
            ending = ("error", {"code": "unavailable", "message": "Something went wrong while June answered."})
        self._leftover(lane, reply, item.agent)
        if ending[0] == "done":
            self.answered[item.id] = ending[1]["id"]
            while len(self.answered) > MOST_REPLIES:
                self.answered.popitem(last=False)
        reply.emit(*ending)

    # --- steer notes ---

    def steer(self, text: str, thread_id: str | None) -> Steer:
        """A note to the reply June is writing in that thread."""
        thread_id = self.known(thread_id)
        lane = self.lane(thread_id)
        if not lane.working:
            raise ApiError(409, "conflict", "June isn't answering in this thread right now. Send a message instead.")
        if len(lane.steers) >= MOST_STEERS:
            raise ApiError(409, "conflict", f"{MOST_STEERS} notes are already waiting for June.")
        note = Steer(id=f"{STEER_PREFIX}{secrets.token_hex(8)}", text=text.strip(), status="waiting", at=clock.now())
        lane.steers.append(note)
        self._tell(lane, note)
        return note

    def _tell(self, lane: Lane, note: Steer) -> None:
        current = lane.current
        if isinstance(current, Waiting) and (reply := self.replies.get(current.id)) is not None:
            reply.emit("steer", dump(note))

    def _notes(self, lane: Lane, reply: Reply | None, agent: str | None) -> Callable[..., list[str]]:
        """What June reads before each tool round: the notes waiting, in order. Each stays in the thread as your
        message, where she read it. ``withheld`` is what stays home from the model answering: when the server chose
        a cloud model (``auto``, or a turn that answers no message), a note about what stays home isn't read there.
        It waits, with the ones after it, and becomes your next message, which is routed like any other."""
        state = self.state

        def private(text: str) -> bool:
            return bool(state.privacy.touches(text) or state.privacy.touches_spaces(text))

        def read(withheld=frozenset()) -> list[str]:
            guarded = bool(withheld) and agent != "claude" and not state.on_claude
            texts = []
            while lane.steers and not (guarded and private(lane.steers[0].text)):
                note = lane.steers[0]
                message = state.add_your_message(note.text, None, thread=lane.thread, steer=True)  # the disk can't take it: it stays waiting
                lane.steers.pop(0)
                note.status, note.message_id = "read", message.id
                self._tell(lane, note)
                texts.append(note.text)
            return texts

        return read

    def _leftover(self, lane: Lane, reply: Reply | None, agent: str | None) -> None:
        """Notes June didn't read before the reply ended become your next message, first in the queue."""
        if not lane.steers:
            return
        notes, lane.steers = lane.steers, []
        item = Waiting(
            id=self.state._next_message_id(), thread=lane.thread, text="\n\n".join(note.text for note in notes),
            created_at=clock.now(), agent=agent, steer=True,
        )
        self._reply(item)
        lane.jobs.insert(0, item)
        self._save_queue()
        for note in notes:
            note.status, note.message_id = "sent", item.id
            if reply is not None:
                reply.emit("steer", dump(note))

    # --- one reply ---

    def _route(self, item: Waiting) -> Route:
        """Where this message is answered. In a side thread, what it started from is part of every turn: one about
        something that never leaves home stays home when the server chooses (``auto``)."""
        state = self.state
        agent = item.agent or state.default_agent()
        route = state.privacy.route(agent, item.text, len(item.images or []))
        record = self.threads.get(item.thread)
        if record is not None and agent == "auto" and route.where != "local" and not state.on_claude:
            if self._private(record):
                return Route("local")
            if record.card and not item.images:
                # A cloud model never sees a card's words (``seed_for``), so a question that leans on the card ("its
                # opening hours") is answered at home, where the card is in view. A photo needs the cloud to be seen:
                # that may go, with the card's words left out.
                return Route("local")
        return route

    async def _consent(self, route: Route, reply: Reply) -> bool:
        """Ask, then wait for the answer: no answer in time means no."""
        privacy = self.state.privacy
        consent_id, answer = privacy.ask(route.shares)
        reply.asking = {"id": consent_id, "agent": "claude", "reason": route.reason, "shares": route.shares}
        reply.emit("consent", reply.asking)
        waited = 0
        try:
            while waited < privacy.consent_seconds and not self.closing:
                try:
                    return bool(await asyncio.wait_for(asyncio.shield(answer), 1.0))
                except TimeoutError:
                    waited += 1
        finally:
            privacy.forget(consent_id)
            reply.asking = None
        return False

    async def _answer(self, item: Waiting, reply: Reply, notes: Callable[[], list[str]]) -> Event:
        """June's reply to one message: its events go to ``reply`` as they happen. Returns the event that ends it
        (``done`` once the reply is kept, or ``error``)."""
        state = self.state
        route = self._route(item)
        where = route.where
        if where == "ask":
            where = "cloud" if await self._consent(route, reply) else "local"
        brain = state.cloud_brain() if where == "cloud" else state.local_brain
        if brain is not None:
            watch = state.brain_watch  # the model box: gone for a while, slow to start, or fine
            asked = next((m for m in reversed(self.history(item.thread)) if m.id == item.id), None)
            if (gone := await watch.before_turn(asked, brain)) is not None:
                return "error", {"code": "unavailable", "message": gone}
            # The model, with its tools. Memory, tools and skills are sent as they happen; the reply is checked for
            # bot habits before any of it is sent. Pictures go only to a cloud model, and only the ones picked for
            # this message.
            answer = None
            try:
                # Only `auto` lets the server choose: a stuck turn at home may then go to Claude (hustle.py). Not in a
                # side thread that keeps its turns home (``_route``): what it started from never leaves home, or it
                # leans on a card a cloud model never sees.
                record = self.threads.get(item.thread)
                kept_home = record is not None and (self._private(record) or (record.card and not item.images))
                hand_off = item.agent == "auto" and not kept_home
                thinking = state.think(item.text, brain, item.images, hand_off=hand_off, thread=item.thread, notes=notes)
                async for kind, value in watch.watching(thinking, brain, asked):
                    if kind == "done":
                        answer = value
                    elif kind == "delta":
                        reply.emit("delta", {"text": value})
                    else:
                        reply.emit(kind, dump(value))
            except ModelError as problem:
                log.warning("Chat: %s", problem)
                return "error", {"code": "unavailable", "message": await watch.failed_turn(asked, brain, problem)}
            kept = state.keep(answer, item.thread)
            return "done", dump(self.linked([kept])[0])  # the checked reply; the app swaps it in
        if state.real:
            # A real server never answers with sample replies.
            if where == "local":
                missing = "June has no model at home on this server." if state.on_claude else "June has no model set up yet."
            else:
                missing = state.claude_problem or (
                    "June has no Claude key yet." if state.on_claude else "The cloud agent isn't set up yet."
                )
            return "error", {"code": "unavailable", "message": missing}
        return await self._sample(item, where, reply, notes)

    async def _sample(self, item: Waiting, where: str, reply: Reply, notes: Callable[[], list[str]]) -> Event:
        """A canned reply, streamed the way a model would (servers without a model, in sample mode)."""
        state = self.state
        pause = state.settings.sample_delay
        answer = state.draft_reply(where, item.text)
        # Nothing that sounds like a bot goes out unchecked. A canned reply has nothing to rewrite it, so a hit is
        # only counted and logged.
        answer.text = await state.voice.say(answer.text)
        for tool in answer.tools:
            notes()  # a tool round: notes waiting are read here, as with a model
            reply.emit("tool", dump(tool))
            await asyncio.sleep(pause)
        for ref in answer.memory:
            reply.emit("memory", dump(ref))
            await asyncio.sleep(pause)
        for piece in re.findall(r"\S+\s*", answer.text):  # a few words at a time, the way a model streams
            reply.emit("delta", {"text": piece})
            await asyncio.sleep(pause / 5)
        for skill in answer.skills:
            reply.emit("skill", dump(skill))
        for proposal in answer.proposals or []:
            reply.emit("proposal", dump(proposal))
        kept = state.keep(answer, item.thread)
        return "done", dump(self.linked([kept])[0])



def _short(text: str, most: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


PLAIN_TITLE = "About: a message"


def _title(text: str) -> str:
    """A side thread's title, from the message it is about. A message of the kinds that stay personal (#457) gives a plain
    one, with none of its words."""
    if stays_personal(text):
        return PLAIN_TITLE
    return f"About: {_short(text, TITLE_WORDS)}"
