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

Every fact says where it came from (``origin``, see ``memory/pagefile.py``). Your reminders, photos, visits
and contacts are your own data. A calendar event may be an invite someone else wrote, and the phone doesn't
say which, so events count as outside. What June reads in mail and Messages is outside: a thread holds other
people's words, and the facts are the model's reading of all of it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

from . import clock
from .memory.pagefile import Fact, PageFormatError, Source, check_fact
from .memory.personal import PLAIN_EVENT, PLAIN_REMINDER, left_out, plain_title
from .memory.store import NoSuchFact, NoSuchPage, OwnersWord, Removed, StaysPersonal, WikiError
from .memory.wiki import WikiMemory
from .models import IngestItem, iso
from .redact import _normalize as _folded
from .redact import contains_secret

log = logging.getLogger("june.import")

# Sources June reads itself (see inbox/): what is forgotten from them is not kept as history.
READ_BY_JUNE = ("mail", "messages")
# Where the facts from each kind of item come from (see the module's notes).
EVENT_ORIGIN = "outside"  # the phone doesn't say who wrote an event
REMINDER_ORIGIN = "your_data"
PLACE_ORIGIN = "your_data"  # photos and visits
SUMMARY_ORIGIN = "your_data"  # June's own words about your data: a contact's birthday, "Your reminders, done or not."
THREAD_ORIGIN = "outside"  # mail and Messages
DERIVED = "~"  # in the books, before the source: facts the background worker made from an item
CALENDAR_PAGE = "Calendar"
REMINDERS_PAGE = "Reminders"
# Calendar invitees can be addresses or rooms; only names become people.
_LOOKS_LIKE_A_NAME = re.compile(r"^[^\W\d_][\w .'-]{0,60}$")


def take_out_secrets(text: str) -> str:
    """The text with secrets masked: the full redactor (``redact.py``) plus the sign-in code and link wording of mail
    and texts. (Imported here, not at the top: ``inbox`` imports this module.)

    The redactor reads text folded to look-alikes (full-width letters, invisible marks) so a disguised secret is
    found, and hands that folded text back. Text with no secret in it is returned as it was written: names are
    keys of the wiki ("Ａｎｎｅ" and "Anne" are two pages), and a sync must find the page it made."""
    from .redact_text import redact_all

    masked = redact_all(text)
    return text if masked == _folded(text) else masked


def clean(text: str | None, most: int = 200) -> str:
    """Text the wiki will take: one line, no secrets, no square brackets, no space at either end.

    Codes, sign-in links, card numbers, keys and passwords are masked first (``redact.py``), on the whole
    text, so a secret that straddles the cut is not half kept."""
    text = take_out_secrets(str(text or ""))
    text = " ".join(text.replace("[", "(").replace("]", ")").split())
    return text[:most].strip()


# Endings the wiki reads as a fact's own labels (who set it, where it came from, its id). After clean()
# these are the only ones left; a fact that happens to end like one gets a full stop.
_LOOKS_LIKE_A_LABEL = re.compile(r" \(you\)$| \{(?:yours|your data|outside)(?:, kept)?\}$| \^fact_[A-Za-z0-9_]+$")

_dropped_lock = threading.Lock()
_dropped = 0


def dropped_facts() -> int:
    """How many facts were refused since the server started because they still held a secret after masking.
    Only the count is kept: never the text."""
    return _dropped


def clean_fact(text: str | None, most: int = 300, *, count: bool = True) -> str:
    """A fact the wiki will take, or "" when there is none: it was empty, or still holds a secret after masking.
    ``count=False`` only looks: a fact that still holds a secret is neither counted nor logged."""
    global _dropped
    text = clean(text, most)
    if text and contains_secret(text):
        if count:
            with _dropped_lock:
                _dropped += 1
            log.warning("Dropped a fact that still held a secret (%d so far)", _dropped)
        return ""
    return text + "." if _LOOKS_LIKE_A_LABEL.search(" " + text) else text


def _fact_text(text: str | None) -> str:
    """``clean_fact``, or a refusal the callers already handle when nothing is left to keep."""
    kept = clean_fact(text)
    if not kept:
        raise WikiError("nothing safe to keep in that fact")
    return kept


