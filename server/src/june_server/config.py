"""Settings, read from a TOML file.

Real values (hostnames, addresses, key names) live in ``config/june.local.toml``,
which is never committed. With no config file the server still starts, using the
same generic defaults as ``config/june.example.toml``, so it runs on any laptop.
"""

from __future__ import annotations

import codecs
import difflib
import math
import os
import re
import stat
import sys
import tomllib
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .config_types import ConfigError, check_table, check_value, typed
from .connector_catalog import CONNECTOR_ID, Entry as ConnectorEntry

CONFIG_ENV = "JUNE_CONFIG"
LOCAL_CONFIG = Path("config") / "june.local.toml"
DEFAULT_GIT_COMMIT_EMAIL = "15931917+gi-os@users.noreply.github.com"
GITHUB_NOREPLY_EMAIL = re.compile(r"[A-Za-z0-9._+\[\]-]+@users\.noreply\.github\.com", re.IGNORECASE)


@typed("[server]")
@dataclass(frozen=True)
class ServerSettings:
    # Loopback unless a config file says otherwise: a laptop running the
    # skeleton should not listen on the whole network by accident.
    host: str = "127.0.0.1"
    port: int = field(default=8787, metadata={"min": 1, "max": 65535})
    data_dir: Path = Path("data")
    # June's personality file. Empty means: look for SOUL.md in the folder the
    # server starts in, and the folders above it.
    soul_file: str = ""
    # The https address the phone uses, without /v1, for example behind
    # `tailscale serve`. Set it and the server prints a pairing link to open
    # on the phone (contract 0.3.2).
    public_url: str = ""
    # The https address the Claude app uses for June's MCP server, through a tunnel that carries
    # only /mcp, /oauth/ and /.well-known/ (never the phone's /v1). Empty: public_url is used.
    connect_url: str = ""
    # The interactive API docs at /docs and the schema at /openapi.json. Turn them
    # off when the server can be reached from the internet (a tunnel, say).
    docs: bool = True
    git_commit_email: str = DEFAULT_GIT_COMMIT_EMAIL
    # Home Wi-Fi without Tailscale (contract: Home Wi-Fi): serve https with the server's own key on the network,
    # pinned by the phone, and plain http on 127.0.0.1 only. `june setup`'s "Home network only" turns it on.
    home_wifi: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.git_commit_email, str) or not GITHUB_NOREPLY_EMAIL.fullmatch(self.git_commit_email):
            raise ValueError("server.git_commit_email must be a GitHub noreply address")


@typed("[you]")
@dataclass(frozen=True)
class YouSettings:
    # What June calls you. Empty means June doesn't know yet and won't guess.
    name: str = ""


@typed("[machines.gpu]")
@dataclass(frozen=True)
class GpuSettings:
    base_url: str = ""
    main_model: str = "gpt-oss-120b"
    fast_model: str = "qwen3-30b-a3b"


@typed("[machines.mac]")
@dataclass(frozen=True)
class MacSettings:
    ssh_host: str = ""


BRAIN_PROVIDERS = ("local", "claude")


@typed("[brain]")
@dataclass(frozen=True)
class BrainSettings:
    # "local": the OpenAI-compatible model in [machines.gpu]. "claude": Claude through the API.
    provider: str = "local"


@typed("[claude]")
@dataclass(frozen=True)
class ClaudeSettings:
    # The key itself is never in config or code: the name of the environment variable that
    # holds it, or a file that holds only the key.
    api_key_env: str = "ANTHROPIC_API_KEY"
    # A file with only the key in it, private to you (chmod 600). A relative path is under data_dir.
    # When it is set, it wins over the environment variable.
    api_key_file: str = ""
    default_model: str = "claude-opus-5-5"
    hard_model: str = "claude-fable-5-2"
    fast_model: str = "claude-haiku-5-5"  # calls and check-ins


@typed("[privacy]")
@dataclass(frozen=True)
class PrivacySettings:
    mail: bool = True
    calendar: bool = True
    messages: bool = True
    notes: bool = True
    photos_metadata: bool = True
    work_accounts: bool = False


@typed("[research]")
@dataclass(frozen=True)
class ResearchSettings:
    # A research run (server/docs/research.md). Each limit can only be made smaller than its default, which is the
    # most: 100 pages, 30 sites, 30 minutes, 400,000 model tokens.
    pages: int = 100
    sites: int = 30
    minutes: int = 30
    tokens: int = 400_000
    # Where a search goes. {query} is replaced with the search words. A results page in plain HTML reads best.
    search_url: str = "https://html.duckduckgo.com/html/?q={query}"

    def __post_init__(self) -> None:
        for name in ("pages", "sites", "minutes", "tokens"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"[research] {name} is a whole number of 1 or more")
        if not self.search_url.startswith("https://") or "{query}" not in self.search_url:
            raise ValueError("[research] search_url is an https address with {query} in it")


