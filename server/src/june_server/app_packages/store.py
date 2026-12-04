"""Installed app packages on disk: the files, the install record, accounts, keys, state, cache and old versions.

```
<data_dir>/packages/                      mode 700
  app_3f2a91c4/
    package/       the installed files, as the digest names them
    app.json       the install record (``Record``)
    state.json     the view's own data
    cache/<account id>.json   what the background fetched, per account (cache/app.json with none)
    versions/      the last two packages, for roll back
  .keys/app_3f2a91c4/<account id>   the real tokens, mode 600. Never in a room, never returned by a route
  .removed/        removed apps, kept 7 days for Undo
  .pending/        packages waiting for their install card's answer, copied so the source can't change under it
  did.jsonl        What June Did lines for apps (contract ``Activity``)
```

This is beside the 0.9 apps' ``<data_dir>/apps/`` (PR 120), not inside it, so neither store reads the other's
folders. When both are on main they can share one list.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import clock
from .manifest import Manifest, Package, parse

log = logging.getLogger("june.app_packages")

INSTALL_ID = re.compile(r"^(app_[0-9a-f]{8}|con_[a-z0-9]{1,20})$")
ACCOUNT = re.compile(r"^[a-z0-9_]{1,16}-[0-9]{1,3}$")
KEEP_REMOVED = dt.timedelta(days=7)
KEEP_VERSIONS = 2
KEEP_DID = dt.timedelta(days=90)
MOST_STATE = 256 * 1024
MOST_CACHE = 1024 * 1024
MODES = ("read_only", "ask")
# What an update changes in the install record, and so what a failed update puts back. Nothing the owner sets.
UPDATE_FIELDS = ("name", "version", "digest", "reviewed", "reach", "hosts", "pins", "tool_defs", "held", "held_was", "review_id",
                 "review_pins", "updated_at")  # fmt: skip



def _key(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(n) for n in version.split("."))
    except ValueError:
        return ()

@dataclass
class AccountRecord:
    id: str  # card-1
    kind: str  # the manifest's account id
    label: str
    mode: str = "read_only"
    status: str = "needs_sign_in"  # on, connecting, needs_sign_in, error
    stand_in: str = ""
    token_can_write: bool = False
    detail: str = ""
    made_at: str = ""

    def api(self) -> dict:
        out = {"id": self.id, "kind": self.kind, "label": self.label, "mode": self.mode, "status": self.status}
        if self.detail:
            out["detail"] = self.detail
        if self.token_can_write:
            out["token_can_write"] = True
        return out


@dataclass
class Record:
    install_id: str
    package_id: str
    name: str
    version: str
    digest: str
    origin: str  # june, catalog or outside
    installed_at: str
    updated_at: str
    reviewed: str = ""
    mode: str = "ask"  # the app's own; each account has one too, and the stricter wins
    paused: bool = False
    paused_by: str = ""  # you or june
    paused_why: str = ""
    notes_muted: bool = False
    settings: dict = field(default_factory=dict)
    hosts: list[str] = field(default_factory=list)  # the hosts the owner approved
    pins: dict = field(default_factory=dict)  # tool name -> SHA-256 of what it said at install
    tool_defs: dict = field(default_factory=dict)  # tool name -> {description, input_schema, hints}, as pinned
    held: list[str] = field(default_factory=list)  # tools whose description changed: not used until approved
    held_was: dict = field(default_factory=dict)  # what each held tool said before, for its card
    review_id: str = ""  # the card for the held tools
    review_pins: dict = field(default_factory=dict)  # what the held tools said when that card was made
    accounts: list[AccountRecord] = field(default_factory=list)
    accounts_made: int = 0  # account ids count up from this and are never used again
    links: list = field(default_factory=list)  # links from its notes (acting.Link, as dicts)
    denials: list = field(default_factory=list)  # when proposals from its notes were denied, the last 7 days
    note_proposals: list = field(default_factory=lambda: ["", 0])  # [day, proposals from its notes that day]
    reach: dict = field(default_factory=dict)
    runs: list = field(default_factory=lambda: ["", 0])  # [day, background runs that day]
    last_run: str = ""
    problem: str = ""
    skipped: str = ""  # a catalog version the owner rolled back from: the catalog sync doesn't put it in again by itself
    installing: bool = False  # saved while an install's first runs go: one still set at start was cut off (``clear_leftovers``)

    def account(self, account_id: str) -> AccountRecord | None:
        return next((account for account in self.accounts if account.id == account_id), None)

    def by_label(self, label: str) -> AccountRecord | None:
        """The one account with this label (or id). None when none or several match."""
        wanted = str(label or "").strip().lower()
        found = [a for a in self.accounts if a.label.lower() == wanted]  # labels first: they are what the model is offered
        if found:
            return found[0] if len(found) == 1 else None
        return self.account(wanted)


def mode_of(record: Record, account: AccountRecord | None) -> str:
    """The stricter of the app's mode and the account's."""
    if record.mode == "read_only" or (account is not None and account.mode == "read_only"):
        return "read_only"
    return "ask"


def _write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(scratch, mode)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def _clear(path: Path) -> bool:
    """Remove a folder with what it holds, or a file or a link (never what a link points to). Whether it's gone."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink()
    return not os.path.lexists(path)


