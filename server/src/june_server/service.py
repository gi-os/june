"""June in the background: a LaunchAgent on macOS, a systemd user unit on Linux.

Both start at login and start again if the server stops. Neither needs sudo.
``june setup`` installs one; ``june start``, ``stop``, ``restart``, ``status``
and ``logs`` drive it.

Each manager takes the function that runs commands, so tests can see which
commands would run without touching the machine's real services.
"""

from __future__ import annotations

import os
import plistlib
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

LABEL = "io.github.gi-os.june-server"
UNIT = "june.service"
SAFE_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def run_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a command and keep what it prints, without raising when it fails."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as problem:
        return subprocess.CompletedProcess(command, 127, "", str(problem))


@dataclass(frozen=True)
class Job:
    """What the background service runs."""

    program: list[str]  # the command and its arguments
    folder: Path  # where it starts, so a relative data_dir means the same as in the wizard
    path: str  # PATH for the server, which needs git and may need bw and tailscale


def job_for(config: Path, folder: Path, path_env: str | None = None) -> Job:
    """The server, run with the Python that is running this command, so it needs no PATH to be found."""
    path = path_env if path_env is not None else os.environ.get("PATH", "")
    parts = [part for part in path.split(os.pathsep) if part]
    parts += [part for part in SAFE_PATH if part not in parts]
    return Job(
        program=[sys.executable, "-m", "june_server.cli", "--config", str(config.resolve())],  # the service starts in another folder
        folder=folder,
        path=os.pathsep.join(parts),
    )


class Service:
    """What both managers do. ``what`` is a short name for messages."""

    what = "service"

    def __init__(self, user_home: Path, run: Run = run_command) -> None:
        self.user_home = user_home
        self.run = run

    def file(self) -> Path:
        raise NotImplementedError

    def render(self, job: Job) -> bytes:
        raise NotImplementedError

    def start(self) -> bool:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def restart(self) -> bool:
        raise NotImplementedError

    def running(self) -> bool:
        raise NotImplementedError

    def log_command(self) -> list[str]:
        raise NotImplementedError

    def register(self) -> bool:
        """Tell the system about the file and start the service. True if that worked."""
        raise NotImplementedError

    def unregister(self) -> None:
        raise NotImplementedError

    def note(self) -> str:
        """One more thing to tell the user after installing, if any."""
        return ""

    def installed(self) -> bool:
        return self.file().is_file()

    def private_log(self) -> Path | None:
        """The file the service writes to, if it has one. It can show the pairing link, so only this user may read it."""
        return None

    def install(self, job: Job) -> bool:
        """Write the file and start the service. True if it was started."""
        if log := self.private_log():
            log.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
            os.chmod(log, 0o600)  # launchd keeps the mode of a file that is already there
        target = self.file()
        target.parent.mkdir(parents=True, exist_ok=True)
        content = self.render(job)
        if not target.is_file() or target.read_bytes() != content:
            target.write_bytes(content)
        return self.register()

    def remove(self) -> bool:
        """Stop the service and delete its file. True if there was one."""
        existed = self.installed()
        if existed:
            self.unregister()
            self.file().unlink(missing_ok=True)
        return existed


