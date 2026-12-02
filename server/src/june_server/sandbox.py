"""Run a command in a macOS sandbox, so a command June runs can only touch her workspace.

``sandbox-exec`` is the command line for Apple's Seatbelt, the same mechanism that confines
apps from the App Store. The profile built here keeps everything a command normally needs
and takes away what an attacker (or a prompt-injected model) would want:

- **No network.** A command cannot send anything out, or pull anything in, unless asked to.
- **Writes only in the workspace** (and a private temp folder).
- **No reads of June's secrets**: the data folder except the workspace (device tokens, audit
  log, browser profile, wiki), the config file, and the owner's keys, Keychains, mail,
  Messages, browser data, documents and cloud folders.
- **No password or system tools**: ``security`` (Keychain), ``osascript``, ``sudo``, ``open``,
  ``launchctl``, ``ssh`` and friends cannot be started.
- **No signals to other programs**, so a command cannot stop the server.

It is a deny list on top of "allow everything else", so it is a strong fence, not a vault:
a path nobody thought to list stays readable. The stronger setup is a separate macOS account
for the whole server (``deploy/dedicated-user.sh``); this helps inside either.

``wrap(argv, ...)`` returns the command line to run instead of ``argv``. Chromium cannot run
inside it (it applies its own sandbox, and Seatbelt does not nest); for the browser use the
separate account.

    python -m june_server.sandbox --workspace W --data D -- ls -la
"""

from __future__ import annotations

import glob
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from .config import find_config

__all__ = [
    "app_profile", "available", "backend", "bwrap_available", "bwrap_path", "command_wrap", "disabled", "main", "profile", "wrap",
    "wrap_app", "wrap_bwrap",
]

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
BWRAP = "bwrap"
# The one switch for a machine where the sandbox breaks. Read when the server starts.
OFF_VARIABLE = "JUNE_COMMAND_SANDBOX"

# Under the owner's home folder: keys, secrets and personal data that a command has no business reading.
HOME_DENY = (
    ".ssh", ".aws", ".gnupg", ".config", ".netrc", ".docker", ".kube", ".npmrc", ".pypirc", ".claude", ".june",
    ".zsh_history", ".bash_history", ".local/share",
    "Library/Keychains", "Library/Application Support", "Library/Mail", "Library/Messages", "Library/Safari",
    "Library/Cookies", "Library/Containers", "Library/Group Containers", "Library/CloudStorage",
    "Library/Mobile Documents", "Library/Calendars", "Library/Accounts", "Library/Preferences",
    "Documents", "Desktop", "Downloads", "Pictures", "Movies", "Music",
)  # fmt: skip
# Programs that reach secrets or other programs. A command cannot start them.
NO_EXEC = (
    "/usr/bin/security", "/usr/bin/osascript", "/usr/bin/sudo", "/usr/bin/su", "/usr/bin/open", "/bin/launchctl",
    "/usr/bin/ssh", "/usr/bin/scp", "/usr/bin/sftp", "/usr/bin/ssh-add", "/usr/bin/ssh-keygen", "/usr/bin/pbcopy",
    "/usr/bin/pbpaste", "/usr/bin/defaults", "/usr/bin/dscl", "/usr/bin/sysadminctl", "/usr/sbin/networksetup",
    "/usr/bin/tccutil", "/usr/bin/screencapture", "/usr/bin/say", "/usr/bin/automator", "/usr/bin/shortcuts",
)  # fmt: skip
# The same idea on Linux: these are covered by an empty file inside the sandbox, so they cannot start.
NO_EXEC_LINUX = (
    "/usr/bin/sudo", "/usr/bin/su", "/bin/su", "/usr/bin/doas", "/usr/bin/pkexec", "/usr/bin/security", "/usr/bin/osascript",
    "/usr/bin/ssh", "/usr/bin/scp", "/usr/bin/sftp", "/usr/bin/ssh-add", "/usr/bin/ssh-keygen", "/usr/bin/nsenter",
)  # fmt: skip


# Service sockets on a Linux host: a command with no network can still connect to these files (Docker's gives root).
SOCKET_PATTERNS = ("/run/*.sock", "/run/*/*.sock", "/run/dbus/system_bus_socket", "/run/systemd/private", "/run/docker.sock")


