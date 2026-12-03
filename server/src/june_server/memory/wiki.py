"""The wiki as the API sees it: the store and the index behind three calls.

``summaries`` lists or searches, ``page`` reads one, ``patch`` applies an edit
you made in the app. Everything else about the wiki (importing, the nightly
tidy-up) will talk to the store directly.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .. import models
from ..errors import ApiError, not_found
from ..uploads import Uploads
from . import pagefile
from .index import WikiIndex
from .store import NoSuchFact, NoSuchPage, WikiStore


class WikiMemory:
    def __init__(self, folder: Path, uploads: Uploads) -> None:
        self.store = WikiStore(folder / "wiki")
        self.index = WikiIndex(folder / "index.sqlite")
        self._uploads = uploads
        if self.index.commit() != self.store.head():
            # The wiki moved on without the index: edits by hand, an undo, a new index.
            self.index.rebuild(self.store.pages(), self.store.head())

    def close(self) -> None:
        self.index.close()

    # --- bringing pages in ---

    def seed(self, pages: list[models.Page], kinds: dict[str, str]) -> None:
        """Fill an empty wiki with pages given in the API's shape (the sample data).

        The sample pages are invented and ship with June, like the skills that come with her, so what doesn't say
        where it came from counts as yours."""
        with self.store.batch("Start with the sample pages"):
            for page in pages:
                for fact in page.facts:
                    if fact.source:
                        source = fact.source
                        self.index.remember_source(source.id, source.kind, source.title, models.iso(source.at))
                self.store.put(
                    pagefile.Page(
                        id=page.id,
                        kind=kinds[page.id],
                        title=page.title,
                        created=min([fact.date for fact in page.facts], default=page.updated_at.date()),
                        updated=page.updated_at,
                        summary=page.summary,
                        summary_origin="yours" if page.summary else None,
                        images=[image.id for image in page.images or []],
                        facts=[
                            pagefile.Fact(
                                id=fact.id,
                                date=fact.date,
                                text=fact.text,
                                set_by=fact.set_by,
                                source=pagefile.Source(fact.source.kind, fact.source.id, fact.source.title) if fact.source else None,
                                image=pagefile.Image(fact.image.id, fact.image.alt or "") if fact.image else None,
                                origin=fact.origin or "yours",
                            )
                            for fact in page.facts
                        ],
                        history=[pagefile.Past(past.date, past.text, past.replaced_by) for past in page.history],
                        links=[link.title for link in page.links],
                    )
                )
        self.index.rebuild(self.store.pages(), self.store.head())

    # --- from the store's shape to the API's ---

    def _image(self, image_id: str) -> models.ImageRef | None:
        try:
            return self._uploads.get(image_id)
        except ApiError:
            return None  # the image was deleted; the page still reads

    def _links(self, page: pagefile.Page) -> list[models.PageLink]:
        found: dict[str, models.PageLink] = {}
        for title in page.linked_titles():
            other = self.store.find(title)
            if other is not None and other.id != page.id:
                found.setdefault(other.id, models.PageLink(id=other.id, title=other.title))
        return list(found.values())  # a link to a page that does not exist yet is left out

    def _source(self, fact: pagefile.Fact) -> models.SourceRef | None:
        if fact.source is None:
            return None
        at = self.index.source_time(fact.source.id)
        when = dt.datetime.fromisoformat(at) if at else dt.datetime.combine(fact.date, dt.time(12)).astimezone()
        return models.SourceRef(kind=fact.source.kind, id=fact.source.id, title=fact.source.title, at=when)

    def _shape(self, page: pagefile.Page) -> models.Page:
        return models.Page(
            id=page.id,
            title=page.title,
            summary=page.summary,
            images=[ref for ref in map(self._image, page.images) if ref] or None,
            facts=[
                models.Fact(
                    id=fact.id,
                    date=fact.date,
                    text=fact.text,
                    image=self._image(fact.image.id) if fact.image else None,
                    source=self._source(fact),
                    set_by=fact.set_by,
                    origin=fact.origin,
                )
                for fact in page.facts
            ],
            history=[models.HistoryItem(date=past.date, text=past.text, replaced_by=past.replaced_by) for past in page.history],
            links=self._links(page),
            updated_at=page.updated,
        )

    # --- the three calls ---

    def summaries(self, query: str, limit: int) -> list[models.PageSummary]:
        found = self.index.search(query, limit)
        if found is None:
            pages = sorted(self.store.pages(), key=lambda page: page.updated, reverse=True)[:limit]
        else:
            pages = [self.store.get(page_id) for page_id in found]
        return [
            models.PageSummary(
                id=page.id,
                title=page.title,
                summary=page.summary,
                updated_at=page.updated,
                link_count=len(self._links(page)),
            )
            for page in pages
        ]

    def page(self, page_id: str) -> models.Page:
        try:
            return self._shape(self.store.get(page_id))
        except NoSuchPage:
            raise not_found("Page") from None

    def patch(self, page_id: str, patch: models.PagePatch) -> models.Page:
        """An edit from the app. It is yours: marked ``set_by: you`` and committed as you."""
        try:
            page = self.store.get(page_id)
        except NoSuchPage:
            raise not_found("Page") from None
        # Check everything first, so a bad request changes nothing.
        for gone in patch.remove_image_ids or []:
            if gone not in page.images:
                raise not_found("Image")
        added_images = [ref.id for ref in self._uploads.refs(patch.add_image_ids, "add_image_ids") or []]
        fact_images = [
            self._uploads.refs([new.image_id], "add_facts.image_id")[0] if new.image_id else None
            for new in patch.add_facts or []
        ]
        try:
            with self.store.batch(f"Edit {page.title} in the app", by="you"):
                # What the index should be at, if it is current. Read under the writers' lock: nothing else can
                # commit between here and this edit's own commit.
                head = self.store.head()
                if patch.summary is not None and patch.summary != page.summary:
                    self.store.set_summary(page_id, patch.summary, by="you")
                for gone in dict.fromkeys(patch.remove_fact_ids or []):
                    self.store.remove_fact(page_id, gone, by="you")
                for new, image in zip(patch.add_facts or [], fact_images):
                    picture = pagefile.Image(image.id, image.alt or "") if image else None
                    self.store.add_fact(page_id, new.text, date=new.date, by="you", image=picture)
                self.store.set_images(page_id, added_images, patch.remove_image_ids or [], by="you")
        except NoSuchFact:
            raise not_found("Fact") from None
        except pagefile.PageFormatError as problem:
            raise ApiError(422, "invalid_request", str(problem)) from None
        after = self.store.get(page_id)
        if self.index.commit() == head:
            self.index.update(after, self.store.head())
        else:
            # The wiki moved on without the index (`june memory` changed a page): updating one page would mark
            # all of it current. Build it again instead.
            self.index.rebuild(self.store.pages(), self.store.head())
        return self._shape(after)
