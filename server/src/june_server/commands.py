"""Commands June runs on the home server, the way OpenClaw's exec tool does.

June works in ``<data_dir>/workspace``. A few read-only basics run at once:
disk, uptime, processes, and listing or reading files inside the
workspace. Anything else is an approval card in chat with the exact command,
and runs only after you approve it on the phone ("I ask before anything I
can't take back", SOUL.md).

The safe ones run without a shell, so nothing in them can chain another
command. An approved command runs as written, in a shell, because you read it
before you approved it. Either way it runs in the workspace, with a time
limit, and only the end of a long output is kept.

An approved command also runs inside a sandbox (``sandbox.py``: Seatbelt on a Mac, bubblewrap on
Linux). It can write only in the workspace, read nothing of June's data folder, its ``secrets/``
or the owner's keys, reach no network unless it was approved with network, and not start ``sudo``,
``security`` or ``osascript``. The read-only basics above run as they are: they are checked word
by word. ``ping`` is not one of them: a host name in it is a way to send data out. When the machine has no sandbox, or
``JUNE_COMMAND_SANDBOX=off`` is set, commands still run, unsandboxed, and ``june doctor`` says so.

With a workroom (``rooms.py``, ``[workroom] use``), an approved command runs in the workroom instead: a small VM
with no secrets, with the workspace copied in before and back after, and the internet only through the gate. The
read-only basics still run here. ``where`` says which, and the gate's command hand goes by it.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import logging
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

from . import sandbox
from .config import DEFAULT_GIT_COMMIT_EMAIL

log = logging.getLogger("june.commands")

TIMEOUT_SECONDS = 60
GRACE_SECONDS = 2.0  # a command told to stop has this long to end by itself before it is killed


DRAIN_SECONDS = 5.0  # after a command was killed, the pipes are read for this long and then let go


def _drain(child: subprocess.Popen) -> None:
    """Collect what a killed command left in its pipes, for a bounded time: a program that detached itself (``setsid``) can hold a
    pipe open after the group is gone, and the caller must not wait on it. The pipes are closed if it does."""
    try:
        child.communicate(timeout=DRAIN_SECONDS)
    except subprocess.TimeoutExpired:
        for pipe in (child.stdout, child.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()
        with contextlib.suppress(ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
            child.wait(timeout=DRAIN_SECONDS)


def end_group(child: subprocess.Popen, grace: float = GRACE_SECONDS) -> None:
    """End a command and everything it started: ``child`` leads its own process group (``start_new_session``), so the whole
    group is sent SIGTERM, then, if any of it is still there after ``grace`` seconds, SIGKILL. A program that starts itself
    in a session of its own (``setsid``) is outside the group and is not reached."""
    # Safe only while ``child`` has not been collected: once ``communicate`` or ``wait`` has reaped the leader, its number is
    # free and the system may give it to another group. The calls after ``communicate`` below run when a stop came just as
    # the command ended, so the window is a few microseconds and a miss only signals a group that is already gone.
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return  # nothing left in the group
    try:
        child.wait(timeout=grace)  # the leader may end by itself within the grace time
    except subprocess.TimeoutExpired:
        pass
    # Whether or not it did, something it started may still be there: the group gets the signal that can't be ignored.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(timeout=5)


# A server that is killed outright cannot end its commands (``stop_all`` runs only on a normal stop). So each command is started
# through a small wrapper that leaves a watcher in the command's group: a background shell that waits for one line from a pipe
# the server holds. The pipe is the wrapper's standard input: it goes on descriptor 3 for the watcher and is closed for the
# command, which gets /dev/null as before, so no descriptor number is handed over and the command never holds the pipe. The
# server sends "done" when the command is over. If the pipe closes without it, the server is gone, and the watcher ends the
# whole group. The wrapper then becomes the command (``exec``, so the group is still the command's number), and the watcher,
# being a member of the group, keeps the group's number from being given to another. The watcher has no output of its own: it
# must not hold the command's pipes open, or the command would seem to run on. It cannot be started from outside afterwards:
# a process may not join a group of another session. A command that starts a session of its own is out of reach, as before.
SHELL = "/bin/sh"  # what runs the wrapper: dash on Debian and Ubuntu, bash on a Mac. Only the forms every one of them takes are used (``kill -s KILL``, a one-digit ``<&3``).
WRAP = 'exec 3<&0; group=$$; ( IFS= read -r line <&3; [ "$line" = done ] || kill -s KILL -- -"$group" ) >/dev/null 2>&1 & exec "$@" 3<&- </dev/null'


def _unwatch(pipe: int | None) -> None:
    """The command is over: tell its watcher so, and it ends without touching the group."""
    if pipe is None:
        return
    with contextlib.suppress(OSError):
        os.write(pipe, b"done\n")
    with contextlib.suppress(OSError):
        os.close(pipe)


# The commands running now, in their own sessions. A command in its own session is not in the server's process group, so
# nothing ends it when the server does (launchd ends the server's group, not theirs): the server ends each one itself
# when it stops (``stop_all``, from ``State.stop``).
_RUNNING: set[subprocess.Popen] = set()
_RUNNING_LOCK = threading.Lock()


def stop_all(grace: float = GRACE_SECONDS) -> int:
    """End every command that is running, each with its group: the server is stopping. How many there were. A server that
    is killed outright cannot run this."""
    with _RUNNING_LOCK:
        found = list(_RUNNING)
    threads = [threading.Thread(target=end_group, args=(child, grace)) for child in found]
    for thread in threads:  # together, so a stop with several running takes one grace time, not several
        thread.start()
    for thread in threads:
        thread.join()
    return len(found)


# The stop handle of the command the caller is running now. ``gate.command`` sets it around the worker thread (a thread started
# with ``asyncio.to_thread`` takes the caller's context), so ``run`` needs no extra argument from the code that calls it.
CURRENT_STOP: contextvars.ContextVar["StopHandle | None"] = contextvars.ContextVar("june_command_stop", default=None)


class StopHandle:
    """How another thread ends a command that ``Commands.run`` started (or is about to start): the run attaches its process,
    ``stop`` ends it (the group, with a short grace time, then a kill) and returns once it has ended. A stop that comes
    before the process exists ends it the moment it does."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._child: subprocess.Popen | None = None
        self.stopped = False

    def attach(self, child: subprocess.Popen) -> None:
        with self._lock:
            self._child = child
            stopped = self.stopped
        if stopped:
            end_group(child)

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            child = self._child
        if child is not None:
            end_group(child)
