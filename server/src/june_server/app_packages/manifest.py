"""Reading and checking an app package: its folder, its manifest (``app.toml``) and its digest.

A package is a folder with ``app.toml`` and up to four parts: tools, a view, a background part and a skill
(``docs/app-packages.md``, section 1). This module reads one and says what is wrong with it, in plain words.
Nothing here runs the package's code: that happens only in the workroom (``runtime.py``).

- **Files.** Plain files only: a link, a device file or a name that leaves the folder is refused. At most 500
  files and 50 MB, names in ASCII.
- **The digest** names a package exactly: ``sha256:`` and the SHA-256 of one line per file,
  ``<path>\\0<sha256 of the file>\\0<mode>\\n`` (mode ``644`` or ``755``), sorted by path, leaving out ``.git/``
  and the top-level ``AGENTS.md`` (the kit's note for coding agents).
- **The manifest.** Every field of the design's table is checked. A field the reader doesn't know fails the
  check: a new field means a new ``format``.
- **Tool classes.** A tool is a read only when the manifest says ``read`` and its name has no write word in it;
  the server's own hints are checked again when its tools are listed (``classify``). A tool with ``money`` spends.
  One marked ``sends_as_you``, or whose name holds a sending word, sends as the owner.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import secrets
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

FORMAT = 1
MANIFEST = "app.toml"
MOST_FILES = 500
MOST_BYTES = 50 * 1024 * 1024
PEBBLES = ("clay", "ochre", "sage", "mist", "lilac")
# The kinds of the owner's data June can hand an app (``docs/app-packages.md``, "Data kinds"), and the privacy id
# each one follows. Only ``money`` has a builder today; the others are accepted in a manifest and handed in empty.
DATA_KINDS = {"money": "money", "calendar": "calendar", "reminders": "reminders", "parcels": "mail", "places": "location"}
SECTIONS = ("format", "app", "reads", "hosts", "accounts", "settings", "suggest", "view", "tools", "background", "skill")
FROM = ("june", "catalog", "outside")

# The word check. A name with one of these words in it changes something, whatever its manifest says.
WRITE_WORDS = frozenset({
    "add", "archive", "book", "buy", "cancel", "change", "charge", "checkout", "comment", "create", "delete", "dm", "edit",
    "email", "forward", "invite", "mark", "move", "notify", "order", "pay", "place", "post", "publish", "purchase", "put",
    "remove", "rename", "renew", "reply", "reserve", "save", "send", "set", "share", "submit", "transfer", "tweet",
    "update", "upload", "write",
})  # fmt: skip
# And these send something in the owner's name.
SEND_WORDS = frozenset({"send", "post", "reply", "forward", "share", "invite", "publish", "comment", "email", "dm", "tweet", "notify"})

_APP_ID = re.compile(r"^[a-z0-9_-]+\.[a-z0-9_-]+$")
_VERSION = re.compile(r"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$")
_ACCOUNT_ID = re.compile(r"^[a-z0-9_]{1,16}$")
_SETTING_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_REQUEST = re.compile(r"^(GET|HEAD|POST|PUT|PATCH|DELETE) (/[A-Za-z0-9._~!$&'()+,;=:@%*/-]*)$")
_HEADER = re.compile(r"^([A-Za-z0-9-]{1,64}): ?(.*)$")
_EVERY = re.compile(r"^([1-9][0-9]{0,4})([mhd])$")
_CLOCK = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MOST_RUNS_A_DAY = 96
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


class ManifestError(ValueError):
    """A package that can't be installed. ``problems`` lists each thing wrong, in plain words."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems or ["The package can't be read."]
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Host:
    host: str
    why: str
    account: str = ""
    queries: tuple[str, ...] = ()


@dataclass(frozen=True)
class Account:
    id: str
    label: str
    sign_in: str  # oauth or key
    many: bool = False
    issuer: str = ""
    scopes_read: tuple[str, ...] = ()
    scopes_write: tuple[str, ...] = ()
    inject: str = ""  # one header line with {token}

    @property
    def token_can_write(self) -> bool:
        """The service can't give a read-only token: a key, or no read scopes to ask for."""
        return self.sign_in == "key" or not self.scopes_read

    @property
    def header(self) -> tuple[str, str]:
        """The header the proxy puts the token in, and its value with ``{token}`` in it."""
        name, _, value = self.inject.partition(":")
        return name.strip(), value.strip()


