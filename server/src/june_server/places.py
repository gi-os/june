"""Places: where each place page stands, and the clean-up to one page per place (``june places``).

``observe`` reads the photos and visits the phone sent and says, for each place page, how many there are, when
the newest was and where they stand (``GET /map/places`` uses it). The same reading drives the clean-up:

- ``june places plan`` looks and prints counts, nothing else. It writes the plan (page and fact ids, no names or
  coordinates) to a file in the data folder.
- ``june places apply`` makes what the plan says, as one wiki change: the per-day photo and visit facts and the
  facts a model wrote about plain photo groups become one count fact per place, and pages for the same place
  are merged. Pages that hold your own words are left alone.
- ``june places undo`` takes that one change back, and the importer's notes with it.

Nothing here runs by itself, on upgrade or in the background. The photos and visits themselves
(``import/*.json``) are never touched, so every count can be made again.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import math
import re
import secrets
import shlex
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import clock
from .importer import PLACED, Importer, _local, clean
from .memory.store import NoSuchFact, NoSuchPage, OwnersWord, UndoConflict, WikiError

PLACED_SOURCES = PLACED  # photos and visits
MOST_PLACES = 1000

# Two pages are the same place only when their names agree (see ``same_name``), they are in the same city, and
# their spots are no further apart than this. Never on distance alone.
MERGE_WITHIN_METERS = 300

PLAN_VERSION = 1
PLAN_FILE = "places-plan.json"
APPLIED_FILE = "places-applied.json"  # what undo needs: kept apart, so planning again can't lose it
LOCK_FILE = ".server.lock"  # held by a running June for as long as she runs

_LEGACY_GROUP = re.compile(r"^group:(photos|location)@(.*)@(\d{4}-\d{2}-\d{2})$")  # one fact per place and day
_PLAIN_PHOTO_TITLE = "Photos at "  # the title the worker gives the source of a fact it wrote from a group of photos


# --- who has the data folder ----------------------------------------------------------------------------------


def hold_data_folder(data_dir: Path):
    """June takes this lock when she starts and keeps it until she stops. ``apply`` and ``undo`` need it, so they can
    never run next to her, whatever port she listens on. Returns the open file (keep it), or None when someone else
    holds it (a second June on the same folder, or a clean-up in progress)."""
    try:
        import fcntl

        folder = Path(data_dir) / "mine"
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / LOCK_FILE, "a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle
    except (ImportError, OSError):
        return None


# --- reading ------------------------------------------------------------------------------------------------


def _moment(raw) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        return None
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment


def spot_of(data) -> tuple[float, float] | None:
    """(lat, lon) from an item's ``data``, rounded to three decimals, or None when it has none that make sense."""
    if not isinstance(data, dict):
        return None
    lat, lon = data.get("lat"), data.get("lon")
    for value in (lat, lon):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return round(lat, 3), round(lon, 3)


@dataclass
class Seen:
    """What the phone sent about one place page."""

    page: object
    count: int = 0
    last: dt.datetime | None = None
    spots: dict[tuple[float, float], int] = field(default_factory=dict)

    @property
    def spot(self) -> tuple[float, float] | None:
        """The spot most of its photos and visits share (the more northern, then eastern, one on a tie)."""
        return max(self.spots.items(), key=lambda s: (s[1], s[0]))[0] if self.spots else None


def observe(importer: Importer, store) -> dict[str, Seen]:
    """The place pages the phone's named photos and visits lead to, by page id.

    A name leads to the page the wiki finds for it (a merged page's old title is an alias of the new one, so both
    count together). A page that isn't a place page (a project with the same title) is not a place. An item with
    no time isn't counted: it makes no fact either."""
    pages: dict[str, object] = {}  # a name's page, looked up once
    found: dict[str, Seen] = {}
    for source in PLACED_SOURCES:
        for item in importer.items(source).values():
            name = clean(item.get("place"), 80)
            moment = _moment(item.get("at"))
            if not name or moment is None:
                continue
            if name not in pages:
                page = store.find(name)
                pages[name] = page if page is not None and page.kind == "place" else None
            page = pages[name]
            if page is None:
                continue
            here = found.setdefault(page.id, Seen(page))
            here.count += 1
            here.last = moment if here.last is None else max(here.last, moment)
            spot = spot_of(item.get("data"))
            if spot is not None:
                here.spots[spot] = here.spots.get(spot, 0) + 1
    return found


