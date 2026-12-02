"""Looking at the home machines: is the model server up, which models does it
have, does the Mac answer.

Nothing here knows a machine by name. Addresses come from the config file.
Every look has a short timeout and is remembered for a few seconds, so
``GET /status`` stays quick however slow or absent a machine is.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import clock
from .config import KeyFileError, Settings, claude_key
from .models import Brain, Machine, ModelInfo, Status

REMEMBER_SECONDS = 10.0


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
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):  # HTTPException: a bad port in the address
        return Seen("down")


def models_at(base_url: str, timeout: float = 2.0) -> list[str] | None:
    """The model ids an OpenAI-compatible server offers, or None if it does not answer."""
    return look_at(base_url, timeout).models


def answers(host: str, port: int = 22, timeout: float = 1.5) -> bool:
    """True if something accepts a connection on that port."""
    host = host.rsplit("@", 1)[-1]  # "user@host" is how ssh hosts are often written
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def uptime(seconds: float) -> str:
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"Up {count} {name}{'' if count == 1 else 's'}"
    return "Just started"


class Probes:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._started = time.monotonic()
        self._seen: dict[str, tuple[float, object]] = {}

    def _look(self, what: str, look):
        seen = self._seen.get(what)
        if seen is None or time.monotonic() - seen[0] > REMEMBER_SECONDS:
            seen = (time.monotonic(), look())
            self._seen[what] = seen
        return seen[1]

    def gpu_models(self) -> list[str] | None:
        """What the GPU box serves; None if it is not set up or does not answer."""
        url = self._settings.gpu.base_url
        return self._look("gpu", lambda: models_at(url)) if url else None

    def mac_answers(self) -> bool:
        host = self._settings.mac.ssh_host
        return bool(host) and self._look("mac", lambda: answers(host))

    def cloud_key_is_set(self) -> bool:
        """Whether there is a Claude key June can use (a key file counts only if it's private). Never the key itself."""
        try:
            return claude_key(self._settings) is not None
        except KeyFileError:
            return False

    def status(self, version: str) -> Status:
        """The machines and models as they are right now."""
        settings = self._settings
        served = self.gpu_models()
        if not settings.gpu.base_url:
            gpu = Machine(role="gpu", online=False, detail="Not set up in the config")
        elif served is None:
            gpu = Machine(role="gpu", online=False, detail="The model server does not answer")
        else:
            gpu = Machine(role="gpu", online=True, detail=f"{len(served)} model{'' if len(served) == 1 else 's'} ready")
        if not settings.mac.ssh_host:
            mac = Machine(role="mac", online=False, detail="Not set up in the config")
        elif self.mac_answers():
            mac = Machine(role="mac", online=True, detail="Answering")
        else:
            mac = Machine(role="mac", online=False, detail=f"No answer at {clock.now():%H:%M}")
        cloud = self.cloud_key_is_set()
        on_claude = settings.brain.provider == "claude"
        claude = settings.claude
        # A server that runs on Claude has no model at home to list; it lists the three it uses.
        models = (
            [
                ModelInfo(id=claude.default_model, where="cloud", ready=cloud),
                ModelInfo(id=claude.hard_model, where="cloud", ready=cloud),
                *([ModelInfo(id=claude.fast_model, where="cloud", ready=cloud)] if claude.fast_model else []),
            ]
            if on_claude
            else [
                ModelInfo(id=settings.gpu.main_model, where="local", ready=settings.gpu.main_model in (served or [])),
                ModelInfo(id=settings.gpu.fast_model, where="local", ready=settings.gpu.fast_model in (served or [])),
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
