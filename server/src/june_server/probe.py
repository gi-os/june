"""Looking at the home machines: is the model server up, which models does it
have, does the Mac answer.

Nothing here knows a machine by name. Addresses come from the config file.
Every look has a short timeout and is remembered for a few seconds, so
``GET /status`` stays quick however slow or absent a machine is.
"""

from __future__ import annotations

import datetime as dt
import errno
import http.client
import json
import socket
import statistics
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import clock
from .config import KeyFileError, Settings, claude_key
from .home import write_private
from .models import Brain, Machine, ModelInfo, ModelSpeed, Status

REMEMBER_SECONDS = 10.0

# A machine that stops answering is "asleep" only when it went quiet (nothing came back, no refusal), it answered
# before, and that was a little while ago and not longer than two weeks (after that it is just off).
QUIET_BEFORE_ASLEEP = 120.0
ASLEEP_FOR_AT_MOST = 14 * 86400.0
SEEN_FILE = "machines_seen.json"  # in the data folder: when each machine last answered
KEPT_ADDRESSES = 4  # per role, so going back to a machine the config named before finds its last answer

# Where `june models test` and the nightly run keep their results, under the data folder.
BAKEOFF_FOLDER = Path("evals") / "bakeoff"
NIGHTLY_FOLDER = Path("evals") / "nightly"
SPEED_DAYS = 7
SPEED_AFTER_TASKS = 10  # a speed is shown once a model has tried this many tasks

FIX = {
    "gpu": "The model computer is asleep. Wake it, or turn off sleep in its energy settings.",
    "mac": "Your Mac is asleep. Open it, or turn off sleep in Energy settings.",
}


@dataclass(frozen=True)
class Seen:
    """What a model server said when asked for its models.

    ``state`` is ``up`` (it listed models, maybe none), ``loading`` (it answers
    but is still loading a model), ``needs key`` (it wants an API key) or
    ``down`` (nothing usable answered).
    """

    state: str
    models: list[str] | None = None
    not_chat: tuple[str, ...] = ()  # ids the server itself marks as embedding or reranking models
    quiet: bool = False  # down, and nothing came back at all (no refusal): the machine may be asleep or off the network


def silent(reason: object) -> bool:
    """Whether a connection problem is silence (a time-out, or no route to the machine) and not an answer.

    A machine that is awake but has nothing listening refuses at once. A machine that is asleep says nothing.
    """
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True
    return isinstance(reason, OSError) and reason.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ENETDOWN)


def _ids(listed: object) -> list[str]:
    """Model ids from a ``/models`` answer. The OpenAI shape is ``data``; some servers also or only send ``models``."""
    if not isinstance(listed, dict):
        raise ValueError("not a model list")
    rows = listed["data"] if isinstance(listed.get("data"), list) else listed["models"]
    ids = []
    for row in rows:
        ids.append(str(row if isinstance(row, str) else row.get("id") or row.get("model") or row["name"]))
    return ids


def _not_chat(listed: dict) -> tuple[str, ...]:
    """The ids a server says cannot chat: Lemonade labels them ``embeddings`` or ``reranking``, and llama.cpp
    lists the kinds of output a model makes. A server that says nothing leaves every id alone."""
    rows = listed["data"] if isinstance(listed.get("data"), list) else listed.get("models", [])
    skip = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        labels = row.get("labels")
        architecture = row.get("architecture")
        outputs = architecture.get("output_modalities") if isinstance(architecture, dict) else None
        if (isinstance(labels, list) and ("embeddings" in labels or "reranking" in labels)) or (isinstance(outputs, list) and "text" not in outputs):
            skip.append(str(row.get("id") or row.get("model") or row.get("name")))
    return tuple(skip)


def look_at(base_url: str, timeout: float = 2.0) -> Seen:
    """Ask an OpenAI-compatible server for its models and say how it answered."""
    if urlsplit(base_url).scheme not in ("http", "https"):
        return Seen("down")
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=timeout) as response:
            listed = json.load(response)
            return Seen("up", _ids(listed), _not_chat(listed))
    except urllib.error.HTTPError as problem:
        # llama-server answers 503 while it loads a model; a server with an API key answers 401.
        if problem.code == 503:
            return Seen("loading")
        if problem.code in (401, 403):
            return Seen("needs key")
        return Seen("down")
    except urllib.error.URLError as problem:
        return Seen("down", quiet=silent(problem.reason))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as problem:  # HTTPException: a bad port in the address
        return Seen("down", quiet=silent(problem))


def models_at(base_url: str, timeout: float = 2.0) -> list[str] | None:
    """The model ids an OpenAI-compatible server offers, or None if it does not answer."""
    return look_at(base_url, timeout).models


