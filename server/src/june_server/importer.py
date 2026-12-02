"""The first import: items from the phone become your own wiki.

The phone sends items with ``POST /ingest`` (contract 0.3). They are kept in
``<data_dir>/import/<source>.json`` and turned into pages in your wiki, in
``<data_dir>/mine/``, apart from the sample pages:

- a contact becomes a person page, with a birthday or company in its summary;
- a calendar event becomes a dated fact on the page of each person in it and
  of the place it's at, or on the "Calendar" page when it has neither;
- a reminder becomes a fact on the "Reminders" page.

Every fact has its source, and each item remembers the facts it made, so
sending an item again replaces them and deleting it on the phone removes
them. Facts and summaries you wrote yourself are never touched.

- photos and visits with a place name (the phone looks them up) become one
  fact per place and day on that place's page: "Took 12 photos", "Visited".

Photos and visits without a name wait for one. Workouts wait for their own pages.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from . import clock
from .memory.pagefile import Source
from .memory.pagefile import PageFormatError
from .memory.store import NoSuchFact, NoSuchPage, OwnersWord, WikiError
from .memory.wiki import WikiMemory
from .models import IngestItem, iso

log = logging.getLogger("june.import")

DERIVED = "~"  # in the books, before the source: facts the background worker made from an item
CALENDAR_PAGE = "Calendar"
REMINDERS_PAGE = "Reminders"
# Calendar invitees can be addresses or rooms; only names become people.
_LOOKS_LIKE_A_NAME = re.compile(r"^[^\W\d_][\w .'-]{0,60}$")


def clean(text: str | None, most: int = 200) -> str:
    """Text the wiki will take: one line, no square brackets, no space at either end."""
    text = " ".join(str(text or "").replace("[", "(").replace("]", ")").split())
    return text[:most].strip()


# Endings the wiki reads as a fact's own labels (who set it, its id). After clean() these
# are the only ones left; a fact that happens to end like one gets a full stop.
_LOOKS_LIKE_A_LABEL = re.compile(r" \(you\)$| \^fact_[A-Za-z0-9_]+$")


def clean_fact(text: str | None, most: int = 300) -> str:
    text = clean(text, most)
    return text + "." if _LOOKS_LIKE_A_LABEL.search(" " + text) else text


def _source_id(source: str, item_id: str) -> str:
    return "src_" + hashlib.sha256(f"{source}:{item_id}".encode()).hexdigest()[:16]


def _day(item: IngestItem) -> dt.date | None:
    return item.at.astimezone(clock.now().tzinfo).date() if item.at else None


PLACED = ("photos", "location")


def _local(raw) -> dt.datetime | None:
    """An item's time from the JSON it's kept as, in the server's timezone."""
    if not raw:
        return None
    try:
        moment = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(clock.now().tzinfo)


