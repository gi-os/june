"""The training set, made only of the owner's own words.

Reads June's data folder and writes examples from three places, and nothing else:

- ``chat``: messages the owner typed in chat (``chat.jsonl``, role ``you``);
- ``facts``: wiki facts whose origin is exactly ``yours`` (not ``your_data``, not ``outside``, and not
  a fact from before June kept track, which counts as outside);
- ``drafts_edited`` and ``drafts_approved``: the final text of a draft the owner changed, and the text of a
  sending the owner approved (``drafts.json``, ``proposals.json``; an approval counts even when the sending then failed).

Never read: mail, Messages, notes, page text, tool results, June's own replies, summaries, other people's
words. Every example goes through the full redactor (``june_server.redact``). One that held a card, a key, a
password and the like is dropped, not masked; one that still holds a secret after masking is dropped too.
One-time codes and sign-in links are masked, because the rest of the sentence is still the owner's.

The set is written with a manifest: counts per source, counts dropped and why, a hash of the set. The
manifest holds counts only, never a dropped text. The files are written only outside a git checkout, into a
new folder that only the owner can read, and a file is never replaced.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from june_server import redact
from june_server.memory.store import WikiStore

FORMAT = 1
SOURCES = ("chat", "facts", "drafts_edited", "drafts_approved")
LEAST_CHARS = 15  # "ok" and "thanks" teach nothing
MOST_CHARS = 4000  # a longer message is almost always something pasted in
# What the redactor may mask and still leave the owner's sentence worth keeping. Any other kind it finds
# (a card, a key, a password, credentials, a cookie, recovery codes ...) drops the whole example.
MASK_AND_KEEP = {"otp", "reset_link", "login_link", "verify_link", "recovery_link", "secret_link"}

REASONS = (
    "too_short",
    "too_long",
    "looks_pasted",
    "duplicate",
    "secret_found",
    "secret_left_after_masking",
    "empty_after_masking",
)

_PASTED = (
    re.compile(r"(?m)^\s*>"),  # a quoted reply
    re.compile(r"(?i)-{2,}\s*(?:original message|forwarded message)\b|begin forwarded message"),
    re.compile(r"(?im)^on .{5,120} wrote:\s*$"),
    re.compile(r"(?im)^(?:from|to|cc|sent|date|subject):[ \t]*\S.*\n(?:.*\n)?(?:from|to|cc|sent|date|subject):[ \t]*\S"),
)


class Refused(Exception):
    """The set was not written, and why."""


def inside_git_checkout(path: Path) -> Path | None:
    """The folder that holds a ``.git`` (a directory, or the file a worktree has) at or above ``path``, or None."""
    here = Path(os.path.abspath(path)).resolve()
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return None


def looks_pasted(text: str) -> bool:
    return any(pattern.search(text) for pattern in _PASTED)


@dataclass
class Candidate:
    source: str
    text: str


@dataclass
class Tally:
    seen: dict[str, int] = field(default_factory=dict)
    kept: dict[str, int] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)  # reason -> count
    dropped_by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    secret_kinds: dict[str, int] = field(default_factory=dict)  # kinds only: never a value
    facts_not_yours: dict[str, int] = field(default_factory=dict)  # origin -> count, not used

    def bump(self, table: dict, key: str, by: int = 1) -> None:
        table[key] = table.get(key, 0) + by

    def drop(self, source: str, reason: str) -> None:
        self.bump(self.dropped, reason)
        self.bump(self.dropped_by_source.setdefault(source, {}), reason)


# --- reading the owner's words ---------------------------------------------------------------------


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def chat_messages(data: Path) -> list[Candidate]:
    """What the owner typed. June's own replies and anything else in the log are never read."""
    try:
        lines = (data / "chat.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("role") == "you" and isinstance(message.get("text"), str):
            found.append(Candidate("chat", message["text"]))
    return found


def load_pages(data: Path) -> list:
    """The wiki's pages. The wiki is copied (without its history) and the copy is read, as the memory eval does, so
    the real wiki is never touched."""
    source = Path(data) / "wiki"
    if not source.is_dir():
        return []
    with tempfile.TemporaryDirectory(prefix="june-train-") as scratch:
        copy = Path(scratch) / "wiki"
        shutil.copytree(source, copy, ignore=shutil.ignore_patterns(".git"))
        return WikiStore(copy).pages()


def wiki_facts(data: Path, tally: Tally) -> list[Candidate]:
    """Facts whose origin is ``yours``."""
    found = []
    for page in load_pages(data):
        for fact in page.facts:
            if fact.origin == "yours":
                found.append(Candidate("facts", fact.text))
            else:
                tally.bump(tally.facts_not_yours, fact.origin or "from_before")
    return found


def drafts(data: Path) -> list[Candidate]:
    """The final text of drafts the owner edited, and the text of sendings the owner approved."""
    found = []
    saved = _read_json(data / "drafts.json")
    if isinstance(saved, dict) and isinstance(saved.get("drafts"), list):
        originals = saved.get("originals") if isinstance(saved.get("originals"), dict) else {}
        for draft in saved["drafts"]:
            if not isinstance(draft, dict) or not isinstance(draft.get("text"), str):
                continue
            before = originals.get(draft.get("id"))
            if isinstance(before, str) and before.strip() != draft["text"].strip():
                found.append(Candidate("drafts_edited", draft["text"]))
    saved = _read_json(data / "proposals.json")
    if isinstance(saved, dict) and isinstance(saved.get("proposals"), list):
        for entry in saved["proposals"]:
            proposal = entry.get("proposal") if isinstance(entry, dict) else None
            if not isinstance(proposal, dict) or not str(proposal.get("id", "")).startswith("prop_send_"):
                continue  # only the sending of a draft: its text is exactly what the owner saw and approved
            # Approved is approved, whether or not the sending then worked: on a real server nothing delivers yet, so
            # every approved draft ends "failed" with the approval still saved (``approved_by``, or the signed ``approval``).
            approved = proposal.get("status") in ("approved", "done") or (proposal.get("status") == "failed" and (proposal.get("approved_by") or entry.get("approval")))
            if not approved:
                continue
            for detail in proposal.get("details") or []:
                if isinstance(detail, dict) and detail.get("id") == "text" and isinstance(detail.get("value"), str):
                    found.append(Candidate("drafts_approved", detail["value"]))
    return found


# --- cleaning ---------------------------------------------------------------------------------------


def clean(candidate: Candidate, tally: Tally) -> str | None:
    """The example's text, or None when it is dropped (and counted)."""
    text = candidate.text.strip()
    source = candidate.source
    if len(text) < LEAST_CHARS:
        tally.drop(source, "too_short")
        return None
    if len(text) > MOST_CHARS:
        tally.drop(source, "too_long")
        return None
    if looks_pasted(text):
        tally.drop(source, "looks_pasted")
        return None
    found = redact.scan(text)
    for kind, count in found.kinds.items():
        tally.bump(tally.secret_kinds, kind, count)
    if set(found.kinds) - MASK_AND_KEEP:
        tally.drop(source, "secret_found")
        return None
    masked = found.text.strip()
    if redact.contains_secret(masked):
        tally.drop(source, "secret_left_after_masking")
        return None
    if len(masked) < LEAST_CHARS:
        tally.drop(source, "empty_after_masking")
        return None
    return masked


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_examples(data: Path, *, skip: tuple[str, ...] = ()) -> tuple[list[dict], Tally]:
    """The examples (``{"text", "source"}``, sorted by a hash of the text so the same data gives the same set)
    and the counts. Nothing is written."""
    tally = Tally()
    candidates = [
        *chat_messages(data),
        *wiki_facts(data, tally),
        *drafts(data),
    ]
    seen: set[str] = set()
    examples = []
    # Edited drafts come before approved ones, so a text that is both counts once, as the edit.
    order = {name: number for number, name in enumerate(SOURCES)}
    for candidate in sorted(candidates, key=lambda c: order[c.source]):
        if candidate.source in skip:
            continue
        tally.bump(tally.seen, candidate.source)
        text = clean(candidate, tally)
        if text is None:
            continue
        key = _digest(" ".join(text.lower().split()))
        if key in seen:
            tally.drop(candidate.source, "duplicate")
            continue
        seen.add(key)
        tally.bump(tally.kept, candidate.source)
        examples.append({"text": text, "source": candidate.source, "_key": key})
    examples.sort(key=lambda e: e["_key"])
    return examples, tally


def split(examples: list[dict]) -> tuple[list[dict], list[dict]]:
    """About one in ten goes to ``valid``, chosen by the text's hash, so a rerun splits the same way. With two or more
    examples each side gets at least one: if the hash picks none, the last goes to ``valid``, and if it picks all, the
    last comes back to ``train``."""
    valid = [e for e in examples if int(e["_key"][:8], 16) % 10 == 0]
    if not valid and len(examples) >= 2:
        valid = [examples[-1]]
    if len(valid) == len(examples) and len(examples) >= 2:
        valid = valid[:-1]
    taken = {e["_key"] for e in valid}
    return [e for e in examples if e["_key"] not in taken], valid


def _jsonl(examples: list[dict]) -> bytes:
    return b"".join(json.dumps({"text": e["text"]}, ensure_ascii=False).encode("utf-8") + b"\n" for e in examples)


def _write_new(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never replaces a file
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)


def write_set(data: Path, out: Path, *, skip: tuple[str, ...] = (), now: dt.datetime | None = None) -> dict:
    """Make the set in the new folder ``out`` and return the manifest. Raises ``Refused`` instead of writing
    inside a git checkout, into a folder that is not empty, or when there is nothing to train on."""
    data, out = Path(data), Path(out)
    unknown = [name for name in skip if name not in SOURCES]
    if unknown:
        raise Refused(f"Unknown source: {', '.join(unknown)}. The sources are {', '.join(SOURCES)}.")
    checkout = inside_git_checkout(out)
    if checkout is not None:
        raise Refused(
            f"{out.name} is inside a git checkout ({checkout.name}). The training set is the owner's own words and "
            "must never be committed. Choose a folder outside every checkout, such as <data>/train/sets/."
        )
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refused(f"{out.name} already exists and is not empty. Choose a new folder: a set is never replaced.")
    if not data.is_dir():
        raise Refused(f"There is no data folder at {data.name}.")
    examples, tally = build_examples(data, skip=skip)
    if not examples:
        raise Refused("Nothing to train on: no example survived. See the counts with --dry-run.")
    train, valid = split(examples)
    if not train or not valid:
        raise Refused("Too few examples: the trainer needs some to train on and at least one to check with, so at least 2. See the counts with --dry-run.")
    train_bytes, valid_bytes = _jsonl(train), _jsonl(valid)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out, 0o700)
    _write_new(out / "train.jsonl", train_bytes)
    _write_new(out / "valid.jsonl", valid_bytes)
    manifest = manifest_for(tally, train, valid, train_bytes, valid_bytes, now=now)
    _write_new(out / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    return manifest


def manifest_for(tally: Tally, train: list[dict], valid: list[dict], train_bytes: bytes, valid_bytes: bytes, *, now: dt.datetime | None = None) -> dict:
    kept_by_source = {name: tally.kept.get(name, 0) for name in SOURCES}
    return {
        "format": FORMAT,
        "made": (now or dt.datetime.now().astimezone()).replace(microsecond=0).isoformat(),
        "examples": len(train) + len(valid),
        "train": len(train),
        "valid": len(valid),
        "by_source": kept_by_source,
        "read_by_source": {name: tally.seen.get(name, 0) for name in SOURCES},
        "dropped": {reason: tally.dropped.get(reason, 0) for reason in REASONS},
        "dropped_by_source": {name: dict(sorted(reasons.items())) for name, reasons in sorted(tally.dropped_by_source.items())},
        "secret_kinds_found": dict(sorted(tally.secret_kinds.items())),
        "facts_not_used_by_origin": dict(sorted(tally.facts_not_yours.items())),
        "files": {
            "train.jsonl": hashlib.sha256(train_bytes).hexdigest(),
            "valid.jsonl": hashlib.sha256(valid_bytes).hexdigest(),
        },
        "set_hash": hashlib.sha256(train_bytes + b"\0" + valid_bytes).hexdigest(),
    }


def dry_run(data: Path, *, skip: tuple[str, ...] = ()) -> dict:
    """The manifest the set would have, with nothing written."""
    examples, tally = build_examples(Path(data), skip=skip)
    train, valid = split(examples)
    return manifest_for(tally, train, valid, _jsonl(train), _jsonl(valid))


def render_manifest(manifest: dict) -> str:
    lines = [f"{manifest['examples']} examples ({manifest['train']} to train on, {manifest['valid']} to check with)"]
    for name in SOURCES:
        lines.append(f"  {name:16} kept {manifest['by_source'][name]} of {manifest['read_by_source'][name]}")
    dropped = {reason: count for reason, count in manifest["dropped"].items() if count}
    lines.append("dropped: " + (", ".join(f"{reason} {count}" for reason, count in dropped.items()) or "none"))
    if manifest["facts_not_used_by_origin"]:
        lines.append("wiki facts not used, by origin: " + ", ".join(f"{k} {v}" for k, v in manifest["facts_not_used_by_origin"].items()))
    lines.append(f"set hash: {manifest['set_hash']}")
    return "\n".join(lines)
