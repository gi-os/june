"""Intents: exactly what a proposal will do, in the form the phone signs (contract 0.10, Signed approvals).

A device token says which phone is asking. It doesn't say you saw the card and agreed. So every
proposal carries an *intent*: the gate's kind of action, what it acts on, what it spends, and the
SHA-256 of its whole content (the message, the script, the cart). The phone signs the intent plus
its decision with a key that never leaves it, and the server checks that signature before anything
runs, then checks the content again just before it runs.

This module owns the pieces both sides must agree on byte for byte:

- the canonical JSON form (RFC 8785 for one flat object of strings and whole numbers);
- the digest of the content;
- the signed bytes: the intent, the decision and the grant;
- the tier table: which key must sign. A proposal's tier never goes below it.

``tests/test_signed_approvals.py`` checks the contract's test vector against it.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from . import grants
from .models import Intent, Proposal, iso

VERSION = 1

# The kinds an approval needs Face ID for (the `auth` key): money, sending as you, sign-ins, commands,
# a new connector or skill, a new device, and any change to the rules. Everything else is `tap`.
MONEY = frozenset({"purchase", "payment", "browser.checkout", "app.spend"})
AUTH = MONEY | frozenset({
    "mail.send", "message.send", "browser.signin", "secret.read", "command.run",
    "mcp.connect", "skill.install", "device.add", "policy.change", "app.install", "app.link",
})
# What stays at home and can be undone: keep a note, add or finish a reminder, file something in June's workspace, plan a
# job. A closed list (#534): a card raised only because a note from outside came up keeps a tap for these when the card
# asks with a tap on its own, and asks for anything not on it (send, post, pay, sign in, run a command, a connector call
# that writes, a new device or skill, a looser setting) with Face ID, as after outside text read in the turn. A card that
# asks with Face ID on its own still does: a note never lowers it.
STAYS_HOME = frozenset({"memory.write", "reminders.add", "reminders.done", "file.write", "job.create"})
# Approved only once, never as a grant.
ONCE_ONLY = frozenset({"device.add", "policy.change", "mcp.connect", "skill.install", "pinned.write", "job.change", "app.install", "app.link"})
# Only change your own settings and devices, so they can be approved, and run, while June is paused.
WHILE_PAUSED = frozenset({"device.add", "policy.change"})

GRANTS = ("once", "task", "until")
UNTIL_MOST = dt.timedelta(days=30)

KEY_LENGTH = 87  # a P-256 point, 0x04 | X | Y, 65 bytes in base64url
SIGNATURE_LENGTH = 86  # r | s, 64 bytes in base64url
_BASE64URL = re.compile(r"^[A-Za-z0-9_-]*$")
_CONTROL = re.compile(r"[\x00-\x1f]")
_NUMBER = re.compile(r"^(0|[1-9][0-9]*)$")

# What a Proposal.kind becomes when nobody said which gate kind it is (the sample proposals, a draft to send).
_FROM_PROPOSAL_KIND = {
    "order": "purchase", "purchase": "purchase", "payment": "payment",
    "email": "mail.send", "message": "message.send",
    "calendar": "calendar.write", "reminder": "reminder.write", "booking": "booking",
}


# --- encodings ------------------------------------------------------------------------------------


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    """Base64url without padding, strictly: anything else is a ValueError."""
    if not isinstance(text, str) or not _BASE64URL.match(text) or len(text) % 4 == 1:
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise ValueError("not base64url") from None


def clean(text: object) -> str:
    """An intent string: control characters (U+0000 to U+001F) become spaces, so they never need escaping."""
    return _CONTROL.sub(" ", str(text or ""))


def canonical(fields: dict) -> bytes:
    """One flat JSON object in its canonical form: keys sorted, no whitespace, raw UTF-8, only ``"`` and ``\\``
    escaped. Values are strings or whole numbers of 0 or more; anything else is a ValueError."""
    for key, value in fields.items():
        if not isinstance(key, str) or not key.isascii() or key != key.lower():
            raise ValueError(f"key {key!r} is not lowercase ASCII")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError(f"{key}: only strings and whole numbers")
        if isinstance(value, int) and value < 0:
            raise ValueError(f"{key}: no negative numbers")
        if isinstance(value, str) and _CONTROL.search(value):
            raise ValueError(f"{key}: control characters")
    # With no control characters, json.dumps escapes only `"` and `\`; ensure_ascii=False keeps UTF-8 as it is.
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(content: str) -> str:
    """SHA-256 of the content's UTF-8 bytes, in lowercase hex."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def new_nonce() -> str:
    """16 random bytes: new for each revision, so no two intents are the same, even across a restart."""
    return b64url(secrets.token_bytes(16))