def _copy_package(package: Package, into: Path) -> None:
    """Exactly the files the digest names, as plain files: mode 600, or 700 where the package's was 755."""
    if into.exists():
        shutil.rmtree(into)
    into.mkdir(parents=True, mode=0o700)
    for file in package.files:
        target = into / file.path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = (package.folder / file.path).read_bytes()
        with open(target, "wb") as handle:
            handle.write(data)
        os.chmod(target, 0o700 if file.mode == "755" else 0o600)
    if not (into / "app.toml").is_file():
        raise ValueError("The package has no app.toml")


class Store:
    """The installed packages. Thread-safe: routes run in worker threads, runs in the event loop."""

    def __init__(self, root: Path, *, now=clock.now) -> None:
        self.root = root
        self._now = now
        self._lock = threading.RLock()
        # What June Did's own log (``ActivityLog.record``, set by State): each item here goes there too.
        self.publish: Callable[[dict], str | None] | None = None

    def _ready(self) -> None:
        """The folder, made the first time something is written (a server with no apps makes none)."""
        if not self.root.is_dir():
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):
                os.chmod(self.root, 0o700)

    # --- records ---

    def folder(self, install_id: str) -> Path:
        if not INSTALL_ID.match(install_id or ""):
            raise KeyError(install_id)
        return self.root / install_id

    def ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(path.name for path in self.root.iterdir() if INSTALL_ID.match(path.name) and (path / "app.json").is_file())

    def has(self, install_id: str) -> bool:
        """Whether the app is installed now. A run that ends after the app was removed keeps nothing (its state, cache
        and view are dropped): its writes would make a folder no record owns."""
        return bool(INSTALL_ID.match(install_id)) and (self.folder(install_id) / "app.json").is_file()

    def get(self, install_id: str) -> Record:
        """Raises KeyError for an unknown app, and for an ``app.json`` that isn't a record (``[]``, ``{}``, a bad field)."""
        path = self.folder(install_id) / "app.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise KeyError(install_id) from None
        if not isinstance(raw, dict):
            raise KeyError(install_id)
        try:
            accounts = [AccountRecord(**{k: v for k, v in item.items() if k in AccountRecord.__dataclass_fields__}) for item in raw.pop("accounts", [])]
            return Record(**{k: v for k, v in raw.items() if k in Record.__dataclass_fields__}, accounts=accounts)
        except (TypeError, AttributeError):
            raise KeyError(install_id) from None

    def all(self) -> list[Record]:
        found = []
        for install_id in self.ids():
            with contextlib.suppress(KeyError):
                found.append(self.get(install_id))
        return sorted(found, key=lambda record: record.updated_at, reverse=True)

    def save(self, record: Record) -> None:
        with self._lock:
            _write(self.folder(record.install_id) / "app.json", json.dumps(asdict(record), indent=2, sort_keys=True) + "\n")

    def by_package(self, package_id: str) -> Record | None:
        return next((record for record in self.all() if record.package_id == package_id), None)

    def manifest(self, record: Record) -> Manifest:
        """The installed manifest, read again from the installed files."""
        text = (self.folder(record.install_id) / "package" / "app.toml").read_text(encoding="utf-8")
        files = {path.relative_to(self.package_dir(record.install_id)).as_posix() for path in self.package_dir(record.install_id).rglob("*") if path.is_file()}
        return parse(text, trusted=record.origin in ("june", "catalog"), files=files)

    def package_dir(self, install_id: str) -> Path:
        return self.folder(install_id) / "package"

    # --- install, update, remove ---

    def install(self, package: Package, record: Record) -> Record:
        with self._lock:
            self._ready()
            folder = self.folder(record.install_id)
            if folder.exists():
                raise FileExistsError(record.install_id)
            folder.mkdir(mode=0o700)
            try:
                _copy_package(package, folder / "package")
                (folder / "cache").mkdir(mode=0o700)
                self.save(record)
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
        return record

    def replace(self, record: Record, package: Package) -> Path:
        """Put a new version in place, keeping the old one (and its record) in ``versions/``. Returns where the old one
        is kept. Older versions are pruned only by ``settle``, once the new one is known to work, so a failed update
        (``undo_replace``) costs no saved version."""
        with self._lock:
            folder = self.folder(record.install_id)
            versions = folder / "versions"
            versions.mkdir(exist_ok=True, mode=0o700)
            old = self.get(record.install_id)
            keep = versions / f"{self._now().strftime('%Y%m%d%H%M%S')}-{old.version}"
            shutil.copytree(folder / "package", keep / "package")
            _write(keep / "app.json", json.dumps(asdict(old), indent=2, sort_keys=True) + "\n")
            staged = folder / ".package.new"
            _copy_package(package, staged)
            shutil.rmtree(folder / "package")
            staged.rename(folder / "package")
            self.save(record)
            return keep

    def settle(self, install_id: str) -> None:
        """The new version works: keep the last two old ones for roll back, and let the rest go."""
        with self._lock:
            versions = self.folder(install_id) / "versions"
            kept = sorted(versions.iterdir()) if versions.is_dir() else []
            for extra in kept[:-KEEP_VERSIONS]:
                shutil.rmtree(extra, ignore_errors=True)

    def undo_replace(self, install_id: str, keep: Path) -> Record:
        """A new version that didn't work: the old package back, and only what the update itself changed in the record
        (its version, digest, reach, hosts and tools). What the owner did meanwhile (a pause, settings, an account or a
        link removed) stays as they left it."""
        with self._lock:
            folder = self.folder(install_id)
            old = json.loads((keep / "app.json").read_text(encoding="utf-8"))
            current = self.get(install_id)
            for key in UPDATE_FIELDS:
                if key in old:
                    setattr(current, key, old[key])
            shutil.rmtree(folder / "package")
            shutil.copytree(keep / "package", folder / "package")
            self.save(current)
            shutil.rmtree(keep)
            return current

    def roll_back(self, install_id: str) -> Record | None:
        """The last version back: its package, pins and reach. ``state`` and ``cache`` stay as they are."""
        with self._lock:
            folder = self.folder(install_id)
            versions = sorted((folder / "versions").iterdir()) if (folder / "versions").is_dir() else []
            if not versions:
                return None
            last = versions[-1]
            current = self.get(install_id)
            old = json.loads((last / "app.json").read_text(encoding="utf-8"))
            shutil.rmtree(folder / "package")
            shutil.copytree(last / "package", folder / "package")
            shutil.rmtree(last)
            # The highest version the owner rolled back from: a second roll back doesn't let the first one in again.
            if not current.skipped or _key(current.version) > _key(current.skipped):
                current.skipped = current.version
            for key in ("version", "digest", "pins", "tool_defs", "reach", "hosts", "held", "name"):
                setattr(current, key, old.get(key, getattr(current, key)))
            current.updated_at = self._now().isoformat()
            self.save(current)
            return current

    def remove(self, install_id: str) -> Path:
        """Move the app aside for 7 days (Undo puts it back), and delete its keys now."""
        with self._lock:
            folder = self.folder(install_id)
            aside = self.root / ".removed" / f"{install_id}.{self._now().strftime('%Y%m%d%H%M%S')}"
            aside.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            folder.rename(aside)
            shutil.rmtree(self.root / ".keys" / install_id, ignore_errors=True)
            self._forget_old()
            return aside

    def discard(self, install_id: str) -> None:
        """An app that never finished installing: its folder and its keys go now, with nothing kept aside (``remove`` is
        for an installed app). A later install of the same package can get the same id, so no key of this one may stay."""
        with self._lock:
            shutil.rmtree(self.folder(install_id), ignore_errors=True)
            _clear(self.root / ".keys" / install_id)

    def taken(self, aside: Path) -> bool:
        """Whether an app removed to ``aside`` can't come back: its id, or its package under another id (installed again
        since), is live. One package is installed once."""
        install_id = aside.name.split(".", 1)[0]
        if self.folder(install_id).exists():
            return True
        package_id = self._json(aside / "app.json").get("package_id", "")
        return bool(package_id) and self.by_package(package_id) is not None

    def never_installed(self, aside: Path) -> bool:
        """Whether an app removed to ``aside`` was removed while its first runs went (it still says ``installing``). It
        can't be put back: its install failed when it was removed, and its tools may never have been listed and pinned."""
        return bool(self._json(aside / "app.json").get("installing"))

    def put_back(self, aside: Path) -> Record:
        """Undo a remove: the package, state, cache, settings and modes come back. Accounts must sign in again, and its
        links from notes, ended with the remove, are made again on cards of their own."""
        with self._lock:
            install_id = aside.name.split(".", 1)[0]
            folder = self.folder(install_id)
            if self.taken(aside):
                raise FileExistsError(install_id)
            aside.rename(folder)
            record = self.get(install_id)
            record.links = []
            for account in record.accounts:
                account.status, account.detail = "needs_sign_in", ""
            record.updated_at = self._now().isoformat()
            self.save(record)
            return record

    def _forget_old(self) -> None:
        cutoff = self._now() - KEEP_REMOVED
        removed = self.root / ".removed"
        for path in removed.iterdir() if removed.is_dir() else []:
            with contextlib.suppress(OSError, ValueError):
                made = dt.datetime.strptime(path.name.rsplit(".", 1)[1], "%Y%m%d%H%M%S").replace(tzinfo=cutoff.tzinfo)
                if made < cutoff:
                    shutil.rmtree(path, ignore_errors=True)

    # --- staging a package while its card waits ---

    def clear_leftovers(self) -> list[str]:
        """At start, what a server that stopped mid-way left (issue 583). Every staged copy goes: a restart ends the cards
        they were for. So does an app folder that never got its ``app.json`` (cut off as it was made), and an install whose
        first runs never finished (``installing``): its card already says it may not have happened, and now it didn't.
        Such an app's keys go with it, and so do keys no app folder owns (left by a cut-off install before this check).
        A folder whose ``app.json`` can't be read stays, with its keys and a warning: it may be an app. Returns what went."""
        gone: list[str] = []
        if not self.root.is_dir():
            return gone
        with self._lock:
            pending = self.root / ".pending"
            for path in sorted(pending.iterdir()) if pending.is_dir() else []:
                if _clear(path):
                    gone.append(f".pending/{path.name}")
            for path in sorted(self.root.iterdir()):
                if not INSTALL_ID.match(path.name) or path.is_symlink() or not path.is_dir():
                    continue
                if (path / "app.json").exists():
                    try:
                        if not self.get(path.name).installing:
                            continue
                    except KeyError:
                        log.warning("app packages: %s has an app.json that can't be read; left as it is", path.name)
                        continue
                self.discard(path.name)
                if not os.path.lexists(path):
                    gone.append(path.name)
            keys = self.root / ".keys"
            for path in sorted(keys.iterdir()) if keys.is_dir() else []:
                if INSTALL_ID.match(path.name) and not os.path.lexists(self.root / path.name) and _clear(path):
                    gone.append(f".keys/{path.name}")
        return gone

    def stage(self, package: Package) -> Path:
        """A private copy of the package, so what is installed is what the card showed."""
        self._ready()
        staged = self.root / ".pending" / secrets.token_hex(8)
        _copy_package(package, staged)
        return staged

    # --- keys: the real tokens ---

    def _key_path(self, install_id: str, account_id: str) -> Path:
        self.folder(install_id)
        if not ACCOUNT.match(account_id or ""):
            raise KeyError(account_id)
        return self.root / ".keys" / install_id / account_id

    def put_key(self, install_id: str, account_id: str, token: str) -> None:
        self._ready()
        path = self._key_path(install_id, account_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _write(path, token)

    def token(self, install_id: str, account_id: str) -> str | None:
        try:
            return self._key_path(install_id, account_id).read_text(encoding="utf-8").strip() or None
        except (OSError, KeyError):
            return None

    def drop_key(self, install_id: str, account_id: str) -> None:
        with contextlib.suppress(OSError, KeyError):
            self._key_path(install_id, account_id).unlink()

    # --- the app's own data ---

    def state(self, install_id: str) -> dict:
        return self._json(self.folder(install_id) / "state.json")

    def save_state(self, install_id: str, state: dict) -> None:
        if not self.has(install_id):
            return
        text = json.dumps(state, sort_keys=True)
        if len(text) > MOST_STATE:
            raise ValueError("state is bigger than 256 KB")
        _write(self.folder(install_id) / "state.json", text)

    def cache(self, install_id: str, account_id: str = "") -> dict:
        return self._json(self.folder(install_id) / "cache" / f"{account_id or 'app'}.json")

    def save_cache(self, install_id: str, account_id: str, cache: dict) -> None:
        if not self.has(install_id):
            return
        text = json.dumps(cache, sort_keys=True)
        if len(text) > MOST_CACHE:
            raise ValueError("cache is bigger than 1 MB")
        _write(self.folder(install_id) / "cache" / f"{account_id or 'app'}.json", text)

    def view(self, install_id: str) -> list:
        found = self._json(self.folder(install_id) / "view.json")
        return found.get("blocks", []) if isinstance(found, dict) else []

    def save_view(self, install_id: str, blocks: list, settings: dict | None = None) -> None:
        """The last good view, with the settings it was drawn with (a view drawn before they changed is stale)."""
        if not self.has(install_id):
            return
        _write(self.folder(install_id) / "view.json", json.dumps({"blocks": blocks, "settings": settings or {}}))

    def drawn_with(self, install_id: str) -> dict | None:
        """The settings the last good view was drawn with; None when there is no view yet."""
        found = self._json(self.folder(install_id) / "view.json")
        return found.get("settings", {}) if found else None

    @staticmethod
    def _json(path: Path) -> dict:
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    # --- What June Did ---

    def did(self, kind: str, title: str, *, install_id: str, detail: str = "", why: str = "", on_her_own: bool = False,
            undo: str = "", until: str = "", trigger: str = "", source: str = "", note_id: str = "", grant_id: str = "",
            extra: dict | None = None, public: bool = True, entry_key: str = "", undo_args: dict | None = None) -> dict:  # fmt: skip
        """One What June Did item (contract ``Activity``): kept in ``did.jsonl`` (with what the limits on notes count), and
        published to What June Did's own log through ``publish``. ``undo`` is its button's label ("Put back", "Remove",
        "Roll back"), and ``undo_args`` what State's handler for it needs besides the app's id."""
        item = {
            "id": "atv_" + secrets.token_hex(6), "at": self._now().isoformat(), "kind": kind, "title": title[:120],
            "on_her_own": on_her_own, "link": f"june://apps/{install_id}",
        }  # fmt: skip
        for key, value in (("detail", detail), ("why", why[:120]), ("trigger", trigger), ("source", source),
                           ("note_id", note_id), ("grant_id", grant_id)):  # fmt: skip
            if value:
                item[key] = value
        if undo:
            item["undo"] = {"label": undo, "args": {"id": install_id, **(undo_args or {})}, **({"until": until} if until else {})}
        for key, value in (extra or {}).items():  # the server's own bookkeeping (a note's call), kept beside the item
            item.setdefault(key, value)
        if entry_key:  # What June Did keeps one item per key: an approved card's own entry is keyed by its proposal
            item["key"] = entry_key
        if self.publish is not None and public:  # one the owner approved on a card is in What June Did from the card
            try:
                item["public_id"] = self.publish(item) or ""
            except Exception:  # the package's own line is still kept
                item["public_id"] = ""
        with self._lock:
            self._ready()
            path = self.root / "did.jsonl"
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(item, sort_keys=True) + "\n")
            os.chmod(path, 0o600)
        return item

    def done(self, limit: int = 50) -> list[dict]:
        """What June Did for apps, newest first, the last 90 days."""
        path = self.root / "did.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        cutoff = (self._now() - KEEP_DID).isoformat()
        items = []
        for line in reversed(lines):
            with contextlib.suppress(ValueError):
                item = json.loads(line)
                if isinstance(item, dict) and str(item.get("at", "")) >= cutoff:
                    items.append(item)
            if len(items) >= limit:
                break
        return items
