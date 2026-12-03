"""The Cloudflare tunnel for the Claude app: what it may carry, and the config ``june setup`` writes for it.

Claude's cloud can't reach a private network, so the Claude app's connector needs a public address.
That address only needs June's MCP server and its sign-in: ``/mcp``, ``/oauth/...`` and
``/.well-known/oauth-...``. Everything else, the phone's ``/v1`` above all, stays off it: the phone
uses Tailscale or the home network.

``june setup`` and ``june doctor`` (``doctor.Doctor.tunnel``) look for a cloudflared running here and
read the routes in the config file it uses. The doctor also fetches the address through the tunnel
from this machine.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .home import write_private

# What the tunnel forwards, as a cloudflared ingress path (a regular expression on the request's path).
CONNECT_PATHS = r"^/(mcp/?|oauth/.*|\.well-known/oauth-.*)$"
CONFIG_FILE = "cloudflared.yml"
# Where cloudflared looks for its config when it is given no --config.
DEFAULT_PLACES = ("~/.cloudflared", "~/.cloudflare-warp", "~/cloudflare-warp", "/etc/cloudflared", "/usr/local/etc/cloudflared")
# Paths of June's that are not the Claude app's: if one gets through, the whole port is open.
OTHER_PATHS = ("/healthz", "/v1/today", "/pair")
# Paths the Claude app needs: its MCP address, a sign-in step, and discovery.
CONNECT_NEEDS = ("/mcp", "/oauth/authorize", "/.well-known/oauth-protected-resource")
# The services `cloudflared service install` sets up, by the file each leaves, and how to restart each.
SERVICES = (
    ("~/Library/LaunchAgents/com.cloudflare.cloudflared.plist", "launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared"),
    ("/Library/LaunchDaemons/com.cloudflare.cloudflared.plist", "sudo launchctl kickstart -k system/com.cloudflare.cloudflared"),
    ("/etc/systemd/system/cloudflared.service", "sudo systemctl restart cloudflared"),
)


def config_text(address: str, port: int) -> str:
    """A cloudflared config whose only route is June's connect paths on ``address``; anything else gets 404."""
    host = urlsplit(address).hostname or ""
    return (
        "# Written by june setup. This tunnel carries only what the Claude app needs from June:\n"
        "# /mcp, /oauth/ and /.well-known/oauth-. The phone never uses it, and anything else gets 404.\n"
        "# Run it with: cloudflared tunnel --config <this file> run <your tunnel's name>\n"
        "ingress:\n"
        f"  - hostname: {host}\n"
        f"    path: '{CONNECT_PATHS}'\n"
        f"    service: http://127.0.0.1:{port}\n"
        "  - service: http_status:404\n"
    )


def write_config(folder: Path, address: str, port: int) -> Path:
    """Write the config next to June's settings, readable only by you. Returns where it went."""
    path = folder / CONFIG_FILE
    write_private(path, config_text(address, port))
    return path


def is_public_tunnel(address: str) -> bool:
    """An https address that is not on a tailnet: reachable from the internet, so a tunnel's."""
    parts = urlsplit(address.strip())
    return parts.scheme == "https" and bool(parts.hostname) and not (parts.hostname or "").endswith(".ts.net")


def restart_hint(services: Iterable[tuple[str, str]] = SERVICES) -> str:
    """How to restart cloudflared: the command for the service ``cloudflared service install`` set up, when its
    file is here. A tunnel run some other way (your own launch agent, say) has its own name, so then it is general."""
    for file, command in services:
        if Path(file).expanduser().is_file():
            return f"restart cloudflared: {command}"
    return "restart the service that runs cloudflared"


# --- a cloudflared already running here ---


@dataclass(frozen=True)
class Running:
    """A cloudflared tunnel running on this machine.

    ``config`` is the file its routes come from. It is None when they come from Cloudflare's dashboard
    (it runs with a token) or no config file could be found."""

    config: Path | None


