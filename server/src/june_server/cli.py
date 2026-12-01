"""``june-server``: start the API."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
from pathlib import Path

import uvicorn

from . import CONTRACT_VERSION, __version__
from .app import create_app
from .config import load_settings
from .devices import DevicesFileError

LOOPBACK = {"127.0.0.1", "localhost", "::1"}

PAIR_CODE_ENV = "JUNE_PAIR_CODE"


class Server(uvicorn.Server):
    """uvicorn, plus one thing: when asked to stop, tell the app first.

    A task event stream stays open for as long as the task runs. Without this
    uvicorn waits for such streams, gives up, and cancels them with a
    traceback each.
    """

    def __init__(self, config: uvicorn.Config, on_exit) -> None:
        super().__init__(config)
        self._on_exit = on_exit

    def handle_exit(self, sig, frame) -> None:
        self._on_exit()
        super().handle_exit(sig, frame)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="june-server", description="June's home server.")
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
    if host not in LOOPBACK:
        print("Note: other machines can reach this server, over plain http. Device tokens are")
        print("      only safe on Tailscale or a home network you trust.")
        if app.state.devices.fixed:
            print("Warning: a fixed pairing code is for development. Anyone who can reach this")
            print("         server gets five guesses at it before pairing turns off.")
    print(flush=True, end="")

    def close_streams() -> None:
        app.state.june.tasks.closing = True

    config = uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=5)
    Server(config, on_exit=close_streams).run()


if __name__ == "__main__":
    main()
