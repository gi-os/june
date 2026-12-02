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

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def _write(self, items: list[dict]) -> None:
        scratch = self.path.with_suffix(".tmp")
        scratch.write_text(json.dumps(items, indent=1))
        os.replace(scratch, self.path)

    def all(self) -> list[dict]:
        return self._read()

    def hold(self, key: str, facts: list[tuple]) -> int:
        """Replace what a thread had waiting with these facts: ``(page title, page kind, text, day, Source, at)``.
        An empty list clears it. Returns how many are waiting for the thread now."""
        items = []
        for title, kind, text, day, source, at in facts:
            ident = "hld_" + hashlib.sha256(f"{key}|{title}|{text}".encode()).hexdigest()[:12]
            if any(item["id"] == ident for item in items):
                continue
            items.append(
                {
                    "id": ident, "key": key, "page": title, "kind": kind, "text": text,
                    "day": day.isoformat() if day else "", "at": at.isoformat() if at else "",
                    "source": {"kind": source.kind, "id": source.id, "title": source.title},
                }
            )  # fmt: skip
        with self._locked():
            rest = [item for item in self._read() if item.get("key") != key]
            if items or len(rest) != len(self._read()):
                self._write(rest + items)
        return len(items)

    def drop(self, keys: list[str] | None = None, *, prefix: str = "") -> None:
        """Forget what waits for these threads, or for every thread whose key starts with ``prefix``."""
        wanted = set(keys or [])
        with self._locked():
            items = self._read()
            rest = [item for item in items if item.get("key") not in wanted and not (prefix and str(item.get("key", "")).startswith(prefix))]
            if len(rest) != len(items):
                self._write(rest)

    def take(self, ident: str) -> dict | None:
        """Take one fact off the list and give it back, or None if it is not there."""
        with self._locked():
            items = self._read()
            found = next((item for item in items if item.get("id") == ident), None)
            if found is not None:
                self._write([item for item in items if item is not found])
            return found
