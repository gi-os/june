"""A real server process on a throwaway data folder and a free port.

It is started the way a home server is: the server's own entry point (``june_server.cli.main``, through
``launch.py``, which only adds a movable clock when a test asks for one) with a config file, from the checkout the
tests run in. Nothing is shared with an install: its home folder, its data folder and its secrets are inside the
test's own folder, and the workroom is off (``[workroom] use = "never"``), so no virtual machine is started.

    server = JuneServer(folder, model_url=model.url)
    server.start()
    phone = server.pair("iPhone")        # the pairing window is opened the way ``june pair`` opens it
    ...
    server.stop()
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import httpx2 as httpx

SERVER_DIR = Path(__file__).resolve().parents[3]  # server/
LAUNCH = Path(__file__).with_name("launch.py")
SOUL = SERVER_DIR.parent / "SOUL.md"
MODEL = "e2e-model"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def toml_text(tables: Mapping, prefix: str = "") -> str:
    """A small TOML writer for a config: tables, arrays of tables, strings, numbers, booleans and lists of strings."""

    def value(item) -> str:
        if isinstance(item, bool):
            return "true" if item else "false"
        if isinstance(item, (int, float)):
            return repr(item)
        if isinstance(item, (list, tuple)):
            return "[" + ", ".join(value(part) for part in item) + "]"
        text = str(item).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{text}"'

    plain = {key: item for key, item in tables.items() if not isinstance(item, (Mapping, list)) or _is_scalars(item)}
    out = []
    if plain and prefix:
        out.append(f"[{prefix}]")
    out += [f"{key} = {value(item)}" for key, item in plain.items()]
    for key, item in tables.items():
        if key in plain:
            continue
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, Mapping):
            out.append("")
            out.append(toml_text(item, name))
        else:  # an array of tables
            for entry in item:
                out.append("")
                out.append(f"[[{name}]]")
                out += [f"{k} = {value(v)}" for k, v in entry.items()]
    return "\n".join(out).strip() + "\n"


def _is_scalars(item) -> bool:
    return isinstance(item, list) and all(not isinstance(part, Mapping) for part in item)


def merged(base: dict, more: Mapping) -> dict:
    """``more`` laid over ``base``, table by table."""
    out = dict(base)
    for key, item in more.items():
        if isinstance(item, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = merged(out[key], item)
        else:
            out[key] = item
    return out


class JuneServer:
    """One server process. ``config`` is laid over the defaults below (table by table); ``env`` over its environment."""

    def __init__(
        self,
        folder: Path,
        *,
        model_url: str = "",
        config: Mapping | None = None,
        env: Mapping[str, str] | None = None,
        movable_clock: bool = False,
        name: str = "Sam",
        code: Path | None = None,
    ) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.data = self.folder / "data"
        self.home_dir = self.folder / "home"
        self.config_path = self.folder / "june.local.toml"
        self.log_path = self.folder / "server.log"
        self.model_url = model_url
        self.extra_config = dict(config or {})
        self.extra_env = dict(env or {})
        self.code = code  # a folder with another version of ``june_server`` in it, for the upgrade test
        self.name = name
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.phones: list = []  # the phones paired so far that sign: one of them lets the next one in
        self.clock_file = self.folder / "clock-seconds" if movable_clock else None
        if self.clock_file is not None:
            self.clock_file.write_text("0")
        self.write_config()

    # -- what it is started with ------------------------------------------------------------------------

    def settings(self) -> dict:
        gpu = {"base_url": self.model_url, "main_model": MODEL, "fast_model": MODEL} if self.model_url else {}
        base = {
            "server": {"host": "127.0.0.1", "port": self.port or 8787, "data_dir": str(self.data), "soul_file": str(SOUL)},
            "you": {"name": self.name},
            "machines": {"gpu": gpu} if gpu else {},
            "brain": {"provider": "local"},
            "checkins": {"enabled": False},  # nothing asks the model on its own: a test's script is for the test
            "worker": {"enabled": False},
            "workroom": {"use": "never"},
        }
        return merged(base, self.extra_config)

    def write_config(self) -> None:
        self.config_path.write_text(toml_text(self.settings()), encoding="utf-8")

    def env(self) -> dict[str, str]:
        kept = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR") if key in os.environ}
        kept.update(
            HOME=str(self.home_dir),
            JUNE_HOME=str(self.folder / "no-june-here"),
            JUNE_WORKROOM="never",
            PYTHONUNBUFFERED="1",
            PYTHONDONTWRITEBYTECODE="1",
        )
        if self.clock_file is not None:
            kept["JUNE_E2E_CLOCK_FILE"] = str(self.clock_file)
        # Another checkout's server code (a fix on a branch) can be put under the same tests: JUNE_E2E_CODE=<that checkout>/server/src.
        # The upgrade test names an older release's code itself, and that wins.
        code = self.code or os.environ.get("JUNE_E2E_CODE")
        if code:
            kept["PYTHONPATH"] = str(code)
        kept.update(self.extra_env)
        self.home_dir.mkdir(parents=True, exist_ok=True)
        return kept

    # -- running it -------------------------------------------------------------------------------------

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _spawn(self) -> None:
        log = open(self.log_path, "ab")
        log.write(f"\n--- start {dt.datetime.now():%H:%M:%S} on port {self.port}\n".encode())
        log.flush()
        self.proc = subprocess.Popen(
            [sys.executable, str(LAUNCH), "--config", str(self.config_path), "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=self.folder, env=self.env(), stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        log.close()

    def start(self, timeout: float = 180.0, tries: int = 3) -> JuneServer:
        """Start the process and wait until ``/healthz`` answers. A port that was taken in between gets another try."""
        for attempt in range(tries):
            if not self.port or attempt:
                self.port = free_port()  # a restart keeps its port, so a phone's address still works; a taken one gets a new one
            self.write_config()
            self._spawn()
            outcome = self._wait_healthy(timeout)
            if outcome == "up":
                return self
            self.stop()
            if outcome != "port" or attempt == tries - 1:
                raise RuntimeError(f"the server did not start ({outcome}); its log:\n{self.log()[-3000:]}")
        raise RuntimeError("unreachable")

    def start_expecting_exit(self, timeout: float = 120.0) -> tuple[int | None, str]:
        """Start it with a config it should turn down. Returns (exit status, what it printed); the status is None, and
        the server is stopped again at once, when it came up after all."""
        if not self.port:
            self.port = free_port()
        self.write_config()
        before = len(self.log())
        self._spawn()
        outcome = self._wait_healthy(timeout)
        status = self.proc.poll() if outcome == "exited" else None
        self.stop()
        return status, self.log()[before:]

    def _wait_healthy(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                return "exited" if "address already in use" not in self.log().lower() else "port"
            try:
                if httpx.get(f"{self.base}/healthz", timeout=1.0).status_code == 200:
                    return "up"
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        return "timeout"

    def stop(self, timeout: float = 30.0) -> None:
        """Ask it to stop (as ``june stop`` does), and make sure it did."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(10)

    def restart(self, timeout: float = 180.0) -> JuneServer:
        self.stop()
        return self.start(timeout)

    def kill(self) -> None:
        """Stop it with no warning, as a power cut would."""
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(10)

    def log(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def close(self, keep: bool = False) -> None:
        self.stop()
        if not keep:
            shutil.rmtree(self.folder, ignore_errors=True)

    # -- the clock --------------------------------------------------------------------------------------

    def move_clock(self, *, hours: float = 0, minutes: float = 0, days: float = 0, seconds: float = 0) -> None:
        """Put the server's clock that much ahead of the real one (it needs ``movable_clock=True``)."""
        if self.clock_file is None:
            raise RuntimeError("this server was started with its own clock; make it with movable_clock=True")
        total = days * 86400 + hours * 3600 + minutes * 60 + seconds
        self.clock_file.write_text(repr(float(total)))

    # -- the command line -------------------------------------------------------------------------------

    def june(self, *args: str, timeout: float = 120.0, input: str | None = None) -> subprocess.CompletedProcess:
        """The ``june`` command, against this server's config and data folder (it never looks at an installed June)."""
        return subprocess.run(
            [sys.executable, "-c", "from june_server.cli import june; june()", *args],
            cwd=self.folder, env={**self.env(), "JUNE_CONFIG": str(self.config_path)},
            capture_output=True, text=True, timeout=timeout, input=input,
        )

    def sentinel(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
        """``python -m june_server.sentinel``: the pause switch, the policy and the audit log, from a terminal."""
        return subprocess.run(
            [sys.executable, "-m", "june_server.sentinel", "--config", str(self.config_path), "--data", str(self.data), *args],
            cwd=self.folder, env=self.env(), capture_output=True, text=True, timeout=timeout,
        )

    # -- pairing ----------------------------------------------------------------------------------------

    def open_pairing(self) -> str:
        """Open the ten-minute pairing window the way ``june pair`` does, and return its code."""
        from june_server.devices import open_window

        return open_window(self.data).code

    def pair(self, name: str = "iPhone", *, signs: bool = True, scope: str | None = None, code: str | None = None, let_in: bool = True):
        """Pair a device: open the window, send the code (and, for a phone that signs, its two keys), keep the token.

        Once a phone that signs is paired, a new device waits to be let in: a new ``app`` device since contract 0.10, a
        device of any kind once the server answers ``waiting: true`` (a ``device.add`` card on the phones that sign).
        ``let_in`` has the first phone approve it, as the owner would; pass ``False`` to see the device while it waits."""
        from .client import Device, Phone

        phone = Phone() if signs else None
        body: dict = {"code": code or self.open_pairing(), "device_name": name}
        if phone is not None:
            body["keys"] = phone.keys()
        if scope is not None:
            body["scope"] = scope
        answer = httpx.post(f"{self.base}/v1/pair", json=body, timeout=30.0)
        assert answer.status_code == 200, answer.text
        device = Device(self, answer.json(), phone, name)
        if let_in and (device.paired.get("waiting") or (scope in (None, "app") and device.paired.get("proposal_id"))):
            card = self.device_add_card(device)
            answer = None
            for earlier in self.phones:  # the first may have been unpaired since: the next one lets it in
                answer = earlier.approve(card)
                if answer.status_code == 200:
                    break
            assert answer is not None and answer.status_code == 200, answer.text if answer is not None else "no phone here can let it in"
        if phone is not None and scope in (None, "app"):
            self.phones.append(device)
        return device

    def device_add_card(self, device, seconds: float = 20.0) -> str:
        """The id of the ``device.add`` card a device that waits has on the phones that sign. The pairing answer gives it
        (``proposal_id``) before the waiting rule; after it the card is found among what the phones that sign have waiting,
        by the name the device paired with (it is named there, between quotes)."""
        from .client import until

        if device.paired.get("proposal_id"):
            return device.paired["proposal_id"]

        def found() -> str | None:
            for earlier in self.phones:
                for card in earlier.waiting():
                    if card.get("intent", {}).get("kind") == "device.add" and f"'{device.name}'" in card.get("summary", ""):
                        return card["id"]
            return None

        until(lambda: found() is not None, seconds=seconds, what=f"the card that lets {device.name} in")
        return found()

    def pairing_terminal(self) -> PairingTerminal:
        """``june pair`` running in a terminal: it shows the code and waits for a phone."""
        return PairingTerminal(self)


class PairingTerminal:
    """The ``june pair`` command, running. ``code()`` waits for the code it shows; ``finish()`` for it to end."""

    def __init__(self, server: JuneServer) -> None:
        self.lines: list[str] = []
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "from june_server.cli import june; june()", "pair", "--config", str(server.config_path)],
            cwd=server.folder, env={**server.env(), "JUNE_CONFIG": str(server.config_path)},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\n"))

    def code(self, timeout: float = 90.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in list(self.lines):
                found = re.search(r"Code:\s*(\d{6})", line)
                if found:
                    return found.group(1)
            time.sleep(0.1)
        raise AssertionError("june pair showed no code: " + " | ".join(self.lines))

    def finish(self, timeout: float = 90.0) -> str:
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise
        self._reader.join(5)
        return "\n".join(self.lines)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