@typed("[actions]")
@dataclass(frozen=True)
class ActionSettings:
    # The most that approvals may spend in one day, as a decimal string in
    # the currency of the costs. Empty means no cap.
    daily_spending_cap: str = ""
    # The most one purchase may cost, the same way. Empty means no cap.
    per_purchase_cap: str = ""
    # Whether June may put a card saved in the password manager into a checkout. Off, she
    # hands checkout to you in the browser. On, she still needs both caps above.
    pay_with_saved_card: bool = False
    # The one currency the server counts money in (the caps above, and the limits in Autonomy). An ISO code.
    currency: str = "USD"


@typed("[cards]")
@dataclass(frozen=True)
class CardSettings:
    # One-time cards (server/docs/one-time-cards.md): a card made for each approved purchase, capped at its total.
    # "privacy" is Privacy.com's card API; empty means none, and June hands checkout to you.
    issuer: str = ""
    # The API key, in a file that holds only the key, private (chmod 600). A relative path is under data_dir.
    api_key_file: str = "secrets/card-issuer.key"
    base_url: str = ""  # empty: the service's own; "https://sandbox.privacy.com/v1" to try it with test cards
    close_after_minutes: int = 60  # an unused card is closed after this long

    def __post_init__(self) -> None:
        if self.issuer not in ("", "privacy"):
            raise ValueError(f'[cards] issuer is "privacy" or empty, not {self.issuer!r}')
        if self.base_url and not self.base_url.startswith("https://"):
            raise ValueError("[cards] base_url is an https address")
        if not isinstance(self.close_after_minutes, int) or isinstance(self.close_after_minutes, bool) or not 1 <= self.close_after_minutes <= 60:
            raise ValueError("[cards] close_after_minutes is a whole number from 1 to 60")


@typed("[[meeting_services]]")
@dataclass(frozen=True)
class MeetingServiceSettings:
    """A notes service you already use for meetings, read through its MCP server.

    The address goes in ``config/june.local.toml``, never in the repo. Sign in
    from Setup, or name an environment variable that holds a token.
    """

    id: str  # starts with svc_, for example "svc_notes"
    name: str  # shown in Setup, Days and Today
    url: str  # the service's MCP address
    space: str = "home"  # "work" keeps it in the work space
    headers_file: str = ""  # instead of signing in: a private file of "Name: value" lines, as for [[mcp.servers]]
    list_tool: str = "list_meetings"  # called with two ISO dates
    list_args: tuple[str, str] = ("start", "end")
    get_tool: str = "get_meeting"  # called with the service's meeting id
    get_arg: str = "id"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"svc_[a-z0-9_]+", self.id):
            raise ValueError("meeting_services: id must look like svc_notes")
        if self.space not in ("home", "work"):
            raise ValueError("meeting_services: space must be home or work")
        address = urlsplit(self.url)
        local = address.scheme == "http" and address.hostname in ("127.0.0.1", "localhost", "::1")
        if not (address.scheme == "https" and address.hostname) and not local:
            raise ValueError("meeting_services: url must be https (or http on this machine)")
        if len(self.list_args) != 2 or not all(isinstance(name, str) and name for name in self.list_args):
            raise ValueError("meeting_services: list_args names the two date arguments, like [\"start\", \"end\"]")
        if len(self.id) > 24:
            raise ValueError("meeting_services: id is at most 24 characters")

    def tool_server(self) -> McpServerSettings:
        """The service as main's MCP client takes it (never offered to a brain: see ``Settings``)."""
        return McpServerSettings(name=self.id, url=self.url, headers_file=self.headers_file)


def same_address(one: str, other: str) -> bool:
    """Two MCP addresses that reach the same server."""
    a, b = urlsplit(one), urlsplit(other)
    ports = {"https": 443, "http": 80}
    return (
        (a.hostname or "").lower() == (b.hostname or "").lower()
        and (a.port or ports.get(a.scheme)) == (b.port or ports.get(b.scheme))
        and a.path.rstrip("/") == b.path.rstrip("/")
    )


@typed("[meetings]")
@dataclass(frozen=True)
class MeetingSettings:
    """Recording meetings: where the audio is turned into words, and the limits on an upload.

    ``transcribe_url`` is an OpenAI-compatible address on your own network (what LM Studio, llama.cpp's
    server and whisper.cpp's server offer), for example ``http://gpu-box:8080/v1``. Recordings never go to
    a cloud service, so an address outside your own network is refused. Empty means no transcription yet.
    """

    transcribe_url: str = ""
    transcribe_model: str = "whisper-1"
    part_size: int = 8 * 1024 * 1024  # bytes in each part of an upload
    max_megabytes: int = 1024  # the most one recording may be
    max_hours: int = 8  # the longest one recording may go on

    def __post_init__(self) -> None:
        for name in ("part_size", "max_megabytes", "max_hours"):
            if not isinstance(getattr(self, name), int) or isinstance(getattr(self, name), bool) or getattr(self, name) < 1:
                raise ValueError(f"[meetings] {name} must be a whole number above 0")


