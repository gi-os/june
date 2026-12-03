"""The trained add-on, encrypted at rest.

The add-on (a LoRA adapter file) is learned from the owner's own words, so the file is as private as those
words. It is kept only as ``<data>/train/addon.enc``: AES-256-GCM, with the key in
``<data>/secrets/train_addon.key``, the folder where June keeps its other secrets (the folder is mode 700,
the file 600, and a key file that other people can read is refused, as for the Claude key).

The plain file exists only while the model server starts: ``open_addon`` writes it into a private folder,
the server reads it, and ``close_addon`` removes it. ``drop`` removes the encrypted file and the key too.

What this does not do: the key sits on the same disk as the file, so this protects a copied or backed-up
add-on, not a machine whose files someone can read. Deleting a file on an SSD is not a secure wipe.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SERVER = Path(__file__).resolve().parents[2]
if str(SERVER / "src") not in sys.path:  # run from a checkout without the package installed
    sys.path.append(str(SERVER / "src"))
from june_server.config import PrivateFileError, private_text  # noqa: E402

MAGIC = b"JUNEADDON1\n"
KEY_NAME = "train_addon.key"
LIVE_NAME = "live"  # the plain copy, only while the server starts
STATES = ("sealed", "on", "off", "dropped")
NAMES = ("style", "memory")  # one add-on per mode, each with its own file, state and switch
DEFAULT = "style"


class VaultError(Exception):
    """The add-on can't be sealed, opened or found, and why."""


def train_dir(data: Path) -> Path:
    return Path(data) / "train"


def key_path(data: Path) -> Path:
    return Path(data) / "secrets" / KEY_NAME


def check_name(name: str) -> str:
    if name not in NAMES:
        raise VaultError(f"The add-on is one of: {', '.join(NAMES)}.")
    return name


def addon_path(data: Path, name: str = DEFAULT) -> Path:
    return train_dir(data) / f"addon-{check_name(name)}.enc"


def state_path(data: Path, name: str = DEFAULT) -> Path:
    return train_dir(data) / f"state-{check_name(name)}.json"


def live_dir(data: Path, name: str | None = None) -> Path:
    """Where the plain copy lives while the server starts: ``live/<name>/<name>.gguf``. With no name, the folder of all."""
    base = train_dir(data) / LIVE_NAME
    return base if name is None else base / check_name(name)


def live_file(data: Path, name: str = DEFAULT, set_hash: str = "") -> Path:
    """``<name>.gguf``, or ``<name>-<first 12 of the set's hash>.gguf``: the server lists the file's path, so a check
    can see which set the loaded add-on was trained on."""
    return live_dir(data, name) / (f"{name}-{set_hash[:12]}.gguf" if set_hash else f"{name}.gguf")


def sealed_names(data: Path) -> list[str]:
    """The add-ons with a sealed file here, in a fixed order."""
    return [name for name in NAMES if addon_path(data, name).exists()]


def _private_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(path, 0o700)


def _write_private(path: Path, content: bytes, *, replace: bool = False) -> None:
    """A file only the owner can read, written whole or not at all."""
    _private_folder(path.parent)
    if not replace:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        return
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as scratch:  # created with mode 600
        scratch.write(content)
    os.replace(scratch.name, path)


# --- the key --------------------------------------------------------------------------------------


def make_key(data: Path) -> None:
    path = key_path(data)
    _private_folder(path.parent)
    try:
        _write_private(path, base64.b64encode(secrets.token_bytes(32)))
    except FileExistsError:
        raise VaultError(f"{path.name} already exists. Keep it: an add-on sealed with it can't be opened without it.") from None


def read_key(data: Path) -> bytes:
    path = key_path(data)
    try:
        text = private_text(path, "add-on key file").strip()
        key = base64.b64decode(text, validate=True)
    except PrivateFileError as problem:
        raise VaultError(str(problem)) from None
    except ValueError:
        raise VaultError(f"The add-on key file {path.name} is not a key.") from None
    if len(key) != 32:
        raise VaultError(f"The add-on key file {path.name} is not a key.")
    return key


# --- state ------------------------------------------------------------------------------------------


