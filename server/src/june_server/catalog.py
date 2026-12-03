"""The models June knows (``docs/models.json``), how much memory this machine has, and which models fit.

One data file feeds both the docs (``docs/models.md``) and the commands (``june models``, the one-machine step in
``june setup``), so they cannot disagree. A test checks that the table in the docs and the file say the same.

Memory is counted in decimal gigabytes, like the sizes on a model's page. A model "fits" when the model, a cache for
the context June needs and a little working space fit in memory with some left over for the system, June and her
browser. The numbers are estimates: ``june models test`` measures what a machine really does.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DATA_NAME = "models.json"
# In an installed copy the file is packaged inside june_server; in a checkout it is next to the docs.
PACKAGED = Path(__file__).with_name("models_data.json")
CHECKOUT = Path(__file__).resolve().parents[2] / "docs" / DATA_NAME

FITS, TIGHT, TOO_BIG, UNKNOWN = "fits", "tight", "too big", "unknown"
MOST_TOKENS = 131_072  # a bigger cache is not worth the memory for chat
ONE_CHAT_TOKENS = 32_768  # what one chat needs (docs/models.md)
STEP = 4096


@dataclass(frozen=True)
class Entry:
    id: str
    card: str  # the model's own page on Hugging Face: owner/name
    license: str
    size_gb: float | None  # what the download takes, with a projector file for a model that reads pictures
    kv_kb_per_token: float | None  # cache per token, counting every layer as full attention (an upper bound)
    least_memory_gb: float | None  # size + cache for the context June needs + working space, rounded up
    tools: bool | None  # None: the card does not say
    images: bool
    start_rank: int  # the highest rank that fits is where a new machine starts
    llamacpp: str | None  # the repo (and file kind) for llama-server -hf
    lemonade: str | None  # what lemonade pull takes


@dataclass(frozen=True)
class Catalog:
    entries: tuple[Entry, ...]
    open_licenses: tuple[str, ...]
    context_tokens: int
    overhead_gb: float
    headroom_gb: float
    checked: str

    def find(self, name: str) -> Entry | None:
        """The entry a name means: its id, its card, its download repo, or the name after the owner."""
        wanted = _plain(name)
        for entry in self.entries:
            names = {entry.id, entry.card, *(repo for repo in (entry.llamacpp, entry.lemonade) if repo)}
            names |= {name.rsplit("/", 1)[-1] for name in names}
            if wanted in {_plain(n) for n in names}:
                return entry
        return None

    def is_open(self, license_name: str) -> bool:
        return license_name.strip().casefold() in {name.casefold() for name in self.open_licenses}


def _plain(name: str) -> str:
    return name.strip().casefold().split(":", 1)[0]


class CatalogError(Exception):
    pass


def load(path: Path | None = None) -> Catalog:
    """Read the model file. Raises ``CatalogError`` if it is missing or damaged."""
    candidates = [path] if path else [PACKAGED, CHECKOUT]
    found = next((p for p in candidates if p.is_file()), None)
    if found is None:
        raise CatalogError("June's list of models (models.json) is missing. Install June again.")
    try:
        raw = json.loads(found.read_text(encoding="utf-8"))
        entries = tuple(
            Entry(
                id=row["id"],
                card=row["card"],
                license=row["license"],
                size_gb=row["size_gb"],
                kv_kb_per_token=row["kv_kb_per_token"],
                least_memory_gb=row["least_memory_gb"],
                tools=row["tools"],
                images=bool(row["images"]),
                start_rank=int(row["start_rank"]),
                llamacpp=row["llamacpp"],
                lemonade=row["lemonade"],
            )
            for row in raw["models"]
        )
        return Catalog(
            entries,
            tuple(raw["open_licenses"]),
            int(raw["context_tokens"]),
            float(raw["overhead_gb"]),
            float(raw["headroom_gb"]),
            str(raw["checked"]),
        )
    except (ValueError, KeyError, TypeError) as problem:
        raise CatalogError(f"{found} is not a model list June can read ({type(problem).__name__}: {problem}).") from None


# --- this machine's memory ---------------------------------------------------------------------


def memory_gb(platform: str | None = None, meminfo: Path = Path("/proc/meminfo")) -> float | None:
    """The memory this computer has, in GB, or None when it cannot be read.

    On a machine where the graphics unit shares memory with the processor (a Mac, a Ryzen AI Max), this is the
    shared pool. If the BIOS sets part of it aside for graphics, the system reports less.
    """
    platform = platform or sys.platform
    try:
        if platform == "darwin":
            done = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5, check=True)
            return round(int(done.stdout.strip()) / 1e9, 1)
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) * 1024 / 1e9, 1)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return None


def fit(entry: Entry, total_gb: float | None, catalog: Catalog) -> str:
    """``fits`` with room to spare, ``tight`` (it loads, little is left), ``too big``, or ``unknown``."""
    if total_gb is None or entry.least_memory_gb is None:
        return UNKNOWN
    if entry.least_memory_gb + catalog.headroom_gb <= total_gb:
        return FITS
    return TIGHT if entry.least_memory_gb <= total_gb else TOO_BIG


def context_for(entry: Entry, total_gb: float, catalog: Catalog) -> tuple[int, int] | None:
    """``(context tokens for the whole server, chats at once)`` that this memory allows, or None when not even one
    chat's worth fits. Two chats need twice a chat's context, because the context is shared between the slots."""
    if entry.size_gb is None or entry.kv_kb_per_token is None:
        return None
    spare = total_gb - catalog.headroom_gb - entry.size_gb - catalog.overhead_gb
    tokens = int(spare * 1e9 / (entry.kv_kb_per_token * 1024)) // STEP * STEP if spare > 0 else 0
    tokens = min(tokens, MOST_TOKENS)
    if tokens >= 2 * ONE_CHAT_TOKENS:
        return tokens, 2
    if tokens >= ONE_CHAT_TOKENS:
        return tokens, 1
    return None


def where_to_start(total_gb: float | None, catalog: Catalog) -> Entry | None:
    """The model a machine with this much memory should start with: the highest start rank that fits."""
    if total_gb is None:
        return None
    fitting = [e for e in catalog.entries if e.llamacpp and e.start_rank > 0 and fit(e, total_gb, catalog) == FITS]
    return max(fitting, key=lambda e: e.start_rank, default=None)


def llama_command(entry: Entry, *, context: int, slots: int, host: str = "127.0.0.1", port: int = 9931) -> str:
    """The exact ``llama-server`` line for a model (docs/models.md says what each flag does)."""
    if entry.llamacpp is None:
        raise ValueError(f"no download is known for {entry.id}")
    return (
        f"llama-server -hf {entry.llamacpp} --alias {entry.id} --jinja -c {context} -np {slots} "
        f"--cache-reuse 256 --host {host} --port {port}"
    )


def size_text(gb: float | None) -> str:
    return "unknown" if gb is None else f"{gb:g} GB"


# Names in docs/models.md's table are links: "[gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b)".
CARD_LINK = re.compile(r"\[[^\]]*\]\(https://huggingface\.co/([^)\s]+)\)")
