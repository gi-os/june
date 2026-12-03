"""How the model server loads the add-on, and the switch that turns it off.

Runtime: llama.cpp's ``llama-server``. It loads a LoRA adapter (a GGUF file) when it starts, with
``--lora FILE``, and ``--lora-init-without-apply`` loads it switched off. ``GET /lora-adapters`` lists what is
loaded and ``POST /lora-adapters`` sets each adapter's scale at run time: 1.0 is on, 0 is off, and an adapter at
0 changes nothing, so the server then answers exactly as the plain model. That setting is the whole switch. It
is the same for every client, June included, and June's own config does not change: it still names the model by
its alias.

Not available today: loading a new file into a running server (the docs only scale what was loaded at start),
Lemonade (its ``lora`` role is applied at start only, and it has no switch), and the per-request ``lora`` field
on the chat endpoint (the docs show it for ``/completion`` only).

There are two add-ons, one per mode (``style``: the owner's words, ``memory``: facts from the wiki), each its own
file, its own adapter in the server and its own switch. Both are off until a check turns one on.

``serve`` is the one program that touches the plain add-ons: it opens each encrypted file, starts the server with
them loaded and off, removes the plain files as soon as the server is up, and then watches for an explicit request to
remove one. A scale of 0 is only a switch, never a request: a check sets it to 0 and 1 and back all the time. The request
is the marker ``off-<name>`` that ``off`` writes on the model machine (``off --home DIR``, run there). When it
sees one, ``serve`` removes that add-on's sealed file (and the key, when it was the last one) and restarts the server
with the others still loaded and in the state they were in, so the memory the dropped one held is freed as well. If the
restart cannot load the others, it starts the plain model: June is never left without one.

The model's own port has no password (June sends no key; see ``models.md``), so anyone who can reach it can change a
scale. That is why a scale can switch an add-on off but never remove a file.
"""

from __future__ import annotations

import json
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import vault

DEFAULT_PORT = 9931  # llama-server's default, as in server/docs/models.md
OFF_MARKER = "off"  # <home>/train/off-<name>: `off` writes it, `serve` reads it


class ServerError(Exception):
    """The model server can't be reached or did not do what was asked."""


def root_of(base_url: str) -> str:
    """The server's own address: an OpenAI base like ``http://host:9931/v1`` without its ``/v1``."""
    return re.sub(r"/v1/?$", "", base_url.rstrip("/"))