def _is_socket(path: str) -> bool:
    import stat

    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(*, network: bool = False, ancestors: int = 0) -> str:
    """The Seatbelt profile. Paths come in as parameters (``-D``), never inside the text."""
    rules = [
        "(version 1)",
        "(allow default)",
        "; no network",
        *([] if network else ["(deny network*)"]),
        "; writes only in the workspace and the private temp folder",
        "(deny file-write*)",
        '(allow file-write* (subpath (param "WORKSPACE")) (subpath (param "TMP")) (literal "/dev/null")',
        '  (literal "/dev/dtracehelper") (regex #"^/dev/(tty|ttys[0-9]+|fd/[0-9]+)$"))',
        "; the owner's keys and personal folders. They come first: June's data may sit inside one of them",
        "; (the default is ~/.june/data), and the workspace exception below has to win over them",
        *[f'(deny file-read* (subpath (string-append (param "HOME") {_quote("/" + name)})))' for name in HOME_DENY],
        "; June's own data and the config are not for commands, except the workspace inside the data folder",
        '(deny file-read* (subpath (param "DATA")))',
        '(allow file-read* (subpath (param "WORKSPACE")))',
        "; git and others look at the folders above the workspace (not inside them) to work out where they are",
        '(allow file-read-metadata (literal (param "DATA")))',
        *[f'(allow file-read-metadata (literal (param "ANC{i}")))' for i in range(ancestors)],
        "; the config file, even if it sits inside the workspace (this comes after the workspace is allowed)",
        '(deny file-read* (literal (param "CONFIG")))',
        "; config and secret files by name, wherever they are (even if no config file was named)",
        '(deny file-read* (regex #"/[^/]*\\.local\\.toml$") (regex #"/\\.env($|\\.)"))',
        "; tools that reach secrets or other programs",
        "(deny process-exec " + " ".join(f"(literal {_quote(path)})" for path in NO_EXEC) + ")",
        "; signals only to itself and its own children, so a command cannot stop the server",
        "(deny signal)",
        "(allow signal (target self) (target children))",
    ]
    return "\n".join(rules) + "\n"