def meters_between(one: tuple[float, float], other: tuple[float, float]) -> float:
    """The distance on the ground between two (lat, lon) spots, in meters (haversine)."""
    (lat1, lon1), (lat2, lon2) = (tuple(math.radians(v) for v in spot) for spot in (one, other))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def split_name(title: str) -> tuple[str, str]:
    """"Corner Cafe, Brooklyn" -> ("Corner Cafe", "Brooklyn"): the phone names a spot "name, city". No city is ""."""
    name, comma, city = title.rpartition(",")
    return (name.strip(), city.strip()) if comma else (title.strip(), "")


def folded(text: str) -> str:
    """Case, accents, punctuation, spaces and a leading "the" folded away, so "The Café" and "cafe" agree.
    Letters, numbers and the marks that are part of a letter's spelling stay in every script: a Japanese name is not
    an empty one, and a Devanagari vowel sign is not punctuation. Only an accent on a Latin letter is dropped."""
    plain = unicodedata.normalize("NFKD", text).casefold()
    kept: list[str] = []
    for ch in plain:
        kind = unicodedata.category(ch)
        if kind[0] == "M":
            base = kept[-1] if kept and kept[-1] != " " else ""
            if base and base.isascii():
                continue  # an accent on a Latin letter ("é" is "e" and an accent)
            kept.append(ch)
        elif kind[0] in "LN":
            kept.append(ch)
        else:
            kept.append(" ")  # punctuation, symbols, spaces, "_"
    plain = " ".join("".join(kept).split())
    return plain[4:] if plain.startswith("the ") else plain


def owner_words(page) -> bool:
    """Whether the page holds something you wrote: a summary, or a fact you set."""
    return bool(page.summary and page.summary_by == "you") or any(fact.set_by == "you" for fact in page.facts)


# --- the plan -----------------------------------------------------------------------------------------------


@dataclass
class Plan:
    collapse: list[dict] = field(default_factory=list)  # {"page", "importer": [fact ids], "model": [fact ids]}
    merges: list[dict] = field(default_factory=list)  # {"keep": page id, "drop": page id}
    skipped: list[str] = field(default_factory=list)  # page ids that hold your words
    places: int = 0

    def steps(self) -> dict:
        return {
            "collapse": sorted(self.collapse, key=lambda step: step["page"]),
            "merges": sorted(self.merges, key=lambda step: (step["keep"], step["drop"])),
            "skipped": sorted(self.skipped),
        }

    def counts(self) -> dict[str, int]:
        return {
            "places": self.places,
            "pages_to_collapse": len(self.collapse),
            "per_day_facts": sum(len(step["importer"]) for step in self.collapse),
            "model_facts": sum(len(step["model"]) for step in self.collapse),
            "merge_pages": len(self.merges),
            "merge_groups": len({step["keep"] for step in self.merges}),
            "skipped": len(self.skipped),
        }


def calendar_days(importer: Importer) -> set[dt.date]:
    """The days with something on the calendar: a photo group of such a day gets a model's reading."""
    days = set()
    for item in importer.items("calendar").values():
        moment = _local(item.get("at"))
        if moment is not None:
            days.add(moment.date())
    return days


def _fact_on(store, page_id: str, fact_id: str):
    try:
        return next((f for f in store.get(page_id).facts if f.id == fact_id), None)
    except NoSuchPage:
        return None