def _source_id(source: str, item_id: str) -> str:
    return "src_" + hashlib.sha256(f"{source}:{item_id}".encode()).hexdigest()[:16]


def _zoned(moment: dt.datetime) -> dt.datetime | None:
    """``moment`` in the server's time zone, or None when it can't be shown there: a date at the edge of what a date can
    hold (the year 1, the year 9999) falls out of range in a zone to the west or the east of UTC."""
    try:
        return moment.astimezone(clock.now().tzinfo)
    except (OverflowError, ValueError):
        return None


def _day(item: IngestItem) -> dt.date | None:
    local = _zoned(item.at) if item.at else None
    return local.date() if local is not None else None


PLACED = ("photos", "location")
PLACES_MODE = "_places_mode"
_PER_DAY = re.compile(r"^group:(photos|location)@.*@\d{4}-\d{2}-\d{2}$")  # the notes of a fact for a place and a day


def _alone(key: str, reminders: dict[str, dict]) -> bool:
    """Whether what an entry of the books made came from where only the owner writes: their photos and visits
    (``group:photos@…``, ``photos:…``, and what the worker read from them, ``~photos:…``), or a reminder in a list
    the phone says is theirs alone."""
    if key.startswith("group:"):
        return key[len("group:") :].split("@", 1)[0] in PLACED
    source, _, item_id = key.removeprefix(DERIVED).partition(":")
    if source in PLACED:
        return True
    data = (reminders.get(item_id) or {}).get("data") if source == "reminders" else None
    return isinstance(data, dict) and data.get("shared") is False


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
    return _zoned(moment)


