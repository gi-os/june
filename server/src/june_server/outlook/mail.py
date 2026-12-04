"""Reading the work account's mail through Microsoft Graph, read only (issue 391, part 2).

``GraphMail`` lists a folder's messages in a window of days and fetches each one's MIME, through ``Outlook.get`` (in
Keys, or here when Keys is off: the same answers either way). What it reads is outside text, kept in the inbox's own
store for this account (``Inbox.outlook_store``) and never learned from (rule R4): no wiki facts, no Today cards, no
connector suggestions, nothing for the style profile. Chat can search it, unless the model asking may not see it
(``con_outlook`` or ``mail`` in never_send keeps it home).

- The window is a ``$filter`` on ``receivedDateTime``, written with ``%20`` for its spaces (``graph_path`` takes plain
  printable ASCII only).
- the next-page link (``nextLink``) is followed only as a path and query on Graph's host that ``graph_path`` passes. Anything else
  ends the listing there, and is logged without the address.
- ``429`` waits for ``Retry-After`` (at most ``MOST_WAIT``), a few times. ``SignedOut`` and ``Unavailable`` go to the
  caller: the account stops, or is tried at the next look.
- Logs hold the connector id and counts, never a subject, sender, address, tenant or user id.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
from urllib.parse import quote, urlsplit

from june_keys.microsoft import GRAPH_HOST, graph_path

from .service import ID

log = logging.getLogger("june.outlook")

FOLDERS = (("sentitems", "sent"), ("inbox", "inbox"))  # Sent first, so "who you wrote to" is known before the inbox
PAGE = 50
FETCH_BYTES = 60_000  # of one message's MIME: the text June keeps is short anyway
MOST_PAGES = 40  # of one window: 2,000 messages
MOST_WAIT = 120.0  # seconds a 429 may ask June to wait
MOST_TRIES = 3
PREFER = {"prefer": 'IdType="ImmutableId"', "accept": "application/json"}  # an id that stays when a message is moved
WORK_SPACE = False  # the owner's answer (1a): no Work space; the account is kept home by its own place in never_send


class Busy(Exception):
    """Graph kept answering 429, or answered something June can't use: try again at the next look."""


def _stamp(day: dt.date) -> str:
    return f"{day.isoformat()}T00:00:00Z"


def window_target(folder: str, since: dt.date, before: dt.date | None) -> str:
    """The first page of a folder's messages received in ``[since, before)``, as a path and query ``graph_path`` takes."""
    wanted = f"receivedDateTime ge {_stamp(since)}" + (f" and receivedDateTime lt {_stamp(before)}" if before else "")
    query = f"$filter={quote(wanted, safe=':')}&$select=id,receivedDateTime&$top={PAGE}"
    return f"/v1.0/me/mailFolders/{folder}/messages?{query}"


def next_target(link: object) -> str | None:
    """the next-page link (``nextLink``) as a path and query June may read, or None: Graph's own host over https, and a target
    ``graph_path`` passes. Never a host the answer names."""
    if not isinstance(link, str):
        return None
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or (parts.hostname or "").lower() != GRAPH_HOST or port not in (None, 443) or parts.username or parts.password:
        return None
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    return graph_path(target)


def _arrived(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=dt.UTC)


class GraphMail:
    def __init__(self, outlook, sleep=asyncio.sleep) -> None:
        self.outlook = outlook
        self.sleep = sleep

    async def _get(self, target: str, most: int, headers: dict) -> tuple[int, dict, bytes]:
        for _ in range(MOST_TRIES):
            status, answer_headers, body = await self.outlook.get(target, headers, most)
            if status != 429:
                return status, answer_headers, body
            try:
                wait = float(answer_headers.get("retry-after") or 5)
            except ValueError:
                wait = 5.0
            await self.sleep(min(max(wait, 1.0), MOST_WAIT))
        raise Busy()

    async def window(self, folder: str, since: dt.date, before: dt.date | None) -> tuple[list[tuple[str, dt.datetime]], bool]:
        """(message id, when it arrived) of the messages in the window, as Graph lists them, and whether the listing
        reached its end: one cut short (``MOST_PAGES``, or a next page June won't follow) can't say what was deleted."""
        found: list[tuple[str, dt.datetime]] = []
        target: str | None = window_target(folder, since, before)
        whole = False
        for _ in range(MOST_PAGES):
            if target is None:
                break
            status, _, body = await self._get(target, 4_000_000, PREFER)
            if status != 200:
                log.info("%s: Graph answered %d for a mail folder", ID, status)
                raise Busy()
            try:
                page = json.loads(body)
            except ValueError:
                raise Busy() from None
            for item in page.get("value") or [] if isinstance(page, dict) else []:
                if isinstance(item, dict) and isinstance(item.get("id"), str) and (at := _arrived(item.get("receivedDateTime"))):
                    found.append((item["id"], at))
            link = page.get("@odata.nextLink") if isinstance(page, dict) else None
            target = next_target(link)
            if link is None:
                whole = True
            elif target is None:
                log.warning("%s: a next page Graph named isn't one June reads: the listing stops there", ID)
        return found, whole

    async def raw(self, message_id: str) -> bytes | None:
        """One message's MIME, at most ``FETCH_BYTES``. None when Graph doesn't give it (gone since, say)."""
        target = graph_path(f"/v1.0/me/messages/{message_id}/$value")
        if target is None:
            return None  # an id June can't put in a path as it is: left out
        status, _, body = await self._get(target, FETCH_BYTES, {"prefer": PREFER["prefer"]})
        return body if status == 200 else None
