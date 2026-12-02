"""Looking at things from outside the server: does the key work, does the address answer.

``june setup`` and ``june doctor`` both use these. None of them ever return or
print a key: a check gives back whether it worked and, if not, the kind of
problem in a few plain words.
"""

from __future__ import annotations

import getpass
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .service import Run, Service, run_command

ANTHROPIC_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
BASE_URL_ENV = "ANTHROPIC_BASE_URL"
USER_AGENT = f"june-server/{__version__}"


@dataclass(frozen=True)
class Verdict:
    """The result of one check. ``kind`` says what was wrong, in a few words, when ``ok`` is false."""

    ok: bool
    kind: str = ""


# --- the Anthropic API --------------------------------------------------------------------


def anthropic_url() -> str:
    return (os.environ.get(BASE_URL_ENV) or ANTHROPIC_URL).rstrip("/")


def _kind_of(problem: urllib.error.HTTPError) -> str:
    detail, kind = "", ""
    try:
        body = json.load(problem)["error"]
        kind, detail = str(body.get("type", "")), str(body.get("message", ""))
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        pass
    status = problem.code
    if status == 401 or kind == "authentication_error":
        return "invalid key"
    if status == 403 or kind == "permission_error":
        return "not allowed"
    if status == 402 or kind == "billing_error" or "credit balance" in detail.lower():
        return "no credit"
    if status == 404 or kind == "not_found_error":
        return "model not found"
    if status == 429 or kind == "rate_limit_error":
        return "rate limited"
    if status >= 500 or kind in ("api_error", "overloaded_error"):
        return "server error"
    return "unexpected reply"


def _claude(key: str, method: str, path: str, body: dict | None = None, timeout: float = 20.0) -> Verdict:
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        return Verdict(False, "invalid key")
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "user-agent": USER_AGENT}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    request = urllib.request.Request(anthropic_url() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            json.load(response)
        return Verdict(True)
    except urllib.error.HTTPError as problem:
        return Verdict(False, _kind_of(problem))
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return Verdict(False, "no network")
    except (ValueError, OSError):
        return Verdict(False, "unexpected reply")


def claude_key_works(key: str) -> Verdict:
    """Ask Anthropic for one model. Free, and it needs no model name to exist."""
    return _claude(key, "GET", "/v1/models?limit=1")


def claude_answers(key: str, model: str) -> Verdict:
    """A one-token message to ``model``, which is as small as a real call gets."""
    return _claude(key, "POST", "/v1/messages", {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]})


# --- this machine and its neighbors ---------------------------------------------------------


def healthy(address: str, timeout: float = 3.0) -> bool:
    """True if June answers ``/healthz`` at ``address`` (an http or https address, without /v1)."""
    return reaches(address, "/healthz", timeout)


def reaches(address: str, path: str, timeout: float = 5.0) -> bool:
    """True if ``path`` at ``address`` answers 200."""
    return answer(address, path, timeout) == 200


def answer(address: str, path: str, timeout: float = 5.0) -> int | None:
    """The HTTP status ``path`` at ``address`` answers with, or None when nothing answers.

    Sent with June's own user agent: Cloudflare refuses Python's default one (403) before the tunnel sees it."""
    request = urllib.request.Request(address.rstrip("/") + path, headers={"user-agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as problem:
        return problem.code
    except (OSError, ValueError):
        return None


def running_commands() -> str:
    """The command lines of the programs running here, one per line, to find a running cloudflared.

    Read and never shown: a tunnel started with a token has it on its command line."""
    try:
        return subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def lan_address() -> str | None:
    """A name or address the phone can use on the home network, or None."""
    import re
    import socket
    import subprocess

    if sys.platform == "darwin":
        try:
            name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            name = ""
        if re.fullmatch(r"[A-Za-z0-9-]+", name):
            return f"{name}.local"  # keeps working when the router hands out another address
    try:
        # A UDP "connection" sends nothing; it only asks the system which address it would use.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("203.0.113.7", 9))
            found = probe.getsockname()[0]
        return None if found.startswith("127.") or found == "0.0.0.0" else found
    except OSError:
        return None


SOUL_URL = "https://raw.githubusercontent.com/gi-os/june/main/SOUL.md"


def fetch_soul() -> str:
    """June's personality file from the project's repository."""
    request = urllib.request.Request(SOUL_URL, headers={"user-agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=15) as response:
        text = response.read(200_000).decode("utf-8")
    if not text.strip():
        raise ValueError("empty")
    return text


# --- the browser and Bitwarden ------------------------------------------------------------------


def playwright_present() -> bool:
    """Whether this June has a browser at all (it needs the playwright package)."""
    return importlib.util.find_spec("playwright") is not None


def browsers_dir() -> Path:
    """Where Playwright keeps the browsers it downloads."""
    chosen = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if chosen == "0":
        spec = importlib.util.find_spec("playwright")
        folders = list(spec.submodule_search_locations or []) if spec else []
        return Path(folders[0] if folders else ".") / "driver" / "package" / ".local-browsers"
    if chosen:
        return Path(chosen).expanduser()
    if sys.platform == "darwin":
        return Path("~/Library/Caches/ms-playwright").expanduser()
    cache = os.environ.get("XDG_CACHE_HOME")
    return (Path(cache).expanduser() if cache else Path("~/.cache").expanduser()) / "ms-playwright"


# What `playwright install chromium` puts in the browsers folder: the full browser and the headless
# shell. With `--only-shell` (the Docker image) there is only the shell, which is what June's headless browser runs.
CHROMIUM_FOLDERS = ("chromium-*", "chromium_headless_shell-*")


def chromium_installed() -> bool:
    folder = browsers_dir()
    if not folder.is_dir():
        return False
    return any(any(folder.glob(pattern)) for pattern in CHROMIUM_FOLDERS)


# --- everything above, gathered ---------------------------------------------------------------------


@dataclass
class Tools:
    """What setup and the doctor use from outside this program.

    The defaults are the real thing. Tests replace them, so no test reads from a
    keyboard, starts a real background service or waits.
    """

    # Looked up when called, so a test can replace input or getpass.getpass.
    ask: Callable[[str], str] = lambda prompt: input(prompt)
    ask_secret: Callable[[str], str] = lambda prompt: getpass.getpass(prompt)
    say: Callable[[str], None] = lambda text="": print(text, flush=True)
    service: Service | None = None
    run: Run = run_command
    which: Callable[[str], str | None] = shutil.which
    sleep: Callable[[float], None] = time.sleep
    lan_address: Callable[[], str | None] = lan_address
    fetch_soul: Callable[[], str] = fetch_soul
    processes: Callable[[], str] = running_commands
    container: bool = False
    color: bool = False
