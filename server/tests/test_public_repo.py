"""This repository is public. Nothing in server/ or config/ may look like a
real address, mailbox, hostname or secret. Real values belong in
config/june.local.toml, which is never committed.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SKIP_FOLDERS = {".venv", "__pycache__", ".pytest_cache", "data", ".git"}
SKIP_FILES = {"uv.lock", "june.local.toml", Path(__file__).name}
TEXT = {".py", ".md", ".toml", ".txt", ".json", ".yml", ".yaml", ".cfg", ".ini", ""}

# This machine, "every address", the start of the range Tailscale gives out
# (used as an example of one), and an address reserved for documentation.
ALLOWED_ADDRESSES = {"127.0.0.1", "0.0.0.0", "100.64.0.0", "100.64.0.1", "203.0.113.7"}

PATTERNS = {
    "IP address": re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
    "email address": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}(?![\w-])"),
    "Tailscale name": re.compile(r"[\w-]+\.ts\.net"),
    "local hostname": re.compile(r"\b[\w-]+\.(?:local|lan|home|internal)\b(?![.\w])"),
    "home folder": re.compile(r"/(?:home|Users)/[\w.-]+"),
    "API key": re.compile(r"\b(?:sk-ant-|sk-proj-|ghp_|gho_|github_pat_|tskey-)[\w-]{8,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def tracked_files():
    for root in (REPO / "server", REPO / "config"):
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name in SKIP_FILES or path.suffix not in TEXT:
                continue
            if SKIP_FOLDERS & set(path.relative_to(REPO).parts):
                continue
            yield path


FILES = list(tracked_files())


def test_there_is_something_to_check():
    assert len(FILES) > 20


@pytest.mark.parametrize("path", FILES, ids=lambda path: str(path.relative_to(REPO)))
def test_no_personal_data_or_secrets(path):
    text = path.read_text(errors="replace")
    for what, pattern in PATTERNS.items():
        for found in pattern.findall(text):
            if what == "IP address" and found in ALLOWED_ADDRESSES:
                continue
            if what == "email address" and found.rsplit("@", 1)[1].lower() == "users.noreply.github.com":
                continue
            raise AssertionError(f"{path.relative_to(REPO)} has what looks like a real {what}: {found!r}")