@dataclass(frozen=True)
class Setting:
    id: str
    label: str
    kind: str  # text, choice or toggle
    choices: tuple[str, ...] = ()
    required: bool = False


@dataclass(frozen=True)
class Tool:
    name: str
    klass: str  # read or change, as the manifest says
    requests: tuple[str, ...] = ()
    undo: str = ""
    money: dict | None = None  # {"amount": arg, "currency": arg or code, "payee": label}
    sends_as_you: bool = False
    does: str = ""

    @property
    def spends(self) -> bool:
        return self.money is not None

    @property
    def changes(self) -> bool:
        """What the gate treats it as: a change unless the manifest and the word check both say read."""
        return self.klass != "read" or self.spends or self.sends_as_you or not reads_by_name(self.name)


@dataclass(frozen=True)
class Schedule:
    every: int = 0  # seconds between runs, 0 with ``at``
    at: tuple[str, ...] = ()  # local times
    window: tuple[str, str] | None = None
    days: tuple[str, ...] = ()
    links: tuple[str, ...] = ()

    @property
    def runs_a_day(self) -> int:
        if self.at:
            return len(self.at)
        return min(MOST_RUNS_A_DAY, max(1, 86400 // self.every)) if self.every else 0

    def words(self) -> str:
        """When it runs, in words ("Every 6 hours, 7 am to 9 pm")."""
        if self.at:
            said = "At " + ", ".join(self.at)
        elif self.every % 86400 == 0:
            said = "Every day" if self.every == 86400 else f"Every {self.every // 86400} days"
        elif self.every % 3600 == 0:
            said = "Every hour" if self.every == 3600 else f"Every {self.every // 3600} hours"
        else:
            said = f"Every {self.every // 60} minutes"
        if self.window:
            said += f", {_clock_words(self.window[0])} to {_clock_words(self.window[1])}"
        if self.days:
            said += ", " + ", ".join(day.capitalize() for day in self.days)
        return said


def _clock_words(text: str) -> str:
    hour, minute = (int(part) for part in text.split(":"))
    suffix = "am" if hour < 12 else "pm"
    shown = hour % 12 or 12
    return f"{shown} {suffix}" if minute == 0 else f"{shown}:{minute:02d} {suffix}"


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    publisher: str
    does: str
    pebble: str = "clay"
    license: str = ""
    source: str = ""
    reads: tuple[str, ...] = ()
    reads_why: str = ""
    hosts: tuple[Host, ...] = ()
    accounts: tuple[Account, ...] = ()
    settings: tuple[Setting, ...] = ()
    suggest: dict = field(default_factory=dict)
    view: str = ""  # the view's file, or "" without one
    tools_run: str = ""
    tools_url: str = ""
    tools: tuple[Tool, ...] = ()
    background: str = ""
    schedule: Schedule | None = None
    skill: str = ""

    @property
    def parts(self) -> list[str]:
        found = []
        if self.view:
            found.append("view")
        if self.tools_run or self.tools_url:
            found.append("tools")
        if self.background:
            found.append("background")
        if self.skill:
            found.append("skill")
        return found

    @property
    def reaches_internet(self) -> bool:
        """It lists hosts or has a remote tool server: then only its view sees the owner's data."""
        return bool(self.hosts) or bool(self.tools_url)

    @property
    def needs_workroom(self) -> bool:
        """Its code runs only in the workroom: a view, local tools or a background part (and hosts). The design lets a
        view that reaches nothing run in Seatbelt on macOS; that fallback is the 0.9 apps' (PR 120), not built here."""
        return bool(self.view or self.tools_run or self.background or self.hosts)

    def tool(self, name: str) -> Tool | None:
        return next((tool for tool in self.tools if tool.name == name), None)

    def account(self, kind: str) -> Account | None:
        return next((account for account in self.accounts if account.id == kind), None)

    def host(self, name: str) -> Host | None:
        return next((host for host in self.hosts if host.host == name), None)


@dataclass(frozen=True)
class PackageFile:
    path: str
    size: int
    sha256: str
    mode: str  # 644 or 755
    text: bool


@dataclass(frozen=True)
class Package:
    folder: Path
    manifest: Manifest
    digest: str
    files: tuple[PackageFile, ...]

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files)


# --- the word check -------------------------------------------------------------------------------


def words_of(name: str) -> list[str]:
    """A tool name as lower-case words: ``renewLoan``, ``renew_loan`` and ``renew-loan`` are ``renew``, ``loan``."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [word for word in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if word]


def reads_by_name(name: str) -> bool:
    return not any(word in WRITE_WORDS for word in words_of(name))


def sends_by_name(name: str) -> bool:
    return any(word in SEND_WORDS for word in words_of(name))


def classify(tool: Tool | None, name: str, hints: dict | None = None) -> str:
    """``read``, ``change``, ``spend`` or ``send``, as the gate sees a call. The manifest, the word check and the
    server's hints can each only make a tool ask more, never less."""
    hints = hints or {}
    if tool is not None and tool.spends:
        return "spend"
    if (tool is not None and tool.sends_as_you) or sends_by_name(name):
        return "send"
    if tool is None or tool.changes or hints.get("destructiveHint") is True or hints.get("readOnlyHint") is False:
        return "change"
    return "read"


# --- files and the digest -------------------------------------------------------------------------


def _left_out(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return ".git" in parts or path == "AGENTS.md"


def files_of(folder: Path) -> tuple[list[PackageFile], list[str]]:
    """Every file under ``folder`` that the digest covers, and what is wrong with the folder."""
    problems: list[str] = []
    found: list[PackageFile] = []
    total = 0
    root = folder.resolve()
    if not root.is_dir():
        return [], ["The package isn't a folder."]
    for top, folders, names in os.walk(root, followlinks=False):
        here = Path(top)
        for name in sorted([*folders]):
            entry = here / name
            relative = entry.relative_to(root).as_posix()
            if entry.is_symlink():
                problems.append(f"{relative} is a link; a package holds plain files only")
                folders.remove(name)
            elif name == ".git":
                folders.remove(name)
        for name in sorted(names):
            path = here / name
            relative = path.relative_to(root).as_posix()
            if _left_out(relative):
                continue
            if not relative.isascii() or _CONTROL.search(relative):
                problems.append(f"{relative!r}: file names are ASCII")
                continue
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                problems.append(f"{relative} is a link; a package holds plain files only")
                continue
            if not stat.S_ISREG(info.st_mode):
                problems.append(f"{relative} isn't a plain file")
                continue
            total += info.st_size
            if len(found) >= MOST_FILES:
                problems.append(f"More than {MOST_FILES} files")
                return found, problems
            if total > MOST_BYTES:
                problems.append("Bigger than 50 MB")
                return found, problems
            data = path.read_bytes()
            try:
                data.decode("utf-8")
                text = b"\x00" not in data
            except UnicodeDecodeError:
                text = False
            mode = "755" if info.st_mode & 0o111 else "644"
            found.append(PackageFile(relative, info.st_size, hashlib.sha256(data).hexdigest(), mode, text))
    found.sort(key=lambda file: file.path.encode("utf-8"))
    return found, problems


def digest_of(files: list[PackageFile] | tuple[PackageFile, ...]) -> str:
    lines = "".join(f"{file.path}\0{file.sha256}\0{file.mode}\n" for file in sorted(files, key=lambda f: f.path.encode("utf-8")))
    return "sha256:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()


# --- the manifest ---------------------------------------------------------------------------------


class _Reader:
    """Reads one table, noting every problem instead of stopping at the first."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems

    def table(self, value: Any, where: str, known: tuple[str, ...]) -> dict:
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.problems.append(f"{where} should be a table")
            return {}
        for key in value:
            if key not in known:
                self.problems.append(f"{where}.{key} isn't a field this server knows")
        return value

    def text(self, table: dict, key: str, where: str, *, most: int, needed: bool = False, default: str = "") -> str:
        value = table.get(key)
        if value is None:
            if needed:
                self.problems.append(f"{where}.{key} is needed")
            return default
        if not isinstance(value, str):
            self.problems.append(f"{where}.{key} should be text")
            return default
        value = value.strip()
        if _CONTROL.search(value):
            self.problems.append(f"{where}.{key} has control characters")
            return default
        if needed and not value:
            self.problems.append(f"{where}.{key} is needed")
        if len(value) > most:
            self.problems.append(f"{where}.{key} is longer than {most} characters")
        return value

    def words(self, table: dict, key: str, where: str, *, most_each: int = 200, most: int = 50) -> tuple[str, ...]:
        value = table.get(key)
        if value is None:
            return ()
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            self.problems.append(f"{where}.{key} should be a list of text")
            return ()
        if len(value) > most:
            self.problems.append(f"{where}.{key} has more than {most} items")
        for item in value:
            if len(item) > most_each or _CONTROL.search(item):
                self.problems.append(f"{where}.{key} has an item that is too long or has control characters")
        return tuple(item.strip() for item in value)

    def flag(self, table: dict, key: str, where: str) -> bool:
        value = table.get(key, False)
        if not isinstance(value, bool):
            self.problems.append(f"{where}.{key} should be true or false")
            return False
        return value

    def items(self, value: Any, where: str) -> list[dict]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            self.problems.append(f"{where} should be a list of tables")
            return []
        return value


def host_ok(name: str) -> bool:
    """An exact public name: no wildcard, no address, no port."""
    if not name or len(name) > 253 or name != name.lower() or name.endswith("."):
        return False
    try:
        ipaddress.ip_address(name.strip("[]"))
        return False
    except ValueError:
        pass
    labels = name.split(".")
    return len(labels) >= 2 and all(_LABEL.match(label) for label in labels) and not labels[-1].isdigit()


def _local_url(url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?(/|$)", url))


def parse(text: str, *, trusted: bool = False, catalog: bool = False, files: set[str] | None = None) -> Manifest:
    """Check a manifest's text. ``trusted`` is June's own or the catalog's (``june.`` ids and the publisher June are
    allowed). ``catalog`` also needs a license and a source. ``files`` are the package's files, to check the parts
    exist. Raises ``ManifestError`` with every problem found."""
    problems: list[str] = []
    read = _Reader(problems)
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ManifestError([f"app.toml isn't valid TOML ({str(error)[:120]})"]) from None
    top = read.table(raw, "app.toml", SECTIONS)
    if top.get("format") != FORMAT:
        problems.append(f"format should be {FORMAT}")

    app = read.table(top.get("app"), "app", ("id", "name", "version", "publisher", "does", "pebble", "license", "source"))
    if "app" not in top:
        problems.append("[app] is needed")
    app_id = read.text(app, "id", "app", most=48, needed=True)
    if app_id and not _APP_ID.match(app_id):
        problems.append("app.id is publisher.name: lowercase letters, digits, - and _, and one dot")
    if app_id.startswith("june.") and not trusted:
        problems.append("june. ids are only for June's own apps and the catalog")
    name = read.text(app, "name", "app", most=40, needed=True)
    version = read.text(app, "version", "app", most=20, needed=True)
    if version and not _VERSION.match(version):
        problems.append("app.version is major.minor.patch")
    publisher = read.text(app, "publisher", "app", most=60, needed=True)
    if publisher.strip().lower() == "june" and not trusted:
        problems.append("The publisher June is only for June's own apps and the catalog")
    does = read.text(app, "does", "app", most=120, needed=True)
    pebble = read.text(app, "pebble", "app", most=10, default="clay") or "clay"
    if pebble not in PEBBLES:
        problems.append(f"app.pebble is one of {', '.join(PEBBLES)}")
    license_ = read.text(app, "license", "app", most=60)
    source = read.text(app, "source", "app", most=300)
    if source and not source.startswith("https://"):
        problems.append("app.source is an https link")
    if catalog and not (license_ and source):
        problems.append("A catalog app needs app.license and app.source")

    reads_table = read.table(top.get("reads"), "reads", ("kinds", "why"))
    kinds = read.words(reads_table, "kinds", "reads", most=len(DATA_KINDS))
    for kind in kinds:
        if kind not in DATA_KINDS:
            problems.append(f"reads.kinds: {kind} isn't a kind June hands apps")
    reads_why = read.text(reads_table, "why", "reads", most=120, needed=bool(kinds))

    accounts: list[Account] = []
    for number, item in enumerate(read.items(top.get("accounts"), "accounts")):
        where = f"accounts[{number}]"
        table = read.table(item, where, ("id", "label", "many", "sign_in", "issuer", "scopes_read", "scopes_write", "inject"))
        account_id = read.text(table, "id", where, most=16, needed=True)
        if account_id and not _ACCOUNT_ID.match(account_id):
            problems.append(f"{where}.id is 1 to 16 of a-z, 0-9 and _")
        sign_in = read.text(table, "sign_in", where, most=10, needed=True)
        if sign_in and sign_in not in ("oauth", "key"):
            problems.append(f"{where}.sign_in is oauth or key (never a password)")
        issuer = read.text(table, "issuer", where, most=300)
        if issuer and not issuer.startswith("https://"):
            problems.append(f"{where}.issuer is an https address")
        inject = read.text(table, "inject", where, most=200)
        header = _HEADER.match(inject) if inject else None
        if inject and (header is None or "{token}" not in header.group(2) or header.group(1).lower() in ("host", "content-length", "transfer-encoding", "connection")):
            problems.append(f"{where}.inject is one header line with {{token}} in it")
        accounts.append(Account(
            account_id, read.text(table, "label", where, most=40, needed=True), sign_in, read.flag(table, "many", where), issuer,
            read.words(table, "scopes_read", where), read.words(table, "scopes_write", where), inject,
        ))  # fmt: skip
    account_ids = [account.id for account in accounts]
    if len(set(account_ids)) != len(account_ids):
        problems.append("Two accounts have the same id")

    hosts: list[Host] = []
    for number, item in enumerate(read.items(top.get("hosts"), "hosts")):
        where = f"hosts[{number}]"
        table = read.table(item, where, ("host", "why", "account", "queries"))
        host = read.text(table, "host", where, most=253, needed=True)
        if host and not host_ok(host):
            problems.append(f"{where}.host is an exact name in lower case: no wildcard, address or port")
        account = read.text(table, "account", where, most=16)
        if account and account not in account_ids:
            problems.append(f"{where}.account isn't one of the accounts")
        queries = read.words(table, "queries", where, most=20)
        for query in queries:
            if not query.startswith("POST ") or not _REQUEST.match(query):
                problems.append(f"{where}.queries are POST /path requests that only read")
        hosts.append(Host(host, read.text(table, "why", where, most=120, needed=True), account, queries))
    names = [host.host for host in hosts]
    if len(set(names)) != len(names):
        problems.append("A host is listed twice")

    settings: list[Setting] = []
    for number, item in enumerate(read.items(top.get("settings"), "settings")):
        where = f"settings[{number}]"
        table = read.table(item, where, ("id", "label", "kind", "choices", "required"))
        setting_id = read.text(table, "id", where, most=32, needed=True)
        if setting_id and not _SETTING_ID.match(setting_id):
            problems.append(f"{where}.id is a short lower-case name")
        kind = read.text(table, "kind", where, most=10, needed=True)
        if kind and kind not in ("text", "choice", "toggle"):
            problems.append(f"{where}.kind is text, choice or toggle")
        choices = read.words(table, "choices", where, most_each=60, most=20)
        if kind == "choice" and not choices:
            problems.append(f"{where} is a choice with no choices")
        settings.append(Setting(setting_id, read.text(table, "label", where, most=40, needed=True), kind, choices, read.flag(table, "required", where)))
    if len(settings) > 10:
        problems.append("At most 10 settings")

    suggest_table = read.table(top.get("suggest"), "suggest", ("domains", "words", "asks"))
    suggest = {key: list(read.words(suggest_table, key, "suggest", most=20)) for key in ("domains", "words", "asks") if key in suggest_table}

    view = ""
    if "view" in top:
        view = read.text(read.table(top["view"], "view", ("file",)), "file", "view", most=100, default="view.py") or "view.py"

    tools_run = tools_url = ""
    tools: list[Tool] = []
    if "tools" in top:
        table = read.table(top["tools"], "tools", ("run", "url", "tool"))
        tools_run = read.text(table, "run", "tools", most=100)
        tools_url = read.text(table, "url", "tools", most=300)
        if bool(tools_run) == bool(tools_url):
            problems.append("[tools] has run (a Python file) or url (a remote server), one of them")
        if tools_url and not (tools_url.startswith("https://") or _local_url(tools_url)):
            problems.append("tools.url is https (http only for this machine)")
        for number, item in enumerate(read.items(table.get("tool"), "tools.tool")):
            where = f"tools.tool[{number}]"
            spec = read.table(item, where, ("name", "class", "requests", "undo", "money", "sends_as_you", "does"))
            tool_name = read.text(spec, "name", where, most=64, needed=True)
            if tool_name and not _TOOL_NAME.match(tool_name):
                problems.append(f"{where}.name is letters, digits, - and _")
            klass = read.text(spec, "class", where, most=10, needed=True)
            if klass and klass not in ("read", "change"):
                problems.append(f"{where}.class is read or change")
            requests = read.words(spec, "requests", where, most=20)
            for request in requests:
                matched = _REQUEST.match(request)
                if not matched or matched.group(1) in ("GET", "HEAD"):
                    problems.append(f"{where}.requests are writes: POST, PUT, PATCH or DELETE and a /path")
            if requests and klass == "read":
                problems.append(f"{where} reads, so it lists no requests")
            if klass == "change" and tools_run and hosts and not requests:
                problems.append(f"{where} changes things, so it lists the writes it makes in requests")
            money = spec.get("money")
            if money is not None:
                money_table = read.table(money, f"{where}.money", ("amount", "currency", "payee"))
                for key, most in (("amount", 64), ("currency", 64), ("payee", 60)):
                    read.text(money_table, key, f"{where}.money", most=most, needed=True)
                money = {key: str(money_table.get(key, "")).strip() for key in ("amount", "currency", "payee")}
                if klass != "change":
                    problems.append(f"{where} spends, so its class is change")
            tools.append(Tool(
                tool_name, klass, requests, read.text(spec, "undo", where, most=64), money, read.flag(spec, "sends_as_you", where),
                read.text(spec, "does", where, most=120),
            ))  # fmt: skip
        if tools_run and not tools:
            problems.append("A tools program lists its tools in [[tools.tool]]")
        tool_names = [tool.name for tool in tools]
        if len(set(tool_names)) != len(tool_names):
            problems.append("Two tools have the same name")
        for tool in tools:
            if tool.undo and (tool.undo not in tool_names or tool.undo == tool.name):
                problems.append(f"{tool.name}: undo names another of its tools")
            if tool.money and _CURRENCY.match(tool.money.get("currency", "")) is None and not re.match(r"^[a-z_][a-z0-9_]*$", tool.money.get("currency", "")):
                problems.append(f"{tool.name}.money.currency is an argument name or a code like USD")

    background = ""
    schedule: Schedule | None = None
    if "background" in top:
        table = read.table(top["background"], "background", ("file", "every", "at", "window", "days", "links"))
        background = read.text(table, "file", "background", most=100, default="background.py") or "background.py"
        every_text = read.text(table, "every", "background", most=10)
        at = read.words(table, "at", "background", most=MOST_RUNS_A_DAY)
        every = 0
        if bool(every_text) == bool(at):
            problems.append("background has every or at, one of them")
        if every_text:
            matched = _EVERY.match(every_text)
            if not matched:
                problems.append("background.every is like 15m, 6h or 1d")
            else:
                every = int(matched.group(1)) * {"m": 60, "h": 3600, "d": 86400}[matched.group(2)]
                if every < 15 * 60:
                    problems.append("background.every is 15m or more")
        for moment in at:
            if not _CLOCK.match(moment):
                problems.append("background.at holds local times like 07:30")
        window_text = read.text(table, "window", "background", most=11)
        window = None
        if window_text:
            start, _, end = window_text.partition("-")
            if not (_CLOCK.match(start) and _CLOCK.match(end)) or start == end:
                problems.append("background.window is like 07:00-21:00")
            else:
                window = (start, end)
        days = read.words(table, "days", "background", most=7)
        if any(day not in DAYS for day in days):
            problems.append("background.days are mon to sun")
        links = read.words(table, "links", "background", most=20)
        for link in links:
            if link not in [tool.name for tool in tools]:
                problems.append(f"background.links: {link} isn't one of its tools")
        schedule = Schedule(every, at, window, days, links)

    skill = ""
    if "skill" in top:
        skill = read.text(read.table(top["skill"], "skill", ("file",)), "file", "skill", most=100, default="SKILL.md") or "SKILL.md"

    for account in accounts:
        if account.sign_in == "oauth" and not account.issuer and not tools_url:
            problems.append(f"accounts {account.id}: an oauth account names its issuer")
        bound = [host for host in hosts if host.account == account.id]
        if bound and not account.inject:
            problems.append(f"accounts {account.id}: inject says where the proxy puts its token")

    if not any((view, tools_run, tools_url, background, skill)):
        problems.append("A package needs at least one part: a view, tools, a background part or a skill")
    if files is not None:
        for label, path in (("view", view), ("tools.run", tools_run), ("background", background), ("skill", skill)):
            if path and (path.startswith("/") or ".." in PurePosixPath(path).parts or path not in files):
                problems.append(f"{label}: {path} isn't a file in the package")
        for label, path in (("view", view), ("tools.run", tools_run), ("background", background)):
            if path and not path.endswith(".py"):
                problems.append(f"{label} is a Python file (app code is Python for now)")
    if problems:
        raise ManifestError(problems)
    return Manifest(
        app_id, name, version, publisher, does, pebble, license_, source, kinds, reads_why, tuple(hosts), tuple(accounts),
        tuple(settings), suggest, view, tools_run, tools_url, tuple(tools), background, schedule, skill,
    )  # fmt: skip


def read(folder: Path, *, trusted: bool = False, catalog: bool = False) -> Package:
    """Read and check the package in ``folder``. Raises ``ManifestError`` with every problem found."""
    files, problems = files_of(Path(folder))
    paths = {file.path for file in files}
    if MANIFEST not in paths:
        raise ManifestError([*problems, "There is no app.toml"])
    try:
        manifest = parse((Path(folder) / MANIFEST).read_text(encoding="utf-8"), trusted=trusted, catalog=catalog, files=paths)
    except ManifestError as error:
        raise ManifestError([*problems, *error.problems]) from None
    except UnicodeDecodeError:
        raise ManifestError([*problems, "app.toml isn't UTF-8"]) from None
    if problems:
        raise ManifestError(problems)
    return Package(Path(folder), manifest, digest_of(files), tuple(files))


def install_id(manifest: Manifest, taken: set[str] | frozenset[str] = frozenset()) -> str:
    """``con_<name>`` for a package that is only a remote tool server, else ``app_`` and 8 random hex digits."""
    if manifest.parts == ["tools"] and manifest.tools_url:
        return "con_" + re.sub(r"[^a-z0-9]", "", manifest.id.split(".", 1)[1])[:20]
    while True:
        made = "app_" + secrets.token_hex(4)
        if made not in taken:
            return made


# --- reach: what a package may do, for updates ----------------------------------------------------


def reach(manifest: Manifest, skill_text: str = "") -> dict:
    """Everything that decides what a package may do, and its name. An update that adds to any of it, or changes the
    name, asks again."""
    return {
        "name": manifest.name,  # who speaks on its cards, approval cards and pushes: the owner approves a new one
        "kinds": sorted(manifest.reads),
        "hosts": sorted(host.host for host in manifest.hosts),
        "tools_url": manifest.tools_url,
        "queries": sorted(f"{host.host} {query}" for host in manifest.hosts for query in host.queries),
        "accounts": sorted(f"{account.id} {account.sign_in}" for account in manifest.accounts),
        "keys": sorted(f"{host.account} to {host.host} in {manifest.account(host.account).header[0] if manifest.account(host.account) else '?'}"
                       for host in manifest.hosts if host.account),
        "scopes": sorted(f"{account.id} {scope}" for account in manifest.accounts for scope in (*account.scopes_read, *account.scopes_write)),
        "tools": sorted(f"{tool.name} {classify(tool, tool.name)}" for tool in manifest.tools),
        "requests": sorted(f"{tool.name} {request}" for tool in manifest.tools for request in tool.requests),
        "runs": manifest.schedule.runs_a_day if manifest.schedule else 0,
        "links": sorted(manifest.schedule.links) if manifest.schedule else [],
        "skill": hashlib.sha256(skill_text.encode()).hexdigest() if skill_text else "",
    }


def more_reach(old: dict, new: dict) -> list[str]:
    """What ``new`` may do that ``old`` may not, in words, and a new name. Empty: the update reaches no further and keeps
    its name. A ``old`` with no name (saved before the name was kept here) says nothing about one: the caller fills it."""
    said = []
    if new.get("name") and old.get("name") and new["name"] != old["name"]:
        said.append(f"be called {new['name']} instead of {old['name']}")
    for key, label in (("kinds", "read"), ("hosts", "reach"), ("queries", "query"), ("accounts", "sign in to"),
                       ("scopes", "ask for the scope"), ("tools", "use the tool"), ("requests", "make the request"), ("keys", "send the key of"),
                       ("links", "lead June to")):  # fmt: skip
        for item in sorted(set(new.get(key, [])) - set(old.get(key, []))):
            said.append(f"{label} {item}")
    if new.get("tools_url") != old.get("tools_url") and new.get("tools_url"):
        said.append(f"use the tool server {new['tools_url']}")
    if int(new.get("runs", 0)) > int(old.get("runs", 0)):
        said.append(f"run {new['runs']} times a day")
    if new.get("skill") and new.get("skill") != old.get("skill"):
        said.append("change what its skill tells June")
    return said


def card(package: Package, origin: str, reviewed: str = "") -> str:
    """The install card's text, the content the owner signs: everything the package may do, and its digest."""
    m = package.manifest
    lines = [
        f"Install {m.name} {m.version}",
        f"Package: {m.id}",
        ("From the catalog" + (f", reviewed {reviewed}" if reviewed else "")) if origin == "catalog"
        else ("Written by June" if origin == "june" else f"Not from the catalog. Says it's from {m.publisher}"),
        f"Publisher: {m.publisher}",
        f"Does: {m.does}",
    ]  # fmt: skip
    if m.license:
        lines.append(f"License: {m.license}")
    if m.source:
        lines.append(f"Source: {m.source}")
    if m.reads:
        lines.append(f"Reads: {', '.join(m.reads)} ({m.reads_why})")
        if m.reaches_internet:
            lines.append("Only its page sees this. Nothing it reads leaves this server.")
    if m.hosts:
        lines += [f"Reaches: {host.host} ({host.why})" for host in m.hosts]
        lines.append("Nothing else on the internet, and nothing at home.")
    elif m.tools_url:
        lines.append(f"Reaches: its tool server {m.tools_url}")
    else:
        lines.append("Reaches: nothing. It has no network.")
    for account in m.accounts:
        lines.append(f"Account: {account.label} ({account.sign_in}{', several' if account.many else ''})")
        if account.token_can_write:
            lines.append("  This service can't give June a read-only key.")
    for tool in m.tools:
        kind = classify(tool, tool.name)
        words = {"read": "reads", "change": "changes things", "spend": f"spends money (pays {tool.money['payee']})" if tool.money else "spends",
                 "send": "sends as you"}[kind]  # fmt: skip
        lines.append(f"Tool: {tool.name}: {words}{', can be undone' if tool.undo else ''}")
    if m.schedule:
        lines.append(f"On its own: {m.schedule.words()}")
        lines += [f"Its notes may lead June to: {link}" for link in m.schedule.links]
    for setting in m.settings:
        lines.append(f"Setting: {setting.label} ({setting.kind})")
    lines.append(f"Size: {package.size} bytes in {len(package.files)} files")
    lines.append(f"Digest: {package.digest}")
    for file in package.files:
        lines.append(f"File: {file.path} {file.sha256}")
    return "".join(f"{line}\n" for line in lines)
