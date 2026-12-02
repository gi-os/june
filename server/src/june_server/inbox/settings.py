"""Settings for reading mail and Messages.

They live here, not in ``config.py``: the optional ``[inbox]`` table of the config file
(``config/june.local.toml``), plus the ``[privacy]`` switches ``mail`` and ``messages``
that ``config.py`` already reads. Nothing here is a secret. Mail passwords are in
``<data_dir>/secrets/mail.json`` (see ``accounts.py``).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class InboxSettings:
    # Where Messages keeps its database, and where Contacts keeps its own on a Mac.
    chat_db: Path = Path("~/Library/Messages/chat.db")
    address_book: Path = Path("~/Library/Application Support/AddressBook")
    recent_days: int = 90  # read first, so June is useful on day one
    history_years: int = 5  # then older mail and messages, in the background, back this far
    poll_seconds: int = 300  # how often to look for new mail and messages
    wait_hours: int = 20  # a reply is "waiting" after about a day
    learn_batch: int = 8  # threads the model reads before the wiki is written once

    @classmethod
    def load(cls, config_file: Path | None) -> InboxSettings:
        if config_file is None:
            return cls()
        try:
            with config_file.open("rb") as handle:
                table = tomllib.load(handle).get("inbox", {})
        except (OSError, ValueError):
            return cls()
        if not isinstance(table, dict):
            return cls()
        values: dict = {}
        for name in ("chat_db", "address_book"):
            if isinstance(table.get(name), str) and table[name].strip():
                values[name] = Path(table[name]).expanduser()
        for name in ("recent_days", "history_years", "poll_seconds", "wait_hours", "learn_batch"):
            if isinstance(table.get(name), int) and not isinstance(table[name], bool) and table[name] >= 0:
                values[name] = table[name]
        return cls(**values)

    @property
    def chat_db_path(self) -> Path:
        return self.chat_db.expanduser()

    @property
    def address_book_path(self) -> Path:
        return self.address_book.expanduser()
