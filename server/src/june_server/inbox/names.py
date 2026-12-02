"""Names for the phone numbers and addresses in Messages.

Messages knows people by handle (a phone number or an address). June knows them by name, in
the wiki. A handle gets a name from, in this order:

1. a person page in June's wiki that has the handle in its aliases, summary or facts (the
   owner can tell June "Robin's number is ..." and it sticks);
2. Contacts on this Mac, read-only, when the file is there and readable. This is the same
   Full Disk Access that Messages needs.

A handle with no name is not turned into a page. A 1:1 chat with one is left out.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d ()./-]{6,}\d")


def normalize(handle: str) -> str:
    """One spelling for a handle: an address in lower case, a number as its digits (the last ten of them)."""
    handle = (handle or "").strip()
    if "@" in handle:
        return handle.lower()
    digits = re.sub(r"\D", "", handle)
    return ("p:" + digits[-10:]) if len(digits) >= 7 else ""


def handles_in(text: str) -> set[str]:
    found = {normalize(m) for m in _EMAIL.findall(text)}
    found |= {normalize(m) for m in _PHONE.findall(_EMAIL.sub(" ", text))}
    found.discard("")
    return found


class Names:
    def __init__(self, pages, address_book: Path | None = None) -> None:
        """``pages`` is a function that returns the wiki's pages."""
        self._pages = pages
        self._book_path = address_book
        self._wiki: dict[str, str] = {}
        self._book: dict[str, str] = {}
        self.refresh()

    def refresh(self) -> None:
        self._wiki = {}
        for page in self._pages():
            if page.kind != "person":
                continue
            blobs = [page.title, *page.aliases, page.summary, *(fact.text for fact in page.facts)]
            for handle in handles_in("\n".join(blobs)):
                self._wiki.setdefault(handle, page.title)
        self._book = self._read_book()

    def _read_book(self) -> dict[str, str]:
        if self._book_path is None:
            return {}
        try:
            files = sorted(self._book_path.rglob("AddressBook-v22.abcddb"))
        except OSError:  # no access
            return {}
        found: dict[str, str] = {}
        for path in files:
            try:
                db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            except sqlite3.Error:
                continue
            try:
                db.execute("PRAGMA query_only = ON")
                people = {
                    pk: _name(first, last, org, nick)
                    for pk, first, last, org, nick in db.execute(
                        "SELECT Z_PK, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION, ZNICKNAME FROM ZABCDRECORD"
                    )
                }
                for owner, number in db.execute("SELECT ZOWNER, ZFULLNUMBER FROM ZABCDPHONENUMBER"):
                    if people.get(owner) and (key := normalize(number or "")):
                        found.setdefault(key, people[owner])
                for owner, address in db.execute("SELECT ZOWNER, ZADDRESS FROM ZABCDEMAILADDRESS"):
                    if people.get(owner) and (key := normalize(address or "")):
                        found.setdefault(key, people[owner])
            except (sqlite3.Error, OSError):
                continue
            finally:
                db.close()
        return found

    def lookup(self, handle: str) -> str | None:
        key = normalize(handle)
        return (self._wiki.get(key) or self._book.get(key)) if key else None


def _name(first, last, org, nick) -> str:
    person = " ".join(part.strip() for part in (first or "", last or "") if part and part.strip())
    return person or (nick or "").strip() or (org or "").strip()
