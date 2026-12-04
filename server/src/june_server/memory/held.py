"""Facts that wait for you before they reach the wiki.

Mail from someone you have never written to does not write facts into the wiki. What June learns from it
is kept here instead, a few lines per thread, and shows up in ``june memory review`` next to the facts that
read like an order. Keeping one files it on its page (marked as from outside and kept); removing one leaves
nothing behind.

A plain JSON file in the data folder (``mine/held.json``), so ``june memory`` can read and change it with
June stopped, and June can write to it while it runs: every change reads the file again first, under a lock.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path

from .personal import left_out, stays_personal


def held_path(mine: Path) -> Path:
    return mine / "held.json"


class HeldFacts:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextlib.contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _load(self) -> tuple[list[dict], list[dict]]:
        """(facts waiting, facts you removed): the second is so a later read of the thread can't bring a removed one back."""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return [], []
        if isinstance(data, list):  # the first format: the facts only
            return [item for item in data if isinstance(item, dict)], []
        if not isinstance(data, dict):
            return [], []
        return (
            [item for item in data.get("items", []) if isinstance(item, dict)],
            [item for item in data.get("declined", []) if isinstance(item, dict)],
        )

    def _read(self) -> list[dict]:
        return self._load()[0]

    def _write(self, items: list[dict], declined: list[dict] | None = None) -> None:
        """Private to the account that runs June: these are words from other people's mail."""
        if declined is None:
            declined = self._load()[1]
        scratch = self.path.with_suffix(".tmp")
        fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump({"items": items, "declined": declined}, out, indent=1)
        os.replace(scratch, self.path)

    def all(self) -> list[dict]:
        return self._read()

    @staticmethod
    def fact_id(key: str, title: str, text: str) -> str:
        return "hld_" + hashlib.sha256(f"{key}|{title}|{text}".encode()).hexdigest()[:12]

    @staticmethod
    def words_id(key: str, text: str) -> str:
        """A fact by its words and thread only: the page it is meant for can change between two readings."""
        return hashlib.sha256(f"{key}|{text}".encode()).hexdigest()[:12]

    def allowed(self, key: str, facts: list[tuple]) -> list[tuple]:
        """The facts of a thread without the ones you removed from the list before."""
        gone = {item.get("words") for item in self._load()[1]}
        return [fact for fact in facts if self.words_id(key, fact[2]) not in gone]

    def hold(self, key: str, facts: list[tuple], senders: list[tuple[str, str]] = ()) -> int:
        """Replace what a thread had waiting with these facts: ``(page title, page kind, text, day, Source, at)``.
        An empty list clears it. ``senders`` is who wrote the mail, as (name as sent, address): each fact keeps it, so the
        review list can say who it came from. Returns how many are waiting for the thread now. Nothing that stays personal
        waits here (``personal.py``): it is counted and left out."""
        who = [{"name": name, "address": address} for name, address in senders if address][:3]
        items = []
        for title, kind, text, day, source, at in facts:
            if stays_personal(title, text):
                left_out()
                continue
            ident = self.fact_id(key, title, text)
            if any(item["id"] == ident for item in items):
                continue
            items.append(
                {
                    "id": ident, "key": key, "page": title, "kind": kind, "text": text,
                    "day": day.isoformat() if day else "", "at": at.isoformat() if at else "",
                    "source": {"kind": source.kind, "id": source.id, "title": source.title},
                    **({"senders": who} if who else {}),
                }
            )  # fmt: skip
        with self._locked():
            old = self._read()
            rest = [item for item in old if item.get("key") != key]
            if items or len(rest) != len(old):
                self._write(rest + items)
        return len(items)

    def drop(self, keys: list[str] | None = None, *, prefix: str = "") -> None:
        """Forget what waits for these threads, or for every thread whose key starts with ``prefix``."""
        wanted = set(keys or [])
        def goes(item: dict) -> bool:
            return item.get("key") in wanted or bool(prefix and str(item.get("key", "")).startswith(prefix))

        with self._locked():
            items, declined = self._load()
            rest = [item for item in items if not goes(item)]
            left = [item for item in declined if not goes(item)]
            if len(rest) != len(items) or len(left) != len(declined):
                self._write(rest, left)

    def mask_unsafe(self, mask) -> tuple[int, int]:
        """Rewrite the waiting facts a rule now masks (made when fewer things were masked): ``mask(text)`` gives the words as they may be
        kept, or ``None`` when the words are fine as they are, or ``""`` when nothing readable is left. The words, the page title and the
        source's label are replaced by their masked form; the fact stays on the list with its id and its source, and what you do with it
        is as before. A fact with nothing readable left goes. Returns (how many were masked, how many went). What you removed from the
        list stays removed."""
        if not self.path.exists():
            return 0, 0
        masked = gone = 0
        with self._locked():
            items, declined = self._load()
            kept = []
            for item in items:
                if not isinstance(item.get("text"), str):
                    continue
                text = mask(item["text"])
                if text == "":
                    gone += 1
                    continue
                # A title or a label with nothing readable left is replaced, never kept: it would keep the value it was masked for.
                title = mask(str(item.get("page", ""))) if item.get("page") else None
                if title == "":
                    title = "(title removed)"
                source = item.get("source") if isinstance(item.get("source"), dict) else None
                label = mask(str(source.get("title", ""))) if source and source.get("title") else None
                if label == "":
                    label = "(label removed)"
                # Who wrote it: the name is the sender's own text (the address stays as it is).
                senders = item.get("senders") if isinstance(item.get("senders"), list) else None
                names = [mask(str(who.get("name", ""))) if isinstance(who, dict) and who.get("name") else None for who in senders or []]
                if text is None and title is None and label is None and all(name is None for name in names):
                    kept.append(item)
                    continue
                changed = dict(item)
                if text is not None:
                    changed["text"] = text
                if title:
                    changed["page"] = title
                if label and source is not None:
                    changed["source"] = {**source, "title": label}
                if senders and any(name is not None for name in names):
                    changed["senders"] = [
                        {**who, "name": "(name removed)" if name == "" else name} if name is not None else who for who, name in zip(senders, names)
                    ]
                kept.append(changed)
                masked += 1
            if masked or gone:
                self._write(kept, declined)
        return masked, gone

    def take(self, ident: str, *, declined: bool = False) -> dict | None:
        """Take one fact off the list and give it back, or None if it is not there (someone else did, or its mail was
        forgotten). ``declined`` remembers that you removed it."""
        with self._locked():
            items, gone = self._load()
            found = next((item for item in items if item.get("id") == ident), None)
            if found is not None:
                if declined:
                    gone = [*gone, {"id": found["id"], "key": found.get("key", ""), "words": self.words_id(found.get("key", ""), found["text"])}]
                self._write([item for item in items if item is not found], gone)
            return found

    def put_back(self, entry: dict) -> None:
        with self._locked():
            items, gone = self._load()
            if not any(item.get("id") == entry["id"] for item in items):
                self._write([*items, entry], gone)
