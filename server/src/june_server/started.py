"""What the server writes first when it starts: its version and the commit its code is on.

The updater (``deploy/update.sh``) goes back to the previous version by itself only if the new one never
got as far as writing this. A server writes it before it opens or changes anything in the data folder, so a
stamp for the new commit means the new version may already have changed its data (a move into a new file,
say), and going back on its own could run old code over data it doesn't understand. ``june-server start-stamp``
prints the commit; ``deploy/update.sh`` reads it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path

from . import __version__

STAMP = "server-started.json"


def code_commit() -> str:
    """The commit this code is on, or empty when it isn't a git copy (or git can't be run)."""
    try:
        done = subprocess.run(
            ["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def write(data_dir: Path) -> None:
    """Write the stamp, atomically. Raises ``OSError`` if it can't be written."""
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = {"version": __version__, "commit": code_commit(), "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    temporary = data_dir / f"{STAMP}.tmp"
    temporary.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
    os.replace(temporary, data_dir / STAMP)


def read(data_dir: Path) -> dict:
    """The stamp, or an empty dict if there is none or it can't be read."""
    try:
        found = json.loads((data_dir / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}
