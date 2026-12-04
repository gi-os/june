"""The everyday ``june`` commands: start, stop, restart, status, logs, pair, devices, install-browser, uninstall."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .checks import Tools, healthy, playwright_present
from .config import LOCAL_CONFIG
from .devices import Devices, DevicesFileError, RemovalNotSaved, data_folder
from .errors import ApiError
from .home import DEFAULT_PORT, View, load_view, resolve_config
from .wizard import Wizard, devices_in, real_tools

HELP = {
    "start": "Start June in the background.",
    "stop": "Stop June. It starts again at login.",
    "restart": "Restart June, for example after changing settings.",
    "status": "Show whether June is running and how many phones are paired.",
    "logs": "Follow June's log.",
    "pair": "Open pairing for ten minutes, show the link and QR code, and wait for a phone.",
    "devices": "List the paired devices and which ones wait for approval. june devices approve <id> approves one, june devices revoke <id> removes one.",
    "install-browser": "Download Chromium, which June's browser uses.",
    "uninstall": "Remove June's background service. Your data and settings stay.",
}


def _view(path: Path | None) -> View | None:
    found = resolve_config(path)
    if found is None or not found.is_file():
        return None
    return load_view(found)


def _wait_until_up(address: str, tools: Tools) -> bool:
    for _ in range(40):
        if healthy(address, timeout=1.0):
            return True
        tools.sleep(0.5)
    return False


def devices_command(argv: list[str], tools: Tools) -> int:
    """``june devices``, ``june devices approve <id>`` and ``june devices revoke <id>``. They work on the files, so June need
    not be running (a server that is running notices the change). A warning from the files it works on is not for what it
    prints: it says what happened in its own words, and nothing else."""
    june = logging.getLogger("june")
    quiet = logging.NullHandler()  # with a handler on the way, Python prints no warning of its own to the terminal
    june.addHandler(quiet)
    try:
        return _devices_command(argv, tools)
    finally:
        june.removeHandler(quiet)


def _devices_command(argv: list[str], tools: Tools) -> int:
    parser = argparse.ArgumentParser(prog="june devices", description=HELP["devices"])
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, for a server started by hand from another folder (it prints it when it starts)")
    parser.add_argument("action", nargs="?", choices=("list", "approve", "revoke"), default="list")
    parser.add_argument("device", nargs="?", help="the id to approve or remove, as `june devices list` shows it")
    args = parser.parse_intermixed_args(argv)
    say = tools.say
    try:
        view = _view(args.config)
    except ValueError as problem:
        say(f"june devices: {problem}")
        return 1
    try:
        folder = data_folder(view, args.data_dir) if view is not None or args.data_dir is not None else Path.cwd() / "data"
        devices = Devices(folder)  # no settings: the built-in default folder
    except DevicesFileError as problem:
        say(f"june devices: {problem}")
        return 1
    def written(event: str, record: dict, by: str) -> None:
        """What happened to a device that waits, in the gate's log, as made at the terminal."""
        from . import signing
        from .sentinel import Sentinel

        signing.device_event(Sentinel(folder, repair=False), event, record, by)

    devices.on_event = written
    if args.action == "approve":
        if not args.device:
            say("Say which one: june devices approve <id>. The ids are in june devices.")
            return 2
        try:
            from .sentinel import Sentinel  # late: only a change to a device writes to the log

            devices.note = Sentinel(folder, repair=False).admin  # the gate's log, as the server writes it
            approved = devices.approve_here(args.device, "terminal")
        except ApiError as problem:
            say(problem.message)
            return 1
        if approved is None:
            say(f"There is no paired device {args.device}. See june devices.")
            return 1
        say(f"Approved {approved.get('device_name') or 'the device'} ({args.device}). It can use June now.")
        return 0
    if args.action == "revoke":
        if not args.device:
            say("Say which one: june devices revoke <id>. The ids are in june devices.")
            return 2
        from .sentinel import Sentinel  # late: only a removal writes to the log

        gate = Sentinel(folder, repair=False)
        devices.note = gate.admin  # the gate's log, as the server writes it
        try:
            removed = devices.revoke_id(args.device, by="terminal", once=True)
        except RemovalNotSaved:  # a full disk: nothing was written, so it is still paired
            say(f"Could not remove {args.device}: the change could not be saved, so nothing was removed and it is still paired. Free some space and run this again.")
            return 1
        if removed is None:
            say(f"There is no paired device {args.device}. See june devices.")
            return 1
        say(f"Removed {removed.get('device_name') or 'the device'} ({args.device}). It can't use June any more.")
        if gate.waiting_lines():  # this command ends, so nothing will write the line later
            gate.leave()
            say("The log could not be written, so this removal is not in it.")
        return 0
    found = devices.listing()
    if not found:
        say("No phones are paired. Run june pair to add one.")
        return 0
    for item in found:  # an app that signed in over MCP says where its sign-in returns to
        if item.get("via") == "sign_in":
            hosts = [urlsplit(origin).hostname or origin for origin in item["returns_to"].split(", ") if origin]
            item["device_name"] += f" (app, returns to {', '.join(hosts) or 'unknown'})"
    width = max(len(item["device_name"]) for item in found)
    say(f"{'ID':<12} {'NAME':<{max(width, 4)}}  {'PAIRED':<10}  {'LAST SEEN':<16}  WAITING")
    for item in found:
        say(f"{item['id']:<12} {item['device_name']:<{max(width, 4)}}  {item['paired_at'][:10]:<10}  {item['last_seen'][:16].replace('T', ' ') or 'never':<16}  {_waiting_words(item)}".rstrip())
    if any(item.get("waiting_until") for item in found):
        say("A device that waits opens nothing until it is approved. Compare its check code with the one on the device, then june devices approve <id>.")
    return 0