class LaunchAgent(Service):
    what = "LaunchAgent"

    def __init__(self, user_home: Path, run: Run = run_command, uid: int | None = None) -> None:
        super().__init__(user_home, run)
        self.uid = os.getuid() if uid is None else uid

    @property
    def target(self) -> str:
        return f"gui/{self.uid}/{LABEL}"

    def file(self) -> Path:
        return self.user_home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def log_file(self) -> Path:
        return self.user_home / "Library" / "Logs" / "june-server.log"

    def private_log(self) -> Path:
        return self.log_file()

    def render(self, job: Job) -> bytes:
        log = str(self.log_file())
        return plistlib.dumps(
            {
                "Label": LABEL,
                "ProgramArguments": job.program,
                "WorkingDirectory": str(job.folder),
                "EnvironmentVariables": {"PATH": job.path, "PYTHONUNBUFFERED": "1"},
                "RunAtLoad": True,
                "KeepAlive": True,
                "ThrottleInterval": 10,
                "StandardOutPath": log,
                "StandardErrorPath": log,
            }
        )

    def _loaded(self) -> bool:
        return self.run(["launchctl", "print", self.target]).returncode == 0

    def _bootstrap(self) -> bool:
        self.log_file().parent.mkdir(parents=True, exist_ok=True)
        return self.run(["launchctl", "bootstrap", f"gui/{self.uid}", str(self.file())]).returncode == 0

    def register(self) -> bool:
        self.stop()  # a changed file only takes effect when loaded again
        return self._bootstrap()  # RunAtLoad starts it

    def unregister(self) -> None:
        self.stop()

    def start(self) -> bool:
        if not self._loaded():
            return self._bootstrap()
        return self.run(["launchctl", "kickstart", self.target]).returncode == 0

    def stop(self) -> None:
        self.run(["launchctl", "bootout", self.target])

    def restart(self) -> bool:
        if not self._loaded():
            return self._bootstrap()
        return self.run(["launchctl", "kickstart", "-k", self.target]).returncode == 0

    def running(self) -> bool:
        result = self.run(["launchctl", "print", self.target])
        return result.returncode == 0 and "state = running" in result.stdout

    def log_command(self) -> list[str]:
        return ["tail", "-n", "50", "-F", str(self.log_file())]  # -F: by name, so it goes on when the log is moved aside


class SystemdUser(Service):
    what = "systemd user service"

    def file(self) -> Path:
        return self.user_home / ".config" / "systemd" / "user" / UNIT

    def render(self, job: Job) -> bytes:
        text = "\n".join(
            [
                "[Unit]",
                "Description=June, your home AI",
                "After=network-online.target",
                "",
                "[Service]",
                "ExecStart=" + " ".join(_quote_unit(part) for part in job.program),
                "WorkingDirectory=" + _quote_unit(str(job.folder)),
                "Environment=" + _quote_unit("PATH=" + job.path),
                "Environment=PYTHONUNBUFFERED=1",
                "Restart=always",
                "RestartSec=10",
                "",
                "[Install]",
                "WantedBy=default.target",
                "",
            ]
        )
        return text.encode()

    def register(self) -> bool:
        self.run(["systemctl", "--user", "daemon-reload"])
        enabled = self.run(["systemctl", "--user", "enable", UNIT]).returncode == 0
        return enabled and self.restart()

    def unregister(self) -> None:
        self.run(["systemctl", "--user", "disable", "--now", UNIT])
        self.run(["systemctl", "--user", "daemon-reload"])

    def start(self) -> bool:
        return self.run(["systemctl", "--user", "start", UNIT]).returncode == 0

    def stop(self) -> None:
        self.run(["systemctl", "--user", "stop", UNIT])

    def restart(self) -> bool:
        return self.run(["systemctl", "--user", "restart", UNIT]).returncode == 0

    def running(self) -> bool:
        return self.run(["systemctl", "--user", "is-active", UNIT]).stdout.strip() == "active"

    def log_command(self) -> list[str]:
        return ["journalctl", "--user", "-u", UNIT, "-n", "50", "-f"]

    def note(self) -> str:
        return "To keep June running when you are logged out, run: loginctl enable-linger $USER"


def _quote_unit(text: str) -> str:
    """One word of a systemd command line: quoted when it has anything that needs it."""
    plain = text.replace("%", "%%").replace("$", "$$")
    if plain and all(char.isalnum() or char in "/._-=:@+," for char in plain):
        return plain
    return '"' + plain.replace("\\", "\\\\").replace('"', '\\"') + '"'


def for_this_machine(user_home: Path | None = None, run: Run = run_command) -> Service | None:
    """The background service this machine can have, or None (a container, or another system)."""
    from .home import in_container

    if in_container():
        return None
    user_home = user_home or Path("~").expanduser()
    if sys.platform == "darwin":
        return LaunchAgent(user_home, run)
    if sys.platform.startswith("linux"):
        return SystemdUser(user_home, run)
    return None


def command_line(program: list[str]) -> str:
    """A command as the user would type it."""
    return " ".join(shlex.quote(part) for part in program)
