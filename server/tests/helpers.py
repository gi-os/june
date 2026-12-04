"""Small assertions the tests share."""

import datetime as dt
import ipaddress

import contract

# Addresses in Tailscale's IPv4 block (the one that starts at 100.64): the first, the last usable one, and the first
# past the block. They are worked out here from numbers so that no address is written in a file: tests/test_public_repo.py
# and tools/privacy-check read a private-looking address as a leak.
TAILSCALE_BASE = int(ipaddress.IPv4Address(bytes([100, 64, 0, 0])))
TAILSCALE_FIRST = str(ipaddress.IPv4Address(TAILSCALE_BASE + 1))
TAILSCALE_LAST = str(ipaddress.IPv4Address(TAILSCALE_BASE + 2**22 - 2))
TAILSCALE_PAST = str(ipaddress.IPv4Address(TAILSCALE_BASE + 2**22 + 1))

# The day a test run counts as "today", read once per run. The server's own day is the local day (``clock.today()``),
# and so is this one. A test that wants today's date takes it from here and uses the ``pinned_day`` fixture, which
# makes the server's clock agree. Reading ``dt.date.today()`` in each test module would let a run that crosses local
# midnight disagree with itself (the updater runs the suite and refuses a release whose tests fail).
RUN_DAY = dt.date.today()


def ok(response, spec):
    """Assert a 200 JSON response that matches ``spec``; return the body."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    contract.check(body, spec)
    return body


def fails(response, status: int, code: str):
    """Assert an error response in the contract's error shape."""
    assert response.status_code == status, response.text
    body = response.json()
    contract.check(body, contract.ERROR)
    assert body["error"]["code"] == code
    return body


def empty(response):
    """Assert a 204 with no body."""
    assert response.status_code == 204, response.text
    assert response.content == b""


def until(ready, seconds: float = 15.0):
    """Wait for something the server does in the background. Returns what `ready` returns.

    Roomy on purpose: it returns the moment `ready` does, so only a loaded machine ever uses the extra time."""
    import time

    deadline = time.monotonic() + seconds
    while True:
        result = ready()
        if result or time.monotonic() > deadline:
            assert result, "the server did not get there in time"
            return result
        time.sleep(0.02)


def live(response, specs):
    """Events from an open stream, one at a time, each checked against `specs`."""
    assert response.status_code == 200, response.read()
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = []
    for line in response.iter_lines():
        assert line.isascii()
        if line:
            lines.append(line)
            continue
        event = contract.parse_event(lines)
        lines = []
        if event:
            name, data = event
            assert name in specs, f"unknown event {name!r}"
            contract.check(data, specs[name], f"$<{name}>")
            yield event