def read_state(data: Path, name: str = DEFAULT) -> dict:
    try:
        state = json.loads(state_path(data, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "none"}
    return state if isinstance(state, dict) and state.get("state") in STATES else {"state": "none"}


def write_state(data: Path, state: str, name: str = DEFAULT, **more) -> dict:
    if state not in STATES:
        raise ValueError(state)
    saved = {**{k: v for k, v in read_state(data, name).items() if k not in ("reason", "state", "changed")}, **more}
    saved.update(state=state, changed=dt.datetime.now().astimezone().replace(microsecond=0).isoformat())
    if state != "dropped":
        saved.pop("reason", None)
    elif "reason" in more:
        saved["reason"] = more["reason"]
    _write_private(state_path(data, name), (json.dumps(saved, indent=2) + "\n").encode(), replace=True)
    return saved


# --- sealing and opening ---------------------------------------------------------------------------


def seal(data: Path, plain: Path, *, base_model: str, set_hash: str = "", name: str = DEFAULT, keep_plain: bool = False) -> Path:
    """Encrypt the adapter file ``plain`` into ``<data>/train/addon.enc`` and remove ``plain``.

    Makes the key when there is none. Never replaces an add-on that is there: drop it first."""
    plain = Path(plain)
    if not plain.is_file():
        raise VaultError(f"There is no add-on file at {plain.name}.")
    target = addon_path(data, name)
    if target.exists():
        raise VaultError(f"A {name} add-on is already sealed. Drop it first (off), then seal the new one.")
    if not key_path(data).exists():
        make_key(data)
    key = read_key(data)
    header = json.dumps({"v": 1, "name": name, "base_model": base_model, "set_hash": set_hash}, sort_keys=True).encode()
    nonce = secrets.token_bytes(12)
    body = AESGCM(key).encrypt(nonce, plain.read_bytes(), MAGIC + header)
    blob = MAGIC + len(header).to_bytes(4, "big") + header + nonce + body
    _write_private(target, blob)
    # The sealed file must open again before the plain one goes.
    opened, _ = _decrypt(blob, key)
    if opened != plain.read_bytes():
        target.unlink()
        raise VaultError("The sealed add-on did not open again, so nothing was removed.")
    if not keep_plain:
        plain.unlink()
    write_state(data, "sealed", name, base_model=base_model, set_hash=set_hash)
    return target


def _decrypt(blob: bytes, key: bytes) -> tuple[bytes, dict]:
    try:
        if not blob.startswith(MAGIC):
            raise ValueError("not an add-on file")
        start = len(MAGIC)
        size = int.from_bytes(blob[start : start + 4], "big")
        header = blob[start + 4 : start + 4 + size]
        nonce = blob[start + 4 + size : start + 16 + size]
        body = blob[start + 16 + size :]
        info = json.loads(header)
        return AESGCM(key).decrypt(nonce, body, MAGIC + header), info
    except (InvalidTag, ValueError, OverflowError):
        raise VaultError("The add-on could not be opened: the key is wrong or the file was changed.") from None


def open_addon(data: Path, name: str = DEFAULT) -> Path:
    """Write the plain add-on into ``<data>/train/live/<name>/`` and return its path. Remove it with ``close_addon``."""
    target = addon_path(data, name)
    if read_state(data, name).get("state") == "dropped" or not target.exists():
        raise VaultError(f"There is no {name} add-on to open: none was sealed, or it was dropped.")
    plain, info = _decrypt(target.read_bytes(), read_key(data))
    if info.get("name") != name:
        raise VaultError("The sealed file is for a different add-on.")
    path = live_file(data, name, str(info.get("set_hash") or ""))
    _private_folder(path.parent)
    _write_private(path, plain, replace=True)
    return path


def close_addon(data: Path, name: str | None = None) -> int:
    """Remove the plain copy (of one add-on, or of all). Returns how many files went."""
    gone = 0
    for each in [name] if name else list(NAMES):
        folder = live_dir(data, each)
        if folder.is_dir():
            for path in folder.iterdir():
                if path.is_file():
                    path.unlink()
                    gone += 1
            try:
                folder.rmdir()
            except OSError:
                pass
    try:
        live_dir(data).rmdir()  # the folder of all, once empty
    except OSError:
        pass
    return gone


def drop(data: Path, reason: str, name: str = DEFAULT) -> dict:
    """Remove the plain copy and the sealed add-on and say why. The key goes too when no other add-on still needs it."""
    close_addon(data, name)
    try:
        addon_path(data, name).unlink()
    except FileNotFoundError:
        pass
    if not sealed_names(data):
        try:
            key_path(data).unlink()
        except FileNotFoundError:
            pass
    return write_state(data, "dropped", name, reason=reason[:500])


def status(data: Path, name: str = DEFAULT) -> dict:
    state = read_state(data, name)
    folder = live_dir(data, name)
    return {
        "name": name,
        **state,
        "sealed_file": addon_path(data, name).exists(),
        "key_file": key_path(data).exists(),
        "plain_copy": folder.is_dir() and any(folder.iterdir()),
    }
