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

import os
import platform
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from .config import find_config

__all__ = ["app_profile", "available", "main", "profile", "wrap", "wrap_app"]

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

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


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(*, network: bool = False) -> str:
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
        "; June's own data and the config are not for commands, except the workspace inside the data folder",
        '(deny file-read* (subpath (param "DATA")))',
        '(allow file-read* (subpath (param "WORKSPACE")))',
        "; the config file, even if it sits inside the workspace (this comes after the workspace is allowed)",
        '(deny file-read* (literal (param "CONFIG")))',
        "; config and secret files by name, wherever they are (even if no config file was named)",
        '(deny file-read* (regex #"/[^/]*\\.local\\.toml$") (regex #"/\\.env($|\\.)"))',
        "; the owner's keys and personal folders",
        *[f'(deny file-read* (subpath (string-append (param "HOME") {_quote("/" + name)})))' for name in HOME_DENY],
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
    command = [SANDBOX_EXEC, "-p", profile(network=network)]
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

