"""Small assertions the tests share."""

import contract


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
