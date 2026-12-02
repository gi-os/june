"""``june-server connections``: see which apps Claude is signed in through, and end one.

It works on the token file in the data folder, so it needs no running server and no token.
A running server reads the file again when it changes, so a revoked connection stops at once.
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from ..config import load_settings
from .store import Connections


def run(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="june-server connections", description="List the apps signed in to June's MCP server, or end one.")
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    parser.add_argument("action", nargs="?", choices=["list", "revoke"], default="list")
    parser.add_argument("id", nargs="?", help="the connection to end, from the list")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as problem:
        raise SystemExit(f"june-server: cannot read the config: {problem}") from None
    store = Connections(settings.server.data_dir / "connect")

    if args.action == "revoke":
        if not args.id:
            raise SystemExit("june-server: say which connection to end. `june-server connections` lists them.")
        if not store.revoke(args.id):
            raise SystemExit(f"june-server: there is no connection {args.id}.")
        print(f"Ended {args.id}. It stops working at once.")
        return

    found = store.connections()
    if not found:
        print("No apps are signed in.")
    for link in found:
        approved = dt.datetime.fromtimestamp(link["created"]).strftime("%Y-%m-%d")
        print(f"{link['id']}  {link['name']}  approved {approved}")
