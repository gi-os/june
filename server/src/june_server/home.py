"""Where a June install keeps its files, and what its config says.

A developer runs June from a checkout, with ``config/june.local.toml`` in the
repository. Someone who installed June with the one-line installer has no
repository: everything lives in one folder, ``~/.june`` (or ``$JUNE_HOME``).
In a container the config is in ``config/`` next to where the server starts.

``june setup``, ``june doctor``, and the other ``june`` commands all use
``resolve_config`` to find the file, so they agree with each other.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import LOCAL_CONFIG, find_config, read_table

HOME_ENV = "JUNE_HOME"

# What the brain section of the config holds (docs/setup.md). Read from the raw
# file, so these commands work whichever fields the server's own settings know.
CLAUDE_KEY_FILE = "secrets/anthropic_key"
CLAUDE_MODELS = {
    "default_model": "claude-opus-5-5",
    "hard_model": "claude-fable-5-2",
    "fast_model": "claude-haiku-5-5",
}
LOCAL_MODELS_URL = "http://localhost:1234/v1"
DEFAULT_PORT = 8787
PAIRING_CODE_FILE = Path("secrets") / "pairing_code"


def write_private(path: Path, text: str, mode: int = 0o600) -> None:
    """Write ``text`` to ``path`` so that it is never readable by others, not even for a moment."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), mode)
            out.write(text)
        os.replace(scratch, path)
    except BaseException:
        try:
            os.unlink(scratch)
        except OSError:
            pass
        raise


def june_home() -> Path:
    return Path(os.environ.get(HOME_ENV) or "~/.june").expanduser().absolute()  # absolute: the server may change folders


def in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def resolve_config(explicit: Path | None = None, create: bool = False) -> Path | None:
    """The config file to use.

    In order: the path given, ``$JUNE_CONFIG`` or a ``config/june.local.toml`` in
    this folder or above it, then (in a container) ``./config/june.local.toml``,
    then the file in June's own folder. With ``create`` the last choice is
    returned even if there is no file yet, for ``june setup`` to write; without
    it the answer is None when there is nothing to read.
    """
    if explicit is not None:
        return explicit.expanduser()
    found = find_config()
    if found is not None:
        return found
    candidates = []
    if in_container():
        candidates.append(Path.cwd() / LOCAL_CONFIG)
    candidates.append(june_home() / LOCAL_CONFIG)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0] if create else None


def base_folder(config_path: Path) -> Path:
    """The folder a relative path in the config is relative to: the one that holds ``config/``.

    The background service starts the server here, so the wizard and the server agree.
    """
    return config_path.resolve().parent.parent


@dataclass(frozen=True)
class View:
    """The parts of the config the wizard and the doctor look at, with defaults filled in."""

    path: Path
    raw: dict

    @property
    def base(self) -> Path:
        return base_folder(self.path)

    @property
    def host(self) -> str:
        return str(self.raw.get("server", {}).get("host", "127.0.0.1"))

    @property
    def port(self) -> int:
        return int(self.raw.get("server", {}).get("port", DEFAULT_PORT))

    @property
    def public_url(self) -> str:
        return str(self.raw.get("server", {}).get("public_url", ""))

    @property
    def home_wifi(self) -> bool:
        """The server's own key on home Wi-Fi (``home_listener``): on only without a ``public_url``, and never in a
        container (behind published ports the server can't tell who is calling)."""
        return self.raw.get("server", {}).get("home_wifi") is True and not self.public_url and not in_container()

    @property
    def connect_url(self) -> str:
        """The Claude app's address: a tunnel that carries only what the app needs."""
        return str(self.raw.get("server", {}).get("connect_url", ""))

    @property
    def data_dir(self) -> Path:
        value = Path(str(self.raw.get("server", {}).get("data_dir", "data"))).expanduser()
        return value if value.is_absolute() else self.base / value

    @property
    def name(self) -> str:
        return str(self.raw.get("you", {}).get("name", ""))

    @property
    def claude(self) -> dict:
        return {**CLAUDE_MODELS, "api_key_file": "", "api_key_env": "ANTHROPIC_API_KEY", **self.raw.get("claude", {})}

    @property
    def gpu(self) -> dict:
        return dict(self.raw.get("machines", {}).get("gpu", {}))

    @property
    def provider(self) -> str:
        """``claude``, ``local``, or empty when the config does not say and there is nothing to guess from."""
        chosen = str(self.raw.get("brain", {}).get("provider", ""))
        if chosen in ("claude", "local"):
            return chosen
        if self.gpu.get("base_url"):
            return "local"
        return ""

    def under_data(self, name: str) -> Path:
        """A path from the config: a relative one is under the data folder, like the server reads it."""
        value = Path(name.strip()).expanduser()
        return value if value.is_absolute() else self.data_dir / value

    @property
    def key_file(self) -> Path | None:
        """The key file the config names, or None when the key comes from the environment."""
        name = str(self.claude["api_key_file"]).strip()
        return self.under_data(name) if name else None

    @property
    def new_key_file(self) -> Path:
        """Where setup saves a key: the file the config names, else the default one."""
        return self.key_file or self.under_data(CLAUDE_KEY_FILE)

    @property
    def local_address(self) -> str:
        """Where this machine reaches its own server."""
        host = "127.0.0.1" if self.host in ("", "0.0.0.0", "::") else self.host
        return f"http://[{host}]:{self.port}" if ":" in host else f"http://{host}:{self.port}"

    @property
    def pairing_code_file(self) -> Path:
        """The server keeps the current pairing code here (mode 600) for ``june pair`` and ``june setup``."""
        return self.data_dir / PAIRING_CODE_FILE


def load_view(path: Path) -> View:
    """The config file at ``path`` (empty if it is not there). Raises ``ValueError`` if it is damaged."""
    if not path.exists():
        return View(path, {})
    return View(path, read_table(path))