def reach(host: str, port: int = 22, timeout: float = 1.5) -> str:
    """``up`` if something accepts a connection on that port, ``refused`` if the machine answered that nothing
    listens, ``silent`` if nothing came back, ``down`` for any other problem (a name that does not exist)."""
    host = host.rsplit("@", 1)[-1]  # "user@host" is how ssh hosts are often written
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "up"
    except ConnectionRefusedError:
        return "refused"
    except OSError as problem:
        return "silent" if silent(problem) else "down"


def answers(host: str, port: int = 22, timeout: float = 1.5) -> bool:
    """True if something accepts a connection on that port."""
    return reach(host, port, timeout) == "up"


def uptime(seconds: float) -> str:
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"Up {count} {name}{'' if count == 1 else 's'}"
    return "Just started"


def _result_files(folder: Path, since: dt.date):
    """``(date, models)`` for each bake-off result in a folder that is from ``since`` on. A file that is not a
    result, or is damaged, is skipped."""
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            day = dt.date.fromisoformat(str(data["date"]))
            # The nightly result keeps its bake-off under "bakeoff"; a `june models test` result lists models at the top.
            models = data["bakeoff"]["models"] if "bakeoff" in data else data["models"]
            if day >= since and isinstance(models, list):
                yield day, models
        except (OSError, ValueError, KeyError, TypeError):
            continue


def speeds(data_dir: Path, today: dt.date, days: int = SPEED_DAYS) -> dict[str, ModelSpeed]:
    """How each model did on June's own tool tasks in the last ``days`` days, from the nightly runs and from
    ``june models test``. Only a model that tried ``SPEED_AFTER_TASKS`` tasks and made a first word is listed.

    This is the bake-off's number, measured on scripted tasks, and not on the owner's real chats.
    """
    since = today - dt.timedelta(days=days - 1)
    per_model: dict[str, dict] = {}
    for folder in (BAKEOFF_FOLDER, NIGHTLY_FOLDER):
        for day, models in _result_files(data_dir / folder, since):
            for entry in models:
                try:
                    summary = entry["summary"]
                    seen = per_model.setdefault(str(entry["model"]), {"done": 0, "tried": 0, "first": [], "days": set()})
                    seen["done"] += int(summary["finished"])
                    seen["tried"] += int(summary["tasks"])
                    if summary.get("seconds_to_first_word") is not None:
                        seen["first"].append(float(summary["seconds_to_first_word"]))
                    seen["days"].add(day)
                except (KeyError, TypeError, ValueError):
                    continue
    return {
        model: ModelSpeed(first_word_s=round(statistics.median(seen["first"]), 1), tasks_done=seen["done"], tasks_tried=seen["tried"], days=days)
        for model, seen in per_model.items()
        if seen["tried"] >= SPEED_AFTER_TASKS and seen["first"]
    }


