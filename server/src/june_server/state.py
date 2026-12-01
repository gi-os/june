"""Everything the skeleton remembers, kept in memory.

It starts from the sample data on every launch and forgets changes when the
server stops. The real stores (wiki, chat history, tasks) replace it piece by
piece in phase 1.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from functools import partial

from . import clock, sample, sample_life
from .config import Settings
from .errors import not_found
from .models import (
    Board,
    Fact,
    HistoryItem,
    ImageRef,
    MemoryRef,
    Message,
    Night,
    Page,
    PagePatch,
    PageSummary,
    Proposal,
    SkillChip,
    SourceRef,
    ToolLine,
)
from .meetings import Meetings
from .onboarding import Onboarding
from .privacy import PrivacyStore
from .proposals import Drafts, Proposals
from .tasks import TaskStore
from .today import TodayCards
from .uploads import Uploads

_ASKS_FOR_ORDER = re.compile(r"\b(order|buy)\b", re.IGNORECASE)
_ASKS_FOR_BOOKING = re.compile(r"\b(book|reserve)\b", re.IGNORECASE)


class State:
    def __init__(self, settings: Settings, uploads: Uploads) -> None:
        self.settings = settings
        self.uploads = uploads
        for ref in sample.IMAGES.values():
            uploads.add_sample(ref, partial(sample.paint, ref.id))
        self.messages: list[Message] = sample.chat_history(settings)
        self.pages: dict[str, Page] = {page.id: page for page in sample.pages()}
        self.boards: dict[str, Board] = {board.id: board for board in sample.boards()}
        self.nights: list[Night] = sample.nights()
        self.undone: set[str] = set()
        self.ratings: dict[tuple[str, str], str] = {}
        self.tasks = TaskStore(settings.sample_delay)
        self.tasks.seed(settings.gpu.main_model)

        # Contract v0.3: live cards, proposals, drafts, setup, privacy, meetings.
        cards = sample.cards()
        cards[1].view = sample_life.photos_view()
        self.today = TodayCards([*cards, *sample_life.live_cards()], settings.sample_delay)
        self.proposals = Proposals(settings.sample_delay, on_change=self.today.proposal_changed)
        for proposal, outcome in sample_life.proposals():
            self.proposals.add(proposal, outcome)
        self.drafts = Drafts(sample_life.drafts(), self.proposals)
        self.drafts.link("drf_landlord_reply", "prop_landlord_email")
        self.onboarding = Onboarding(settings, uploads)
        self.privacy = PrivacyStore(settings.consent_seconds)
        self.meetings = Meetings(settings.sample_delay)
        # What you taught June today: counted here, shown per night as `signals`.
        self.signals: Counter[str] = Counter()
        self._proposal_count = 0
        self._message_count = len(self.messages)
        self._fact_count = sum(len(page.facts) for page in self.pages.values())
        self._reply_count = 0

    # --- starting and stopping ---

    def start(self) -> None:
        """Begin the scripted background work. Needs a running event loop."""
        self.tasks.start()

    def close_streams(self) -> None:
        """Ask every open event stream to end. Safe to call from a signal handler."""
        self.tasks.closing = True
        self.today.closing = True

    async def stop(self) -> None:
        self.close_streams()
        await self.tasks.stop()
        await self.today.stop()
        await self.proposals.stop()
        await self.meetings.stop()

    # --- feedback ---

    def rate(self, target_type: str, target_id: str, rating: str | None) -> None:
        if target_type == "card":
            known = set(self.today.cards)
        else:
            known = {message.id for message in self.messages}
        if target_id not in known:
            raise not_found("Card" if target_type == "card" else "Message")
        if rating is None:
            self.ratings.pop((target_type, target_id), None)
        else:
            self.ratings[(target_type, target_id)] = rating
        self.signals["ratings"] += 1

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
        self.signals["chats"] += 1
        return message

    def _proposals_for(self, text: str) -> list[Proposal] | None:
        """A stand-in for June deciding to act: ask to order or book, get a proposal."""
        if _ASKS_FOR_ORDER.search(text):
            template, outcome = sample_life.proposals()[0]
        elif _ASKS_FOR_BOOKING.search(text):
            template, outcome = sample_life.proposals()[1]
        else:
            return None
        self._proposal_count += 1
        proposal = template.model_copy(update={"id": f"prop_chat_{self._proposal_count:04d}"}, deep=True)
        return [self.proposals.add(proposal, outcome)]

    def draft_reply(self, where: str = "local", text: str = "") -> Message:
        """June's next canned reply. Not in the history until ``keep``.

        ``where`` is where the answer ran: ``local`` or ``cloud``.
        """
        asked = text
        text, memory, tools, skills, images = sample.REPLIES[self._reply_count % len(sample.REPLIES)]
        self._reply_count += 1
        cloud = where == "cloud"
        return Message(
            id=self._next_message_id(),
            role="june",
            text=text,
            created_at=clock.now(),
            where=where,
            # A cloud answer in this skeleton always "searched the web".
            sources=(
                [SourceRef(kind="web", id="src_web_example", title="Example Domain", at=clock.now(), url="https://example.com/")]
                if cloud
                else None
            ),
            proposals=self._proposals_for(asked),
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

    def page(self, page_id: str) -> Page:
        page = self.pages.get(page_id)
        if page is None:
            raise not_found("Page")
        return page

    def search_pages(self, query: str, limit: int) -> list[PageSummary]:
        needle = query.strip().casefold()

        def matches(page: Page) -> bool:
            if not needle:
                return True
            text = " ".join([page.title, page.summary, *(fact.text for fact in page.facts)])
            return needle in text.casefold()

        found = sorted(
            (page for page in self.pages.values() if matches(page)),
            key=lambda page: page.updated_at,
            reverse=True,
        )
        return [
            PageSummary(
                id=page.id,
                title=page.title,
                summary=page.summary,
                updated_at=page.updated_at,
                link_count=len(page.links),
            )
            for page in found[:limit]
        ]

    def patch_page(self, page_id: str, patch: PagePatch) -> Page:
        page = self.page(page_id)
        today = clock.today()
        # Check everything first, so a bad id changes nothing.
        by_id = {fact.id: fact for fact in page.facts}
        removed = []
        for gone in dict.fromkeys(patch.remove_fact_ids or []):
            if gone not in by_id:
                raise not_found("Fact")
            removed.append(by_id[gone])
        pictures = {image.id: image for image in page.images or []}
        for gone in patch.remove_image_ids or []:
            if gone not in pictures:
                raise not_found("Image")
        added_pictures = self.uploads.refs(patch.add_image_ids, "add_image_ids") or []
        fact_pictures = [
            self.uploads.refs([new.image_id], "add_facts.image_id")[0] if new.image_id else None
            for new in patch.add_facts or []
        ]
        if patch.summary is not None and patch.summary != page.summary:
            page.history.append(HistoryItem(date=today, text=f"Summary was: {page.summary}"))
            page.summary = patch.summary
        for fact in removed:
            page.facts.remove(fact)
            page.history.append(HistoryItem(date=today, text=fact.text))
        for new, picture in zip(patch.add_facts or [], fact_pictures):
            self._fact_count += 1
            page.facts.append(
                Fact(
                    id=f"fact_{self._fact_count:04d}",
                    date=new.date or today,
                    text=new.text,
                    image=picture,
                    set_by="you",
                )
            )
        for gone in patch.remove_image_ids or []:
            pictures.pop(gone, None)
        for picture in added_pictures:
            pictures[picture.id] = picture
        page.images = list(pictures.values()) or None
        self.signals["edits"] += 1
        page.updated_at = clock.now()
        return page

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
