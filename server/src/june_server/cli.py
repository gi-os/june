"""``june-server``: start the API."""

from __future__ import annotations

import argparse
import copy
import dataclasses
import logging
import os
import shutil
import sys
from pathlib import Path

import uvicorn

from . import CONTRACT_VERSION, __version__, started
from .config import find_config, load_or_exit, load_settings
from .home import base_folder, in_container, resolve_config
from .limits import LOW, make_room_for_files

LOOPBACK = {"127.0.0.1", "localhost", "::1"}

PAIR_CODE_ENV = "JUNE_PAIR_CODE"

# The commands of `june` (the friendly name for this program), each run by its own module.
SUBCOMMANDS = ("setup", "doctor", "selftest", "pair", "devices", "models", "start", "stop", "restart", "status", "logs", "install-browser", "uninstall")

USAGE = """june: set up and run June, your home AI.

  june setup             guided setup; run it again to change something
  june doctor            check that everything works, and how to fix what does not
  june selftest          check that June can do her job: the model and one full chat turn
  june pair              open pairing for ten minutes and show the link and QR code
  june devices           list the paired phones (june devices revoke <id> removes one)
  june models            list, choose, test and fetch the models June thinks with
  june start             start June in the background
  june stop              stop June (it starts again at login)
  june restart           restart June, after changing settings
  june status            show whether June is running
  june logs              follow June's log
  june trace             follow what June's loop does, step by step
  june install-browser   download the browser June uses
  june browser           the sites June's browser remembers asking for a person check (forget <site>, clear)
  june uninstall         remove the background service (your data stays)
  june serve             run the server in this window
  june check             look at the config and the home machines
  june connections       list the Claude apps signed in to MCP (open lets a new one in, revoke <id> ends one)
  june memory review     facts from outside waiting for you, from people you never wrote to or reading like an order
  june memory personal   what June kept before she stopped keeping anything personal (june memory personal --help)
  june places plan       look at the place pages and print counts; apply and undo clean them up (june places --help)
  june app               make, check, run and install app packages (june app --help)
  june tls               the home Wi-Fi key: show its fingerprint, or make a new one (every phone pairs again)

Start with june setup.
"""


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


def log_config() -> dict:
    """uvicorn's logging, with the access line written from the message like every other line.

    ``install_log_redaction`` folds a record's arguments into its message, and redacts it, when the
    record is made. uvicorn's own access formatter reads those arguments, so with it every request
    wrote a traceback to the log instead of its line.
    """
    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["formatters"]["access"] = dict(config["formatters"]["default"])
    return config


def installed_config(explicit: Path | None) -> Path | None:
    """The config for a server started by hand, found the way ``june setup`` and ``june doctor`` find it.

    An explicit path, ``$JUNE_CONFIG`` or a ``config/june.local.toml`` in this folder or above it
    work as they always did. Otherwise, with June installed by the installer, the settings are in
    June's own folder. The server then starts there too, as the background service does, so a
    relative ``data_dir`` and SOUL.md mean what they meant to setup.
    """
    if explicit is not None or find_config() is not None:
        return explicit
    installed = resolve_config()
    if installed is not None:
        installed = installed.absolute()  # it must still be found after changing folders
        os.chdir(base_folder(installed))
    return installed


def serves_home_wifi(settings) -> bool:
    """Whether this server serves home Wi-Fi with its own key (``home_listener``): ``[server] home_wifi``, no
    ``public_url``, and never in a container, where the server can't tell who is calling behind published ports."""
    return settings.server.home_wifi and not settings.server.public_url and not in_container()


def tls(argv: list[str]) -> int:
    """``june tls show`` and ``june tls rotate``: the server's own key on home Wi-Fi (issue 475)."""
    from . import home_tls

    parser = argparse.ArgumentParser(prog="june tls", description="The server's own key on home Wi-Fi.")
    parser.add_argument("action", choices=("show", "rotate"))
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    parser.add_argument("--yes", action="store_true", help="rotate without asking")
    args = parser.parse_args(argv)
    settings = load_or_exit(installed_config(args.config), "june tls")
    data_dir = settings.server.data_dir
    home = home_tls.current(data_dir)
    if args.action == "show":
        if home is None:
            print("No home Wi-Fi key yet. June makes one when it starts with home_wifi on (june setup, Home network only).")
            return 1
        print(f"Name: {home.host}")
        print(f"Key fingerprint: {home_tls.fingerprint(home.pin)}")
        return 0
    if not args.yes:
        print("A new key means every phone shows \"This isn't the June you paired with\" and pairs again.")
        if input("Type rotate to make a new key: ").strip().lower() != "rotate":
            print("Nothing changed.")
            return 1
    home_tls.rotate(data_dir)
    print("The old key file is gone, but the running server keeps using the old key until it restarts.")
    print("Restart June (june restart) to make the new one, then pair each phone again (june pair).")
    return 0