def make_plan(importer: Importer, store, *, days_with_events: set[dt.date] | None = None) -> Plan:
    """What the clean-up would change. Reads, never writes."""
    days_with_events = calendar_days(importer) if days_with_events is None else days_with_events
    seen = observe(importer, store)
    plan = Plan(places=len(seen))
    made = importer._made

    # 1. The facts to collapse, by page: the importer's fact for each place and day, and the facts a model wrote
    # about a group of photos with nothing on the calendar that day.
    per_day: dict[str, list[str]] = {}
    for key, entries in made.items():
        if _LEGACY_GROUP.match(key) and isinstance(entries, list):
            for page_id, fact_id in entries:
                if _fact_on(store, page_id, fact_id) is not None:
                    per_day.setdefault(page_id, []).append(fact_id)
    model: dict[str, list[str]] = {}
    for key, entries in made.items():
        if key.startswith("~photos:") and isinstance(entries, list):
            for page_id, fact_id in entries:
                try:
                    page = store.get(page_id)
                except NoSuchPage:
                    continue
                fact = next((f for f in page.facts if f.id == fact_id), None)
                plain = (
                    fact is not None
                    and page.kind == "place"
                    and fact.set_by != "you"
                    and fact.source is not None
                    and fact.source.kind == "photo"
                    and fact.source.title.startswith(_PLAIN_PHOTO_TITLE)
                    and fact.date not in days_with_events
                )
                if plain:
                    model.setdefault(page_id, []).append(fact_id)
    skipped = set()
    for page_id in sorted({*per_day, *model}):
        try:
            page = store.get(page_id)
        except NoSuchPage:
            continue
        if owner_words(page):
            skipped.add(page_id)
            continue
        plan.collapse.append({"page": page_id, "importer": sorted(set(per_day.get(page_id, []))), "model": sorted(set(model.get(page_id, [])))})

    # 2. Pages for the same place: the same city, the same name once folded, and spots close together.
    groups: dict[tuple[str, str], list[Seen]] = {}
    for here in seen.values():
        name, city = split_name(here.page.title)
        if folded(city) and folded(name) and here.spot is not None and here.page.id not in skipped:  # no name or city, no match
            if owner_words(here.page):
                skipped.add(here.page.id)
            else:
                groups.setdefault((folded(city), folded(name)), []).append(here)
    for group in groups.values():
        # The same name can be several places in one city. Take the busiest page left as an anchor, fold in the
        # pages within reach of it, and go on with the rest: a chain of neighbors never pulls in a far page.
        left = sorted(group, key=lambda here: (-here.count, here.page.title))
        while left:
            keep, left = left[0], left[1:]
            near = [other for other in left if meters_between(keep.spot, other.spot) <= MERGE_WITHIN_METERS]
            plan.merges += [{"keep": keep.page.id, "drop": other.page.id} for other in near]
            left = [other for other in left if other not in near]
    plan.skipped = sorted(skipped)
    return plan


def say_counts(plan: Plan, say: Callable[[str], None]) -> None:
    n = plan.counts()
    say(f"Places with a page: {n['places']}")
    say(f"Pages whose per-day facts become one count: {n['pages_to_collapse']}")
    say(f"  per-day photo and visit facts to remove: {n['per_day_facts']}")
    say(f"  facts a model wrote about plain photo groups to remove: {n['model_facts']}")
    say(f"Pages that would be merged into another: {n['merge_pages']} (in {n['merge_groups']} places)")
    say(f"  a merge needs the same city, the same name once folded, and spots within {MERGE_WITHIN_METERS} m")
    say(f"Pages left alone because they hold your own words: {n['skipped']}")


# --- apply and undo -----------------------------------------------------------------------------------------


class PlacesError(Exception):
    """Something the owner should read: the plan is stale, it was applied already, or an undo can't be clean."""


class StuckRecord(PlacesError):
    """An apply that stopped part way, after its wiki change, and whose change later edits built on: it can't be rolled
    back, so only ``retire`` gets out (it keeps the wiki and the notes as they are)."""


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise PlacesError(f"Can't read the plan file {path.name}. Run june places plan first.") from None


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(value, indent=1))
    scratch.chmod(0o600)  # page ids only, but it is about your places: for you alone
    scratch.replace(path)


def applied_path(importer: Importer) -> Path:
    """Where what ``undo`` needs is kept: in the wiki's own data folder, whatever plan file was used."""
    return importer._made_path.with_name(APPLIED_FILE)


def write_plan(importer: Importer, store, path: Path) -> Plan:
    plan = make_plan(importer, store)
    _write(path, {"version": PLAN_VERSION, "created": clock.now().isoformat(timespec="seconds"), "merge_meters": MERGE_WITHIN_METERS, "steps": plan.steps(), "counts": plan.counts()})
    return plan


