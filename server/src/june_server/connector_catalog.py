"""The services June can offer to connect, each with its own MCP server and its own sign-in page.

Only public service addresses are here, nothing about the owner. Each address was checked against the
service's own documentation (the page is named in ``docs``), and each service signs you in with OAuth in
the browser and lets June register itself (dynamic client registration), so no key is pasted anywhere.
A service June could not confirm that way is left out; the server's config can add more
(``[[connectors.add]]``) and turn any of these off (``[connectors] off``).
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .config_types import typed

CONNECTOR_ID = re.compile(r"con_[a-z0-9]{1,20}")
DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def _private_address(host: str | None) -> bool:
    """An address written out (not a name) that is inside the home network or this machine."""
    try:
        return not ipaddress.ip_address((host or "").strip("[]")).is_global
    except ValueError:
        return False


@typed("[[connectors.add]]")
@dataclass(frozen=True)
class Entry:
    id: str  # con_notion: the Source id, and what goes in never_send
    name: str  # as Setup shows it
    does: str  # one line, plain words, on what June can do with it
    url: str  # the service's MCP server
    domains: tuple[str, ...] = ()  # mail from these (and their subdomains) means you use the service
    words: tuple[str, ...] = ()  # names you would say in chat
    match_case: bool = False  # for a name that is also a plain word ("Linear")
    asks: tuple[str, ...] = ()  # patterns for what you might ask for without naming it ("my todo list")
    docs: str = ""  # the service's own page that names the address
    approve: str = "writes"  # "writes": a tool that only reads runs at once, the rest ask. "all": every call asks
    # What a sign-in asks for. A service with read scopes gives June a key that can only read when the account is read
    # only; one with none can't (the account says so: ``token_can_write``). ``write_scopes`` are asked for as well when
    # changes are allowed. Space-separated, as OAuth writes them.
    read_scopes: str = ""
    write_scopes: str = ""

    def __post_init__(self) -> None:
        where = f"[[connectors.add]] {self.id!r}"
        if not isinstance(self.id, str) or not CONNECTOR_ID.fullmatch(self.id):
            raise ValueError(f"{where}: id looks like con_notion (con_, then letters and digits, up to 24 characters in all)")
        for field_name in ("name", "does", "url"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{where}: {field_name} is needed")
        if len(self.name) > 40 or len(self.does) > 120:
            raise ValueError(f"{where}: name is at most 40 characters and does at most 120")
        address = urlsplit(self.url)
        local = address.scheme == "http" and address.hostname in ("127.0.0.1", "localhost", "::1")
        if not (address.scheme == "https" and address.hostname) and not local:
            raise ValueError(f"{where}: url is https (http only for this machine)")
        if address.scheme == "https" and _private_address(address.hostname):
            raise ValueError(f"{where}: url is a public address (an address inside the home network can't be reached)")
        if not all(isinstance(domain, str) and DOMAIN.fullmatch(domain) for domain in self.domains):
            raise ValueError(f"{where}: domains are lower-case host names like notion.so")
        if self.approve not in ("writes", "all"):
            raise ValueError(f'{where}: approve is "writes" or "all"')
        if not all(isinstance(word, str) and word.strip() for word in self.words):
            raise ValueError(f"{where}: words are names, like Notion")
        for pattern in self.asks:
            try:
                re.compile(pattern)
            except (re.error, TypeError):
                raise ValueError(f"{where}: asks has a pattern that isn't a regular expression") from None

    def mail_from(self, address: str) -> bool:
        """Whether a mail address belongs to this service's domains (or a subdomain of one)."""
        host = address.rpartition("@")[2].strip().lower().rstrip(">")
        return any(host == domain or host.endswith("." + domain) for domain in self.domains)

    def named_in(self, text: str) -> bool:
        """Whether a chat message names the service."""
        flags = 0 if self.match_case else re.IGNORECASE
        return any(re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, flags) for word in (*self.words, self.name))


# The services below are the ones whose own documentation gives the address and says you sign in with OAuth.
BUILT_IN: tuple[Entry, ...] = (
    Entry(
        id="con_notion", name="Notion", does="Search, read and add pages",
        url="https://mcp.notion.com/mcp", domains=("notion.so", "notion.com", "makenotion.com"), words=("Notion",),
        docs="https://developers.notion.com/guides/mcp/get-started-with-mcp",
    ),
    Entry(
        id="con_linear", name="Linear", does="Find, read and create issues",
        url="https://mcp.linear.app/mcp", domains=("linear.app",), words=("Linear",), match_case=True,
        docs="https://linear.app/docs/mcp",
    ),
    Entry(
        id="con_todoist", name="Todoist", does="Look at and add your tasks",
        url="https://ai.todoist.net/mcp", domains=("todoist.com",), words=("Todoist",),
        asks=(r"\b(add|put)\b[^.?!]{0,60}\b(to|on|onto) my (to-?do|task)( list)?\b",),
        docs="https://developer.todoist.com/api/v1/todoist-mcp.md",
    ),
    Entry(
        id="con_atlassian", name="Atlassian", does="Search and update Jira and Confluence",
        url="https://mcp.atlassian.com/v2/mcp", domains=("atlassian.com", "atlassian.net", "jira.com"),
        words=("Jira", "Confluence", "Atlassian"),
        docs="https://support.atlassian.com/atlassian-rovo-mcp-server/docs/getting-started-with-the-atlassian-remote-mcp-server/",
    ),
    Entry(
        id="con_calendly", name="Calendly", does="See your meetings and booking times",
        url="https://mcp.calendly.com", domains=("calendly.com",), words=("Calendly",),
        asks=(r"\b(booking|scheduling) (link|page)\b",),
        docs="https://developer.calendly.com/calendly-mcp-server",
    ),
)


def catalog(added: tuple[Entry, ...] = ()) -> dict[str, Entry]:
    """The built-in services, with the config's additions (an entry with a built-in's id replaces it)."""
    known = {entry.id: entry for entry in BUILT_IN}
    for entry in added:
        known[entry.id] = entry
    return known