class Probes:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._started = time.monotonic()
        self._seen: dict[str, tuple[float, object]] = {}
        self._answered: dict[str, dt.datetime] = self._load_answered()
        self._written: dict[str, dt.datetime] = dict(self._answered)

    # When each machine last answered is kept in the data folder, so a restart does not forget a machine that
    # went to sleep overnight. Losing the file only means a sleeping machine shows as "not answering".
    # Each answer is kept under the machine's address, {role: {address: when}}: after the config points a role at
    # another machine, the old one's answer is not the new one's, and a new machine that never answered is not
    # called asleep. The old one's answer stays in the file, for when the config goes back to it.

    def _seen_path(self) -> Path:
        return self._settings.server.data_dir / SEEN_FILE

    def _where(self, role: str) -> str:
        """The machine a role is now, by its address in the config, written the way it is reached."""
        if role == "gpu":
            return (self._settings.gpu.base_url or "").rstrip("/")
        return self._settings.mac.ssh_host.rsplit("@", 1)[-1] if role == "mac" else ""  # as ``reach``: no user name

    def _load_answered(self) -> dict[str, dt.datetime]:
        self._saved: dict[str, dict[str, str]] = {}
        try:
            raw = json.loads(self._seen_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        # A file from before addresses were kept ({role: when}) has no address to go by: nothing in it counts.
        for role, seen in raw.items() if isinstance(raw, dict) else []:
            if isinstance(seen, dict):
                self._saved[role] = {str(where): when for where, when in seen.items() if isinstance(when, str)}
        found = {}
        for role, seen in self._saved.items():
            try:
                if when := seen.get(self._where(role)):
                    found[role] = dt.datetime.fromisoformat(when)
            except ValueError:
                continue
        return found

    def _note_answered(self, role: str) -> None:
        now = clock.now()
        self._answered[role] = now
        if (now - self._written.get(role, now - dt.timedelta(days=1))).total_seconds() >= 60:
            self._written[role] = now
            for kept_role, when in self._answered.items():
                seen = self._saved.setdefault(kept_role, {})
                seen.pop(self._where(kept_role), None)  # the newest goes last
                seen[self._where(kept_role)] = when.isoformat()
                while len(seen) > KEPT_ADDRESSES:
                    seen.pop(next(iter(seen)))
            try:
                write_private(self._seen_path(), json.dumps(self._saved))  # the addresses are the owner's: not for others to read
            except OSError:
                pass  # status still works; only a restart forgets

    def _machine(self, role: str, online: bool, detail: str, quiet: bool) -> Machine:
        """A machine, with ``asleep``, ``since`` and ``fix`` when it is quiet and answered before (see QUIET_BEFORE_ASLEEP)."""
        if online:
            self._note_answered(role)
            return Machine(role=role, online=True, detail=detail)
        last = self._answered.get(role)
        quiet_for = (clock.now() - last).total_seconds() if last else 0.0
        if quiet and last and QUIET_BEFORE_ASLEEP <= quiet_for <= ASLEEP_FOR_AT_MOST and role in FIX:
            return Machine(role=role, online=False, detail=detail, asleep=True, since=last.isoformat(), fix=FIX[role])
        return Machine(role=role, online=False, detail=detail)

    def _look(self, what: str, look):
        seen = self._seen.get(what)
        if seen is None or time.monotonic() - seen[0] > REMEMBER_SECONDS:
            seen = (time.monotonic(), look())
            self._seen[what] = seen
        return seen[1]

    def _gpu_seen(self) -> Seen | None:
        url = self._settings.gpu.base_url
        return self._look("gpu", lambda: look_at(url)) if url else None

    def _gpu(self, seen: Seen | None) -> Machine:
        """The model server as status shows it."""
        served = seen.models if seen else None
        if not self._settings.gpu.base_url:
            return Machine(role="gpu", online=False, detail="Not set up in the config")
        if served is None:
            return self._machine("gpu", False, "The model server does not answer", bool(seen and seen.quiet))
        return self._machine("gpu", True, f"{len(served)} model{'' if len(served) == 1 else 's'} ready", False)

    def saw_gpu(self, seen: Seen) -> Machine:
        """What the brain watch just saw of the model server (it looks every minute, with the app open or not), taken
        in as if status had looked. So ``since`` is the box's real last answer, and the watch's card has this fix."""
        self._seen["gpu"] = (time.monotonic(), seen)
        return self._gpu(seen)

    def gpu_models(self) -> list[str] | None:
        """What the GPU box serves; None if it is not set up or does not answer."""
        seen = self._gpu_seen()
        return seen.models if seen else None

    def _mac_reach(self) -> str:
        host = self._settings.mac.ssh_host
        return self._look("mac", lambda: reach(host)) if host else "down"

    def mac_answers(self) -> bool:
        return self._mac_reach() == "up"

    def cloud_key_is_set(self) -> bool:
        """Whether there is a Claude key June can use (a key file counts only if it's private). Never the key itself."""
        try:
            return claude_key(self._settings) is not None
        except KeyFileError:
            return False

    def status(self, version: str) -> Status:
        """The machines and models as they are right now."""
        settings = self._settings
        seen = self._gpu_seen()
        served = seen.models if seen else None
        gpu = self._gpu(seen)
        reached = self._mac_reach()
        if not settings.mac.ssh_host:
            mac = Machine(role="mac", online=False, detail="Not set up in the config")
        elif reached == "up":
            mac = self._machine("mac", True, "Answering", False)
        else:
            mac = self._machine("mac", False, f"No answer at {clock.now():%H:%M}", reached == "silent")
        cloud = self.cloud_key_is_set()
        on_claude = settings.brain.provider == "claude"
        claude = settings.claude
        speed = speeds(settings.server.data_dir, clock.today())
        # A server that runs on Claude has no model at home to list; it lists the three it uses.
        models = (
            [
                ModelInfo(id=claude.default_model, where="cloud", ready=cloud, role="main"),
                ModelInfo(id=claude.hard_model, where="cloud", ready=cloud),
                *([ModelInfo(id=claude.fast_model, where="cloud", ready=cloud, role="fast")] if claude.fast_model else []),
            ]
            if on_claude
            else [
                ModelInfo(id=settings.gpu.main_model, where="local", ready=settings.gpu.main_model in (served or []), role="main", speed=speed.get(settings.gpu.main_model)),
                ModelInfo(id=settings.gpu.fast_model, where="local", ready=settings.gpu.fast_model in (served or []), role="fast", speed=speed.get(settings.gpu.fast_model)),
                ModelInfo(id=claude.default_model, where="cloud", ready=cloud),
                ModelInfo(id=claude.hard_model, where="cloud", ready=cloud),
            ]
        )
        return Status(
            version=version,
            brain=Brain(where="cloud", model=claude.default_model) if on_claude else Brain(where="local", model=settings.gpu.main_model),
            machines=[
                gpu,
                Machine(role="server", online=True, detail=uptime(time.monotonic() - self._started)),
                mac,
            ],
            models=models,
        )