@lru_cache(maxsize=1)
def available() -> bool:
    """True on a Mac where ``sandbox-exec`` can run a program (it cannot inside another sandbox)."""
    if platform.system() != "Darwin" or not Path(SANDBOX_EXEC).exists():
        return False
    try:
        done = subprocess.run([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def wrap(
    argv: list[str],
    *,
    workspace: Path,
    data_dir: Path,
    config_file: Path | None = None,
    home: Path | None = None,
    temp: Path | None = None,
    network: bool = False,
) -> list[str]:
    """``argv`` inside the sandbox. Paths are resolved first, because Seatbelt matches real paths."""
    real = lambda path: str(Path(path).expanduser().resolve())  # noqa: E731
    home = home if home is not None else Path(os.path.expanduser("~"))
    temp = temp if temp is not None else Path(tempfile.gettempdir())
    params = {
        "WORKSPACE": real(workspace),
        "DATA": real(data_dir),
        "HOME": real(home),
        "TMP": real(temp),
        "CONFIG": real(config_file or find_config() or "/nonexistent/june-config"),
    }
    # The folders above the workspace may be denied (``~/.june``): their own details (not their contents) stay visible.
    above = [str(folder) for folder in Path(params["WORKSPACE"]).parents if str(folder) != "/"]
    params.update({f"ANC{i}": folder for i, folder in enumerate(above)})
    command = [SANDBOX_EXEC, "-p", profile(network=network, ancestors=len(above))]
    for name, value in params.items():
        command += ["-D", f"{name}={value}"]
    return [*command, *argv]


def app_profile() -> str:
    """The profile for an app's code: far stricter than ``profile``, which starts from "allow everything".

    This one starts from "deny everything" and adds back only what a Python program needs to start
    (Apple's ``bsd.sb`` base), to read its own folder and the Python install, and to run that one
    interpreter. So the code cannot reach the network, write a file, read any other file or folder,
    start another program or make a copy of itself. It takes its input on stdin and answers on stdout.
    """
    return "\n".join([
        "(version 1)",
        "(deny default)",
        '(import "bsd.sb")',
        "; no network, no writes (the app's state is returned, and the server keeps it)",
        "(deny network*)",
        "(deny file-write*)",
        "; reads: its own folder and the Python install, and nothing else (the base profile also opens",
        "; the account list, which a Python program has no need of)",
        '(deny file-read* (literal "/private/etc/passwd") (literal "/private/etc/master.passwd"))',
        '(allow file-read* (subpath (param "APP")) (subpath (param "PYTHON_HOME")))',
        "; running Python, and no other program",
        '(allow process-exec (literal (param "PYTHON")) (subpath (param "PYTHON_HOME")))',
        "(deny process-fork)",
        "(deny signal)",
        "(allow signal (target self))",
    ]) + "\n"


def wrap_app(argv: list[str], *, folder: Path, python: Path, python_home: Path) -> list[str]:
    """``argv`` (a Python program in ``folder``) inside ``app_profile``. Paths are resolved first."""
    real = lambda path: str(Path(path).expanduser().resolve())  # noqa: E731
    params = {"APP": real(folder), "PYTHON": real(python), "PYTHON_HOME": real(python_home)}
    command = [SANDBOX_EXEC, "-p", app_profile()]
    for name, value in params.items():
        command += ["-D", f"{name}={value}"]
    return [*command, *argv]


def disabled() -> bool:
    """True when ``JUNE_COMMAND_SANDBOX=off`` is set: commands then run without any sandbox."""
    return os.environ.get(OFF_VARIABLE, "").strip().lower() == "off"


_bwrap_found: list[str] = []  # the one working bwrap, as an absolute path (only a success is remembered)


def bwrap_path() -> str | None:
    """The absolute path of a ``bwrap`` that works here, or None (Linux only).

    Found on the PATH this process has, and used by that path alone: the commands themselves run with a
    fixed PATH, so the bare name could not be found there. A failed probe is not remembered, so installing
    bubblewrap takes effect without a restart."""
    if _bwrap_found:
        return _bwrap_found[0]
    found = shutil.which(BWRAP) if platform.system() == "Linux" else None
    if found is None:
        return None
    found = str(Path(found).resolve())
    try:
        done = subprocess.run(
            [found, "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-net", "--", "/bin/true"], capture_output=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    _bwrap_found.append(found)
    return found


def bwrap_available() -> bool:
    """True on Linux where ``bwrap`` (bubblewrap) is installed and may create its namespaces here."""
    return bwrap_path() is not None


def backend() -> str | None:
    """Which sandbox this machine can use for commands: ``"seatbelt"`` (macOS), ``"bwrap"`` (Linux) or None."""
    if available():
        return "seatbelt"
    if bwrap_available():
        return "bwrap"
    return None


def wrap_bwrap(
    argv: list[str],
    *,
    workspace: Path,
    data_dir: Path,
    config_file: Path | None = None,
    home: Path | None = None,
    network: bool = False,
    cwd: Path | None = None,
) -> list[str]:
    """``argv`` inside bubblewrap, with the same rules as the macOS profile.

    Everything is visible read-only, then the data folder, the home folder and ``/tmp`` are replaced by
    empty folders, and only the workspace is put back (writable). So a command cannot read June's
    data or ``secrets/`` or the owner's keys, and cannot write anywhere but the workspace and a
    throwaway ``/tmp``. No network unless asked to. ``sudo``, ``ssh`` and the like are covered by an
    empty file. It runs in its own process group and dies with the server.
    """
    real = lambda path: str(Path(path).expanduser().resolve())  # noqa: E731
    workspace_path, data_path = real(workspace), real(data_dir)
    home_path = real(home if home is not None else Path(os.path.expanduser("~")))
    out = [bwrap_path() or BWRAP, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]  # noqa: S108
    # Per-login sockets (the desktop bus, the agent) and their folders. First, so that anything put back below
    # (a data folder that lives under /run/user) is not covered by it.
    if Path("/run/user").is_dir():
        out += ["--tmpfs", "/run/user"]
    # Hide the owner's home and June's data. Skip a folder that is "/" or does not exist.
    hidden = [h for h in dict.fromkeys((home_path, data_path)) if h not in ("/", "/tmp") and Path(h).is_dir()]  # noqa: S108
    for folder in hidden:
        out += ["--tmpfs", folder]
    out += ["--bind", workspace_path, workspace_path]
    # Masks come before the folders are made read-only: bubblewrap has to create each mount point first.
    config = real(config_file or find_config() or "/nonexistent/june-config")
    masked = [config] if Path(config).is_file() and not Path(config).is_relative_to(workspace_path) else []
    masked += [real(path) for path in NO_EXEC_LINUX if Path(path).is_file()]
    masked += [real(path) for pattern in SOCKET_PATTERNS for path in glob.glob(pattern) if _is_socket(path)]
    for path in dict.fromkeys(masked):  # a socket file replaced by an empty file cannot be connected to
        out += ["--ro-bind", "/dev/null", path]
    for folder in hidden:  # the empty stand-ins cannot be written to either (the workspace inside stays writable)
        out += ["--remount-ro", folder]
    out += ["--unshare-pid", "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--new-session"]
    if not network:
        out += ["--unshare-net"]
    return [*out, "--chdir", real(cwd or workspace_path), "--", *argv]


def command_wrap(
    argv: list[str],
    *,
    workspace: Path,
    data_dir: Path,
    config_file: Path | None = None,
    network: bool = False,
    temp: Path | None = None,
    cwd: Path | None = None,
) -> list[str] | None:
    """``argv`` inside whichever sandbox this machine has, or None if it has none."""
    kind = backend()
    if kind == "seatbelt":
        return wrap(argv, workspace=workspace, data_dir=data_dir, config_file=config_file, temp=temp, network=network)
    if kind == "bwrap":
        return wrap_bwrap(argv, workspace=workspace, data_dir=data_dir, config_file=config_file, network=network, cwd=cwd)
    return None


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m june_server.sandbox", description="Run a command in June's sandbox.")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--network", action="store_true", help="allow network access")
    parser.add_argument("--print-profile", action="store_true")
    parser.add_argument("command", nargs="*")
    args = parser.parse_args(argv)
    if args.print_profile:
        print(profile(network=args.network), end="")
        return 0
    if not args.command:
        parser.error("give a command after --")
    if not available():
        print("The sandbox is only on macOS, and not inside another sandbox.", file=sys.stderr)
        return 3
    full = wrap(args.command, workspace=args.workspace, data_dir=args.data, config_file=args.config, network=args.network)
    os.execv(full[0], full)
    return 0  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