def names_config(argv: list[str]) -> bool:
    """Whether the arguments give a config path: ``--config``, ``--config=…`` or an abbreviation argparse accepts."""
    return any(len(flag) > 2 and "--config".startswith(flag) for flag in (arg.split("=", 1)[0] for arg in argv if arg.startswith("--")))


REFUSED_CONFIG = 78  # EX_CONFIG: the config can't be used. The updater tells this from "the tool couldn't run" (exit 1 from uv itself)


def service_view(plist: Path) -> Path | None:
    """Make this process find the config the way the launchd service does, from the service's own plist.

    Takes the folder it starts in and the JUNE_* variables it sets, and returns the ``--config`` it is given (or
    None). Raises ``OSError`` or ``ValueError`` when the plist can't be read."""
    import plistlib

    with plist.open("rb") as handle:
        data = plistlib.load(handle)
    for name, value in (data.get("EnvironmentVariables") or {}).items():
        if str(name).startswith("JUNE_"):
            os.environ[str(name)] = str(value)
    folder = data.get("WorkingDirectory")
    if folder:
        os.chdir(folder)
    config = None
    arguments = [str(item) for item in data.get("ProgramArguments") or []]
    for number, item in enumerate(arguments):
        if item == "--config" and number + 1 < len(arguments):
            config = Path(arguments[number + 1])
        elif item.startswith("--config="):
            config = Path(item.split("=", 1)[1])
    return config


def _load_for_update_check(config: Path | None, plist: Path | None = None):
    """The config as the server loads it. With ``plist``, as the service started from that launchd file loads it.

    A config the server refuses stops the command with the one plain line and exit code 78; a plist that can't
    be read stops it with exit 1 (the check could not run, which isn't a refusal)."""
    if plist is not None:
        try:
            config = service_view(plist) or config
        except (OSError, ValueError, KeyError) as problem:
            raise SystemExit(f"june-server: can't read the service file {plist.name}: {getattr(problem, 'strerror', None) or problem}") from None
    try:
        return load_settings(installed_config(config))
    except (OSError, ValueError) as problem:
        print(f"june-server: {problem}", file=sys.stderr)
        raise SystemExit(REFUSED_CONFIG) from None