# --- keys and signatures --------------------------------------------------------------------------


def public_key(text: str) -> ec.EllipticCurvePublicKey:
    """A device key as the contract sends it: the uncompressed P-256 point in base64url. ValueError if it isn't one."""
    if not isinstance(text, str) or len(text) != KEY_LENGTH:
        raise ValueError("a key is 87 characters of base64url")
    raw = unb64url(text)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("a key is an uncompressed P-256 point")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def fingerprint(text: str) -> str:
    """What the owner compares when a device is added: SHA-256 of the key's 65 bytes, in hex."""
    return hashlib.sha256(unb64url(text)).hexdigest()


def verify(key: str, signature: str, message: bytes) -> bool:
    """Whether ``signature`` (r | s, base64url) is ECDSA P-256 SHA-256 over ``message`` by ``key``."""
    try:
        point = public_key(key)
        if not isinstance(signature, str) or len(signature) != SIGNATURE_LENGTH:
            return False
        raw = unb64url(signature)
        if len(raw) != 64:
            return False
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        point.verify(der, message, ec.ECDSA(hashes.SHA256()))
    except (ValueError, InvalidSignature):
        return False
    return True


# --- tiers and grants -----------------------------------------------------------------------------


def tier_for(
    kind: str, amount: str | None = None, at_least: str | None = None, *, read_outside: bool = False, outside_note: bool = False,
) -> str:
    """Which key must sign: ``auth`` for the kinds in AUTH, every command kind (``command.*``), anything that
    spends, and anything raised after the task read outside text (``read_outside``), so the owner looks with Face ID
    whatever the app does; ``tap`` otherwise. A card raised only because a note from outside came up by itself
    (``outside_note``, #534) keeps a tap only for what stays at home and can be undone (``STAYS_HOME``), and asks with
    Face ID for anything else. ``at_least`` can raise it to ``auth``, never lower it.

    The one place a proposal's tier is picked (``make``): each mark a proposal can carry is a keyword here, and none
    lowers what the others give."""
    if kind in AUTH or kind.startswith("command.") or amount or at_least == "auth" or read_outside:
        return "auth"
    if outside_note and kind not in STAYS_HOME:
        return "auth"
    return "tap"


def grant_options(kind: str) -> list[str]:
    """What the card offers under Approve: only what the grants store keeps (``grants.options``). Commands, sending
    as you, sign-ins, secrets, uploads and the kinds that are never allowed are approved once at a time."""
    return ["once"] if kind in ONCE_ONLY else grants.options(kind)


def signed_bytes(
    intent: Intent, decision: str, grant: str = "once", grant_until: str | None = None, grant_cap: str | None = None,
) -> bytes:
    """The bytes the phone signs: the intent's fields, the decision and the grant, canonical."""
    fields = intent.model_dump(mode="json", exclude_none=True)
    fields["decision"] = decision
    fields["grant"] = grant or "once"
    if grant_until is not None:
        fields["grant_until"] = grant_until
    if grant_cap is not None:
        fields["grant_cap"] = grant_cap
    return canonical(fields)


def grant_problem(
    kind: str, grant: str, grant_until: str | None, grant_cap: str | None, now: dt.datetime,
) -> str:
    """Why this grant can't be given for this kind (a 422), or ""."""
    if grant not in grant_options(kind):
        return f"grant: only once for {kind}" if grant_options(kind) == ["once"] else "grant: once, task or until"
    if grant == "until":
        if not grant_until:
            return "grant_until: needed with until"
        try:
            until = dt.datetime.fromisoformat(grant_until)
        except ValueError:
            return "grant_until: not a time"
        if until.tzinfo is None:
            return "grant_until: needs an offset"
        if until <= now or until > now + UNTIL_MOST:
            return "grant_until: from now to 30 days ahead"
    elif grant_until is not None:
        return "grant_until: only with until"
    if grant_cap is not None:
        if grant == "once":
            return "grant_cap: only with task or until"
        try:
            cap = Decimal(grant_cap)
        except InvalidOperation:
            return "grant_cap: a decimal amount"
        if not cap.is_finite() or cap <= 0:
            return "grant_cap: a decimal amount"
    elif grant != "once" and kind in MONEY:
        return "grant_cap: needed for money"
    return ""