@typed("[checkins]")
@dataclass(frozen=True)
class CheckinSettings:
    # June looks at your day by herself and speaks up, in the app only, when something is worth it.
    enabled: bool = True
    every_minutes: int = 30  # how often she looks (the loop never goes below a minute, whatever this says)
    start: str = "08:00"  # she only speaks between these two times, in the server's timezone
    end: str = "22:00"
    most_per_day: int = field(default=4, metadata={"min": 0})
    min_gap_minutes: int = field(default=120, metadata={"min": 0})  # at least this long between two check-ins
    most_looks_per_day: int = field(default=48, metadata={"min": 0})  # model looks, even when nothing is posted


MCP_NAME = re.compile(r"[a-z][a-z0-9_-]{0,23}")
MCP_APPROVE = ("all", "none")


@typed("[[mcp.servers]]")
@dataclass(frozen=True)
class McpServerSettings:
    """A tool server June can use (MCP). Either a program she starts (``command``) or one she reaches (``url``)."""

    name: str
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    headers_file: str = ""  # a private file of "Name: value" lines, for a url
    # "all": every call waits for your OK. "none": none does. A tool in run_at_once never waits (a read-only one).
    approve: str = "all"
    run_at_once: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        where = f"[[mcp.servers]] {self.name!r}"
        if not isinstance(self.name, str) or not MCP_NAME.fullmatch(self.name):
            raise ValueError(f"{where}: name is lowercase letters, digits, - and _, starting with a letter, up to 24 characters")
        if bool(self.command) == bool(self.url):
            raise ValueError(f"{where}: give either command (and args) or url, not both and not neither")
        if self.command and self.headers_file:
            raise ValueError(f"{where}: headers_file goes with url")
        if self.url:
            parts = urlsplit(self.url)
            loopback = parts.hostname in ("localhost", "127.0.0.1", "::1")
            if not (parts.scheme == "https" or (parts.scheme == "http" and loopback)) or not parts.hostname:
                raise ValueError(f"{where}: url is https (http only for this machine)")
        if self.approve not in MCP_APPROVE:
            raise ValueError(f'{where}: approve is "all" or "none", not {self.approve!r}')
        if not all(isinstance(item, str) for item in (*self.args, *self.run_at_once)):
            raise ValueError(f"{where}: args and run_at_once are lists of text")


@typed("[mcp]")
@dataclass(frozen=True)
class McpSettings:
    servers: tuple[McpServerSettings, ...] = ()
    most_tools: int = field(default=40, metadata={"min": 1})  # tools offered to the model, across every server

    def __post_init__(self) -> None:
        names = [server.name for server in self.servers]
        if len(set(names)) != len(names):
            raise ValueError("[[mcp.servers]]: two servers have the same name")
        if any(name.startswith("con_") for name in names):
            # A connector's tools follow their own rules (reads run at once, never_send): a configured server must not be taken for one.
            raise ValueError("[[mcp.servers]]: names that start with con_ are for connectors (see [connectors])")


@typed("[connectors]")
@dataclass(frozen=True)
class ConnectorSettings:
    """Apps and services June can sign in to as you (``[connectors]``). The built-in list is in ``connector_catalog``."""

    add: tuple[ConnectorEntry, ...] = ()  # more services, each with its own MCP address
    off: tuple[str, ...] = ()  # ids that stay off: never suggested, never connected
    suggest: bool = True  # June may suggest one when she sees a use for it
    # Sign in with a client ID metadata document (the current MCP spec): the client_id is the https address of a small
    # public document. ``client_metadata_url`` is your own, at a public address, whose sign-ins come back to
    # ``<base>/connectors/callback``. Left out, the project's shared document is used and sign-ins come back to the app
    # link june://oauth/callback. ``metadata_documents = false`` keeps the 0.9 registration for every service.
    client_metadata_url: str = ""
    metadata_documents: bool = True

    def __post_init__(self) -> None:
        if self.client_metadata_url:
            parts = urlsplit(self.client_metadata_url)
            if parts.scheme != "https" or not parts.hostname or parts.path in ("", "/"):
                raise ValueError("[connectors] client_metadata_url is an https address with a path, like https://example.org/june/client.json")
        ids = [entry.id for entry in self.add]
        if len(set(ids)) != len(ids):
            raise ValueError("[[connectors.add]]: two services have the same id")
        if not all(isinstance(name, str) and CONNECTOR_ID.fullmatch(name) for name in self.off):
            raise ValueError("[connectors] off is a list of ids like con_notion")


_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@typed("[outlook]")
@dataclass(frozen=True)
class OutlookSettings:
    """A work Microsoft 365 account, read only (``[outlook]``, see ``outlook/``). Off until ``client_id`` is set.

    ``client_id`` is the Application (client) ID of the app registration the owner made: a public client, no secret.
    ``tenant`` pins the work tenant from the first sign-in (its id); left out, the first sign-in pins it."""

    client_id: str = ""
    tenant: str = ""
    # Days of the work account's mail June reads (the owner's answer: 90). Never more than [inbox] history_years.
    history_days: int = field(default=90, metadata={"min": 1, "max": 3650})

    def __post_init__(self) -> None:
        for name in ("client_id", "tenant"):
            value = getattr(self, name)
            if not isinstance(value, str) or (value and not _GUID.fullmatch(value.strip().lower())):
                raise ValueError(f"[outlook] {name} is an id like 00000000-0000-0000-0000-000000000000")
            object.__setattr__(self, name, value.strip().lower())


