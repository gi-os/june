"""``config/june.example.toml`` says what the code does: it shows every key the code reads, the defaults it shows
are the code's, and copying it as it is sets nothing that isn't set on purpose (issue 523)."""

import dataclasses
import re
import tomllib
from pathlib import Path

import pytest

from june_server import config
from june_server.inbox.settings import InboxSettings
from june_server.zones import Zones

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "june.example.toml"
HEADER = re.compile(r"^#?\s*(\[{1,2})([a-z_.]+)\]{1,2}\s*$")
KEY = re.compile(r"^#?\s*([a-z_]+)\s*=\s*(.*)$")

# Which Settings attribute holds each table of the file.
ATTRIBUTE = {"machines.gpu": "gpu", "machines.mac": "mac"}

# Shown with a value that is not the code's default, for a reason the example gives.
DIFFERENT_ON_PURPOSE = {
    ("server", "soul_file"), ("server", "public_url"), ("server", "connect_url"),  # empty means "not set"; the line shows one
    ("machines.gpu", "base_url"), ("machines.mac", "ssh_host"),  # a placeholder, commented out so it can't count as set
    ("mcp.servers", "args"), ("mcp.servers", "run_at_once"), ("mcp.servers", "headers_file"),  # an example server
    ("connectors.add", "words"), ("connectors.add", "asks"), ("connectors.add", "domains"),  # an example service
    ("connectors", "off"), ("connectors", "client_metadata_url"),
    ("zones", "keys_socket"),
    ("workroom", "backend"),  # the example lists the choices, the default is empty
}


def lines() -> list[tuple[str, str, str, bool]]:
    """(table, key, text after the =, written as a comment) for every setting line of the example file."""
    found, table = [], ""
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        if match := HEADER.match(line):
            table = match[2]
        elif (match := KEY.match(line)) and table:
            found.append((table, match[1], match[2], line.lstrip().startswith("#")))
    return found


def expected() -> set[tuple[str, str]]:
    """Every (table, key) the code reads from the file."""
    keys: set[tuple[str, str]] = set()
    for name, cls in {**config.SECTIONS, **config.TABLE_LISTS}.items():
        skip = {"docs"} if cls is config.ConnectorEntry else set()  # not a setting: the catalog's own page
        keys |= {(name, field) for field in cls.__dataclass_fields__ if field not in skip}
    keys |= {("mcp", "most_tools")} | {("connectors", key) for key in config.OTHER_KEYS["connectors"] - {"add"}}
    keys |= {("inbox", key) for key in config.INBOX_KEYS} | {("zones", key) for key in config.ZONES_KEYS}
    return keys


def default_of(table: str, key: str):
    """What the code uses when the key is left out, as TOML would write it; ``dataclasses.MISSING`` if it has none."""
    cls = {**config.SECTIONS, **config.TABLE_LISTS, "inbox": InboxSettings, "zones": Zones}.get(table)
    if table == "mcp":
        cls = config.McpSettings
    if table == "connectors":
        cls = config.ConnectorSettings
    field = cls.__dataclass_fields__[key]
    if field.default is not dataclasses.MISSING:
        value = field.default
    elif field.default_factory is not dataclasses.MISSING:
        value = field.default_factory()
    else:
        return dataclasses.MISSING
    return list(value) if isinstance(value, tuple) else str(value) if isinstance(value, Path) else value


def test_the_example_shows_every_key_the_code_reads():
    shown = {(table, key) for table, key, _, _ in lines()}
    missing = sorted(expected() - shown)
    assert not missing, f"config/june.example.toml doesn't show these (a commented line is enough): {missing}"


def test_the_example_shows_no_key_the_code_does_not_read():
    unknown = sorted({(table, key) for table, key, _, _ in lines()} - expected())
    assert not unknown, f"config/june.example.toml shows keys nothing reads: {unknown}"


@pytest.mark.parametrize("table,key,text", [(t, k, v) for t, k, v, _ in lines() if (t, k) not in DIFFERENT_ON_PURPOSE])
def test_a_value_the_example_shows_is_the_default_unless_it_says_otherwise(table, key, text):
    try:
        shown = tomllib.loads(f"value = {text.split(' #')[0].strip()}")["value"]
    except tomllib.TOMLDecodeError:
        pytest.skip("not a value")  # prose that happens to start with a key's name
    default = default_of(table, key)
    if default is dataclasses.MISSING or default in ("", None, []):
        pytest.skip("the code has no default to compare with: the line is an illustration")
    assert shown == default, f"[{table}] {key} is {shown!r} in the example and {default!r} in the code"


def test_copying_the_example_as_it_is_changes_nothing_from_the_defaults():
    settings = config.load_settings(EXAMPLE)
    for name, cls in config.SECTIONS.items():
        loaded = getattr(settings, ATTRIBUTE.get(name, name))
        assert loaded == cls(), f"[{name}] differs from the defaults when the example is copied as it is"
    assert settings.gpu.base_url == "" and settings.mac.ssh_host == ""  # no placeholder counts as a setting


def test_no_line_of_the_example_that_is_not_a_comment_holds_a_placeholder():
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        if not line.lstrip().startswith("#"):
            assert not re.search(r"TAILSCALE-NAME|GPU-BOX|YOUR NAME|<[a-z-]+>", line), line


def test_the_example_loads_with_nothing_unknown_in_it():
    assert config.load_settings(EXAMPLE).warnings == ()