def _diff(before: dict, after: dict) -> dict:
    """What changed in the importer's notes, so an undo puts back only that (the notes may have moved on since)."""
    counts_before, counts_after = before.get("_counts") or {}, after.get("_counts") or {}
    return {
        "set": {k: v for k, v in before.items() if k != "_counts" and after.get(k) != v},
        "unset": [k for k in after if k != "_counts" and k not in before],
        "counts_set": {k: v for k, v in counts_before.items() if counts_after.get(k) != v},
        "counts_unset": [k for k in counts_after if k not in counts_before],
    }


def settle(importer: Importer, store, index=None) -> bool:
    """Roll back an ``apply`` that was interrupted. It writes its record before it changes anything, so a record still
    marked pending means it stopped part way: the wiki change (if it was made) is reverted and the importer's notes
    go back as they were. Returns whether there was anything to roll back."""
    done = applied_path(importer)
    if not done.exists():
        return False
    with importer._lock:
        record = _read(done)
        if record.get("state") != "pending" or record.get("undone"):
            return False
        try:
            if store.commits_of(record["change"]):
                store.undo(record["change"])
        except WikiError as problem:
            raise StuckRecord(
                f"An earlier apply was interrupted after it changed the wiki, and it can't be rolled back cleanly: {problem}. "
                "Nothing was changed. To keep the wiki and the notes as they are and clear the record, run june places retire; "
                "then june places plan and june places apply finish the job."
            ) from None
        importer._made.clear()
        importer._made.update(record["before"])
        importer._save(importer._made_path, importer._made)
        if index is not None:
            index.rebuild(store.pages(), store.head())
        done.unlink()
    return True


def apply(importer: Importer, store, path: Path, *, index=None) -> dict[str, int]:
    """Make what the plan file says, as one wiki change. Stopped at any point (an error, a power cut), it leaves
    either nothing changed or a record that the next ``apply`` or ``undo`` rolls back."""
    record = _read(path)
    settle(importer, store, index)
    done = applied_path(importer)
    if done.exists() and not _read(done).get("undone"):
        raise PlacesError("A clean-up was applied and not undone. Undo it first (june places undo), or keep it and drop its undo record (june places retire).")
    with importer._lock:
        plan = make_plan(importer, store)
        if plan.steps() != record.get("steps"):
            raise PlacesError("The wiki or the phone's photos changed since this plan was made. Run june places plan again.")
        before = copy.deepcopy(importer._made)
        head = store.head()
        change = f"chg_places_{secrets.token_hex(4)}"
        removed = 0
        at = clock.now().isoformat(timespec="seconds")
        # The record goes first, with the notes as they are: from here on an interruption leaves something to roll back.
        _write(done, {"version": PLAN_VERSION, "at": at, "change": change, "state": "pending", "before": before, "undone": False})
        try:
            with store.batch("Collapse place pages to one count each", change=change):
                for step in plan.collapse:
                    for fact_id in [*step["importer"], *step["model"]]:
                        try:
                            store.remove_fact(step["page"], fact_id, change=change)
                            removed += 1
                        except (NoSuchPage, NoSuchFact, OwnersWord):
                            continue
                    _forget_notes(importer, step)
                for merge in plan.merges:
                    _, moved = store.merge(merge["keep"], merge["drop"], change=change)
                    importer._refile(dict.fromkeys(moved, merge["keep"]))
                importer._made["_places_mode"] = {"one_page": True}
                for source in PLACED_SOURCES:
                    importer._places(source, importer.items(source))
        except Exception:
            # The wiki was put back by the batch: so are the notes, and the record has nothing to say.
            importer._made.clear()
            importer._made.update(before)
            done.unlink(missing_ok=True)
            raise
        notes = _diff(before, importer._made)
        committed = store.head() != head
        if not committed and not any(notes.values()):
            # Nothing at all changed: there is nothing to take back, so there is no record.
            importer._made.clear()
            importer._made.update(before)
            done.unlink(missing_ok=True)
            return {**plan.counts(), "removed": 0, "changed": False}
        importer._save(importer._made_path, importer._made)
        if committed and index is not None:
            index.rebuild(store.pages(), store.head())
        # With no page changed there is no wiki change to revert: the record then holds the importer's notes alone
        # (the switch to one count per place), and undo puts those back.
        _write(done, {"version": PLAN_VERSION, "at": at, "change": change if committed else None, "notes": notes, "undone": False})
    return {**plan.counts(), "removed": removed, "changed": True, "pages_changed": committed}