def _connectors(table: dict) -> ConnectorSettings:
    added = table.get("add", [])
    if not isinstance(added, list) or not all(isinstance(entry, dict) for entry in added):
        raise ValueError("[[connectors.add]] has to be a list of tables")
    known = set(ConnectorEntry.__dataclass_fields__) - {"docs"}
    built = []
    for entry in added:
        check_table(ConnectorEntry, entry)
        values = {key: value for key, value in entry.items() if key in known}
        for key in ("domains", "words", "asks"):
            if key in values:
                if not isinstance(values[key], list):
                    raise ValueError(f"[[connectors.add]] {entry.get('id')!r}: {key} is a list")
                values[key] = tuple(values[key])
        missing = {"id", "name", "does", "url"} - set(values)
        if missing:
            raise ValueError(f"[[connectors.add]]: every service needs {', '.join(sorted(missing))}")
        built.append(ConnectorEntry(**values))
    off = table.get("off", [])
    if not isinstance(off, list):
        raise ValueError("[connectors] off is a list")
    values = {key: table[key] for key in ("suggest", "client_metadata_url", "metadata_documents") if key in table}
    return ConnectorSettings(add=tuple(built), off=tuple(off), **values)


def _mcp(table: dict) -> McpSettings:
    servers = table.get("servers", [])
    if not isinstance(servers, list) or not all(isinstance(entry, dict) for entry in servers):
        raise ValueError("[[mcp.servers]] has to be a list of tables")
    known = set(McpServerSettings.__dataclass_fields__)
    built = []
    for entry in servers:
        check_table(McpServerSettings, entry)
        values = {key: value for key, value in entry.items() if key in known}
        for key in ("args", "run_at_once"):
            if key in values:
                if not isinstance(values[key], list):
                    raise ValueError(f"[[mcp.servers]] {entry.get('name')!r}: {key} is a list")
                values[key] = tuple(values[key])
        if "name" not in values:
            raise ValueError("[[mcp.servers]]: every server needs a name")
        built.append(McpServerSettings(**values))
    values = {key: table[key] for key in ("most_tools",) if key in table}
    return McpSettings(servers=tuple(built), **values)


