"""``june-server``: start the API."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import shutil
import sys
from pathlib import Path

import uvicorn

from . import CONTRACT_VERSION, __version__
from .app import create_app
from .config import load_settings
from .devices import DevicesFileError
from .pair_page import pairing_link
from .probe import Probes
from .voice import find_soul

LOOPBACK = {"127.0.0.1", "localhost", "::1"}

PAIR_CODE_ENV = "JUNE_PAIR_CODE"


class Server(uvicorn.Server):
    """uvicorn, plus one thing: when asked to stop, tell the app first.

    A task event stream stays open for as long as the task runs, and the
    Today stream for as long as the app is open. Without this uvicorn waits
    for such streams, gives up, and cancels them with a traceback each.
    """

    def __init__(self, config: uvicorn.Config, on_exit) -> None:
        super().__init__(config)
        self._on_exit = on_exit

    def handle_exit(self, sig, frame) -> None:
        self._on_exit()
        super().handle_exit(sig, frame)


def check(argv: list[str]) -> None:
    """`june-server check`: look at the config and the machines, and say what is wrong."""
    parser = argparse.ArgumentParser(prog="june-server check", description="Check the config and the home machines.")
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as problem:
        raise SystemExit(f"june-server: cannot read the config: {problem}") from None

    problems = 0

    def line(what: str, fine: bool | None, text: str) -> None:
        nonlocal problems
        problems += fine is False
        print(f"{'ok ' if fine else '!! ' if fine is False else '-- '} {what:<12} {text}")

    print(f"June server {__version__}, API contract v{CONTRACT_VERSION}")
    line("Config", None if settings.source is None else True, str(settings.source or "none found, using built-in defaults"))

    folder = settings.server.data_dir
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".write-test").write_text("")
        (folder / ".write-test").unlink()
        line("Data folder", True, f"{folder.resolve()} can be written")
    except OSError as problem:
        line("Data folder", False, f"{folder.resolve()} cannot be written: {problem.strerror}")

    git = shutil.which("git")
    line("Git", bool(git), "found" if git else "not installed, and the wiki needs it")

    soul = find_soul(settings.server.soul_file)
    found = soul is not None and soul.is_file()
    line("SOUL.md", found, str(soul) if found else "not found: June has no personality to give the models")

    public = settings.server.public_url
    if not public:
        line("Public URL", None, "not set, so no pairing link ([server] public_url)")
    else:
        https = public.startswith("https://")
        line("Public URL", https, public if https else f"{public} is not https, and the app only takes https outside the home network")

    probes = Probes(settings)
    if not settings.gpu.base_url:
        line("GPU box", None, "not set up ([machines.gpu] base_url)")
    else:
        served = probes.gpu_models()
        if served is None:
            line("GPU box", False, f"{settings.gpu.base_url} does not answer")
        else:
            line("GPU box", True, f"{settings.gpu.base_url} answers with {len(served)} models")
            for label, model in (("Main model", settings.gpu.main_model), ("Fast model", settings.gpu.fast_model)):
                line(label, model in served, f"{model} is {'there' if model in served else 'not on the GPU box'}")

    if not settings.mac.ssh_host:
        line("Mac", None, "not set up ([machines.mac] ssh_host)")
    else:
        line("Mac", probes.mac_answers(), f"{settings.mac.ssh_host} {'answers' if probes.mac_answers() else 'does not answer'} on the ssh port")

    # Only whether there is a key June can use. The key itself is never printed.
    on_claude = settings.brain.provider == "claude"
    has_key = probes.cloud_key_is_set()
    if settings.claude.api_key_file:
        said = f"{settings.claude.api_key_file} has a key" if has_key else f"{settings.claude.api_key_file} can't be used (missing, empty, or not private: chmod 600)"
    else:
        key = settings.claude.api_key_env
        said = f"${key} is set" if has_key else f"${key} is not set"
    if on_claude:
        line("Brain", has_key, f"June runs on Claude: {said}")
    else:
        line("Cloud agent", True if has_key else None, said + ("" if has_key else ", so the cloud agent is off"))

    if problems:
        raise SystemExit(f"{problems} thing{'' if problems == 1 else 's'} to fix.")
    print("Nothing to fix.")


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["check"]:
        return check(argv[1:])
    if argv[:1] == ["connections"]:
        from .connect.admin import run as connections

        return connections(argv[1:])
    parser = argparse.ArgumentParser(
        prog="june-server",
        description="June's home server.",
        epilog="`june-server check` looks at the config and the home machines without starting the server. "
        "`june-server connections` lists the Claude apps signed in to MCP, and ends one.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="config file (default: $JUNE_CONFIG, then config/june.local.toml, then built-in defaults)",
    )
    parser.add_argument("--host", help="address to listen on (default: from config, else 127.0.0.1)")
    parser.add_argument("--port", type=int, help="port to listen on (default: from config, else 8787)")
    parser.add_argument(
        "--pair-code",
        default=os.environ.get(PAIR_CODE_ENV),
        help=f"use this pairing code instead of a random one, for development (or ${PAIR_CODE_ENV})",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = dataclasses.replace(load_settings(args.config), pair_code=args.pair_code)
    host = args.host or settings.server.host
    port = args.port or settings.server.port
    try:
        app = create_app(settings)
    except DevicesFileError as problem:
        raise SystemExit(f"june-server: {problem}") from None

    print(f"June server {__version__} (API contract v{CONTRACT_VERSION}, sample data)")
    print(f"Config: {settings.source or 'none found, using built-in defaults'}")
    print(f"API: http://{host}:{port}/v1    Docs: http://{host}:{port}/docs")
    print(f"Pairing code: {app.state.devices.code}")

    def link(code: str) -> str | None:
        return pairing_link(code, settings.server.public_url, host, port)

    if first := link(app.state.devices.code):
        print(f"Pairing link: {first}")
        print("      Open it on the iPhone to pair June. It works once; a new one is printed after.")
        if first.startswith("http://"):
            print("Note: the app only takes plain http over Tailscale or the home network.")
        pairing_log = logging.getLogger("june.pairing")
        app.state.devices.on_new_code = lambda code: pairing_log.info("New pairing link: %s", link(code))
    else:
        print("Pairing link: none. Set [server] public_url to the address the phone uses to get one.")
    if host not in LOOPBACK:
        print("Note: other machines can reach this server, over plain http. Device tokens are")
        print("      only safe on Tailscale or a home network you trust.")
        if app.state.devices.fixed:
            print("Warning: a fixed pairing code is for development. Anyone who can reach this")
            print("         server gets five guesses at it before pairing turns off.")
    print(flush=True, end="")

    config = uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=5)
    Server(config, on_exit=app.state.june.close_streams).run()


if __name__ == "__main__":
    main()
