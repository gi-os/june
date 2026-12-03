"""The catalog: reviewed app packages that come with each release, and the signed index the server reads.

```
catalog/
  README.md          how to add an app, and the review checklist
  index.toml         every entry
  index.toml.sig     the release key's signature over index.toml (ssh-keygen -Y sign -n june-catalog)
  apps/<package id>/ each app, whole, as reviewed
```

```toml
serial = 12                      # goes up with every change to this file

[[app]]
id = "june.spending-watch"
version = "1.0.0"
digest = "sha256:…"
path = "apps/june.spending-watch"
reviewed = "2026-12-10"

[[withdrawn]]
id = "example.something"
versions = ["1.0.0"]             # or ["*"]
why = "Sent more than it said"
```

The server trusts the index only when its signature checks against the allowed-signers file the updater uses
(``JUNE_ALLOWED_SIGNERS``, by default ``~/.june/allowed_signers``), which June's user can't write. It keeps the
highest ``serial`` it has seen and refuses a lower one, so an old signed index can't be played again. A catalog that
fails any check counts as empty, and says why. Each package is checked against its digest when it is installed.

Until ``AGENTS.md`` gives pond the top-level ``catalog/`` folder, the catalog ships in ``server/catalog/``.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .manifest import ManifestError, Package, read

NAMESPACE = "june-catalog"
PACKAGED = Path(__file__).resolve().parents[1] / "catalog"  # in an installed copy (pyproject's force-include)
CHECKOUT = PACKAGED if (PACKAGED / "index.toml").is_file() else Path(__file__).resolve().parents[3] / "catalog"  # or server/catalog
SYSTEM_SIGNERS = Path("/usr/local/etc/june/allowed_signers")  # where server/docs/deploy.md puts it, owned by root
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def allowed_signers() -> Path:
    """The updater's allowed-signers file: ``JUNE_ALLOWED_SIGNERS``, else the root-owned one deploy.md sets up, else
    ``~/.june/allowed_signers``. The release key's line must list ``june-catalog`` in its namespaces."""
    if os.environ.get("JUNE_ALLOWED_SIGNERS"):
        return Path(os.environ["JUNE_ALLOWED_SIGNERS"])
    return SYSTEM_SIGNERS if SYSTEM_SIGNERS.is_file() else Path(os.path.expanduser("~/.june/allowed_signers"))


@dataclass(frozen=True)
class Entry:
    id: str
    version: str
    digest: str
    path: str
    reviewed: str

    def key(self) -> tuple[int, ...]:
        return tuple(int(part) for part in self.version.split("."))


@dataclass
class Index:
    serial: int = 0
    entries: list[Entry] = field(default_factory=list)
    withdrawn: dict[str, tuple[set[str], str]] = field(default_factory=dict)  # id -> (versions, why)
    problem: str = ""  # why the catalog counts as empty, or ""

    def latest(self, package_id: str) -> Entry | None:
        found = [entry for entry in self.entries if entry.id == package_id and not self.pulled(entry.id, entry.version)]
        return max(found, key=Entry.key) if found else None

    def find(self, package_id: str, version: str | None = None) -> Entry | None:
        if version is None:
            return self.latest(package_id)
        return next((e for e in self.entries if e.id == package_id and e.version == version and not self.pulled(e.id, e.version)), None)

    def pulled(self, package_id: str, version: str) -> str:
        """Why this version was withdrawn, or ""."""
        versions, why = self.withdrawn.get(package_id, (set(), ""))
        return (why or "Withdrawn from the catalog") if ("*" in versions or version in versions) else ""