def _time_of_day(value) -> str:
    """"HH:MM", checked, so a typo stops the server at startup instead of silencing check-ins."""
    text = str(value).strip()
    try:
        hour, minute = text.split(":")
        if not (hour.isdigit() and minute.isdigit() and 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
            raise ValueError
    except ValueError:
        raise ValueError(f'[checkins] times look like "08:00", not {text!r}') from None
    return f"{int(hour):02d}:{int(minute):02d}"


@typed("[worker]")
@dataclass(frozen=True)
class WorkerSettings:
    # June keeps working in the background while nobody is using her model: tidying memory, getting
    # ready for the day, looking ahead. Chat, calls and Desk tasks always go first.
    enabled: bool = True
    quiet_hours: str = ""  # "23:00-07:00": no background work between these times; empty means none
    cloud_daily_tokens: int = field(default=20_000, metadata={"min": 0})  # on a Claude brain, the most background work may use in a day


@typed("[browser]")
@dataclass(frozen=True)
class BrowserSettings:
    # How long a Desk task waits for you when June needs you in her browser (a person check, a code), in hours. If it
    # would end inside your quiet hours, it waits until an hour after they end. Between a quarter of an hour and a day.
    wait_for_you_hours: float = 12.0

    @property
    def wait_for_you(self) -> float:
        """The wait in seconds, kept between 15 minutes and a day."""
        hours = float(self.wait_for_you_hours)
        return min(max(hours if math.isfinite(hours) else 12.0, 0.25), 24.0) * 3600.0


@typed("[budgets]")
@dataclass(frozen=True)
class BudgetSettings:
    """What chat, Desk tasks and calls may use in a day when the brain is a cloud model (``[brain] provider = "claude"``).

    Counted in tokens (what Claude says a call used: what went in, new cache entries and what came out), per
    local day. 0 turns a budget off. Background work has its own, ``[worker] cloud_daily_tokens``. A model at
    home has none of these: nothing is counted and nothing is refused.
    """

    chat_daily_tokens: int = field(default=400_000, metadata={"min": 0})
    tasks_daily_tokens: int = field(default=1_000_000, metadata={"min": 0})
    calls_daily_tokens: int = field(default=150_000, metadata={"min": 0})


def _hours(value: float) -> float:
    """More than none, so 0 stops the server at startup instead of ending every wait at once. Text, a switch and nan
    have already been refused by the field's type (``check_table``)."""
    if value <= 0:
        raise ConfigError(f"[browser] wait_for_you_hours accepts a number more than 0, like 12. Found {value}.")
    return float(value)


def _quiet_hours(value) -> str:
    """"HH:MM-HH:MM" or empty, checked, so a typo stops the server at startup instead of being ignored."""
    text = str(value).strip()
    if not text:
        return ""
    try:
        start, end = text.split("-")
        return f"{_time_of_day(start)}-{_time_of_day(end)}"
    except ValueError:
        raise ValueError(f'[worker] quiet_hours looks like "23:00-07:00", not {text!r}') from None


WORKROOM_USE = ("auto", "never", "always")


@typed("[workroom]")
@dataclass(frozen=True)
class WorkroomSettings:
    # Where June's hands run (server/docs/workroom.md). "auto": in a workroom when this machine has one, else as
    # before. "never": as before. "always": in a workroom, and nothing at all without one.
    use: str = "auto"
    backend: str = ""  # "container", "lima" or "podman"; empty: the first one installed
    tools_on_server: tuple[str, ...] = ()  # tool servers (MCP over stdio) whose program still starts on the server

    def __post_init__(self) -> None:
        if self.use not in WORKROOM_USE:
            raise ValueError(f'[workroom] use is "auto", "never" or "always", not {self.use!r}')
        if self.backend not in ("", "container", "lima", "podman"):
            raise ValueError(f'[workroom] backend is "container", "lima", "podman" or empty, not {self.backend!r}')
        if not all(isinstance(name, str) for name in self.tools_on_server):
            raise ValueError("[workroom] tools_on_server is a list of tool server names")


@typed("[push]")
@dataclass(frozen=True)
class PushSettings:
    # Push notifications through Apple (APNs), with token-based sign-in. Create a key in your Apple Developer
    # account (Certificates, Identifiers & Profiles, Keys, with Apple Push Notifications on) and download its
    # .p8 file once. Nothing here is ever committed: key_file is a private file (chmod 600, a relative path is
    # under data_dir), and the three ids stay in config/june.local.toml. Left empty, June sends no pushes.
    key_file: str = ""
    key_id: str = ""  # the key's 10-character id
    team_id: str = ""  # your Apple Developer team's 10-character id
    bundle_id: str = ""  # the app's bundle id, for example com.example.june


@dataclass(frozen=True)
class Settings:
    server: ServerSettings = field(default_factory=ServerSettings)
    you: YouSettings = field(default_factory=YouSettings)
    gpu: GpuSettings = field(default_factory=GpuSettings)
    mac: MacSettings = field(default_factory=MacSettings)
    brain: BrainSettings = field(default_factory=BrainSettings)
    claude: ClaudeSettings = field(default_factory=ClaudeSettings)
    mcp: McpSettings = field(default_factory=McpSettings)
    privacy: PrivacySettings = field(default_factory=PrivacySettings)
    research: ResearchSettings = field(default_factory=ResearchSettings)
    actions: ActionSettings = field(default_factory=ActionSettings)
    cards: CardSettings = field(default_factory=CardSettings)
    meeting_services: tuple[MeetingServiceSettings, ...] = ()
    connectors: ConnectorSettings = field(default_factory=ConnectorSettings)
    outlook: OutlookSettings = field(default_factory=OutlookSettings)
    meetings: MeetingSettings = field(default_factory=MeetingSettings)
    checkins: CheckinSettings = field(default_factory=CheckinSettings)
    worker: WorkerSettings = field(default_factory=WorkerSettings)
    budgets: BudgetSettings = field(default_factory=BudgetSettings)
    workroom: WorkroomSettings = field(default_factory=WorkroomSettings)
    push: PushSettings = field(default_factory=PushSettings)
    browser: BrowserSettings = field(default_factory=BrowserSettings)

    # Not from the file: set by the command line, the environment or tests.
    pair_code: str | None = None  # fixed pairing code; None means a random one
    sample_delay: float = 0.35  # seconds between sample stream events
    consent_seconds: float = 120.0  # how long a "may I use the cloud?" waits for you
    source: Path | None = None  # the config file that was loaded, if any
    warnings: tuple[str, ...] = ()  # what the file holds that nothing reads (a typo, most often); see ``_unknown``

    def __post_init__(self) -> None:
        ids = [service.id for service in self.meeting_services]
        if len(set(ids)) != len(ids):
            raise ValueError("meeting_services: two services have the same id")
        for service in self.meeting_services:
            for server in self.mcp.servers:
                # A notes service's tools must never reach a brain: its Work meetings follow the Work space's rules.
                if server.url and same_address(server.url, service.url):
                    raise ValueError(f"[[mcp.servers]] {server.name!r} is the notes service {service.id}: list it in one place only")
        if self.outlook.client_id and any(entry.id == "con_outlook" for entry in self.connectors.add):
            raise ValueError(
                "[outlook] and [[connectors.add]] 'con_outlook' are both set, and Outlook uses that id: "
                "give the [[connectors.add]] entry another id, or leave [outlook] client_id empty"
            )
        for entry in self.connectors.add:
            # A connector's tools reach the brains, so it can't also be a notes service (its Work rules) or a tool server (its own approvals).
            for other in (*(s.url for s in self.meeting_services), *(s.url for s in self.mcp.servers if s.url)):
                if same_address(other, entry.url):
                    raise ValueError(f"[[connectors.add]] {entry.id!r} is already listed as a notes service or tool server: list it in one place only")


def find_config(start: Path | None = None) -> Path | None:
    """Return the config file to load, or None to run on defaults.

    Order: ``$JUNE_CONFIG``, then ``config/june.local.toml`` in the current
    directory or any parent (so it is found from the repo root and from
    ``server/``).
    """
    env = os.environ.get(CONFIG_ENV)
    if env:
        return Path(env).expanduser()
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / LOCAL_CONFIG
        if candidate.is_file():
            return candidate
    return None


def _provider(value) -> str:
    """"local" or "claude", checked, so a typo stops the server at startup instead of picking a brain for you."""
    text = str(value).strip().lower()
    if text not in BRAIN_PROVIDERS:
        raise ValueError(f'[brain] provider is "local" or "claude", not {text!r}')
    return text


def _currency(value) -> str:
    """An ISO currency code such as "USD", checked, so a typo stops the server at startup."""
    text = str(value).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", text):
        raise ValueError('[actions] currency is a three-letter code such as "USD"')
    return text


def _section(cls, table, **converters):
    """Build a settings dataclass from a TOML table. Every value is checked against its field's type first (a
    switch is true or false and nothing else, a number is a whole number), then converted if it needs it. Keys
    the class doesn't have are left out here and reported by ``_unknown``."""
    if not isinstance(table, dict):
        raise ConfigError(f"{cls.__config_label__} has to be a table, with its settings under it")
    check_table(cls, table)
    known = {name for name in cls.__dataclass_fields__}
    values = {key: value for key, value in table.items() if key in known}
    for key, convert in converters.items():
        if key in values:
            values[key] = convert(values[key])
    return cls(**values)


# Every settings table of the config file that one dataclass holds, by its name in the file.
SECTIONS = {
    "server": ServerSettings,
    "you": YouSettings,
    "machines.gpu": GpuSettings,
    "machines.mac": MacSettings,
    "brain": BrainSettings,
    "claude": ClaudeSettings,
    "privacy": PrivacySettings,
    "research": ResearchSettings,
    "actions": ActionSettings,
    "cards": CardSettings,
    "outlook": OutlookSettings,
    "meetings": MeetingSettings,
    "checkins": CheckinSettings,
    "worker": WorkerSettings,
    "budgets": BudgetSettings,
    "workroom": WorkroomSettings,
    "push": PushSettings,
    "browser": BrowserSettings,
}
# Lists of tables, by the name of the list in the file.
TABLE_LISTS = {"meeting_services": MeetingServiceSettings, "mcp.servers": McpServerSettings, "connectors.add": ConnectorEntry}
# Read where they are used, not into ``Settings``: (kind, smallest whole number) of each key. ``[inbox]`` is read by
# ``inbox/settings.py`` and ``[zones]`` by ``zones.py``; they are checked here so that a wrong value stops the
# server at start instead of being ignored there.
INBOX_KEYS = {"chat_db": ("str", None), "address_book": ("str", None), "recent_days": ("int", 0), "history_years": ("int", 0),
              "poll_seconds": ("int", 0), "wait_hours": ("int", 0), "learn_batch": ("int", 0)}
ZONES_KEYS = {"keys_socket": ("str", None), "claude_key": ("str", None)}
# Keys that sit directly in a table the classes above only partly hold.
OTHER_KEYS = {"mcp": {"servers", "most_tools"}, "connectors": {"add", "off", "suggest", "client_metadata_url", "metadata_documents"}}


def _check_extra(raw: dict) -> None:
    """Check ``[inbox]`` and ``[zones]``, which are read outside ``Settings``."""
    for name, spec in (("inbox", INBOX_KEYS), ("zones", ZONES_KEYS)):
        table = raw.get(name, {})
        if not isinstance(table, dict):
            raise ConfigError(f"[{name}] has to be a table, with its settings under it")
        for key, (kind, low) in spec.items():
            if key in table:
                check_value(f"[{name}]", key, kind, table[key], low)


def _closest(name: str, known) -> str:
    near = difflib.get_close_matches(name, sorted(known), n=1, cutoff=0.6)
    return near[0] if near else ""


# Sections where a key June doesn't know stops the server, not just a warning: a typo here leaves a setting at its
# default, and for these the default can be the open side (``mial`` leaves mail on, ``enabeld`` leaves check-ins on).
# A section name that is nearly a real one (``[privcy]``) stops it too, wherever it would have gone.
STRICT_SECTIONS = {"privacy", "zones", "actions", "outlook", "push", "checkins", "worker", "server"}


def _unknown(raw: dict) -> list[tuple[bool, str]]:
    """What the file holds that nothing reads, as (stops the server, the line). Most often a typo.

    A key in a section outside ``STRICT_SECTIONS`` is only a warning (it is ignored, as it always was)."""
    found: list[tuple[bool, str]] = []

    def unknown_keys(label: str, table, known, strict: bool) -> None:
        if not isinstance(table, dict):
            return
        for key in table:
            if key in known:
                continue
            near = _closest(key, known)
            if strict:
                found.append((True, f"Unknown setting {label} {key}." + (f" Did you mean {near}?" if near else "") + " Fix the spelling or take the line out."))
            else:
                found.append((False, f"Unknown setting {label} {key} is ignored." + (f" Did you mean {near}?" if near else "")))

    def unknown_section(label: str, name: str, known) -> None:
        near = _closest(name, known)
        if near:
            found.append((True, f"Unknown section {label} looks like [{near}]. Fix the spelling or take it out."))
        else:
            found.append((False, f"Unknown section {label} is ignored."))

    top = {name.split(".")[0] for name in SECTIONS} | {"mcp", "connectors", "meeting_services", "inbox", "zones"}
    for name in raw:
        if name not in top:
            unknown_section(f"[{name}]", name, top)
    for name, cls in SECTIONS.items():
        table = raw
        for part in name.split("."):
            table = table.get(part, {}) if isinstance(table, dict) else {}
        unknown_keys(cls.__config_label__, table, set(cls.__dataclass_fields__), name in STRICT_SECTIONS)
    machines = raw.get("machines", {})
    if isinstance(machines, dict):
        for key in machines:
            if key not in ("gpu", "mac"):
                unknown_section(f"[machines.{key}]", key, {"gpu", "mac"})
    for name, keys in OTHER_KEYS.items():
        unknown_keys(f"[{name}]", raw.get(name, {}), keys, name in STRICT_SECTIONS)
    for name, cls in TABLE_LISTS.items():
        table = raw
        for part in name.split("."):
            table = table.get(part, []) if isinstance(table, dict) else []
        known = set(cls.__dataclass_fields__) - ({"docs"} if cls is ConnectorEntry else set())
        for entry in table if isinstance(table, list) else []:
            unknown_keys(cls.__config_label__, entry, known, False)
    unknown_keys("[inbox]", raw.get("inbox", {}), set(INBOX_KEYS), "inbox" in STRICT_SECTIONS)
    unknown_keys("[zones]", raw.get("zones", {}), set(ZONES_KEYS), "zones" in STRICT_SECTIONS)
    return found


def _refuse_unknown(found: list[tuple[bool, str]]) -> None:
    stops = [text for strict, text in found if strict]
    if stops:
        raise ConfigError(stops[0] + (f" ({len(stops) - 1} more like it.)" if len(stops) > 1 else ""))


def read_table(path: Path) -> dict:
    """The config file as a dict. Anything that stops it being read is a ``ConfigError`` that says so in one line:
    a file that is not UTF-8 text, one that starts with a byte-order mark (some Windows editors add one), invalid TOML."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise ConfigError(f"There is no config file at {path}.") from None
    except OSError as problem:
        raise ConfigError(f"The config file {path} can't be read ({problem.strerror}).") from None
    if data.startswith(codecs.BOM_UTF8):
        raise ConfigError(f"The config file {path} starts with a byte-order mark. Save it again as UTF-8 without one.")
    try:
        return tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ConfigError(f"The config file {path} isn't UTF-8 text. Save it again as UTF-8.") from None
    except tomllib.TOMLDecodeError as problem:
        raise ConfigError(f"{path} is not valid TOML: {problem}") from None


def load_settings(path: Path | None = None) -> Settings:
    """Load settings from ``path``, or from the file ``find_config`` picks.

    A value of the wrong type, or one out of range, raises ``ConfigError`` (a ``ValueError``) with one plain line.
    A setting or section it doesn't know stops it too where a typo would leave something on (``STRICT_SECTIONS``) and
    is listed in ``Settings.warnings`` elsewhere."""
    path = path or find_config()
    if path is None:
        return Settings()
    raw = read_table(path)
    _check_extra(raw)
    unknown = _unknown(raw)
    _refuse_unknown(unknown)
    machines = raw.get("machines", {})
    if not isinstance(machines, dict):
        raise ConfigError("[machines] has to be a table, with [machines.gpu] and [machines.mac] under it")
    for name in ("meeting_services",):
        if not isinstance(raw.get(name, []), list) or not all(isinstance(table, dict) for table in raw.get(name, [])):
            raise ConfigError(f"[[{name}]] has to be a list of tables")
    mcp, connectors = raw.get("mcp", {}), raw.get("connectors", {})
    for label, table in (("[mcp]", mcp), ("[connectors]", connectors)):
        if not isinstance(table, dict):
            raise ConfigError(f"{label} has to be a table, with its settings under it")
    return Settings(
        server=_section(ServerSettings, raw.get("server", {}), data_dir=lambda value: Path(value).expanduser()),
        you=_section(YouSettings, raw.get("you", {})),
        cards=_section(CardSettings, raw.get("cards", {})),
        gpu=_section(GpuSettings, machines.get("gpu", {})),
        mac=_section(MacSettings, machines.get("mac", {})),
        brain=_section(BrainSettings, raw.get("brain", {}), provider=_provider),
        claude=_section(ClaudeSettings, raw.get("claude", {})),
        mcp=_mcp(mcp),
        connectors=_connectors(connectors),
        outlook=_section(OutlookSettings, raw.get("outlook", {})),
        research=_section(ResearchSettings, raw.get("research", {})),
        privacy=_section(PrivacySettings, raw.get("privacy", {})),
        actions=_section(ActionSettings, raw.get("actions", {}), currency=_currency),
        meeting_services=tuple(_section(MeetingServiceSettings, table, list_args=tuple) for table in raw.get("meeting_services", [])),
        meetings=_section(MeetingSettings, raw.get("meetings", {})),
        checkins=_section(CheckinSettings, raw.get("checkins", {}), start=_time_of_day, end=_time_of_day),
        budgets=_section(BudgetSettings, raw.get("budgets", {})),
        worker=_section(WorkerSettings, raw.get("worker", {}), quiet_hours=_quiet_hours),
        workroom=_section(WorkroomSettings, raw.get("workroom", {}), tools_on_server=tuple),
        push=_section(PushSettings, raw.get("push", {})),
        browser=_section(BrowserSettings, raw.get("browser", {}), wait_for_you_hours=_hours),
        source=path,
        warnings=tuple(text for _, text in unknown),
    )


def load_or_exit(path: Path | None, program: str) -> Settings:
    """``load_settings`` for a command: a config that can't be used stops the command with one plain line (no
    traceback), and what nothing reads in it (a typo, most often) is said on stderr as a warning."""
    try:
        settings = load_settings(path)
    except (OSError, ValueError) as problem:
        raise SystemExit(f"{program}: {problem}") from None
    for line in settings.warnings:
        print(f"{program}: warning: {line}", file=sys.stderr)
    return settings


class PrivateFileError(Exception):
    """A file that must be private can't be used. The message is short and never holds what's in the file."""


class KeyFileError(PrivateFileError):
    """The Claude key file can't be used."""


