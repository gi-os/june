"""Commands June runs on the home server, the way OpenClaw's exec tool does.

June works in ``<data_dir>/workspace``. A few read-only basics run at once:
disk, uptime, processes, a short ping, and listing or reading files inside the
workspace. Anything else is an approval card in chat with the exact command,
and runs only after you approve it on the phone ("I ask before anything I
can't take back", SOUL.md).

The safe ones run without a shell, so nothing in them can chain another
command. An approved command runs as written, in a shell, because you read it
before you approved it. Either way it runs in the workspace, with a time
limit, and only the end of a long output is kept.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

TIMEOUT_SECONDS = 60
MOST_OUTPUT = 4000

# Read-only basics that run without asking.
SAFE = {
    "date", "df", "du", "echo", "head", "hostname", "ls", "ping", "pmset", "ps", "sw_vers",
    "tail", "uname", "uptime", "wc", "whoami", "cat",
}  # fmt: skip
# These read files: their paths must stay inside the workspace.
READS_FILES = {"cat", "du", "head", "ls", "tail", "wc"}
_SHELL_MARKS = set(";|&<>`$\n\\(){}*?")


class Commands:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def is_safe(self, command: str) -> bool:
        """True for a read-only basic that may run without asking."""
        if not command.strip() or any(mark in command for mark in _SHELL_MARKS):
            return False
        try:
            words = shlex.split(command)
        except ValueError:
            return False
        program, args = words[0], words[1:]
        if program not in SAFE:
            return False
        if program == "ping":
            # A few pings, never a flood: "-c" with up to 5.
            return "-c" in args and args.index("-c") + 1 < len(args) and args[args.index("-c") + 1].isdigit() and 0 < int(args[args.index("-c") + 1]) <= 5 and not any(a in ("-f", "-i") for a in args)
        if program == "pmset":
            return args[:1] == ["-g"]
        if program in READS_FILES:
            for arg in args:
                if arg.startswith("-"):
                    continue
                if arg.startswith(("/", "~")) or ".." in Path(arg).parts:
                    return False
        return True

    def run(self, command: str, *, shell: bool) -> tuple[int, str]:
        """Run in the workspace. Returns the exit code and the output (the end of it, if long)."""
        self.workspace.mkdir(parents=True, exist_ok=True)
        argv = ["/bin/sh", "-c", command] if shell else shlex.split(command)
        env = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", ""), "LANG": "en_US.UTF-8"}
        try:
            done = subprocess.run(
                argv, cwd=self.workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            return 124, f"stopped after {TIMEOUT_SECONDS} s"
        except OSError as problem:
            return 127, str(problem)
        output = (done.stdout + done.stderr).strip()
        if len(output) > MOST_OUTPUT:
            output = "…" + output[-MOST_OUTPUT:]
        return done.returncode, output