MOST_OUTPUT = 4000

# Read-only basics that run without asking.
SAFE = {
    "date", "df", "du", "echo", "head", "hostname", "ls", "pmset", "ps", "sw_vers",
    "tail", "uname", "uptime", "wc", "whoami", "cat",
}  # fmt: skip
# These read files: their paths must stay inside the workspace.
READS_FILES = {"cat", "du", "head", "ls", "tail", "wc"}
# ``ps`` only in the plain forms that list processes. The BSD ``e`` option (``ps eww``, ``ps -e``) prints
# each process's environment, which holds the server's own secrets.
PS_ARGS = {"aux", "-A", "-a", "-x", "-ax", "-axu", "-u", "-l"}
# Git options that write a file, read outside the repository, or run another program. Git also accepts any
# unambiguous start of a long option (``--pathspec-fr``), so a start of one of these counts as well.
_FOLLOWS_LINKS = re.compile(r"^-[A-Za-z]*[LH][A-Za-z]*$")
_GIT_UNSAFE = (
    "--output", "--no-index", "--exec-path", "--upload-pack", "--receive-pack", "--ext-diff", "--textconv",
    "--pathspec-from-file", "--git-dir", "--work-tree", "-O",
)
# ``git commit`` can read its message from any file (-F, --file, -t, --template), and a link in the workspace
# can make that file any file at all. It also takes those as ``--fil`` or in a cluster (``-aF``), so a list of
# the options to block cannot be complete: only these run without asking.
_COMMIT_FLAGS = {"-a", "--all", "--allow-empty", "-q", "--quiet", "-s", "--signoff", "--amend", "--no-edit"}
_COMMIT_SHORT = re.compile(r"^-(?:[aqs]*m|[aqs]+)$")  # -a, -qs, -m, -am: a trailing m takes the message that follows
# Local git, all undoable and none of it leaves the machine. Pushing, cloning,
# remotes and config always ask.
SAFE_GIT = {"status", "diff", "log", "show", "branch", "add", "commit", "restore", "switch", "checkout"}
_SHELL_MARKS = set(";|&<>`$\n\\(){}*?")