# --- what a proposal does -------------------------------------------------------------------------


@dataclass
class Parts:
    """What the code that makes a proposal knows about the action, for its intent.

    ``content`` writes out everything the action will do, as text. It is called when the proposal is
    made and each time it changes, and once more just before the action runs: if what it writes then
    hashes to something else, the action doesn't run."""

    kind: str
    target: str
    content: Callable[[], str]
    origin: str | None = None
    at_least: str | None = None  # "auth" to raise the tier; it is never lowered
    trigger: str | None = None  # "schedule" for a job June runs on her own; left out for you
    source: str | None = None  # that job's id
    task: str | None = None  # the Desk task that asked, for a grant that lasts the task
    # Needs a signature from every device, even one without keys and before any device signs: an outside
    # app's sign-in, which has no pairing code behind it.
    always_signed: bool = False


def parts(
    kind: str, target: str, content: str | Callable[[], str], *, origin: str | None = None, at_least: str | None = None,
    trigger: str | None = None, source: str | None = None, task: str | None = None, always_signed: bool = False,
) -> Parts:
    """The one helper the places that make proposals call. ``content`` is the text, or a function that writes it."""
    write = content if callable(content) else (lambda text=str(content): text)
    return Parts(
        kind, target, write, origin=origin, at_least="auth" if always_signed else at_least, trigger=trigger, source=source,
        task=task, always_signed=always_signed,
    )


def describe(proposal: Proposal) -> str:
    """A proposal's own words as content: for proposals whose maker gave no content of its own."""
    lines = [proposal.title, proposal.summary]
    lines += [f"{detail.label}: {detail.value}" for detail in proposal.details]
    if proposal.cost:
        lines.append(f"Total {proposal.cost.amount} {proposal.cost.currency}")
    if proposal.pays_from:
        lines.append(f"Paid from {proposal.pays_from}")
    return "".join(f"{line}\n" for line in lines if line)


def from_proposal(proposal: Proposal) -> Parts:
    """Parts for a proposal nobody described: its kind from ``Proposal.kind``, its target from who it goes
    to or its title, and its content from its own title, details and cost, read again when it changes.
    Its tier is ``auth`` unless it is a known kind that can be undone."""
    kind = _FROM_PROPOSAL_KIND.get(proposal.kind, "other")
    to = next((detail.value for detail in proposal.details if detail.id == "to"), "")
    # Nobody said what this is: Face ID unless it is a known kind that can be undone.
    careful = "auth" if kind == "other" or not proposal.can_undo else None
    return parts(kind, to or proposal.title, lambda: describe(proposal), at_least=careful)


def make(proposal: Proposal, made: Parts, content: str) -> Intent:
    """A new intent for this revision of ``proposal``, with a new nonce."""
    amount = proposal.cost.amount if proposal.cost else None
    tier = tier_for(made.kind, amount, made.at_least, read_outside=bool(proposal.read_outside), outside_note=bool(proposal.outside_note))
    return Intent(
        v=VERSION,
        proposal_id=proposal.id,
        revision=proposal.revision,
        kind=clean(made.kind),
        tier=tier,
        target=clean(made.target)[:300],
        origin=clean(made.origin) if made.origin else None,
        amount=amount,
        currency=proposal.cost.currency if proposal.cost else None,
        digest=digest(content),
        expires_at=iso(proposal.expires_at),
        nonce=new_nonce(),
        trigger=made.trigger if made.trigger in ("schedule", "app") else None,
        source=clean(made.source) if made.source else None,
    )


# --- content for the kinds that run something -----------------------------------------------------

MOST_SCRIPT = 64 * 1024  # a script longer than this is listed by its SHA-256, not written out
MOST_FILES = 20_000  # files the workspace fingerprint looks at, at most
MOST_HASHED = 1024 * 1024  # files up to this size are fingerprinted by their bytes; bigger ones by size and time
MOST_READ = 64 * 1024 * 1024  # bytes read for one fingerprint, at most