def _forget_notes(importer: Importer, step: dict) -> None:
    """The importer's notes of the facts a step removed, so it doesn't try to remove them again."""
    gone = {*step["importer"], *step["model"]}
    made = importer._made
    for key in [k for k in made if _LEGACY_GROUP.match(k)]:
        if made[key] and made[key][0][0] == step["page"]:
            made.pop(key)
            (made.get("_counts") or {}).pop(key.removeprefix("group:"), None)
    for key in [k for k in made if k.startswith("~photos:")]:
        made[key] = [entry for entry in made[key] if not (entry[0] == step["page"] and entry[1] in gone)]
        if not made[key]:
            made.pop(key)


def undo(importer: Importer, store, *, index=None) -> None:
    """Take the apply back: its one wiki change, and the importer's notes as they were. Stops, changing nothing,
    when later changes built on it."""
    settle(importer, store, index)
    done = applied_path(importer)
    if not done.exists():
        raise PlacesError("There is nothing to undo.")
    applied = _read(done)
    if applied.get("undone"):
        raise PlacesError("There is nothing to undo.")
    with importer._lock:
        try:
            if applied.get("change"):
                store.undo(applied["change"])
        except UndoConflict as problem:
            raise PlacesError(f"Can't undo cleanly: {problem}. Nothing was changed. To keep the clean-up and drop this undo record, run june places retire.") from None
        except WikiError as problem:
            raise PlacesError(f"Can't undo: {problem}. Nothing was changed. To keep the clean-up and drop this undo record, run june places retire.") from None
        notes, made = applied["notes"], importer._made
        for key in notes["unset"]:
            made.pop(key, None)
        made.update(notes["set"])
        counts = made.setdefault("_counts", {})
        for key in notes["counts_unset"]:
            counts.pop(key, None)
        counts.update(notes["counts_set"])
        importer._save(importer._made_path, made)
        if index is not None:
            index.rebuild(store.pages(), store.head())
        applied["undone"] = True
        _write(done, applied)


def _pending(importer: Importer) -> bool:
    done = applied_path(importer)
    try:
        return done.exists() and _read(done).get("state") == "pending" and not _read(done).get("undone")
    except PlacesError:
        return False


def retire(importer: Importer, store=None) -> str:
    """Drop the undo record without reverting any page.

    For a clean-up that can no longer be undone cleanly (later edits changed what it did), so that a new plan can be
    applied: returns ``"kept"``. For an apply that stopped part way: the rollback is tried first and returns
    ``"rolled back"`` when it is clean; when later changes built on it, the wiki and the notes stay as they are, the
    record goes, and it returns ``"stopped part way"``. ``plan`` and ``apply`` then finish from what is there."""
    if store is not None:
        try:
            if settle(importer, store):
                return "rolled back"
        except StuckRecord:
            with importer._lock:
                record = _read(applied_path(importer))
                record.pop("before", None)  # the notes as they were: not needed once nothing will be rolled back
                record["undone"], record["retired"] = True, True
                _write(applied_path(importer), record)
            return "stopped part way"
    done = applied_path(importer)
    if not done.exists() or _read(done).get("undone"):
        raise PlacesError("There is nothing to retire.")
    with importer._lock:
        record = _read(done)
        record["undone"], record["retired"] = True, True
        _write(done, record)
    return "kept"


# --- the command --------------------------------------------------------------------------------------------


class _NoIndex:
    """June's search index is built again when she starts and sees the wiki moved on (as for ``june memory``)."""

    def rebuild(self, *args) -> None:
        pass

    def remember_source(self, *args) -> None:
        pass


def _open(args):
    from types import SimpleNamespace

    from .devices import data_folder
    from .home import load_view, resolve_config
    from .memory.store import WikiStore

    found = resolve_config(args.config)
    view = load_view(found) if found is not None and found.is_file() else None
    folder = data_folder(view, args.data_dir) if (view is not None or args.data_dir) else Path.cwd() / "data"
    mine = folder / "mine"
    if not (mine / "wiki" / ".git").is_dir():
        raise SystemExit(f"june places: there is no wiki in {mine}. Start June once, or point at it with --data-dir.")
    store = WikiStore(mine / "wiki")
    importer = Importer(folder, SimpleNamespace(store=store, index=_NoIndex()))
    return importer, store, folder


