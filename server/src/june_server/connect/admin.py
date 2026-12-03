"""``june connections``: see which apps Claude is signed in through, end one, and let a new one in.

- ``june connections`` lists every connection: its id, the app's name, when you approved it,
  when it was last used, and where its sign-in returns to. Then whether adding an app is open.
- ``june connections revoke <id>`` ends one. Its tokens stop working at once.
- ``june connections open`` lets one new app in for ten minutes (``--minutes`` to change it).
  It closes again by itself once a new app is connected. ``june connections close`` closes it now.

Connected apps are devices (contract 0.10), so the list and the ids are the ones ``june devices``
shows, and ending one here or there is the same thing.

It works on the files in the data folder, so it needs no running server and no token.
A running server reads them again when they change.
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from ..config import load_settings
from ..devices import Devices, DevicesFileError
from .store import REGISTRATION_SECONDS, Connections

MOST_MINUTES = 60


def _when(stamp: float | int | None, form: str = "%Y-%m-%d %H:%M") -> str:
    return dt.datetime.fromtimestamp(stamp).strftime(form) if stamp else "never"


def _apps(devices: Devices) -> list[dict]:
    return [item for item in devices.listing() if item.get("via") == "sign_in"]


def run(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="june connections",
        description="List the apps signed in to June's MCP server, end one, or let a new one in for a few minutes.",
    )
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    parser.add_argument("action", nargs="?", choices=["list", "revoke", "open", "close"], default="list")
    parser.add_argument("id", nargs="?", help="the connection to end, from the list")
    parser.add_argument("--minutes", type=int, default=REGISTRATION_SECONDS // 60, help="how long open lets a new app in (1 to 60)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as problem:
        raise SystemExit(f"june: cannot read the config: {problem}") from None
    store = Connections(settings.server.data_dir / "connect")
    try:
        devices = Devices(settings.server.data_dir)
    except DevicesFileError as problem:
        raise SystemExit(f"june: {problem}") from None

    if args.action == "revoke":
        if not args.id:
            raise SystemExit("june: say which connection to end. june connections lists them.")
        from ..sentinel import Sentinel  # late: only a removal writes to the log

        devices.note = Sentinel(settings.server.data_dir, repair=False).admin  # the gate's log, as the server writes it
        if args.id not in {app["id"] for app in _apps(devices)} or devices.revoke_id(args.id, by="terminal") is None:
            raise SystemExit(f"june: there is no connected app {args.id}. june connections lists them.")
        print(f"Ended {args.id}. It stops working at once.")
        return

    if args.action == "open":
        if not 1 <= args.minutes <= MOST_MINUTES:
            raise SystemExit(f"june: --minutes is 1 to {MOST_MINUTES}.")
        until = store.open_registration(args.minutes * 60)
        print(f"Adding an app is open until {_when(until, '%H:%M')}.")
        print("Add June in the Claude app now, then approve it on your phone.")
        print("It closes again once a new app is connected. To close it sooner: june connections close")
        return

    if args.action == "close":
        store.close_registration()
        print("Adding an app is closed.")
        return

    found = _apps(devices)
    if not found:
        print("No apps are signed in.")
    for app in found:
        used = app["last_seen"][:16].replace("T", " ") or "never"
        print(f"{app['id']}  {app['device_name']}  approved {app['paired_at'][:10]}  last used {used}  returns to {app['returns_to'] or 'unknown'}")
    until = store.registration_until()
    print(f"Adding an app is open until {_when(until, '%H:%M')}." if until else "Adding an app is closed. To let one in: june connections open")
