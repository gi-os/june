"""``june browser``: the sites June's browser remembers asking for a person check (issue 410).

- ``june browser sites`` lists them: each site (its registered domain), how many times it asked, and the last day.
- ``june browser forget <site>`` forgets one site. ``june browser clear`` forgets them all.

This is browsing history, so it is kept with the browser's own data, in June's browser profile folder
(``<data_dir>/browser/sites.json``). A running server holds it in memory and writes it back, so forget and clear
refuse while June answers: stop her first (``june stop``), then start her again.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .checks import healthy
from .devices import data_folder
from .home import DEFAULT_PORT, load_view, resolve_config
from .person_check import Sites, site_of

SITES_FILE = Path("browser") / "sites.json"


def run(argv: list[str], *, say=print, answers=healthy) -> int:
    parser = argparse.ArgumentParser(
        prog="june browser",
        description="List the sites June's browser remembers asking for a person check, forget one, or clear them all.",
    )
    parser.add_argument("action", nargs="?", choices=["sites", "forget", "clear"], default="sites")
    parser.add_argument("site", nargs="?", help="the site to forget, as june browser sites shows it")
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it isn't where the settings say")
    args = parser.parse_args(argv)
    found = resolve_config(args.config)
    try:
        view = load_view(found) if found is not None and found.is_file() else None
    except ValueError as problem:
        say(f"june browser: {problem}")
        return 1
    if view is None and args.data_dir is None:
        say("june browser: no settings found. Point it at June's data folder with --data-dir.")
        return 1
    folder = data_folder(view, args.data_dir) if view is not None else args.data_dir.expanduser().absolute()
    sites = Sites(folder / SITES_FILE)

    if args.action == "sites":
        if not sites.sites:
            say("June's browser remembers no site asking for a person check.")
            return 0
        say("Sites that asked for a person check (site, times, last day):")
        for site, (times, last, _) in sorted(sites.sites.items(), key=lambda item: item[1][1], reverse=True):
            say(f"  {site}  {times}  {last.isoformat()}")
        return 0

    address = view.local_address if view is not None else f"http://127.0.0.1:{DEFAULT_PORT}"
    if answers(address, timeout=2.0):
        say("June is running and keeps this list in memory, so it would be written back. Stop her first (june stop), then try again.")
        return 1
    if args.action == "forget":
        site = site_of(f"https://{args.site}/") if args.site else ""
        if not site:
            say("june browser: say which site to forget. june browser sites lists them.")
            return 2
        if site not in sites.sites:
            say(f"June's browser remembers nothing about {site}.")
            return 0
        sites.forget(site)
        say(f"Forgot {site}.")
        return 0
    sites.clear()
    say("Cleared: June's browser remembers no site asking for a person check.")
    return 0
