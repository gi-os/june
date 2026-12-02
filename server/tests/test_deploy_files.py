"""What the Docker files promise: nothing reaches June but this machine unless the owner widens it."""

import re
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
COMPOSE = (SERVER / "deploy" / "compose.example.yaml").read_text()
DOCKERFILE = (SERVER / "Dockerfile").read_text()


def active_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def test_the_compose_example_publishes_the_port_on_this_machine_only():
    ports = [line for line in active_lines(COMPOSE) if re.match(r'- "[\d.:A-Za-z-]*\d+:\d+"$', line) and ":8787" in line]
    assert ports == ['- "127.0.0.1:8787:8787"']
    assert "TAILSCALE-ADDRESS:8787:8787" in COMPOSE  # the comment says how to widen it


def test_the_compose_example_drops_capabilities_and_blocks_new_privileges():
    lines = active_lines(COMPOSE)
    assert "cap_drop:" in lines and "- ALL" in lines
    assert "- no-new-privileges:true" in lines


def test_the_base_image_is_pinned_by_digest():
    (base,) = [line for line in DOCKERFILE.splitlines() if line.startswith("FROM ")]
    assert re.fullmatch(r"FROM python:3\.12-slim@sha256:[0-9a-f]{64}", base), base