def running_tunnel(commands: str, places: Iterable[str] = DEFAULT_PLACES) -> Running | None:
    """The cloudflared tunnel running here, from the output of ``ps``, or None.

    Only the config file's path is kept from a command line: a tunnel run with a token has it there."""
    for line in commands.splitlines():
        words = line.split()
        if not words or Path(words[0]).name != "cloudflared" or "tunnel" not in words:
            continue
        if any(word == "--token" or word.startswith("--token=") for word in words):
            return Running(None)
        for index, word in enumerate(words):
            if word.startswith("--config="):
                return Running(Path(word.split("=", 1)[1]).expanduser())
            if word == "--config" and index + 1 < len(words):
                return Running(Path(_one_path(words[index + 1 :])).expanduser())
        for place in places:
            for name in ("config.yml", "config.yaml"):
                found = Path(place).expanduser() / name
                if found.is_file():
                    return Running(found)
        return Running(None)
    return None


def _one_path(words: list[str]) -> str:
    """A path ``ps`` printed without quotes, which may hold spaces: up to the first word ending in .yml or .yaml."""
    for end, word in enumerate(words):
        if word.endswith((".yml", ".yaml")):
            return " ".join(words[: end + 1])
    return words[0]


# --- what a config does with one address ---


def ingress(text: str) -> list[dict[str, str]]:
    """The ingress rules of a cloudflared config: each rule's hostname, path and service.

    A small reader for the layout cloudflared's docs use, not all of YAML."""
    rules: list[dict[str, str]] = []
    inside = False
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[0].isspace() and not stripped.startswith("-"):
            inside = stripped.split("#")[0].strip() == "ingress:"
            continue
        if not inside:
            continue
        if stripped.startswith("-"):
            rules.append({})
            stripped = stripped[1:].strip()
        key, colon, value = stripped.partition(":")
        key = key.strip()
        if colon and rules and key in ("hostname", "path", "service") and key not in rules[-1]:
            rules[-1][key] = _plain(value.strip())
    return rules


def _plain(value: str) -> str:
    if value[:1] in ("'", '"'):
        quote = value[0]
        end = value.rfind(quote)
        inner = value[1:end] if end > 0 else value[1:]
        return inner.replace("''", "'") if quote == "'" else inner.replace("\\\\", "\\")
    return value.split(" #")[0].strip()


def _names(pattern: str, host: str) -> bool:
    pattern = pattern.lower()
    return pattern == host or (pattern.startswith("*.") and host.endswith(pattern[1:]))


@dataclass(frozen=True)
class Routes:
    """What a tunnel config does with June's address."""

    everything: bool  # June's other paths (the phone's /v1, /healthz) get through
    connect: bool  # the Claude app's paths get through
    catch_all: bool  # the last rule answers everything else with an HTTP status


def routes_for(text: str, host: str) -> Routes | None:
    """What the config ``text`` lets through for ``host``, or None when it has no rule naming that host."""
    rules, host = ingress(text), host.lower()
    if not any(_names(rule.get("hostname", ""), host) for rule in rules if rule.get("hostname")):
        return None

    def through(path: str) -> bool:
        for rule in rules:
            if rule.get("hostname") and not _names(rule["hostname"], host):
                continue
            if rule.get("path") and not re.search(rule["path"], path):
                continue
            service = rule.get("service", "")
            return bool(service) and not service.startswith("http_status:")
        return False

    last = rules[-1]
    try:
        return Routes(
            everything=any(through(path) for path in OTHER_PATHS),
            connect=all(through(path) for path in CONNECT_NEEDS),
            catch_all=not last.get("hostname") and not last.get("path") and last.get("service", "").startswith("http_status:"),
        )
    except re.error:
        return None


def read_routes(config: Path, host: str) -> Routes | None:
    """``routes_for`` the file at ``config``, or None when it can't be read."""
    try:
        return routes_for(config.read_text(), host)
    except (OSError, UnicodeDecodeError):
        return None