def _update_check_parser(prog: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    parser.add_argument("--service-plist", type=Path, help="find the config the way the service started from this launchd file does")
    return parser


def config_check(argv: list[str]) -> None:
    """`june-server config-check`: can this version start on this machine's config? Exit 0 if so; else one plain line on
    stderr and exit 78 (any other code means the check could not run).

    The updater runs it with a new release, against the real config, before it restarts June into that release."""
    args = _update_check_parser("june-server config-check", "Say whether this version can use the config.").parse_args(argv)
    settings = _load_for_update_check(args.config, args.service_plist)
    print(f"config ok: {settings.source or 'none found, using built-in defaults'}")


def wait_ready(argv: list[str]) -> None:
    """`june-server wait-ready`: wait until the running server answers /healthz at the address its config gives.

    Exit 0 when it does; exit 1, with one line, when it hasn't by the end. The updater runs it after a restart."""
    import time

    from .checks import healthy

    parser = _update_check_parser("june-server wait-ready", "Wait for the server to answer.")
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to wait (default 60)")
    args = parser.parse_args(argv)
    settings = _load_for_update_check(args.config, args.service_plist)
    host = settings.server.host
    host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    address = f"http://[{host}]:{settings.server.port}" if ":" in host else f"http://{host}:{settings.server.port}"
    deadline = time.monotonic() + args.seconds
    while not healthy(address, 2.0):
        if time.monotonic() >= deadline:
            raise SystemExit(f"june-server: June did not answer at {address} within {args.seconds:g} seconds")
        time.sleep(1.0)
    print(f"June answers at {address}")


def start_stamp(argv: list[str]) -> None:
    """`june-server start-stamp`: print the commit the server last wrote at its start (empty if it never has)."""
    from . import started

    args = _update_check_parser("june-server start-stamp", "Print the commit in the server's start stamp.").parse_args(argv)
    settings = _load_for_update_check(args.config, args.service_plist)
    print(started.read(settings.server.data_dir).get("commit", ""))


def check(argv: list[str]) -> None:
    """`june-server check`: look at the config and the machines, and say what is wrong."""
    parser = argparse.ArgumentParser(prog="june-server check", description="Check the config and the home machines.")
    parser.add_argument("--config", type=Path, help="config file (default: as for the server)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(installed_config(args.config))
    except (OSError, ValueError) as problem:
        raise SystemExit(f"june-server: cannot read the config: {problem}") from None

    problems = 0

    def line(what: str, fine: bool | None, text: str) -> None:
        nonlocal problems
        problems += fine is False
        print(f"{'ok ' if fine else '!! ' if fine is False else '-- '} {what:<12} {text}")

    print(f"June server {__version__}, API contract v{CONTRACT_VERSION}")
    line("Config", None if settings.source is None else True, str(settings.source or "none found, using built-in defaults"))
    for warning in settings.warnings:
        line("Config", None, f"warning: {warning}")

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

    from .voice import find_soul  # late, like the app: `june --help` and the commands that don't need them don't pay for them

    soul = find_soul(settings.server.soul_file)
    found = soul is not None and soul.is_file()
    line("SOUL.md", found, str(soul) if found else "not found: June has no personality to give the models")

    public = settings.server.public_url
    if not public:
        line("Public URL", None, "not set, so no pairing link ([server] public_url)")
    else:
        https = public.startswith("https://")
        line("Public URL", https, public if https else f"{public} is not https, and the app only takes https outside the home network")

    from .probe import Probes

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


def subcommand(command: str, argv: list[str]) -> None:
    """Run one of the ``june`` commands, and exit with its status if it failed."""
    if command == "setup":
        from .wizard import run as run_command_
    elif command == "doctor":
        from .doctor import run as run_command_
    elif command == "selftest":
        from .selftest import run as run_command_
    elif command == "models":
        from .modelctl import run as run_command_
    else:
        from .control import run as control

        def run_command_(rest: list[str]) -> int:
            return control(command, rest)

    code = run_command_(argv)
    if code:
        raise SystemExit(code)


def june(argv: list[str] | None = None) -> None:
    """The ``june`` command. Like ``june-server``, but it starts with the guided commands, not the server."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
        return
    if argv[0] == "trace":
        return main(argv)
    if argv[0] == "serve":
        return main(argv[1:])
    if argv[0] in SUBCOMMANDS or argv[0] in ("check", "connections", "memory", "places", "app", "browser"):
        return main(argv)
    print(f"june: {argv[0]!r} is not a command.\n\n{USAGE}", end="", file=sys.stderr)
    raise SystemExit(2)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["trace"]:
        from .trace import run as trace

        if code := trace(argv[1:]):
            raise SystemExit(code)
        return
    if argv[:1] == ["check"]:
        return check(argv[1:])
    if argv[:1] == ["config-check"]:
        return config_check(argv[1:])
    if argv[:1] == ["wait-ready"]:
        return wait_ready(argv[1:])
    if argv[:1] == ["start-stamp"]:
        return start_stamp(argv[1:])
    if argv and argv[0] in SUBCOMMANDS:
        return subcommand(argv[0], argv[1:])
    if argv[:2] == ["memory", "personal"]:
        from .memory.personal_review import run as personal

        if code := personal(argv[2:]):
            raise SystemExit(code)
        return None
    if argv[:1] == ["memory"]:
        from .memory.review import run as memory

        code = memory(argv[1:])
        if code:
            raise SystemExit(code)
        return None
    if argv[:1] == ["tls"]:
        if code := tls(argv[1:]):
            raise SystemExit(code)
        return None
    if argv[:1] == ["places"]:
        from .places import run as places

        if code := places(argv[1:]):
            raise SystemExit(code)
        return None
    if argv[:1] == ["browser"]:
        from .browser_admin import run as browser_admin

        if code := browser_admin(argv[1:]):
            raise SystemExit(code)
        return None
    if argv[:1] == ["app"]:
        from .app_packages.kit import run as app

        if code := app(argv[1:]):
            raise SystemExit(code)
        return None
    if argv[:1] == ["connections"]:
        from .connect.admin import run as connections

        if not names_config(argv[1:]):
            installed_config(None)  # it works on the data folder the server uses, wherever it is run from
        return connections(argv[1:])
    parser = argparse.ArgumentParser(
        prog="june-server",
        description="June's home server.",
        epilog="`june-server check` looks at the config and the home machines without starting the server. "
        "`june-server connections` lists the Claude apps signed in to MCP, and ends one. "
        "`june setup` is the guided setup, and `june doctor` checks it (run `june` for all the commands).",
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
        help=f"keep pairing open with this code, for development only (or ${PAIR_CODE_ENV})",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    room = make_room_for_files()  # before the app opens anything: a Mac gives a background service only 256
    settings = dataclasses.replace(load_or_exit(installed_config(args.config), "june-server"), pair_code=args.pair_code)
    host = args.host or settings.server.host
    port = args.port or settings.server.port
    try:
        # First of all, before the app is even loaded and before anything in the data folder is opened or changed: the
        # updater reads it (see started.py).
        started.write(settings.server.data_dir)
    except OSError as problem:
        raise SystemExit(f"june-server: can't write the start stamp in {settings.server.data_dir} ({problem.strerror}); not starting") from None
    from .app import create_app  # here, not at the top: the whole app is slow to load, and `june --help` and most commands don't start it
    from .devices import DevicesFileError

    try:
        app = create_app(settings)
    except DevicesFileError as problem:
        raise SystemExit(f"june-server: {problem}") from None

    data = ", sample data" if settings.source is None else ""  # a config file means real data, never sample data
    print(f"June server {__version__} (API contract v{CONTRACT_VERSION}{data})")
    print(f"Config: {settings.source or 'none found, using built-in defaults'}")
    print(f"API: http://{host}:{port}/v1    Docs: http://{host}:{port}/docs")
    print(f"Data: {settings.server.data_dir.absolute()}    (june pair --data-dir ... if it is not where june pair looks)")
    if room < LOW:
        print(f"Note: this machine lets June open only {room} files at once, so she can stop answering when it is busy.")
    # The pairing code is never printed here: this output goes to a log when June runs in the background.
    # `june pair` opens pairing and shows the code on its own terminal.
    app.state.devices.tidy()
    if app.state.devices.fixed:
        print("Pairing is open with a fixed code (development only).")
    else:
        print("Pairing is closed unless you open it. To pair a phone, run: june pair")
    home_wifi = serves_home_wifi(settings)
    if settings.server.home_wifi and in_container():
        print("Home Wi-Fi is off in a container: behind published ports June can't tell who is calling. Use Tailscale.")
    if home_wifi:
        print("Home Wi-Fi: https with this server's own key on the network, plain http on 127.0.0.1 only.")
        print("            Phones pin the key when they pair (june pair). No browser on this listener.")
    elif host not in LOOPBACK:
        print("Note: other machines can reach this server, over plain http. Device tokens are")
        print("      only safe on Tailscale or a home network you trust.")
        if app.state.devices.fixed:
            print("Warning: a fixed pairing code is for development. Anyone who can reach this")
            print("         server can try to guess it.")
    print(flush=True, end="")

    from .logfile import KEEP, MAX_BYTES, keep_log_small

    if keep_log_small():  # in the background the log is a file: keep it from growing for ever
        print(f"Log: the file is moved aside at {MAX_BYTES // 2**20} MB, and the last {KEEP} are kept.", flush=True)
    if home_wifi:
        import asyncio

        from .home_listener import Listeners

        listeners = Listeners(app, settings.server.data_dir, port, log_config(), Server, app.state.june.close_streams)
        asyncio.run(listeners.serve())
        return
    config = uvicorn.Config(app, host=host, port=port, log_config=log_config(), timeout_graceful_shutdown=5)
    Server(config, on_exit=app.state.june.close_streams).run()


if __name__ == "__main__":
    main()