def _with_flags(text: str, flags: str) -> str:
    """A command named in a message, with the settings this one was run with: it must reach the same wiki."""
    return re.sub(r"june places (?=(?:plan|apply|undo|retire)\b)", lambda _: f"june places{flags} ", text)


def run(argv: list[str], say: Callable[[str], None] = print, lock: Callable = hold_data_folder) -> int:
    """``june places plan``, ``june places apply [plan file]``, ``june places undo`` and ``june places retire``."""
    parser = argparse.ArgumentParser(
        prog="june places",
        description="One page per place, with a count. plan only looks; apply and undo change your wiki, with June stopped.",
    )
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it is not where the settings say")
    parser.add_argument("action", choices=("plan", "apply", "undo", "retire"))
    parser.add_argument("plan_file", nargs="?", type=Path, help=f"plan and apply: the plan file (default: {PLAN_FILE} in the data folder)")
    args = parser.parse_args(argv)
    if args.action in ("undo", "retire") and args.plan_file is not None:
        parser.error(f"{args.action} takes no file: what it needs is kept in the data folder")
    importer, store, folder = _open(args)
    path = args.plan_file or folder / "mine" / PLAN_FILE
    # The commands this one tells you to run next, with the same settings and plan file as this one.
    flags = "".join(f" {flag} {shlex.quote(str(value))}" for flag, value in (("--config", args.config), ("--data-dir", args.data_dir)) if value)
    named = f" {shlex.quote(str(args.plan_file))}" if args.plan_file else ""
    held = None
    if args.action != "plan":
        held = lock(folder)  # the lock June holds while she runs, on whatever port
        if held is None:
            say(f"June is running (or a clean-up is). Stop her first (june stop), then run june places{flags} {args.action} again, then june start.")
            return 1
    try:
        if held is not None and args.action != "retire" and settle(importer, store):  # retire does this itself, and has a way out
            say("An earlier apply was interrupted before it finished. It has been rolled back: the pages and notes are as they were.")
            if args.action == "undo":
                return 0
        if args.action == "plan":
            if _pending(importer):
                say(f"An earlier apply was interrupted. Stop June and run june places{flags} undo to roll it back before anything else. If that refuses, june places{flags} retire keeps everything as it is and clears the record.")
            plan = write_plan(importer, store, path)
            say_counts(plan, say)
            say(f"Nothing was changed. The plan is in {path}. It holds page and fact ids only; keep it out of the repository.")
            say(f"To make it: june stop, june places{flags} apply{named}, june start. To take it back: june stop, june places{flags} undo, june start.")
        elif args.action == "apply":
            result = apply(importer, store, path)
            if not result["changed"]:
                say("Nothing to change: no page has per-day facts or a duplicate to merge. Nothing was applied, and there is nothing to undo.")
            elif not result["pages_changed"]:
                say("No page needed changing. New photos and visits now make one count per place.")
                say(f"Take it back (June stopped): june places{flags} undo")
            else:
                say(f"Done. Removed {result['removed']} facts, merged {result['merge_pages']} pages, left {result['skipped']} alone.")
                say(f"Take it back (June stopped): june places{flags} undo")
        elif args.action == "retire":
            if _pending(importer):
                say("An earlier apply stopped part way. If it can be rolled back cleanly, retire does that. If later changes built on it, retire keeps the wiki and the notes as they are, drops the record, and leaves nothing to undo.")
            how = retire(importer, store)
            if how == "rolled back":
                say("The earlier apply was rolled back: the pages and notes are as they were.")
            elif how == "stopped part way":
                say("It can't be rolled back, since later changes built on it. Nothing was changed: the wiki and the notes are as they are, and the record is gone.")
                say(f"To finish: june places{flags} plan, then june places{flags} apply.")
            else:
                say("Done. The clean-up stays as it is, and it can no longer be undone with june places undo.")
        else:
            undo(importer, store)
            say("Undone. The pages and facts are back as they were.")
    except PlacesError as problem:
        say(_with_flags(str(problem), flags))
        return 1
    finally:
        if held is not None and hasattr(held, "close"):
            held.close()
    return 0