def _waiting_words(item: dict) -> str:
    """For ``june devices``: whether a device waits for approval, for how long, and its check code."""
    import datetime as dt

    from . import clock

    if not item.get("waiting_until"):
        return ""
    try:
        left = int((dt.datetime.fromisoformat(item["waiting_until"]) - clock.now()).total_seconds() // 60)
    except ValueError:
        left = 0
    code = f", check code {item['check_code']}" if item.get("check_code") else ", no check code yet"
    return f"waits, {left} min left{code}" if left > 0 else "its hour ran out"


def run(command: str, argv: list[str], tools: Tools | None = None) -> int:
    if command == "devices":
        return devices_command(argv, tools or real_tools())
    parser = argparse.ArgumentParser(prog=f"june {command}", description=HELP[command])
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, for a server started by hand from another folder (it prints it when it starts)")
    args = parser.parse_args(argv)
    tools = tools or real_tools()
    say = tools.say
    service = tools.service

    if command == "install-browser":
        return install_browser(tools)

    try:
        view = _view(args.config)
    except ValueError as problem:
        say(f"june {command}: {problem}")
        return 1

    if command == "pair":
        if view is None:
            # No settings anywhere: June runs on its built-in defaults, with its data in ./data. That works for
            # trying it out, so open pairing for it and show the code.
            say("No settings found, so this uses June's defaults (data in ./data on this machine).")
            try:
                return 0 if Wizard(Path.cwd() / LOCAL_CONFIG, tools, args.data_dir).pair() else 1  # a file that is not there reads as empty
            except OSError as problem:
                say(f"june pair: couldn't open pairing ({problem.strerror or problem}). Free some space or fix the data folder, then run it again.")
                return 1
        try:
            return 0 if Wizard(view.path, tools, args.data_dir).pair() else 1
        except OSError as problem:  # a full disk, or a data folder that can't be written
            say(f"june pair: couldn't open pairing ({problem.strerror or problem}). Free some space or fix the data folder, then run it again.")
            return 1

    address = view.local_address if view else f"http://127.0.0.1:{DEFAULT_PORT}"
    if service is None:
        if tools.container:
            say("In Docker, compose runs June: docker compose up -d, docker compose stop, docker compose logs june")
        else:
            say("This system has no background service for June. Run it in a window with: june serve")
        return 1
    if command == "uninstall":
        removed = service.remove()
        say("Removed June's background service." if removed else "June was not set up as a background service.")
        say("Your data and settings are still there. To remove the program too: uv tool uninstall june-server")
        if view:
            say(f"Your data: {view.data_dir}")
            say(f"Your settings: {view.path}")
        return 0
    if command == "status":
        state = "running" if service.running() else "stopped" if service.installed() else "not set up"
        say(f"Background service: {state}")
        say(f"Answers at {address}: {'yes' if healthy(address, timeout=2.0) else 'no'}")
        if view:
            say(f"Paired phones: {len(devices_in(data_folder(view, args.data_dir)))}")
        return 0
    if not service.installed():
        say("June is not set up as a background service. Run june setup.")
        return 1

    if command == "stop":
        service.stop()
        say("June stopped. It starts again at login, or with june start.")
        return 0
    if command in ("start", "restart"):
        started = service.start() if command == "start" else service.restart()
        if not started:
            say("Could not start June. Run june doctor to see why.")
            return 1
        say("June is running." if _wait_until_up(address, tools) else "June did not answer yet. See what it says: june logs")
        return 0
    if command == "logs":
        try:
            return subprocess.call(service.log_command())
        except KeyboardInterrupt:
            return 0
        except OSError as problem:
            say(f"Could not show the log: {problem.strerror or problem}")
            return 1
    return 2  # not reached: the command was checked by the caller


def install_browser(tools: Tools) -> int:
    """Download Chromium with the Playwright that came with June."""
    if not playwright_present():
        tools.say("This version of June has no browser yet, so there is nothing to download.")
        return 0
    tools.say("Downloading Chromium (about 150 MB)...")
    code = subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])
    if code:
        tools.say("Could not download Chromium. Check the internet connection and run june install-browser again.")
    return code
