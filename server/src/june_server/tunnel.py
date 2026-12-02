"""The Cloudflare tunnel for the Claude app: what it may carry, and the config ``june setup`` writes for it.

Claude's cloud can't reach a private network, so the Claude app's connector needs a public address.
That address only needs June's MCP server and its sign-in: ``/mcp``, ``/oauth/...`` and
``/.well-known/oauth-...``. Everything else, the phone's ``/v1`` above all, stays off it: the phone
uses Tailscale or the home network. ``june doctor`` checks it from outside (``doctor.Doctor.tunnel``).
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from .home import write_private

# What the tunnel forwards, as a cloudflared ingress path (a regular expression on the request's path).
CONNECT_PATHS = r"^/(mcp/?|oauth/.*|\.well-known/oauth-.*)$"
CONFIG_FILE = "cloudflared.yml"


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
