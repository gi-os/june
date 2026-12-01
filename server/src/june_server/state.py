"""Everything the skeleton remembers, kept in memory.

It starts from the sample data on every launch and forgets changes when the
server stops. The real stores (wiki, chat history, tasks) replace it piece by
piece in phase 1.
"""

from __future__ import annotations

import datetime as dt
import threading
from functools import partial

from . import clock, sample
from .config import Settings
from .errors import not_found
from .memory.wiki import WikiMemory
from .models import (
    Board,
    ImageRef,
    MemoryRef,
    Message,
    Night,
    Page,
    PagePatch,
    PageSummary,
    SkillChip,
    ToolLine,
)
from .tasks import TaskStore
from .uploads import Uploads


class State:
    def __init__(self, settings: Settings, uploads: Uploads) -> None:
        self.settings = settings
        self.uploads = uploads
        for ref in sample.IMAGES.values():
            uploads.add_sample(ref, partial(sample.paint, ref.id))
        self.messages: list[Message] = sample.chat_history(settings)
        self._wiki: WikiMemory | None = None
        self._wiki_lock = threading.Lock()
        self.boards: dict[str, Board] = {board.id: board for board in sample.boards()}
        self.nights: list[Night] = sample.nights()
        self.undone: set[str] = set()
        self.ratings: dict[tuple[str, str], str] = {}
        self.tasks = TaskStore(settings.sample_delay)
        self.tasks.seed(settings.gpu.main_model)
        self._message_count = len(self.messages)
        self._reply_count = 0

    # --- feedback ---

    def rate(self, target_type: str, target_id: str, rating: str | None) -> None:
        if target_type == "card":
            known = {card.id for card in sample.cards()}
        else:
            known = {message.id for message in self.messages}
        if target_id not in known:
            raise not_found("Card" if target_type == "card" else "Message")
        if rating is None:
            self.ratings.pop((target_type, target_id), None)
        else:
            self.ratings[(target_type, target_id)] = rating

    # --- chat ---

    def messages_before(self, before: str | None, limit: int) -> list[Message]:
        """Up to ``limit`` messages older than ``before``, newest last."""
        end = len(self.messages)
        if before is not None:
            for index, message in enumerate(self.messages):
                if message.id == before:
                    end = index
                    break
            else:
                raise not_found("Message")
        return self.messages[max(0, end - limit) : end]

    def _next_message_id(self) -> str:
        self._message_count += 1
        return f"msg_{self._message_count:04d}"

    def add_your_message(self, text: str, images: list[ImageRef] | None = None) -> Message:
        message = Message(
            id=self._next_message_id(),
            role="you",
            text=text,
            created_at=clock.now(),
            images=images,
            memory=[],
            tools=[],
            skills=[],
            model="",
        )
        self.messages.append(message)
        return message

    def draft_reply(self, agent: str | None) -> Message:
        """June's next canned reply. Not in the history until ``keep``."""
        text, memory, tools, skills, images = sample.REPLIES[self._reply_count % len(sample.REPLIES)]
        self._reply_count += 1
        cloud = agent == "claude"
        return Message(
            id=self._next_message_id(),
            role="june",
            text=text,
            created_at=clock.now(),
            images=[sample.IMAGES[image_id] for image_id in images] or None,
            memory=[
                MemoryRef(page_id=page_id, title=title, date=clock.today() - dt.timedelta(days=days))
                for page_id, title, days in memory
            ],
            tools=[ToolLine(summary=summary) for summary in tools],
            skills=[SkillChip(name=name, event=event) for name, event in skills],
            model=self.settings.claude.default_model if cloud else self.settings.gpu.main_model,
        )

    def keep(self, message: Message) -> None:
        self.messages.append(message)

    # --- wiki ---

    @property
    def wiki(self) -> WikiMemory:
        """The wiki, made the first time it is asked for.

        It is the real thing: page files in a git repository with a search
        index beside them, filled with the sample pages. It lives in
        ``<data_dir>/sample/`` so that it can never be mistaken for, or mixed
        with, the wiki June will build from your own data.
        """
        with self._wiki_lock:
            if self._wiki is None:
                wiki = WikiMemory(self.settings.server.data_dir / "sample", self.uploads)
                if not wiki.store.pages():
                    wiki.seed(sample.pages(), sample.PAGE_KINDS)
                self._wiki = wiki
            return self._wiki

    def page(self, page_id: str) -> Page:
        return self.wiki.page(page_id)

    def search_pages(self, query: str, limit: int) -> list[PageSummary]:
        return self.wiki.summaries(query, limit)

    def patch_page(self, page_id: str, patch: PagePatch) -> Page:
        return self.wiki.patch(page_id, patch)

    # --- map ---

    def board(self, board_id: str) -> Board:
        board = self.boards.get(board_id)
        if board is None:
            raise not_found("Board")
        return board

    # --- learned ---

    def recent_nights(self, limit: int) -> list[Night]:
        """The last ``limit`` nights, newest last, without undone changes."""
        return [
            night.model_copy(
                update={"changes": [change for change in night.changes if change.id not in self.undone]}
            )
            for night in self.nights[-limit:]
        ]

    def undo(self, change_id: str) -> None:
        known = {change.id for night in self.nights for change in night.changes}
        if change_id not in known:
            raise not_found("Change")
        self.undone.add(change_id)