class Importer:
    def __init__(self, data_dir: Path, wiki: WikiMemory) -> None:
        self.folder = data_dir / "import"
        self.wiki = wiki
        self._lock = threading.Lock()
        self._made_path = data_dir / "mine" / "made.json"
        # item key -> [[page_id, fact_id], ...]: the facts each item made
        self._made: dict[str, list[list[str]]] = self._load(self._made_path, {})
        # While an import batch runs, the facts it makes wait here and are written together, once for each page
        # (``_write_queued``): (item key, page id, what ``WikiStore.add_facts`` takes). ``None`` outside a batch.
        self._queue: list[tuple[str, str, dict]] | None = None
        self._queued: set[str] = set()  # the item keys that have a fact waiting
        self._sources: list[tuple[str, str, str, str]] = []  # the sources those facts name, for the index
        # source -> (how its file looked, what was read from it): see ``view``
        self._views: dict[str, tuple[tuple[int, int, int] | None, dict[str, dict]]] = {}
        self._saved: dict[str, int] = {}  # source -> how many times this process has saved its file
        # The photos and visits whose place was left out as personal, counted once each. In memory only: a file of them
        # would be a list of exactly those visits. After a restart one may be counted again; the number is best effort.
        self._left_out: set[str] = set()
        # Called with (source, ids of the items kept) after each batch, for the background worker's queue.
        self.on_taken: Callable[[str, list[str]], None] | None = None
        # Called with (source, ids of items deleted on the phone), or (source, None) when the whole source is forgotten.
        self.on_gone: Callable[[str, list[str] | None], None] | None = None

    # What a contact's summary looks like (see ``_contact``): a birthday and/or an employer, or "In your contacts."
    _CONTACT_SUMMARY = re.compile(r"Birthday \S+\.(?: Works at .+)?|Works at .+|In your contacts\.")

    def contact_pages(self) -> frozenset[str]:
        """The pages whose summary June wrote from your contacts (a birthday, an employer).

        Contacts brought in before pages were marked have no mark, so a person page with a summary June wrote
        in that shape counts too (a page whose summary you wrote never does)."""
        found = set(self._made.get("_contacts", []))
        for page in self.wiki.store.pages():
            if page.kind == "person" and page.summary_by != "you" and self._CONTACT_SUMMARY.fullmatch(page.summary.strip()):
                found.add(page.id)
        return frozenset(found)

    def visit_facts(self) -> frozenset[str]:
        """The facts that came from your location history. They are stored as notes, so this is how they're told apart."""
        return frozenset(
            fact_id for key, made in self._made.items() if key.startswith("group:location@") for _, fact_id in made
        )

    # --- files ---

    @staticmethod
    def _load(path: Path, empty):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return empty

    def _save(self, path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_suffix(".tmp")
        scratch.write_text(json.dumps(value, indent=1, default=str))
        scratch.replace(path)
        if path.parent == self.folder:
            self._saved[path.stem] = self._saved.get(path.stem, 0) + 1  # what was read before is out of date

    def items(self, source: str) -> dict[str, dict]:
        """The source's items, read from its file each time: a copy the caller may change (and save back)."""
        return self._load(self.folder / f"{source}.json", {})

    def written_alone(self) -> set[str]:
        """The facts only the owner can have written (issue 534), by id: made only from their own photos and visits, or
        from reminders in lists the phone says are not shared (``data.shared`` false). An invite, a shared list or one
        the phone can't vouch for, a contact card, a note and a mail can all hold someone else's words, and so can
        anything these books don't know of."""
        with self._lock:
            reminders = self.view("reminders")  # read only: parsed once until the file changes
            alone: dict[str, bool] = {}
            for key, made in self._made.items():
                if key.startswith("_") or not isinstance(made, list):
                    continue
                own = _alone(key, reminders)
                for entry in made:
                    if isinstance(entry, list) and len(entry) == 2:
                        alone[entry[1]] = alone.get(entry[1], True) and own
            return {fact_id for fact_id, own in alone.items() if own}

    def stamp(self, source: str) -> tuple[int, int, int] | None:
        """How the source's file looks now: its size, its time and how many times this process has saved it. Anything
        kept from a reading of the file is out of date when this has changed. None when there is no file."""
        try:
            info = (self.folder / f"{source}.json").stat()
        except OSError:
            return None
        return info.st_size, info.st_mtime_ns, self._saved.get(source, 0)

    def view(self, source: str) -> dict[str, dict]:
        """The source's items, for reading only. The file is parsed once and kept until it changes, so a screen that
        reads it several times (Today, a day, the Map) parses it once. What it returns is shared: never change it. Code
        that changes items reads them with ``items``."""
        stamp = self.stamp(source)
        kept = self._views.get(source)
        if kept is not None and kept[0] == stamp:
            return kept[1]
        found = self._load(self.folder / f"{source}.json", {})
        self._views[source] = (stamp, found)
        return found

    def mark_done(self, source: str, item_id: str) -> dict | None:
        """An item (a reminder) is done: June says so now, and the phone sends it the same way when it has done it
        (the phone has the last word: its next batch puts the item back as it is there). Returns the item, or None.
        What it was is kept in ``said_done``, so ``mark_open`` can put it back exactly."""
        with self._lock:
            kept = self.items(source)
            item = kept.get(item_id)
            if item is None:
                return None
            data = item.get("data") or {}
            if "said_done" not in data:
                data = {**data, "said_done": {"had": "done" in data, "was": data.get("done")}}
            item["data"] = {**data, "done": True}
            self._save(self.folder / f"{source}.json", kept)
            return item

    def mark_open(self, source: str, item_id: str) -> dict | None:
        """Put back what ``mark_done`` marked, when the phone couldn't do it: the item as it was, so a later look at it
        sees the phone's own snapshot again and nothing as changed."""
        with self._lock:
            kept = self.items(source)
            item = kept.get(item_id)
            data = dict((item or {}).get("data") or {})
            said = data.get("said_done")
            if item is None or not data.get("done") or not isinstance(said, dict):
                return None  # the phone has sent it since (its snapshot replaced June's word): that is the truth
            data.pop("said_done")
            if said.get("had"):
                data["done"] = said.get("was")
            else:
                data.pop("done", None)
            item["data"] = data
            self._save(self.folder / f"{source}.json", kept)
            return item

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
                self._queue, self._queued, self._sources = [], set(), []
                try:
                    self._take_each(source, items, kept, before_update)
                    self._write_queued()
                finally:
                    self._queue = None
                if source in PLACED:
                    self._places(source, kept)
            self._save(self.folder / f"{source}.json", kept)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.peek_pages(), store.head())
            changed = len(store.changed_since(before)) if store.head() != before else 0
        self._taken(source, [item.id for item in items if not item.deleted], [item.id for item in items if item.deleted])
        return changed

    def _take_each(self, source: str, items: list[IngestItem], kept: dict, before_update: dict) -> None:
        """Bring each item in. A fact an item makes waits (``_fact``) and is written afterwards with the others."""
        for item in items:
            # What the worker read from an item stays while the item is as it was (the phone sends
            # everything again now and then); it goes with a change or a delete.
            changed = item.deleted or before_update.get(item.id) != kept.get(item.id)
            self._forget(source, item.id, derived=changed)
            if not item.deleted:
                try:
                    self._bring_in(source, item)
                except StaysPersonal:  # counted where it was refused, and named nowhere: not even in the log
                    self._put_back(source, item.id, before_update.get(item.id), kept)
                except (PageFormatError, WikiError) as problem:
                    # One odd item doesn't hold up the rest. If an older version of it was
                    # in the wiki, that version goes back, so nothing is lost.
                    log.warning("Skipped %s item %s: %s", source, item.id, problem)
                    self._put_back(source, item.id, before_update.get(item.id), kept)

    def _write_queued(self) -> None:
        """Write the facts that waited: each page once, with all its facts in the order they came, and the sources they
        name in one go. An item then remembers the facts it made."""
        queue, self._queue, self._queued = self._queue or [], [], set()
        sources, self._sources = self._sources, []
        self.wiki.index.remember_sources(sources)
        by_page: dict[str, list[int]] = {}
        for number, (_, page_id, _) in enumerate(queue):
            by_page.setdefault(page_id, []).append(number)
        made: dict[int, Fact | None] = {}
        for page_id, numbers in by_page.items():
            made.update(zip(numbers, self.wiki.store.add_facts(page_id, [queue[number][2] for number in numbers])))
        for number, (key, page_id, _) in enumerate(queue):
            fact = made[number]
            if fact is not None:  # None: you took these words out in the review list, so they stay out
                self._made.setdefault(key, []).append([page_id, fact.id])

    def _drop_queued(self, key: str) -> None:
        """The facts an item has waiting are not wanted: it came again, or it is being put back."""
        if self._queue is not None and key in self._queued:
            self._queue[:] = [entry for entry in self._queue if entry[0] != key]
            self._queued.discard(key)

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
        except StaysPersonal:
            pass  # counted where it was refused, and named nowhere: not even in the log
        except (PageFormatError, WikiError, ValueError) as problem:
            log.warning("Couldn't put back %s item %s: %s", source, item_id, problem)

    def one_page_per_place(self) -> bool:
        """Whether photos and visits make one count fact per place (new data), or one per place and day (data from
        before, until ``june places apply``: nothing about existing pages changes by itself). Decided once, the
        first time a photo or visit comes in, and kept."""
        mode = self._made.get(PLACES_MODE)
        if mode is None:
            before = any(key.startswith("group:") for key in self._made) or bool(self._made.get("_counts"))
            mode = self._made[PLACES_MODE] = {"one_page": not before}
        return bool(mode.get("one_page"))

    def _place_named(self, source: str, item_id: str, item: dict) -> str:
        """The place a photo or visit is filed at. No model reads its name first, so a name that says what a visit is for
        gets the wider floor, as an event's place does (``memory/personal.py``): left out, with no page, counted once
        for each item while June runs, and named nowhere, not even in a file."""
        named = clean(item.get("place"), 80)
        place = plain_title(named, "")
        if named and not place and f"{source}:{item_id}" not in self._left_out:
            self._left_out.add(f"{source}:{item_id}")
            left_out()
        return place

    def _places(self, source: str, kept: dict[str, dict]) -> None:
        if self.one_page_per_place():
            self._places_by_page(source, kept)
        else:
            self._places_by_day(source, kept)

    def _places_by_page(self, source: str, kept: dict[str, dict]) -> None:
        """One fact per place, for the photos or visits there: how many, dated by the newest. Only places whose
        count or newest day changed are rewritten. A page that still has the per-day facts of before and holds your
        own words is left as it is (``june places apply`` skipped it): the map has the count anyway."""
        store = self.wiki.store
        pages: dict[str, object] = {}
        totals: dict[str, list] = {}  # page id -> [place name, how many, newest day]
        for item_id, item in kept.items():
            place = self._place_named(source, item_id, item)
            moment = _local(item.get("at"))
            if not place or moment is None:
                continue
            if place not in pages:
                try:
                    pages[place] = self._page("place", place)
                except StaysPersonal:
                    pages[place] = None  # counted where it was refused, and named nowhere: not even in the log
                except (PageFormatError, WikiError) as problem:
                    log.warning("Skipped photos or visits at %r: %s", place, problem)
                    pages[place] = None
            page = pages[place]
            if page is None:
                continue
            here = totals.setdefault(page.id, [place, 0, moment.date()])
            here[1] += 1
            here[2] = max(here[2], moment.date())
        held_back = {entries[0][0] for key, entries in self._made.items() if _PER_DAY.match(key) and entries}
        known = self._made.setdefault("_counts", {})  # group key -> what it was written with
        wanted = {f"{source}@{page_id}": f"{n}|{day}" for page_id, (_, n, day) in totals.items() if page_id not in held_back}
        for key in [k for k, v in known.items() if k.startswith(f"{source}@") and (not kept or isinstance(v, str)) and k not in wanted]:
            self._forget_group(key)
            known.pop(key, None)
        for page_id, (place, n, day) in totals.items():
            key = f"{source}@{page_id}"
            if page_id in held_back or known.get(key) == wanted[key]:
                continue
            self._forget_group(key)
            if source == "photos":
                text, kind, title = f"Took {n} photo{'s' if n != 1 else ''}", "photo", f"Photos at {place}"
            else:
                text, kind, title = ("Visited" if n == 1 else f"Visited {n} times"), "note", f"Location at {place}"
            fact = store.add_fact(
                page_id, text, date=day, source=Source(kind=kind, id=_source_id(source, key), title=title[:80]), origin=PLACE_ORIGIN
            )
            self._made[f"group:{key}"] = [[page_id, fact.id]]
            known[key] = wanted[key]

    def _places_by_day(self, source: str, kept: dict[str, dict]) -> None:
        """One fact per place and day, for the photos or visits there. Only groups whose count changed are rewritten."""
        counts: dict[str, tuple[str, dt.date, int]] = {}
        for item_id, item in kept.items():
            place = self._place_named(source, item_id, item)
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
            except StaysPersonal:
                continue  # counted where it was refused, and named nowhere: not even in the log
            except (PageFormatError, WikiError) as problem:
                log.warning("Skipped photos or visits at %r: %s", place, problem)
                continue
            if source == "photos":
                text, kind, title = f"Took {n} photo{'s' if n != 1 else ''}", "photo", f"Photos at {place}"
            else:
                text, kind, title = "Visited", "note", f"Location at {place}"
            fact = self.wiki.store.add_fact(
                page.id, text, date=day, source=Source(kind=kind, id=_source_id(source, key), title=title[:80]), origin=PLACE_ORIGIN
            )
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
        origin: str = "outside",
        **commit,
    ) -> str | None:
        """A fact made from an item by someone other than the importer (the background worker).

        It is kept with the item in the books, so changing or deleting the item, or forgetting its
        source, takes it out (sending the same item again does not). ``also`` are other items it came
        from (the photos of a group): changing or deleting any of them takes it out. ``expect`` is each of those items as the worker read them:
        if any has changed or gone since (Setup forgot the source, an edit came in), nothing is written
        and None is returned. ``origin`` is where the fact came from (outside unless the caller knows better).
        ``commit`` is passed to the wiki (change, job). Returns the fact's id."""
        if at:
            self.wiki.index.remember_source(src.id, src.kind, src.title, iso(at))
        src = Source(kind=src.kind, id=src.id, title=clean(src.title, 80) or src.kind.title())
        with self._lock:
            if expect is not None:
                current = self.items(source)
                if any(current.get(kept_id) != item for kept_id, item in expect.items()):
                    return None
            fact = self.wiki.store.add_fact(page_id, _fact_text(text), date=day, source=src, origin=origin, **commit)
            for kept_id in dict.fromkeys([item_id, *also]):
                self._made.setdefault(f"{DERIVED}{source}:{kept_id}", []).append([page_id, fact.id])
            self._save(self._made_path, self._made)
            return fact.id

    def unchanged(self, source: str, expect: dict[str, dict]) -> bool:
        """Whether these items are still as they were read."""
        current = self.items(source)
        return all(current.get(item_id) == item for item_id, item in expect.items())

    def copy_fact(
        self, fact_id: str, page_id: str, text: str, day: dt.date | None, src: Source, *, origin: str | None = None, **commit
    ) -> str:
        """The same fact on another page (a person named in it, say). It's kept with the items the first
        one came from, so it goes when they do. ``origin`` is the first one's: a fact from before June kept
        track is copied as outside. Returns the new fact's id."""
        with self._lock:
            fact = self.wiki.store.add_fact(page_id, _fact_text(text), date=day, source=src, origin=origin or "outside", **commit)
            for made in self._made.values():
                if isinstance(made, list) and any(isinstance(entry, list) and entry[1:] == [fact_id] for entry in made):
                    made.append([page_id, fact.id])
            self._save(self._made_path, self._made)
            return fact.id

    def refile(self, moved: dict[str, str]) -> None:
        """Facts moved to another page (a merge, or its undo): ``{fact id: the page it is on now}``."""
        with self._lock:
            if self._refile(moved):
                self._save(self._made_path, self._made)

    def _refile(self, moved: dict[str, str]) -> bool:
        changed = False
        for made in self._made.values():
            if not isinstance(made, list):
                continue
            for entry in made:
                if isinstance(entry, list) and len(entry) == 2 and moved.get(entry[1], entry[0]) != entry[0]:
                    entry[0], changed = moved[entry[1]], True
        return changed

    def file(self, source: str, items: dict[str, list[tuple]]) -> int:
        """Put what June learned from items it read itself (mail, Messages) in the wiki, in one commit.

        ``items`` maps an item key (a thread) to its facts: ``(page title, page kind, text, day, Source, at)``.
        Each item's earlier facts are replaced, an empty list removes them, and every fact keeps its
        source, so ``forget`` and ``drop`` take them out again. Returns how many facts were written."""
        if not items:
            return 0
        with self._lock:
            store = self.wiki.store
            before = store.head()
            written = 0
            support = self._support()
            with store.batch(f"Learn from {len(items)} {source} thread{'s' if len(items) != 1 else ''}", sources=[source]):
                for key, facts in items.items():
                    self._forget(source, key, scrub=True, support=support)
                    for title, kind, text, day, src, at in facts:
                        try:
                            page = self._page(kind, title)
                            same = [old for old in page.facts if old.text.casefold() == clean_fact(text).casefold()]
                            if any(old.set_by == "you" for old in same):
                                continue  # the owner already put it there in their own words
                            ours = next((old for old in same if old.source is not None and old.source.kind == src.kind), None)
                            if ours is not None:
                                # Another thread of this source says the same: both stand behind one fact, and it goes with the last.
                                self._made.setdefault(f"{source}:{key}", []).append([page.id, ours.id])
                                support[(page.id, ours.id)] += 1
                                continue
                            self._fact(f"{source}:{key}", page.id, text, day, src, at, THREAD_ORIGIN)  # a fact from another source is not shared
                            written += 1
                        except Removed:
                            continue  # you took these words out in the review list
                        except StaysPersonal:
                            continue  # counted where it was refused, and named nowhere
                        except (PageFormatError, WikiError) as problem:
                            log.warning("Skipped a %s fact: %s", source, problem)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())
            return written

    def drop(self, source: str, keys: list[str]) -> None:
        """Take out what items made, for items that are gone from where they were read."""
        if not keys:
            return
        self.file(source, {key: [] for key in keys})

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
            self._left_out = {key for key in self._left_out if not key.startswith(f"{source}:")}
            kept = self.items(source)
            if not kept and not any(key.startswith((f"{source}:", f"{DERIVED}{source}:", f"group:{source}@")) for key in self._made):
                return 0
            store = self.wiki.store
            before = store.head()
            with store.batch(f"Forget {source}", sources=[source]):
                support = self._support() if source in READ_BY_JUNE else None
                for key in [key for key in self._made if key.startswith((f"{source}:", f"{DERIVED}{source}:"))]:
                    self._forget(source, key.split(":", 1)[1], scrub=source in READ_BY_JUNE, support=support)
                for key in [k for k in self._made.get("_counts", {}) if k.startswith(f"{source}@")]:
                    self._forget_group(key)
                    self._made["_counts"].pop(key, None)
            (self.folder / f"{source}.json").unlink(missing_ok=True)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())
            return len(kept)

    def _support(self) -> Counter:
        """How many items stand behind each fact: (page id, fact id) -> count."""
        return Counter(tuple(ref) for refs in self._made.values() if isinstance(refs, list) for ref in refs)

    def _forget(
        self, source: str, item_id: str, scrub: bool = False, support: Counter | None = None, derived: bool = True, own: bool = True,
        taken: dict | None = None,
    ) -> None:
        """Remove the facts an item made before, so sending it again doesn't double them.

        With ``scrub`` the words are not kept on the page as "no longer true" either. That is for
        facts that are forgotten, not replaced (mail and Messages). With ``support``, a fact that
        another item of the same source also stands behind stays until the last one is gone.
        ``own`` is the importer's facts, ``derived`` what the background worker made from the item. ``taken``
        (``{"notes": {}, "removed": []}``) collects what went, so it can be put back."""
        store = self.wiki.store
        keys = ([f"{source}:{item_id}"] if own else []) + ([f"{DERIVED}{source}:{item_id}"] if derived else [])
        for key in keys:
            self._drop_queued(key)  # a fact of the same item that was still waiting to be written
            entries = self._made.pop(key, [])
            if taken is not None and entries:
                taken["notes"][key] = entries
            for page_id, fact_id in entries:
                if support is not None:
                    support[(page_id, fact_id)] -= 1
                    if support[(page_id, fact_id)] > 0:
                        continue
                try:
                    words = next((f.text for f in store.get(page_id).facts if f.id == fact_id), None) if scrub else None
                    store.remove_fact(page_id, fact_id)
                    if taken is not None:
                        taken["removed"].append([page_id, fact_id])
                    if scrub and words is not None:
                        store.scrub_history(page_id, {words})
                except (NoSuchPage, NoSuchFact, OwnersWord):
                    continue  # gone already, or you made it yours

    def drop_derived(self, source: str, item_ids: Iterable[str], *, change: str | None = None) -> dict:
        """Remove what the background worker made from these items, and nothing the importer made.

        With ``change`` the removal is one wiki change under that id, so it can be taken back. Returns what went:
        ``{"notes": {key: entries}, "removed": [[page id, fact id], ...]}``; ``restore_notes`` puts the notes back."""
        taken: dict = {"notes": {}, "removed": []}
        with self._lock:
            store = self.wiki.store
            before = store.head()
            with store.batch(f"Forget what June read from {source} items", sources=[source], change=change):
                for item_id in item_ids:
                    self._forget(source, item_id, scrub=source in READ_BY_JUNE, derived=True, own=False, taken=taken)
            self._save(self._made_path, self._made)
            if store.head() != before:
                self.wiki.index.rebuild(store.pages(), store.head())
        return taken

    def restore_notes(self, notes: dict) -> None:
        """Put back the notes ``drop_derived`` returned, after its wiki change was undone."""
        with self._lock:
            for key, entries in notes.items():
                self._made.setdefault(key, entries)
            self._save(self._made_path, self._made)

    def _page(self, kind: str, title: str, summary: str = ""):
        """The page with this title, made if there is none. A summary given here is June's own words about your
        data ("Your reminders, done or not.", a contact's birthday)."""
        store = self.wiki.store
        title, summary = clean(title, 80), clean(summary, 300).lstrip("#").strip()
        if not title:
            raise PageFormatError("no name to make a page from")
        page_id = store.id_of(title)
        if page_id is None:
            return store.create(kind, title, summary=summary, origin=SUMMARY_ORIGIN)
        return store.peek(page_id)  # for reading: a copy of a page of thousands of facts is most of what an import costs

    def _fact(self, key: str, page_id: str, text: str, day: dt.date | None, source: Source, at, origin: str) -> None:
        if self._queue is not None:  # in an import batch: kept until the end, then written with the page's others
            if at:
                self._sources.append((source.id, source.kind, source.title, iso(at)))
            kept_source = Source(kind=source.kind, id=source.id, title=clean(source.title, 80) or source.kind.title())
            words = _fact_text(text)
            # What the page will hold is checked now, so a fact that can't be written fails alone, with its item
            # (``_take_each`` puts that item back), not later with the page and everything else on it.
            check_fact(Fact(id="fact_check", date=day or dt.date.today(), text=words, set_by="june", source=kept_source, origin=origin))
            self._queue.append((key, page_id, {"text": words, "date": day, "source": kept_source, "origin": origin}))
            self._queued.add(key)
            return
        if at:
            self.wiki.index.remember_source(source.id, source.kind, source.title, iso(at))
        source = Source(kind=source.kind, id=source.id, title=clean(source.title, 80) or source.kind.title())
        try:
            fact = self.wiki.store.add_fact(page_id, _fact_text(text), date=day, source=source, origin=origin)
        except (Removed, StaysPersonal):
            return  # you took these words out in the review list, or they stay personal: sent again, they stay out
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
            self.wiki.store.set_summary(page.id, summary, origin=SUMMARY_ORIGIN)
        if page.summary_by != "you":
            kept = self._made.setdefault("_contacts", [])  # pages whose summary came from your contacts
            if page.id not in kept:
                kept.append(page.id)

    def _event(self, key: str, title: str, item: IngestItem) -> None:
        if not title:
            return
        # No model reads an event first: a title that says what a visit is for is filed as a plain word, and a place
        # that says it is left out (``memory/personal.py``).
        title = plain_title(title, PLAIN_EVENT)
        source = Source(kind="calendar", id=_source_id("calendar", item.id), title=title)
        day = _day(item)
        named = [clean(p, 80) for p in item.people or [] if _LOOKS_LIKE_A_NAME.match(clean(p, 80))]
        place = plain_title(clean((item.place or "").splitlines()[0] if item.place else "", 80), "")
        homes, people, where = [], [], ""
        for name, kind in [*((name, "person") for name in named), *([(place, "place")] if place else [])]:
            try:
                homes.append(self._page(kind, name).id)
            except StaysPersonal:
                continue  # a name June may not write down is left out of the fact as well
            if kind == "person":
                people.append(name)
            else:
                where = name
        if not homes:
            homes.append(self._page("project", CALENDAR_PAGE, "Events from your calendar.").id)
        with_whom = f" with {', '.join(people)}" if people else ""
        at_where = f" at {where}" if where else ""
        for page_id in dict.fromkeys(homes):
            self._fact(key, page_id, f"{title}{with_whom}{at_where}", day, source, item.at, EVENT_ORIGIN)

    def _reminder(self, key: str, title: str, item: IngestItem) -> None:
        if not title:
            return
        title = plain_title(title, PLAIN_REMINDER)  # no model reads it first: see ``_event``
        done = bool((item.data or {}).get("done"))
        source = Source(kind="task", id=_source_id("reminders", item.id), title=title)
        page = self._page("project", REMINDERS_PAGE, "Your reminders, done or not.")
        text = f"{title} (done)" if done else title
        self._fact(key, page.id, text, _day(item), source, item.at, REMINDER_ORIGIN)


def safe_take(importer: Importer | None, source: str, items: list[IngestItem]) -> None:
    """Bring items in, logging rather than failing the request if the wiki refuses."""
    if importer is None:
        return
    try:
        changed = importer.take(source, items)
        log.info("Imported %d %s items: %d pages changed", len(items), source, changed)
    except WikiError as problem:
        log.warning("Import of %s items stopped: %s", source, problem)