def parse_index(text: str) -> Index:
    """The index's entries. Raises ValueError with what is wrong."""
    raw = tomllib.loads(text)
    unknown = set(raw) - {"serial", "app", "withdrawn"}
    if unknown:
        raise ValueError(f"index.toml has fields this server doesn't know: {', '.join(sorted(unknown))}")
    serial = raw.get("serial")
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 1:
        raise ValueError("index.toml needs a serial, a whole number from 1")
    index = Index(serial)
    seen = set()
    for item in raw.get("app", []):
        if not isinstance(item, dict) or set(item) - {"id", "version", "digest", "path", "reviewed"}:
            raise ValueError("an [[app]] has fields this server doesn't know")
        entry = Entry(**{key: str(item.get(key, "")) for key in ("id", "version", "digest", "path", "reviewed")})
        if not (_VERSION.match(entry.version) and entry.digest.startswith("sha256:") and _DATE.match(entry.reviewed)):
            raise ValueError(f"{entry.id}: an entry has a version, a sha256 digest and the date it was reviewed")
        if entry.path != f"apps/{entry.id}" and not entry.path.startswith(f"apps/{entry.id}/"):
            raise ValueError(f"{entry.id}: its path is apps/{entry.id}")
        if (entry.id, entry.version) in seen:
            raise ValueError(f"{entry.id} {entry.version} is listed twice")
        seen.add((entry.id, entry.version))
        index.entries.append(entry)
    for item in raw.get("withdrawn", []):
        if not isinstance(item, dict) or not isinstance(item.get("versions"), list):
            raise ValueError("a [[withdrawn]] has an id, versions and why")
        index.withdrawn[str(item.get("id", ""))] = ({str(v) for v in item["versions"]}, str(item.get("why", ""))[:200])
    return index


def verify(index_file: Path, signature: Path, signers: Path) -> str:
    """Why the index's signature doesn't check, or "" when it does."""
    program = shutil.which("ssh-keygen")
    if program is None:
        return "ssh-keygen isn't installed, so the catalog's signature can't be checked"
    if not signature.is_file():
        return "The catalog isn't signed"
    if not signers.is_file():
        return f"There is no allowed-signers file at {signers.name}"
    data = index_file.read_bytes()
    try:
        found = subprocess.run(
            [program, "-Y", "find-principals", "-s", str(signature), "-f", str(signers)], capture_output=True, timeout=30, check=False,
        )
        principals = found.stdout.decode("utf-8", "replace").split()
        if found.returncode != 0 or not principals:
            return "The catalog's signature isn't from an allowed signer for june-catalog"
        checked = subprocess.run(
            [program, "-Y", "verify", "-f", str(signers), "-I", principals[0], "-n", NAMESPACE, "-s", str(signature)],
            input=data, capture_output=True, timeout=30, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return "The catalog's signature couldn't be checked"
    if checked.returncode == 0:
        return ""
    if b"not permitted for use in signature namespace" in checked.stderr:
        return 'The release key isn\'t allowed to sign the catalog: its allowed_signers line needs namespaces="git,june-catalog"'
    return "The catalog's signature doesn't match index.toml"


class Catalog:
    """The catalog folder, checked. ``serial_file`` keeps the highest serial seen (in the server's data folder)."""

    def __init__(self, folder: Path | None, serial_file: Path, *, signers: Path | None = None) -> None:
        self.folder = folder
        self.serial_file = serial_file
        self.signers = signers

    def load(self) -> Index:
        """The index if it passes every check, else an empty one whose ``problem`` says why."""
        if self.folder is None or not (self.folder / "index.toml").is_file():
            return Index(problem="There is no catalog here")
        index_file = self.folder / "index.toml"
        if why := verify(index_file, self.folder / "index.toml.sig", self.signers or allowed_signers()):
            return Index(problem=why)
        try:
            index = parse_index(index_file.read_text(encoding="utf-8"))
        except (ValueError, tomllib.TOMLDecodeError, UnicodeDecodeError) as problem:
            return Index(problem=f"index.toml can't be read: {str(problem)[:160]}")
        seen = self._seen()
        if index.serial < seen:
            return Index(problem=f"This catalog (serial {index.serial}) is older than one already seen ({seen})")
        if index.serial > seen:
            with contextlib.suppress(OSError):
                self.serial_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                self.serial_file.write_text(f"{index.serial}\n")
        return index

    def _seen(self) -> int:
        try:
            return int(self.serial_file.read_text().strip() or 0)
        except (OSError, ValueError):
            return 0

    def package(self, entry: Entry) -> Package:
        """The entry's package, checked as a catalog app and against the index's digest. Raises ManifestError."""
        if self.folder is None:
            raise ManifestError(["There is no catalog here"])
        folder = (self.folder / entry.path).resolve()
        if not folder.is_relative_to(self.folder.resolve()):
            raise ManifestError([f"{entry.id}: its path leaves the catalog"])
        package = read(folder, trusted=True, catalog=True)
        if package.manifest.id != entry.id or package.manifest.version != entry.version:
            raise ManifestError([f"{entry.id}: the package says {package.manifest.id} {package.manifest.version}"])
        if package.digest != entry.digest:
            raise ManifestError([f"{entry.id}: its files don't match the digest the index pins"])
        return package