def private_text(path: Path, what: str, error: type[PrivateFileError] = PrivateFileError) -> str:
    """The text of a file that holds a secret, which has to be a plain file nobody else can read.

    ``what`` names it in the messages ("Claude key file"). The messages carry the file's name, never its path
    or its text."""
    try:
        info = path.stat()
    except OSError:
        raise error(f"The {what} {path.name} can't be read.") from None
    if not stat.S_ISREG(info.st_mode):
        raise error(f"The {what} {path.name} isn't a file.")
    if os.name == "posix" and info.st_mode & 0o077:
        raise error(f"The {what} {path.name} can be read by other people. Run chmod 600 on it.")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise error(f"The {what} {path.name} can't be read.") from None


def under_data_dir(settings: Settings, name: str) -> Path:
    """A path from the config: relative ones are under data_dir."""
    path = Path(name.strip()).expanduser()
    return path if path.is_absolute() else settings.server.data_dir / path


def claude_key_file(settings: Settings) -> Path | None:
    """The key file the config names, with a relative path put under data_dir."""
    name = settings.claude.api_key_file.strip()
    return under_data_dir(settings, name) if name else None


def claude_key(settings: Settings) -> str | None:
    """The Claude API key: from the key file if the config names one, else from the environment.

    None when there is no key. Raises ``KeyFileError`` when the key file is named but can't be
    used: missing, empty, or readable by other people. The key is never logged and never in an
    error message, and neither is the path (only the file's name).

    With Keys on (``[zones]``, see ``zones.py``) the answer is a ``HeldKey``: a stand-in that names the key
    Keys holds, never the key itself."""
    from .zones import held_claude_key

    if (held := held_claude_key(settings)) is not None:
        return held
    path = claude_key_file(settings)
    if path is not None:
        key = private_text(path, "Claude key file", KeyFileError).strip()
        if not key or any(ch.isspace() for ch in key):
            raise KeyFileError(f"The Claude key file {path.name} should hold only the key.")
        return key
    name = settings.claude.api_key_env.strip()
    return (os.environ.get(name) or "").strip() or None if name else None


def mcp_headers(settings: Settings, server: McpServerSettings) -> dict[str, str]:
    """The headers an MCP server wants (a token, say), from its private file: one ``Name: value`` per line.

    Raises ``PrivateFileError`` if the file is named but can't be used. Nothing in it is ever logged."""
    if not server.headers_file:
        return {}
    path = under_data_dir(settings, server.headers_file)
    headers: dict[str, str] = {}
    for number, line in enumerate(private_text(path, "headers file").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, colon, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if not colon or not name or not value or not re.fullmatch(r"[A-Za-z0-9-]+", name) or any(ord(c) < 32 for c in value):
            raise PrivateFileError(f"The headers file {path.name} has a line that isn't like Name: value (line {number}).")
        headers[name] = value
    return headers