class Importer:
    def __init__(self, data_dir: Path, wiki: WikiMemory) -> None:
        self.folder = data_dir / "import"
        self.wiki = wiki
        self._lock = threading.Lock()
        self._made_path = data_dir / "mine" / "made.json"
        # item key -> [[page_id, fact_id], ...]: the facts each item made
        self._made: dict[str, list[list[str]]] = self._load(self._made_path, {})
        # Called with (source, ids of the items kept) after each batch, for the background worker's queue.
        self.on_taken: Callable[[str, list[str]], None] | None = None
        # Called with (source, ids of items deleted on the phone), or (source, None) when the whole source is forgotten.
        self.on_gone: Callable[[str, list[str] | None], None] | None = None

    # --- files ---

    @staticmethod
    def _load(path: Path, empty):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return empty

    @staticmethod
    def _save(path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_suffix(".tmp")
        scratch.write_text(json.dumps(value, indent=1, default=str))
        scratch.replace(path)

    def items(self, source: str) -> dict[str, dict]:
        return self._load(self.folder / f"{source}.json", {})

    # --- taking items in ---

    def take(self, source: str, items: list[IngestItem]) -> int:
        """Keep a batch of items and bring them into the wiki. Returns how many pages changed."""
        if not items:
            return 0
        with self._lock:
            kept = self.items(source)
            before_update = dict(kept)  # to put an item back if its new version is refused
            for item in items:
                if item.deleted:
                    kept.pop(item.id, None)
                else:
                    kept[item.id] = item.model_dump(mode="json", exclude_none=True)
            self._save(self.folder / f"{source}.json", kept)

            store = self.wiki.store
            before = store.head()
            with store.batch(f"Import {len(items)} {source} item{'s' if len(items) != 1 else ''} from the phone", sources=[source]):
                for item in items:
                    # What the worker read from an item stays while the item is as it was (the phone sends
                    # everything again now and then); it goes with a change or a delete.
                    changed = item.deleted or before_update.get(item.id) != kept.get(item.id)
                    self._forget(source, item.id, derived=changed)
                    if not item.deleted:
                        try:
                            self._bring_in(source, item)
                        except (PageFormatError, WikiError) as problem:
                            # One odd item doesn't hold up the rest. If an older version of it was
                            # in the wiki, that version goes back, so nothing is lost.
                            log.warning("Skipped %s item %s: %s", source, item.id, problem)
                            self._put_back(source, item.id, before_update.get(item.id), kept)
                if source in PLACED:
                    self._places(source, kept)
            self._save(self.folder / f"{source}.json", kept)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())
            changed = len(store.changed_since(before)) if store.head() != before else 0
        self._taken(source, [item.id for item in items if not item.deleted], [item.id for item in items if item.deleted])
        return changed

    def _taken(self, source: str, ids: list[str], deleted: list[str]) -> None:
        """Tell the background worker what came in. It is a bonus: it never fails an import."""
        for hook, args in ((self.on_gone, deleted), (self.on_taken, ids)):
            if hook is not None and args:
                try:
                    hook(source, args)
                except Exception as problem:
                    log.warning("Couldn't tell the worker about %d %s items: %s", len(args), source, problem)

    def _put_back(self, source: str, item_id: str, previous: dict | None, kept: dict) -> None:
        """The version of an item the wiki had before a refused update."""
        self._forget(source, item_id)
        if previous is None:
            return
        kept[item_id] = previous
        try:
            self._bring_in(source, IngestItem.model_validate(previous))
        except (PageFormatError, WikiError, ValueError) as problem:
            log.warning("Couldn't put back %s item %s: %s", source, item_id, problem)

    def _places(self, source: str, kept: dict[str, dict]) -> None:
        """One fact per place and day, for the photos or visits there. Only groups whose count changed are rewritten."""
        counts: dict[str, tuple[str, dt.date, int]] = {}
        for item in kept.values():
            place = clean(item.get("place"), 80)
            moment = _local(item.get("at"))
            if not place or moment is None:
                continue
            key = f"{source}@{place}@{moment.date()}"
            _, _, n = counts.get(key, (place, moment.date(), 0))
            counts[key] = (place, moment.date(), n + 1)
        known = self._made.setdefault("_counts", {})  # group key -> count it was written with
        for key in [k for k in known if k.startswith(f"{source}@") and k not in counts]:
            self._forget_group(key)
            known.pop(key, None)
        for key, (place, day, n) in counts.items():
            if known.get(key) == n:
                continue
            self._forget_group(key)
            try:
                page = self._page("place", place)
            except (PageFormatError, WikiError) as problem:
                log.warning("Skipped photos or visits at %r: %s", place, problem)
                continue
            if source == "photos":
                text, kind, title = f"Took {n} photo{'s' if n != 1 else ''}", "photo", f"Photos at {place}"
            else:
                text, kind, title = "Visited", "note", f"Location at {place}"
            fact = self.wiki.store.add_fact(page.id, text, date=day, source=Source(kind=kind, id=_source_id(source, key), title=title[:80]))
            self._made[f"group:{key}"] = [[page.id, fact.id]]
            known[key] = n

    def _forget_group(self, key: str) -> None:
        for page_id, fact_id in self._made.pop(f"group:{key}", []):
            try:
                self.wiki.store.remove_fact(page_id, fact_id)
            except (NoSuchPage, NoSuchFact, OwnersWord):
                continue

    def attach(
        self,
        source: str,
        item_id: str,
        page_id: str,
        text: str,
        day: dt.date | None,
        src: Source,
        at,
        *,
        also: Iterable[str] = (),
        expect: dict[str, dict] | None = None,
        **commit,
    ) -> str | None:
        """A fact made from an item by someone other than the importer (the background worker).

        It is kept with the item in the books, so changing or deleting the item, or forgetting its
        source, takes it out (sending the same item again does not). ``also`` are other items it came
        from (the photos of a group): changing or deleting any of them takes it out. ``expect`` is each of those items as the worker read them:
        if any has changed or gone since (Setup forgot the source, an edit came in), nothing is written
        and None is returned. ``commit`` is passed to the wiki (change, job). Returns the fact's id."""
        if at:
            self.wiki.index.remember_source(src.id, src.kind, src.title, iso(at))
        src = Source(kind=src.kind, id=src.id, title=clean(src.title, 80) or src.kind.title())
        with self._lock:
            if expect is not None:
                current = self.items(source)
                if any(current.get(kept_id) != item for kept_id, item in expect.items()):
                    return None
            fact = self.wiki.store.add_fact(page_id, clean_fact(text), date=day, source=src, **commit)
            for kept_id in dict.fromkeys([item_id, *also]):
                self._made.setdefault(f"{DERIVED}{source}:{kept_id}", []).append([page_id, fact.id])
            self._save(self._made_path, self._made)
            return fact.id

    def unchanged(self, source: str, expect: dict[str, dict]) -> bool:
        """Whether these items are still as they were read."""
        current = self.items(source)
        return all(current.get(item_id) == item for item_id, item in expect.items())

    def copy_fact(self, fact_id: str, page_id: str, text: str, day: dt.date | None, src: Source, **commit) -> str:
        """The same fact on another page (a person named in it, say). It's kept with the items the first
        one came from, so it goes when they do. Returns the new fact's id."""
        with self._lock:
            fact = self.wiki.store.add_fact(page_id, clean_fact(text), date=day, source=src, **commit)
            for made in self._made.values():
                if isinstance(made, list) and any(isinstance(entry, list) and entry[1:] == [fact_id] for entry in made):
                    made.append([page_id, fact.id])
            self._save(self._made_path, self._made)
            return fact.id

    def refile(self, moved: dict[str, str]) -> None:
        """Facts moved to another page (a merge, or its undo): ``{fact id: the page it is on now}``."""
        with self._lock:
            changed = False
            for made in self._made.values():
                if not isinstance(made, list):
                    continue
                for entry in made:
                    if isinstance(entry, list) and len(entry) == 2 and moved.get(entry[1], entry[0]) != entry[0]:
                        entry[0], changed = moved[entry[1]], True
            if changed:
                self._save(self._made_path, self._made)

    def forget(self, source: str) -> int:
        """Remove everything a source brought in: its items and the facts they made. Returns how many items."""
        count = self._forget_source(source)
        if self.on_gone is not None:
            try:
                self.on_gone(source, None)
            except Exception as problem:
                log.warning("Couldn't tell the worker that %s was forgotten: %s", source, problem)
        return count

    def _forget_source(self, source: str) -> int:
        with self._lock:
            kept = self.items(source)
            if not kept and not any(key.startswith((f"{source}:", f"{DERIVED}{source}:", f"group:{source}@")) for key in self._made):
                return 0
            store = self.wiki.store
            before = store.head()
            with store.batch(f"Forget {source}", sources=[source]):
                for key in [key for key in self._made if key.startswith((f"{source}:", f"{DERIVED}{source}:"))]:
                    self._forget(source, key.split(":", 1)[1])
                for key in [k for k in self._made.get("_counts", {}) if k.startswith(f"{source}@")]:
                    self._forget_group(key)
                    self._made["_counts"].pop(key, None)
            (self.folder / f"{source}.json").unlink(missing_ok=True)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())
            return len(kept)

    def _forget(self, source: str, item_id: str, derived: bool = True, own: bool = True) -> None:
        """Remove the facts an item made before, so sending it again doesn't double them. ``own`` is the
        importer's facts, ``derived`` what the background worker made from the item."""
        keys = ([f"{source}:{item_id}"] if own else []) + ([f"{DERIVED}{source}:{item_id}"] if derived else [])
        for key in keys:
            for page_id, fact_id in self._made.pop(key, []):
                try:
                    self.wiki.store.remove_fact(page_id, fact_id)
                except (NoSuchPage, NoSuchFact, OwnersWord):
                    continue  # gone already, or you made it yours

    def drop_derived(self, source: str, item_ids: Iterable[str]) -> None:
        """Remove what the background worker made from these items, and nothing the importer made."""
        with self._lock:
            store = self.wiki.store
            before = store.head()
            with store.batch(f"Forget what June read from {source} items", sources=[source]):
                for item_id in item_ids:
                    self._forget(source, item_id, derived=True, own=False)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())

    def _page(self, kind: str, title: str, summary: str = ""):
        store = self.wiki.store
        title, summary = clean(title, 80), clean(summary, 300).lstrip("#").strip()
        if not title:
            raise PageFormatError("no name to make a page from")
        page = store.find(title)
        if page is None:
            page = store.create(kind, title, summary=summary)
        return page

    def _fact(self, key: str, page_id: str, text: str, day: dt.date | None, source: Source, at) -> None:
        if at:
            self.wiki.index.remember_source(source.id, source.kind, source.title, iso(at))
        source = Source(kind=source.kind, id=source.id, title=clean(source.title, 80) or source.kind.title())
        fact = self.wiki.store.add_fact(page_id, clean_fact(text), date=day, source=source)
        self._made.setdefault(key, []).append([page_id, fact.id])

    def _bring_in(self, source: str, item: IngestItem) -> None:
        key = f"{source}:{item.id}"
        title = clean(item.title, 120)
        if item.kind == "contact":
            if title:
                self._contact(title, item)
        elif item.kind == "event":
            self._event(key, title, item)
        elif item.kind == "reminder":
            self._reminder(key, title, item)
        # photos, visits and workouts: see the module's notes

    def _contact(self, name: str, item: IngestItem) -> None:
        data = item.data or {}
        bits = []
        if birthday := data.get("birthday"):
            bits.append(f"Birthday {birthday}.")
        if company := data.get("organization") or data.get("company"):
            bits.append(f"Works at {company}.")
        summary = clean(" ".join(bits), 300) or "In your contacts."
        page = self._page("person", name, summary)
        # June keeps the summary it wrote up to date; one you wrote stays as it is.
        if page.summary != summary and page.summary_by != "you":
            self.wiki.store.set_summary(page.id, summary)

    def _event(self, key: str, title: str, item: IngestItem) -> None:
        if not title:
            return
        source = Source(kind="calendar", id=_source_id("calendar", item.id), title=title)
        day = _day(item)
        people = [clean(p, 80) for p in item.people or [] if _LOOKS_LIKE_A_NAME.match(clean(p, 80))]
        where = clean((item.place or "").splitlines()[0] if item.place else "", 80)
        homes = []
        for name in people:
            homes.append(self._page("person", name).id)
        if where:
            homes.append(self._page("place", where).id)
        if not homes:
            homes.append(self._page("project", CALENDAR_PAGE, "Events from your calendar.").id)
        with_whom = f" with {', '.join(people)}" if people else ""
        at_where = f" at {where}" if where else ""
        for page_id in dict.fromkeys(homes):
            self._fact(key, page_id, f"{title}{with_whom}{at_where}", day, source, item.at)

    def _reminder(self, key: str, title: str, item: IngestItem) -> None:
        if not title:
            return
        done = bool((item.data or {}).get("done"))
        source = Source(kind="task", id=_source_id("reminders", item.id), title=title)
        page = self._page("project", REMINDERS_PAGE, "Your reminders, done or not.")
        text = f"{title} (done)" if done else title
        self._fact(key, page.id, text, _day(item), source, item.at)


def safe_take(importer: Importer | None, source: str, items: list[IngestItem]) -> None:
    """Bring items in, logging rather than failing the request if the wiki refuses."""
    if importer is None:
        return
    try:
        changed = importer.take(source, items)
        log.info("Imported %d %s items: %d pages changed", len(items), source, changed)
    except WikiError as problem:
        log.warning("Import of %s items stopped: %s", source, problem)