class Commands:
    def __init__(
        self, workspace: Path, *, git_commit_email: str = DEFAULT_GIT_COMMIT_EMAIL,
        data_dir: Path | None = None, config_file: Path | None = None, rooms=None,
    ) -> None:
        self.workspace = workspace
        self.git_commit_email = git_commit_email
        # June's data folder holds the workspace; the sandbox keeps everything else in it from commands.
        self.data_dir = data_dir if data_dir is not None else workspace.parent
        # The config file in use, so a command cannot read it. If not given, the sandbox looks for it the way
        # the server does ($JUNE_CONFIG, then config/june.local.toml): a file named some other way, given with
        # ``--config``, is only hidden when the caller passes it here.
        self.config_file = config_file
        # Read once, at start-up (the server builds this when it starts).
        self.sandbox_off = sandbox.disabled()
        if self.sandbox_off:
            log.warning("%s=off: commands June runs are NOT sandboxed on this machine.", sandbox.OFF_VARIABLE)
        self.rooms = rooms  # rooms.Rooms: where approved commands run when there is a workroom; None: always here

    def inside(self, path: Path) -> bool:
        """True if ``path``, with every link followed, is the workspace or in it."""
        try:
            root, real = self.workspace.resolve(), path.resolve()
        except (OSError, RuntimeError):  # a link loop, say
            return False
        return real == root or root in real.parents

    def folder(self, name: str = "") -> Path | None:
        """A folder inside the workspace, or None if the name would leave it (by its words, or by a link)."""
        if not name or name in (".", "./"):
            return self.workspace
        if name.startswith(("/", "~")) or ".." in Path(name).parts:
            return None
        path = self.workspace / name
        return path if self.inside(path) else None

    @staticmethod
    def parts(command: str) -> list[str]:
        """A chain of commands joined with && (``uptime && df -h``), one per part."""
        return [part.strip() for part in command.split("&&")]

    def is_safe(self, command: str) -> bool:
        """True for a read-only basic, or local git, that may run without asking. A chain
        with && is safe when every part is."""
        parts = self.parts(command)
        if len(parts) > 1:
            return all(part and self._is_safe_one(part) for part in parts)
        return self._is_safe_one(command)

    def _is_safe_one(self, command: str) -> bool:
        if not command.strip() or any(mark in command for mark in _SHELL_MARKS):
            return False
        try:
            words = shlex.split(command)
        except ValueError:
            return False
        program, args = words[0], words[1:]
        if program == "git":
            # One plain local subcommand, nothing that points git elsewhere.
            # Global options (-C, -c) would come before the subcommand, so requiring the
            # subcommand first rules them out; these two can still point it elsewhere.
            if not args or args[0] not in SAFE_GIT:
                return False
            options = args[1:]  # all of them: a -- can be the value of an option before it (checkout -b --), not the end of options
            if any(self._git_option_unsafe(option) for option in options):
                return False
            if args[0] == "commit" and not self._commit_options_ok(options):
                return False
            return not any(a.startswith(("/", "~")) or ".." in Path(a).parts for a in args[1:] if not a.startswith("-"))
        if program not in SAFE:
            return False
        if program == "pmset":
            return args[:1] == ["-g"]
        if program == "ps":
            return all(arg in PS_ARGS for arg in args)
        if program in READS_FILES:
            # Options that make them follow links (ls -L, du -H, --dereference) or read names from a file.
            if any(_FOLLOWS_LINKS.match(arg) or arg.startswith(("--dereference", "--files0-from")) for arg in args):
                return False
            for arg in args:
                if arg.startswith("-"):
                    continue
                if arg.startswith(("/", "~")) or ".." in Path(arg).parts:
                    return False
        return True

    @staticmethod
    def _git_option_unsafe(option: str) -> bool:
        """True for an option that writes a file, reads outside the repository or runs a program, written in
        full or as the start of the long name (git takes ``--outp`` for ``--output``)."""
        if not option.startswith("-"):
            return False
        name = option.split("=", 1)[0]
        if option.startswith("--") and len(name) > 2 and any(blocked.startswith(name) for blocked in _GIT_UNSAFE if blocked.startswith("--")):
            return True
        return option.startswith(_GIT_UNSAFE)

    @staticmethod
    def _commit_options_ok(options: list[str]) -> bool:
        """True when ``git commit`` has only the options that cannot read a file: a message, ``-a`` and the like."""
        pending = iter(options)
        for option in pending:
            if option in ("-m", "--message"):
                if next(pending, None) is None:  # the message itself, whatever it looks like
                    return False
            elif option == "--":  # not the value of -m (that is taken above): the end of the options, then file names
                return True
            elif option.startswith("--message=") or option in _COMMIT_FLAGS:
                continue
            elif _COMMIT_SHORT.match(option):
                if option.endswith("m") and next(pending, None) is None:
                    return False
            elif option.startswith("-"):
                return False
        return True

    def _leaves(self, argv: list[str], where: Path) -> bool:
        """True if a file named in a read-only command leads out of the workspace by a link.

        Git is left out on purpose: it never follows a link in the working tree (it treats it as
        a link), and the options that read or write elsewhere are refused in ``_is_safe_one``."""
        if argv[0] not in READS_FILES:
            return False
        operands, after_dashes = [], False
        for arg in argv[1:]:
            if after_dashes or not arg.startswith("-"):
                operands.append(arg)
            elif arg == "--":
                after_dashes = True  # everything after it is a file name, even if it starts with a dash
        return any(not self.inside(where / arg) for arg in operands)

    def sandboxed(self, command: str, *, shell: bool) -> bool:
        """True when this command runs inside the sandbox: everything but a read-only basic."""
        return not (not shell and self.is_safe(command))

    def where(self, command: str, *, shell: bool) -> str:
        """Where a command runs: ``here`` (a read-only basic, or no workroom), ``room`` (the workroom), or
        ``nowhere`` (``[workroom] use = "always"`` and no workroom on this machine)."""
        if self.rooms is None or not self.sandboxed(command, shell=shell):
            return "here"
        if self.rooms.on:
            return "room"
        return "nowhere" if self.rooms.refusal else "here"

    def _git_env(self) -> dict[str, str]:
        return {
            "GIT_AUTHOR_NAME": "June",
            "GIT_AUTHOR_EMAIL": self.git_commit_email,
            "GIT_COMMITTER_NAME": "June",
            "GIT_COMMITTER_EMAIL": self.git_commit_email,
            "GIT_TERMINAL_PROMPT": "0",
        }

    async def run_in_room(self, command: str, *, folder: str = "", turn: dict | None = None) -> tuple[int, str]:
        """Run an approved command in the workroom, in the workspace (or a folder in it). Same answer as ``run``.

        ``turn`` is the chat turn or Desk task it belongs to: after outside text, the gate lets it reach only the
        hosts its line names."""
        from .workroom import WorkroomError, WorkroomUnavailable

        self.workspace.mkdir(parents=True, exist_ok=True)
        where = self.folder(folder)
        if where is None or not where.is_dir():
            return 2, f"no folder {folder} in the workspace"
        inside = where.resolve().relative_to(self.workspace.resolve()).as_posix()
        try:
            code, output = await self.rooms.run_command(
                command, workspace=self.workspace, folder=inside, env=self._git_env(), timeout=TIMEOUT_SECONDS, turn=turn
            )
        except (WorkroomError, WorkroomUnavailable) as problem:
            log.warning("The workroom didn't run a command: %s", problem)  # what a tool printed stays here, not on the card
            return 126, getattr(problem, "plain", str(problem))
        except OSError as problem:  # a file in the workspace that couldn't be read to take in
            return 126, f"The workroom didn't run it: {problem.strerror or type(problem).__name__}"
        if len(output) > MOST_OUTPUT:
            output = "…" + output[-MOST_OUTPUT:]
        return code, output

    def run(self, command: str, *, shell: bool, folder: str = "", network: bool = False, stop: StopHandle | None = None) -> tuple[int, str]:
        """Run in the workspace (or a folder in it). Returns the exit code and the output (the end of it, if long).

        A command that is not a read-only basic runs in the sandbox (see the top of this file).
        ``network=True`` is for a command the owner approved with network; nothing sets it yet. A command that
        belongs in the workroom (``where``) doesn't run here: the gate runs it with ``run_in_room``."""
        place = self.where(command, shell=shell)
        if place == "nowhere":
            return 126, self.rooms.refusal
        if place == "room":
            return 126, "This command runs in June's workroom, not here."
        self.workspace.mkdir(parents=True, exist_ok=True)
        where = self.folder(folder)
        if where is None or not where.is_dir():
            return 2, f"no folder {folder} in the workspace"
        if not shell and len(self.parts(command)) > 1:
            # A safe chain runs part by part, without a shell, stopping at the first that fails.
            outputs = []
            for part in self.parts(command):
                code, output = self.run(part, shell=False, folder=folder, network=network, stop=stop)
                outputs.append(output)
                if code != 0 or (stop is not None and stop.stopped):
                    return code, "\n".join(o for o in outputs if o)
            return 0, "\n".join(o for o in outputs if o)
        argv = ["/bin/sh", "-c", command] if shell else shlex.split(command)
        if not shell and self._leaves(argv, where):
            return 2, "that path leaves the workspace"
        env = {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": os.environ.get("HOME", ""),
            "LANG": "en_US.UTF-8",
            **self._git_env(),
        }
        private_temp: Path | None = None
        if not self.sandbox_off and self.sandboxed(command, shell=shell):
            # A throwaway temp folder: the only place outside the workspace a command may write.
            private_temp = Path(tempfile.mkdtemp(prefix="june-cmd-"))
            wrapped = sandbox.command_wrap(
                argv, workspace=self.workspace, data_dir=self.data_dir, config_file=self.config_file,
                network=network, temp=private_temp, cwd=where
            )
            if wrapped is not None:
                argv = wrapped
                # ~/.config is off limits in there; an empty place keeps git and others from warning about it.
                env["XDG_CONFIG_HOME"] = str(private_temp.resolve())
                if sandbox.backend() == "seatbelt":
                    env["TMPDIR"] = str(private_temp.resolve())
            else:
                log.warning("No sandbox on this machine (macOS sandbox-exec or Linux bubblewrap): running unsandboxed.")
        try:
            # Its own session, so the command and what it starts are one group that can be ended together (``end_group``).
            # Through the wrapper (WRAP): a watcher in the group ends it if this process is killed.
            held, watching = os.pipe()  # the watcher reads ``held``; this process keeps ``watching`` and nothing else has it
            try:
                child = subprocess.Popen(
                    [SHELL, "-c", WRAP, "june-run", *argv], cwd=where, env=env, stdin=held,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True,  # bytes: what it prints is read as it is, then decoded without assuming it is valid text
                )
            except BaseException:
                os.close(watching)
                raise
            finally:
                os.close(held)
        except OSError as problem:
            if private_temp is not None:
                shutil.rmtree(private_temp, ignore_errors=True)
            return 127, str(problem)
        with _RUNNING_LOCK:
            _RUNNING.add(child)
        stop = stop or CURRENT_STOP.get()
        if stop is not None:
            stop.attach(child)
        try:
            try:
                out, err = child.communicate(timeout=TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                end_group(child, 0)  # out of time: the whole group goes, not only the command
                _drain(child)
                return 124, f"stopped after {TIMEOUT_SECONDS} s"
            if stop is not None and stop.stopped:
                end_group(child, 0)  # the leader may have gone with children left: they go too
        finally:
            with _RUNNING_LOCK:
                _RUNNING.discard(child)
            _unwatch(watching)
            if private_temp is not None:
                shutil.rmtree(private_temp, ignore_errors=True)
        output = ((out or b"") + (err or b"")).decode("utf-8", "replace").strip()
        if len(output) > MOST_OUTPUT:
            output = "…" + output[-MOST_OUTPUT:]
        return child.returncode, output


MOST_FILE = 200_000


def read_file(workspace: Path, name: str) -> str:
    """A text file in the workspace, or a short reason it can't be read."""
    path = Commands(workspace).folder(name)
    if path is None:
        return "That path leaves the workspace."
    if not path.is_file():
        return f"No file {name}."
    data = path.read_bytes()
    if len(data) > MOST_FILE:
        return f"{name} is {len(data)} bytes, too big to read whole. Use head or tail."
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return f"{name} isn't text."


def write_file(workspace: Path, name: str, content: str) -> str:
    """Write a text file in the workspace. Returns what happened, for the model."""
    path = Commands(workspace).folder(name)
    if path is None or path == workspace:
        return "That path leaves the workspace."
    if len(content.encode()) > MOST_FILE:
        return "Too big for one file."
    if ".git" in path.relative_to(workspace).parts:
        return "Leave .git alone; use git commands."
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Wrote {name} ({len(content)} characters)."


def list_files(workspace: Path, name: str = "") -> str:
    """The files and folders in a workspace folder, one per line (folders end in /)."""
    path = Commands(workspace).folder(name)
    if path is None:
        return "That path leaves the workspace."
    if not path.is_dir():
        return f"No folder {name or '.'}."
    entries = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir() if p.name != ".git")
    return "\n".join(entries[:300]) or "(empty)"
