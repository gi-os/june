"""Looking at the home machines: is the model server up, which models does it
have, does the Mac answer.

Nothing here knows a machine by name. Addresses come from the config file.
Every look has a short timeout and is remembered for a few seconds, so
``GET /status`` stays quick however slow or absent a machine is.
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import clock
from .config import Settings
from .models import Machine, ModelInfo, Status

REMEMBER_SECONDS = 10.0


def models_at(base_url: str, timeout: float = 2.0) -> list[str] | None:
    """The model ids an OpenAI-compatible server offers, or None if it does not answer."""
    if urlsplit(base_url).scheme not in ("http", "https"):
        return None
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=timeout) as response:
            listed = json.load(response)
        return [str(model["id"]) for model in listed["data"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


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
        return bool(os.environ.get(self._settings.claude.api_key_env))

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
        return Status(
            version=version,
            machines=[
                gpu,
                Machine(role="server", online=True, detail=uptime(time.monotonic() - self._started)),
                mac,
            ],
            models=[
                ModelInfo(id=settings.gpu.main_model, where="local", ready=settings.gpu.main_model in (served or [])),
                ModelInfo(id=settings.gpu.fast_model, where="local", ready=settings.gpu.fast_model in (served or [])),
                ModelInfo(id=settings.claude.default_model, where="cloud", ready=cloud),
                ModelInfo(id=settings.claude.hard_model, where="cloud", ready=cloud),
            ],
        )
