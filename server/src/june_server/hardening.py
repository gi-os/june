"""Checks that June's folders, files and settings are not open to other people or other programs.

Built for ``june doctor`` (the setup wizard calls ``check_all`` and prints ``render``). It only
reads metadata (who owns a path, who can open it) and settings. It never opens a secret file,
and no finding ever holds a file's contents.

What it looks for, and why:

- the data folder is the owner's alone (mode 700), so another account on the Mac, or a program
  running as another user, cannot read device tokens, wiki pages, the browser profile or the
  audit log;
- the files that hold secrets are 600 even if the folder is later opened up;
- nothing in the data folder can be rewritten by someone else;
- the config file (hostnames, key names) is private and not tracked by git;
- the workspace June runs commands in has no link that leads out of it;
- the data folder is not inside a folder that a sync service copies off the machine;
- the server is not running as root;
- the disk is encrypted (macOS FileVault);
- the browser profile and the secrets folder are kept out of Time Machine: the profile's cookies are
  locked with a key anyone can know, so a backup copy of it signs in to the owner's accounts;
- settings that matter when the server is reachable from the internet;
- with the zones on (``server/docs/zones.md``): that Keys and the Messages reader run as accounts of
  their own, from code this account cannot change, and that no copy of a secret they hold is still here.

``fix=True`` repairs what is safe to repair (modes), and says what it did.
"""

from __future__ import annotations

import os
import platform
import shlex
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["Finding", "check_all", "check_backups", "check_permissions", "check_settings", "check_system", "check_zones", "render"]

Level = Literal["ok", "warn", "fail"]

# Files in the data folder that hold secrets, by pattern. They must be 600.
SECRET_FILES = ("devices.json", "connect/access.json", "connect/access.lock", "audit.jsonl", "sentinel.json", "audit.lock")
SECRET_SUFFIXES = (".key", ".pem", ".p12", ".token", ".secret")
SECRET_FOLDERS = ("browser", "chromium", "profile", "bitwarden", "secrets")  # must be 700
SYNCED = ("Mobile Documents", "iCloud", "OneDrive", "Dropbox", "Google Drive", "CloudStorage", "Box Sync", "Box-Box")
MOST_WALKED = 5000


@dataclass(frozen=True)
class Finding:
    level: Level
    what: str  # one plain sentence
    path: str = ""  # where, with the home folder written as ~
    fix: str = ""  # what to do, or what was done


def _shown(path: Path | str) -> str:
    text = str(path)
    home = str(Path(os.path.expanduser("~")))
    return "~" + text[len(home) :] if text == home or text.startswith(home + os.sep) else text


def _mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.lstat().st_mode)
    except OSError:
        return None


def _others(mode: int) -> bool:
    return bool(mode & 0o077)


def _fix_mode(path: Path, mode: int, fix: bool) -> str:
    """The advice for a wrong mode, or (with ``fix``) the repair and its result."""
    advice = f"chmod {mode:o} {_shown(path)}"
    if not fix:
        return advice
    try:
        os.chmod(path, mode)
        return f"Done: {advice}"
    except OSError as problem:
        return f"Could not change it ({problem.strerror}). Run: {advice}"


