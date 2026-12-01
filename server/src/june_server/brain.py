"""June's local model: the OpenAI-compatible server on the GPU box (LM Studio).

Chat goes here when ``[machines.gpu] base_url`` is set and the answer runs
locally. For each message the server:

1. recalls the wiki pages the message is about (word by word, so a whole
   sentence still finds the pages that share its words);
2. builds the prompt: ``SOUL.md``, today's date, those pages, and the recent
   conversation;
3. asks the model, then runs the reply through the "Never like a bot" check
   in ``voice.py``. A reply that fails is rewritten once, naming what failed.

The reply is checked before any of it is sent, so nothing that sounds like a
bot reaches the phone. That costs the time to the first word; the call mode
(phase 3) will need streaming sentence by sentence instead.

The HTTP is the standard library's, read in a thread: the server has no HTTP
client of its own, and one request at a time per message doesn't need one.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import threading
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import AsyncIterator, Iterable

from .memory.pagefile import Page
from .voice import Hit, explain

# Words that say nothing about what a message is about.
_STOP = set(
    """a an and are as at be been but by can could did do does doing done for from get got had has have
    how i i'd i'll i'm i've if in into is it it's its just know let like me my no not now of on or our out
    so some still than that the their them then there they this to too up us was we were what when where
    which who why will with would yes you your you're about any all also anything back been being best
    better did didn't don't going good hey hi ok okay please really should something tell thanks thing
    things think today tomorrow yesterday want way well""".split()
)
_WORD = re.compile(r"[a-z0-9][a-z0-9'-]*")

HISTORY_TURNS = 20  # messages of the conversation sent with each new one
RECALL_PAGES = 4
FACTS_PER_PAGE = 6


class ModelError(Exception):
    """The model server did not answer, or answered with an error."""


# --- memory --------------------------------------------------------------------------


def meaningful_words(text: str) -> list[str]:
    """The words of a message that say what it's about."""
    return list(dict.fromkeys(w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _STOP))


def recall(wiki, text: str, limit: int = RECALL_PAGES) -> list[Page]:
    """The wiki pages a message is about, best first.

    Each word that carries meaning is searched on its own, and a page scores
    one point per word it holds, so "is the mac mini still dropping off wifi"
    finds the Mac mini page even though no page holds every word.
    """
    words = meaningful_words(text)
    score: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    for word in dict.fromkeys(words):
        for page_id in wiki.index.search(word, 8) or []:
            score[page_id] += 1
            first_seen.setdefault(page_id, len(first_seen))
    best = sorted(score, key=lambda page_id: (-score[page_id], first_seen[page_id]))[:limit]
    pages = []
    for page_id in best:
        try:
            pages.append(wiki.store.get(page_id))
        except Exception:  # a page removed since the index saw it
            continue
    return pages


def _describe(page: Page, words: list[str] = ()) -> str:
    """A page for the prompt: its summary, then the facts that share words with the message, then the newest."""
    lines = [f"### {page.title}"]
    if page.summary:
        lines.append(page.summary)
    newest = sorted(page.facts, key=lambda fact: fact.date, reverse=True)
    matching = [fact for fact in newest if any(word in fact.text.lower() for word in words)]
    chosen, seen = [], set()
    for fact in [*matching, *newest] if words else newest:
        if fact.id not in seen and len(chosen) < FACTS_PER_PAGE:
            seen.add(fact.id)
            chosen.append(fact)
    for fact in sorted(chosen, key=lambda fact: fact.date, reverse=True):
        lines.append(f"- {fact.date.isoformat()}: {fact.text}")
    return "\n".join(lines)


# --- prompt --------------------------------------------------------------------------


def system_prompt(soul: str, today: dt.date, pages: Iterable[Page], name: str = "", message: str = "") -> str:
    parts = [soul.strip()] if soul.strip() else []
    who = (
        f"You're texting with {name.strip()}."
        if name.strip()
        else "You don't know their name yet. Don't make one up; leave it out."
    )
    parts.append(f"## Right now\n\nToday is {today:%A, %B} {today.day}, {today.year}. {who}")
    words = meaningful_words(message)
    described = [_describe(page, words) for page in pages]
    if described:
        parts.append(
            "## What you remember\n\n"
            "Notes from your wiki that may bear on this message, newest facts first. "
            "Use what helps and ignore the rest. Don't mention the wiki or these notes.\n\n" + "\n\n".join(described)
        )
    return "\n\n".join(parts)


def conversation(history: Iterable, text: str) -> list[dict]:
    """The recent turns as chat messages, then the new one."""
    turns = []
    for message in list(history)[-HISTORY_TURNS:]:
        if message.text.strip():
            turns.append({"role": "user" if message.role == "you" else "assistant", "content": message.text})
    turns.append({"role": "user", "content": text})
    return turns


# --- the model server ------------------------------------------------------------------


class LocalModel:
    def __init__(self, base_url: str, model: str, *, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    async def stream(self, messages: list[dict], *, max_tokens: int = 1200) -> AsyncIterator[str]:
        """The reply's text as the model writes it. Reasoning, if the model shows it, is left out."""
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "max_tokens": max_tokens,
            "temperature": 0.7,
            # gpt-oss thinks before it answers; for a text, a little is enough.
            "reasoning_effort": "low",
        }
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        )
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()
        done = object()

        def read() -> None:
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    for raw in response:
                        if stop.is_set():
                            return
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            choice = json.loads(data)["choices"][0]
                        except (ValueError, KeyError, IndexError):
                            continue
                        piece = (choice.get("delta") or {}).get("content")
                        if piece:
                            loop.call_soon_threadsafe(queue.put_nowait, piece)
            except urllib.error.HTTPError as problem:
                detail = problem.read().decode("utf-8", "replace")[:200]
                loop.call_soon_threadsafe(queue.put_nowait, ModelError(f"the model server said {problem.code}: {detail}"))
            except (urllib.error.URLError, OSError, TimeoutError) as problem:
                loop.call_soon_threadsafe(queue.put_nowait, ModelError(f"could not reach the model server: {problem}"))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, done)

        threading.Thread(target=read, name="june-model", daemon=True).start()
        try:
            while True:
                item = await queue.get()
                if item is done:
                    return
                if isinstance(item, ModelError):
                    raise item
                yield item
        finally:
            stop.set()

    async def complete(self, messages: list[dict], **options) -> str:
        return "".join([piece async for piece in self.stream(messages, **options)]).strip()

    async def rewrite(self, messages: list[dict], draft: str, hits: list[Hit]) -> str:
        """The same reply, once more, without the bot habits that were found in it."""
        again = [
            *messages,
            {"role": "assistant", "content": draft},
            {"role": "user", "content": explain(hits) + " Send only the new text, nothing before or after it."},
        ]
        return await self.complete(again)