def _call(url: str, body=None, *, timeout: float = 10.0):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="GET" if data is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310 (the model's own address)
            text = reply.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as problem:
        raise ServerError(f"The model server answered {problem.code} to {url.rsplit('/', 1)[-1]}.") from None
    except (urllib.error.URLError, OSError, TimeoutError) as problem:
        raise ServerError(f"The model server can't be reached ({type(problem).__name__}).") from None
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        raise ServerError("The model server's answer was not JSON.") from None


def _stem(path: str) -> str:
    return re.split(r"[\\/]", str(path))[-1].rsplit(".", 1)[0]


def _is(stem: str, name: str) -> bool:
    """``style``, or ``style-<set hash>``: the file name ``vault.live_file`` gives."""
    return stem == name or stem.startswith(name + "-")


class LoraControl:
    """The switches, through the model's own API. An add-on is found by its file name: ``style.gguf``, ``memory.gguf``."""

    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self.root = root_of(base_url)
        self.timeout = timeout

    def adapters(self) -> list[dict]:
        found = _call(f"{self.root}/lora-adapters", timeout=self.timeout)
        if not isinstance(found, list):
            raise ServerError("The model server has no /lora-adapters. Start it with --lora (see the guide).")
        return [a for a in found if isinstance(a, dict) and isinstance(a.get("id"), int)]

    def find(self, name: str | None = None, found: list[dict] | None = None) -> dict:
        """One add-on. With no name, the only one loaded."""
        found = self.adapters() if found is None else found
        if not found:
            raise ServerError("No add-on is loaded in the model server.")
        if name is None:
            if len(found) > 1:
                raise ServerError("More than one add-on is loaded: say which.")
            return found[0]
        for adapter in found:
            if _is(_stem(adapter.get("path", "")), name):
                return adapter
        raise ServerError(f"No {name} add-on is loaded in the model server.")

    def set_hash(self, name: str) -> str:
        """The first 12 characters of the hash of the set the loaded add-on was trained on ("" when not in its file name)."""
        stem = _stem(self.find(name).get("path", ""))
        return stem[len(name) + 1 :] if stem.startswith(name + "-") else ""

    def scales(self) -> dict[int, float]:
        return {a["id"]: float(a.get("scale") or 0.0) for a in self.adapters()}

    def set_scale(self, scale: float, name: str | None = None) -> None:
        """One add-on (or every one, with no name) to ``scale``, the others as they were, then read it back: the
        answer must say it took."""
        found = self.adapters()
        if not found:
            raise ServerError("No add-on is loaded in the model server.")
        targets = {a["id"] for a in found} if name is None and len(found) > 1 else {self.find(name, found)["id"]}
        _call(f"{self.root}/lora-adapters", [{"id": a["id"], "scale": scale if a["id"] in targets else float(a.get("scale") or 0.0)} for a in found], timeout=self.timeout)
        now = self.scales()
        if any(abs(now.get(i, -1.0) - scale) > 1e-6 for i in targets):
            raise ServerError("The model server did not take the new setting.")

    def is_on(self, name: str | None = None) -> bool:
        found = self.adapters()
        if name is None:
            return any(float(a.get("scale") or 0.0) > 0 for a in found)
        return float(self.find(name, found).get("scale") or 0.0) > 0

    def healthy(self) -> bool:
        try:
            reply = _call(f"{self.root}/health", timeout=self.timeout)
        except ServerError:
            return False
        return not isinstance(reply, dict) or reply.get("status", "ok") == "ok"


def port_of(args: list[str]) -> int:
    for number, arg in enumerate(args):
        if arg == "--port" and number + 1 < len(args):
            return int(args[number + 1])
        if arg.startswith("--port="):
            return int(arg.split("=", 1)[1])
    return DEFAULT_PORT


def host_of(args: list[str]) -> str:
    """Where the server listens, from its own command: the ``--host`` it was given, or this machine for none or a wildcard (``[::1]`` for the IPv6 one)."""
    host = ""
    for number, arg in enumerate(args):
        if arg == "--host" and number + 1 < len(args):
            host = args[number + 1]
        elif arg.startswith("--host="):
            host = arg.split("=", 1)[1]
    host = host.strip().strip("[]")
    if host == "::":
        return "[::1]"  # an IPv6-only wildcard bind answers on ::1, not on 127.0.0.1
    if host in ("", "0.0.0.0", "*"):
        return "127.0.0.1"
    return f"[{host}]" if ":" in host else host


def marker(home: Path, name: str) -> Path:
    return vault.train_dir(home) / f"{OFF_MARKER}-{name}"


def off(home: Path, base_url: str | None = None, names: tuple[str, ...] | list[str] | None = None) -> dict:
    """The switch. For each add-on named (all of them when none is): turns it off in the running server (if an address
    is given and it answers), and, for the files in this folder, leaves the marker ``serve`` watches for and removes
    the plain copy, the sealed file and the state.

    A scale can only switch an add-on off. Removing its files is done where they are: run this on the model machine
    with ``--home`` (without ``--server`` if you like). With only ``--server`` from another machine the add-on is
    off at once but its files stay, and the answer says so.

    Returns what happened, in words, for each part. Each part is tried even when another failed."""
    done: dict[str, str] = {}
    for name in names or vault.NAMES:
        label = "" if len(names or vault.NAMES) == 1 else f"{name}: "
        if base_url:
            try:
                LoraControl(base_url).set_scale(0.0, name)
                done[f"{label}server"] = "off"
            except ServerError as problem:
                done[f"{label}server"] = f"not reached: {problem}" if "can't be reached" in str(problem) else f"{problem}"
        here = vault.addon_path(home, name).exists() or vault.read_state(home, name).get("state") in ("sealed", "on", "off")
        if here:
            vault._private_folder(marker(home, name).parent)
            marker(home, name).write_text("off\n", encoding="utf-8")
            vault.drop(home, "switched off", name)
            done[f"{label}files"] = "removed"
        elif base_url:
            done[f"{label}files"] = "not on this machine: to remove them, run off --home DIR on the model machine"
        else:
            done[f"{label}files"] = "nothing here"
    return done


# --- the program that serves ---------------------------------------------------------------------------


class Serving:
    """llama-server with the add-ons loaded and off, and the watch on their switches."""

    def __init__(self, home: Path, command: list[str], *, say: Callable[[str], None] = print, poll: float = 2.0, start_timeout: float = 900.0) -> None:
        self.folder = Path(home)
        self.command = list(command)
        self.say = say
        self.poll = poll
        self.start_timeout = start_timeout
        self.control = LoraControl(f"http://{host_of(command)}:{port_of(command)}", timeout=5.0)  # the address the server was told to listen on
        self.child: subprocess.Popen | None = None
        self.loaded: list[str] = []  # in the order of the --lora flags
        self.was_on: dict[str, bool] = {}
        self.stopping = False

    def _start(self, extra: list[str]) -> None:
        self.child = subprocess.Popen([*self.command, *extra])  # noqa: S603 (the program the owner named)

    def _stop_child(self) -> None:
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.start_timeout
        while time.monotonic() < deadline:
            if self.child.poll() is not None:
                raise ServerError(f"The model server stopped while starting (exit code {self.child.returncode}).")
            if self.control.healthy():
                return
            time.sleep(min(self.poll, 1.0))
        raise ServerError("The model server did not become ready in time.")

    def _launch(self, names: list[str], switched_on: set[str]) -> None:
        """Start the server with these add-ons loaded (off), take the plain files away once it is up, then put the
        ones in ``switched_on`` back on."""
        for name in names:
            marker(self.folder, name).unlink(missing_ok=True)
        flags: list[str] = []
        try:
            for name in names:
                flags += ["--lora", str(vault.open_addon(self.folder, name))]
            self._start([*flags, "--lora-init-without-apply"] if names else [])
            self._wait_ready()
        finally:
            if vault.close_addon(self.folder):  # the plain files live only while the server starts
                self.say("The plain add-on files are removed.")
        self.loaded = list(names)
        found = self.control.adapters() if names else []
        if len(found) != len(names):
            raise ServerError("The server started but did not load every add-on.")
        for name in names:
            on = name in switched_on
            if on:
                self.control.set_scale(1.0, name)
            self.was_on[name] = on
            vault.write_state(self.folder, "on" if on else "off", name)

    def start(self) -> None:
        names = vault.sealed_names(self.folder)
        if not names:
            raise vault.VaultError("There is no add-on to open: none was sealed, or it was dropped.")
        self._launch(names, set())
        self.say(f"The server is up with the {' and '.join(names)} add-on{'s' if len(names) > 1 else ''} loaded and OFF. Run the check to decide whether one is switched on.")

    def drop_and_restart(self, dropped: list[str], why: str) -> None:
        """Remove these add-ons (after an explicit request) and restart the server with the rest."""
        self.say(f"Removing the {' and '.join(dropped)} add-on{'s' if len(dropped) > 1 else ''} ({why}) and restarting the server without {'them' if len(dropped) > 1 else 'it'}.")
        for name in dropped:
            vault.drop(self.folder, why, name)
            marker(self.folder, name).unlink(missing_ok=True)
        # What is left is what is still sealed here: `off` may have taken more than one at once.
        left = [name for name in self.loaded if name not in dropped and vault.addon_path(self.folder, name).exists()]
        still_on = {name for name in left if self.was_on.get(name) and self._is_on(name)}
        self._stop_child()
        for name in dropped:
            self.was_on.pop(name, None)
        try:
            self._launch(left, still_on)
        except (ServerError, vault.VaultError) as problem:
            self.say(f"Could not start with {' and '.join(left)} ({problem}). Starting the plain model instead.")
            self._stop_child()
            self._launch([], set())
        self.say("The server is running again" + (f" with {' and '.join(self.loaded)}." if self.loaded else ": the plain model."))

    def _is_on(self, name: str) -> bool:
        try:
            return self.control.is_on(name)
        except ServerError:
            return False

    def watch_once(self) -> int | None:
        """One look. Returns an exit code when the server stopped, else None.

        An add-on is removed only on a marker, never because its scale went to 0: a check turns it off and on again."""
        code = self.child.poll()
        if code is not None:
            return code
        asked = [name for name in self.loaded if marker(self.folder, name).exists()]
        if asked:
            self.drop_and_restart(asked, "the off marker was set")
            return None
        for name in self.loaded:
            try:
                on = self.control.is_on(name)
            except ServerError:
                continue
            if on != bool(self.was_on.get(name)):  # only for the state file and the log
                self.was_on[name] = on
                vault.write_state(self.folder, "on" if on else "off", name)
                self.say(f"The {name} add-on is {'ON' if on else 'off'}.")
        return None

    def run(self) -> int:
        def stop(*_):
            self.stopping = True

        for sig in ("SIGINT", "SIGTERM"):
            if hasattr(signal, sig):
                signal.signal(getattr(signal, sig), stop)
        try:
            self.start()
            while not self.stopping:
                code = self.watch_once()
                if code is not None:
                    return code
                time.sleep(self.poll)
            return 0
        except (ServerError, vault.VaultError) as problem:
            self.say(f"Stopped: {problem}")
            return 1
        finally:
            vault.close_addon(self.folder)
            self._stop_child()


def serve(home: Path, command: list[str], **options) -> int:
    if not command:
        raise SystemExit("Give the model server's command after --, for example: serve -- llama-server -m model.gguf --port 9931")
    return Serving(home, command, **options).run()