def _git_ignores(path: Path) -> bool | None:
    """True if git ignores ``path``, False if it is in a repo and not ignored, None if not in a repo."""
    path = Path(os.path.abspath(path))  # git runs from the file's folder, so a relative path would be read from there
    try:
        folder = path if path.is_dir() else path.parent
        inside = subprocess.run(["git", "-C", str(folder), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=5)
        if inside.returncode != 0:
            return None
        ignored = subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", str(path)], capture_output=True, timeout=5)
        return ignored.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def check_permissions(
    data_dir: Path,
    *,
    config_file: Path | None = None,
    workspace: Path | None = None,
    fix: bool = False,
) -> list[Finding]:
    """The state of June's data folder, secret files, workspace and config file."""
    found: list[Finding] = []
    data_dir = Path(data_dir).expanduser()
    me = os.geteuid() if hasattr(os, "geteuid") else None

    if me == 0:
        found.append(Finding("fail", "The server is running as root.", fix="Run it as your own account, or a dedicated one with no sudo."))

    if not data_dir.exists():
        found.append(Finding("ok", "The data folder does not exist yet, so nothing is exposed.", _shown(data_dir)))
    else:
        found += _check_data_dir(data_dir, me, fix)
        found += _check_secret_files(data_dir, fix)
        found += _check_workspace(workspace or data_dir / "workspace")
    if config_file is not None:
        found += _check_config(Path(config_file).expanduser(), fix)
    return found


def _check_data_dir(data_dir: Path, me: int | None, fix: bool) -> list[Finding]:
    found: list[Finding] = []
    shown = _shown(data_dir)
    info = data_dir.lstat()
    if stat.S_ISLNK(info.st_mode):
        found.append(Finding("warn", "The data folder is a link. Whoever can change the link controls where June keeps everything.", shown, "Point June at the real folder."))
        data_dir = data_dir.resolve()
        info = data_dir.stat()
    if me is not None and info.st_uid != me:
        found.append(Finding("fail", "The data folder belongs to another user.", shown, f"chown -R $(whoami) {shown}"))
    mode = stat.S_IMODE(info.st_mode)
    if _others(mode):
        found.append(Finding("fail", "Other accounts on this Mac can open June's data folder.", shown, _fix_mode(data_dir, 0o700, fix)))
    else:
        found.append(Finding("ok", "Only you can open the data folder.", shown))
    if any(part in str(data_dir.resolve()) for part in SYNCED):
        found.append(Finding("warn", "The data folder is inside a folder a sync service copies elsewhere, so tokens and memory leave this machine.", shown, "Move it out of iCloud, OneDrive, Dropbox and the like."))
    ignored = _git_ignores(data_dir)
    if ignored is False:
        found.append(Finding("fail", "The data folder is in a git repository and git does not ignore it, so a commit could publish it.", shown, "Add it to .gitignore."))
    # Someone who can replace a folder above it can swap the whole thing.
    for parent in data_dir.resolve().parents:
        parent_mode = _mode(parent)
        if parent_mode is not None and parent_mode & 0o022 and not parent_mode & stat.S_ISVTX and parent != Path("/"):
            found.append(Finding("warn", "A folder above the data folder can be changed by other accounts.", _shown(parent), _fix_mode(parent, parent_mode & ~0o022, False)))
            break
    return found


def _check_secret_files(data_dir: Path, fix: bool) -> list[Finding]:
    found: list[Finding] = []
    wrong, looked, writable = 0, 0, []
    for index, (root, folders, files) in enumerate(os.walk(data_dir, followlinks=False)):
        base = Path(root)
        if ".git" in folders:
            folders.remove(".git")  # a repository's own files are not ours to judge
        for name in folders:
            path = base / name
            mode = _mode(path)
            if mode is None:
                continue
            if name in SECRET_FOLDERS and _others(mode):
                wrong += 1
                found.append(Finding("fail", f"The {name} folder is readable by others.", _shown(path), _fix_mode(path, 0o700, fix)))
            elif mode & 0o022:
                writable.append(path)
        for name in files:
            path = base / name
            looked += 1
            relative = path.relative_to(data_dir).as_posix()
            mode = _mode(path)
            if mode is None:
                continue
            secret = relative in SECRET_FILES or name.endswith(SECRET_SUFFIXES) or name == ".env"
            if secret and _others(mode):
                wrong += 1
                found.append(Finding("fail", "A file that holds secrets is readable by others.", _shown(path), _fix_mode(path, 0o600, fix)))
            elif mode & 0o022:
                writable.append(path)
        if looked > MOST_WALKED:
            found.append(Finding("warn", f"The data folder is large; only the first {MOST_WALKED} files were checked.", _shown(data_dir)))
            break
    if writable:
        first = writable[0]
        found.append(Finding("warn", f"{len(writable)} file(s) or folder(s) in the data folder can be changed by other accounts.", _shown(first), "chmod go-w on them."))
    if not wrong:
        found.append(Finding("ok", "Secret files (device tokens, connections, audit log, policy) are private."))
    return found


def _check_workspace(workspace: Path) -> list[Finding]:
    if not workspace.is_dir():
        return []
    found: list[Finding] = []
    mode = _mode(workspace)
    if mode is not None and mode & 0o022:
        found.append(Finding("fail", "Other accounts can change files in June's workspace, and she runs scripts from there.", _shown(workspace), _fix_mode(workspace, mode & ~0o022, False)))
    outward: list[Path] = []
    seen = 0
    for root, folders, files in os.walk(workspace, followlinks=False):
        if ".git" in folders:
            folders.remove(".git")
        for name in [*folders, *files]:
            seen += 1
            path = Path(root) / name
            if path.is_symlink():
                try:
                    target = path.resolve()
                except OSError:
                    continue
                if workspace.resolve() not in (target, *target.parents):
                    outward.append(path)
        if seen > MOST_WALKED:
            break
    if outward:
        found.append(
            Finding(
                "warn",
                f"{len(outward)} link(s) in the workspace lead outside it, so reading or writing through them leaves the workspace.",
                _shown(outward[0]),
                "Remove them, or keep what they point to inside the workspace.",
            )
        )
    elif not found:
        found.append(Finding("ok", "The workspace has no links that lead out of it.", _shown(workspace)))
    return found


def _check_config(config_file: Path, fix: bool) -> list[Finding]:
    shown = _shown(config_file)
    if not config_file.exists():
        return [Finding("ok", "There is no config file, so June runs on the built-in defaults.", shown)]
    found: list[Finding] = []
    mode = _mode(config_file)
    if mode is not None and _others(mode):
        found.append(Finding("fail", "The config file is readable by others. It names your machines and where your keys live.", shown, _fix_mode(config_file, 0o600, fix)))
    else:
        found.append(Finding("ok", "The config file is private.", shown))
    if _git_ignores(config_file) is False:
        found.append(Finding("fail", "The config file is in a git repository and git does not ignore it, so a commit could publish your hostnames.", shown, "Name it june.local.toml (ignored) or add it to .gitignore."))
    return found


def check_system() -> list[Finding]:
    """Disk encryption and the account the server runs as (macOS only; elsewhere returns nothing)."""
    if platform.system() != "Darwin":
        return []
    try:
        said = subprocess.run(["/usr/bin/fdesetup", "status"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return [Finding("warn", "Could not tell whether the disk is encrypted.", fix="Check System Settings, Privacy & Security, FileVault.")]
    if "FileVault is On" in said:
        return [Finding("ok", "The disk is encrypted (FileVault).")]
    return [Finding("fail", "The disk is not encrypted. Anyone who takes this Mac can read June's data.", fix="Turn on FileVault in System Settings, Privacy & Security.")]


BACKED_UP = {
    "browser": "June's browser profile is in your Time Machine backups. Its cookies are locked with a key anyone can know, so a copy of it signs in to your accounts.",
    "secrets": "June's secrets folder is in your Time Machine backups.",
}


def check_backups(data_dir: Path, run=subprocess.run) -> list[Finding]:
    """Whether the browser profile and the secrets folder are kept out of Time Machine (macOS only).

    Chromium under Playwright locks its cookies with a fixed key (the "mock keychain"), not one from
    the Keychain, so the profile itself has to stay off backup disks."""
    if platform.system() != "Darwin":
        return []
    found: list[Finding] = []
    checked = 0
    for name, what in BACKED_UP.items():
        path = Path(data_dir).expanduser() / name
        if not path.exists():
            continue
        try:
            said = run(["/usr/bin/tmutil", "isexcluded", str(path)], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        if "[Excluded]" in said:
            checked += 1
        elif "[Included]" in said:
            found.append(Finding("warn", what, _shown(path), f"tmutil addexclusion {shlex.quote(str(path))}"))
    if checked and not found:
        found.append(Finding("ok", "The browser profile and secrets are kept out of Time Machine."))
    return found


def check_settings(settings) -> list[Finding]:
    """What matters in the settings when the server can be reached from outside the home."""
    found: list[Finding] = []
    server = settings.server
    public = (server.public_url or "").strip()
    connect = (getattr(server, "connect_url", "") or "").strip()
    if public.lower().startswith("http://"):
        found.append(Finding("fail", "public_url is plain http, so tokens and approvals cross the internet in the open.", fix="Use the https address of the tunnel or of tailscale serve."))
    if connect.lower().startswith("http://"):
        found.append(Finding("fail", "connect_url is plain http, so the Claude app's tokens cross the internet in the open.", fix="Use the https address of the tunnel."))
    if (public or connect) and server.docs:
        found.append(Finding("warn", "The API documentation pages are on while the server has a public address.", fix='Set docs = false under [server].'))
    if public and server.host in ("0.0.0.0", "::", ""):
        found.append(Finding("warn", "The server listens on every network interface as well as through its public address.", fix='A tunnel on this machine only needs host = "127.0.0.1".'))
    if not str(settings.actions.daily_spending_cap).strip():
        found.append(Finding("warn", "There is no daily spending cap.", fix='Set daily_spending_cap under [actions], for example "50".'))
    if settings.privacy.work_accounts:
        found.append(Finding("warn", "Work accounts are allowed. Work mail and files would be read by June and, depending on privacy settings, by a cloud model."))
    if not found:
        found.append(Finding("ok", "The settings that matter for a reachable server look careful."))
    return found


def check_zones(settings) -> list[Finding]:
    """The split between Core, Keys and the Messages reader, when it is on: each runs as an account of its
    own, from code this account cannot change, and no copy of what Keys holds is left here. Nothing when
    it is off (``june doctor`` says so on its Zones line). Whether they answer is the doctor's line too."""
    from .config import claude_key_file
    from .zones import keys_state, load, reader_state, same_account

    zones = load(settings)
    found: list[Finding] = []
    restart = {"Keys": "sudo launchctl kickstart -k system/io.github.gi-os.june-keys", "Messages reader": "sudo launchctl kickstart -k system/io.github.gi-os.june-reader"}
    states = ([keys_state(zones)] if zones.keys_on else []) + ([reader_state(zones)] if zones.messages_on else [])
    for state in states:
        if not state.answered:
            continue
        if same_account(state):
            found.append(Finding("fail", f"{state.name} runs as the server's own account, so it fences off nothing.", fix="sh server/deploy/dedicated-user.sh --zones (see server/docs/zones.md)"))
            continue
        # The program it runs, and its folder: if this account could change them, it could take it over.
        open_to_us = [p for p in (state.status or {}).get("program") or [] if isinstance(p, str) and os.access(p, os.W_OK)]
        if open_to_us:
            found.append(Finding("fail", f"The server's account can change the {state.name} program, so it could take it over.", _shown(open_to_us[0]), "Install it where only root can write: sh server/deploy/dedicated-user.sh --zones"))
            continue
        found.append(Finding("ok", f"{state.name} runs under an account of its own."))
        if state.name == "Keys":
            status = state.status or {}
            if status.get("records") != "checked":
                found.append(Finding("warn", "Keys can't read the gate's audit log, so it takes the gate's records at the server's word.", fix="sh server/deploy/dedicated-user.sh --zones sets the read rule on audit.jsonl"))
            if not status.get("caps"):
                found.append(Finding("warn", "Keys has no spending caps of its own, so it gives out no card.", fix="Set daily_cap and per_purchase_cap under [card] in keys.toml, then restart Keys: " + restart["Keys"]))
    if zones.keys_on:
        keys = next((state for state in states if state.name == "Keys" and state.answered), None)
        held = (keys.status or {}) if keys else {}
        left = [(settings.server.data_dir / "secrets" / "bw_session", held.get("vault") == "set", "Unlock Bitwarden as Keys first (see server/docs/zones.md)")]
        if zones.claude_key and (key_file := claude_key_file(settings)) is not None:
            has_key = bool((held.get("keys") or {}).get(zones.claude_key))
            left.append((key_file, has_key, "Move it to Keys' secrets folder (sh server/deploy/dedicated-user.sh --zones --apply does)"))
        for path, keys_has_it, otherwise in left:
            if not path.exists():
                continue
            if keys_has_it:  # only then is this copy safe to delete
                found.append(Finding("fail", "Keys holds this secret, but a copy is still in the server's folder.", _shown(path), f"rm {_shown(path)}"))
            else:
                found.append(Finding("fail", "This secret is still in the server's folder, and Keys doesn't have it yet.", _shown(path), otherwise))
    return found


def check_all(settings, *, fix: bool = False) -> list[Finding]:
    """Everything above, for one ``june doctor`` section."""
    data_dir = settings.server.data_dir
    return [
        *check_permissions(data_dir, config_file=settings.source, fix=fix), *check_system(), *check_backups(data_dir),
        *check_settings(settings), *check_zones(settings),
    ]


def render(findings: list[Finding]) -> str:
    """Plain text for a terminal, worst first, with the way to fix each."""
    marks = {"fail": "FAIL", "warn": "warn", "ok": "ok  "}
    ordered = sorted(findings, key=lambda item: ("fail", "warn", "ok").index(item.level))
    lines = []
    for item in ordered:
        where = f" ({item.path})" if item.path else ""
        lines.append(f"{marks[item.level]}  {item.what}{where}")
        if item.fix and item.level != "ok":
            lines.append(f"      {item.fix}")
    return "\n".join(lines)