def command_content(command: str, folder: str, base: Path | None, workspace: Path | None = None) -> str:
    """A command's content: the line, the folder, each file the line names (written out, or listed by name and
    SHA-256 when it isn't short text), and a fingerprint of the whole workspace. Files are looked for in the
    folder and in every folder the line moves into (``cd repo && sh setup.sh``). Written out again just before
    the command runs, so a script edited after you approved it, or any other file changed in the workspace,
    stops it."""
    lines = [f"Command: {command}", f"In: {folder or '.'}"]
    if base is None:
        return "".join(f"{line}\n" for line in lines)
    root = (workspace or base).resolve()
    words = re.findall(r"[^\s;&|()<>'\"`$]+", command)
    places = [base.resolve()]
    for before, word in zip(["", *words], words):
        if before in ("cd", "pushd"):
            place = _inside(places[-1], word, root)
            if place is not None and _is(place, Path.is_dir):
                places.append(place)
    shown: set[Path] = set()
    for word in words:
        if word.startswith("-"):
            continue
        for place in places:
            path = _inside(place, word, root)
            if path is None or path in shown or not _is(path, Path.is_file):
                continue
            shown.add(path)
            lines.extend(_written_out(path, path.relative_to(root).as_posix()))
    lines.append(fingerprint_folder(root))
    return "".join(f"{line}\n" for line in lines)


def _inside(place: Path, word: str, root: Path) -> Path | None:
    try:
        path = (place / word).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return path if path.is_relative_to(root) else None


def _is(path: Path, test) -> bool:
    """``Path.is_file`` or ``is_dir``, False instead of an error (a word too long to be a file name, say)."""
    try:
        return test(path)
    except (OSError, ValueError):
        return False


def _written_out(path: Path, name: str) -> list[str]:
    try:
        data = path.read_bytes()
    except OSError:
        return [f"File {name}: can't be read"]
    sha = hashlib.sha256(data).hexdigest()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None or len(data) > MOST_SCRIPT:
        return [f"File {name}: sha256 {sha}"]
    return [f"--- {name} (sha256 {sha})", *text.splitlines(), f"--- end of {name}"]


def fingerprint_folder(root: Path) -> str:
    """One line that changes when any file under ``root`` is added, removed or changed: each file's path, size and
    modification time, and the SHA-256 of its bytes up to what one fingerprint reads. Pipes and sockets are listed,
    never opened, and a file that can't be read is still listed. Git's own
    index and lock files (inside ``.git``) are left out: reading a repository rewrites them. A project's lock
    files (``yarn.lock``, ``uv.lock``) count like any other file."""
    entries: list[str] = []
    read = 0
    for top, folders, files in os.walk(root, followlinks=False):
        folders.sort()
        for name in sorted(files):
            if ".git" in Path(top).relative_to(root).parts and (name == "index" or name.endswith(".lock")):
                continue  # git's own index and lock files only; a project's yarn.lock or uv.lock counts
            path = Path(top) / name
            try:
                info = path.lstat()
                link = os.readlink(path) if stat.S_ISLNK(info.st_mode) else ""
            except OSError:
                continue  # gone since the folder was listed
            if link:
                mark = f"link {link}"
            elif not stat.S_ISREG(info.st_mode):
                mark = f"special {stat.S_IFMT(info.st_mode):o} {info.st_mtime_ns}"  # a pipe or a socket: never opened
            else:
                mark = f"{info.st_size} {info.st_mtime_ns}"  # the time too: make and friends go by it
                if info.st_size <= MOST_HASHED and read + info.st_size <= MOST_READ:
                    try:
                        mark += " " + hashlib.sha256(path.read_bytes()).hexdigest()
                        read += info.st_size
                    except OSError:
                        mark += " unreadable"
            entries.append(f"{path.relative_to(root).as_posix()}\0{mark}")
            if len(entries) > MOST_FILES:
                return f"Workspace: more than {MOST_FILES} files, only the files named above are checked"
    sha = hashlib.sha256("\n".join(entries).encode("utf-8", "surrogateescape")).hexdigest()
    return f"Workspace fingerprint: {sha} ({len(entries)} files)"
