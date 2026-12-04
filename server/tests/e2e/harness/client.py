"""A phone, for end-to-end tests: pairs, holds a token and (when it signs) two keys, and speaks the contract's routes.

``Device`` is one paired device. ``get``, ``post``, ``patch``, ``put`` and ``delete`` take a path under ``/v1`` and
return the response untouched, so a test can look at a refusal as closely as at an answer. ``chat`` reads a reply
stream to its end. ``approve`` signs the way contract 0.10 says an app must (the signing itself is ``phone.Phone``,
the unit tests' own, which writes the canonical bytes with ``json.dumps`` and not with the server's code).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx2 as httpx

import contract
from phone import Phone  # noqa: F401  (re-exported: ``harness.client.Phone``)

TIMEOUT = 60.0


class Api:
    """Plain HTTP to a server: ``/v1`` plus a path. ``server`` is a ``JuneServer`` (its address is read for each
    request, so a restart on another port is followed) or a base address."""

    def __init__(self, server, token: str | None = None) -> None:
        self.server = server
        self.token = token

    @property
    def base(self) -> str:
        return self.server if isinstance(self.server, str) else self.server.base

    def headers(self, extra: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        return {**headers, **(extra or {})}

    def request(self, method: str, path: str, *, root: bool = False, headers: dict | None = None, **kwargs) -> httpx.Response:
        url = f"{self.base}{path if root else '/v1' + path}"
        kwargs.setdefault("timeout", TIMEOUT)
        return httpx.request(method, url, headers=self.headers(headers), **kwargs)

    def get(self, path: str, **kwargs) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, body: dict | None = None, **kwargs) -> httpx.Response:
        return self.request("POST", path, json={} if body is None else body, **kwargs)

    def patch(self, path: str, body: dict, **kwargs) -> httpx.Response:
        return self.request("PATCH", path, json=body, **kwargs)

    def put(self, path: str, body: dict, **kwargs) -> httpx.Response:
        return self.request("PUT", path, json=body, **kwargs)

    def delete(self, path: str, **kwargs) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

    # -- streams (Server-Sent Events) ----------------------------------------------------------------

    def events(self, method: str, path: str, body: dict | None = None, *, seconds: float = 120.0) -> Iterator[tuple[str, dict]]:
        """The events of an open stream, one at a time, until it ends or ``seconds`` have gone."""
        deadline = time.monotonic() + seconds
        timeout = httpx.Timeout(TIMEOUT, read=seconds)
        with httpx.stream(method, f"{self.base}/v1{path}", json=body, headers=self.headers(), timeout=timeout) as response:
            assert response.status_code == 200, f"{method} {path}: {response.status_code} {response.read()[:300]!r}"
            assert response.headers["content-type"].startswith("text/event-stream")
            lines: list[str] = []
            for line in response.iter_lines():
                if line:
                    lines.append(line)
                    continue
                event = contract.parse_event(lines)
                lines = []
                if event:
                    yield event
                if time.monotonic() > deadline:
                    return


class Watch:
    """A stream held open in the background (``Device.watch``): its events as they arrive, for a test to wait on."""

    def __init__(self, api: Api, method: str, path: str, body: dict | None, seconds: float) -> None:
        self.events: list[tuple[str, dict]] = []
        self.error: BaseException | None = None
        self.ended = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(api, method, path, body, seconds), daemon=True)
        self._thread.start()

    def _run(self, api: Api, method: str, path: str, body: dict | None, seconds: float) -> None:
        try:
            for event in api.events(method, path, body, seconds=seconds):
                self.events.append(event)
        except BaseException as problem:  # noqa: BLE001 (a test reads it)
            self.error = problem
        finally:
            self.ended.set()

    def wait_for(self, matches, seconds: float = 60.0, what: str = "the event"):
        """The first event ``matches(name, data)`` accepts, once it has arrived."""

        def found():
            if self.error is not None:
                raise self.error
            return next((event for event in list(self.events) if matches(*event)), None)

        return until(found, seconds, what)

    def names(self) -> list[str]:
        return [name for name, _ in list(self.events)]

    def __enter__(self) -> Watch:
        return self

    def __exit__(self, *_) -> None:
        pass  # a daemon thread: it ends with its time, or with the test run


@dataclass
class Reply:
    """What a chat stream said, in order."""

    events: list[tuple[str, dict]] = field(default_factory=list)

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.events]

    def of(self, name: str) -> list[dict]:
        return [data for event, data in self.events if event == name]

    @property
    def text(self) -> str:
        return "".join(data["text"] for data in self.of("delta"))

    @property
    def done(self) -> dict | None:
        found = self.of("done")
        return found[-1] if found else None

    @property
    def error(self) -> dict | None:
        found = self.of("error")
        return found[-1] if found else None

    @property
    def proposals(self) -> list[dict]:
        return self.of("proposal")

    @property
    def tools(self) -> list[str]:
        return [data["summary"] for data in self.of("tool")]


class Device(Api):
    """A paired phone (or a program with a token). ``phone`` holds its keys when it signs."""

    def __init__(self, server, paired: dict, phone: Phone | None = None, name: str = "iPhone") -> None:
        super().__init__(server, paired["token"])
        self.paired, self.phone, self.name = paired, phone, name
        self.id = paired["device_id"]

    # -- streams and chat ---------------------------------------------------------------------------

    def watch(self, path: str, *, method: str = "GET", body: dict | None = None, seconds: float = 120.0) -> Watch:
        """Hold a stream open in the background, like the app's Today screen does with ``/today/stream``."""
        return Watch(self, method, path, body, seconds)

    def chat(self, text: str, *, agent: str = "local", thread: str | None = None, seconds: float = 120.0, **more) -> Reply:
        body = {"text": text, "agent": agent, **more}
        if thread:
            body["thread"] = thread
        return Reply(list(self.events("POST", "/chat/messages", body, seconds=seconds)))

    def messages(self, **query) -> list[dict]:
        response = self.get("/chat/messages", params=query)
        assert response.status_code == 200, response.text
        return response.json()

    # -- proposals ----------------------------------------------------------------------------------

    def proposal(self, proposal_id: str) -> dict:
        response = self.get(f"/proposals/{proposal_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def waiting(self) -> list[dict]:
        response = self.get("/proposals", params={"status": "waiting"})
        assert response.status_code == 200, response.text
        return response.json()

    def approval(self, proposal_id: str, *, key: str = "auth", signed: bool = True, sign: dict | None = None, **grant) -> dict:
        """The body of an approval: the revision the server shows, and (for a phone that signs) a signature over the intent
        it shows, made with ``key`` (``auth`` or ``tap``). ``signed=False`` leaves the signature out, ``sign`` signs
        something else than the intent the server shows."""
        seen = self.proposal(proposal_id)
        body = {"decision": "approve", "revision": seen["revision"], "grant": grant.get("grant", "once")}
        body.update({name: value for name, value in grant.items() if name != "grant"})
        if signed and self.phone is not None:
            body["signature"] = self.phone.sign(sign or seen["intent"], key=key, **grant)
            body["signed_with"] = key
        return body

    def approve(self, proposal_id: str, **how):
        """Approve a proposal (see ``approval`` for ``key``, ``signed`` and ``sign``)."""
        return self.post(f"/proposals/{proposal_id}", self.approval(proposal_id, **how))

    def deny(self, proposal_id: str):
        seen = self.proposal(proposal_id)
        return self.post(f"/proposals/{proposal_id}", {"decision": "deny", "revision": seen["revision"]})

    def finished(self, proposal_id: str, seconds: float = 60.0) -> dict:
        """The proposal once what it asked for has run (or failed): ``approved`` is the moment in between."""
        deadline = time.monotonic() + seconds
        while True:
            seen = self.proposal(proposal_id)
            if seen["status"] not in ("waiting", "approved") or time.monotonic() > deadline:
                return seen
            time.sleep(0.1)


def until(check, seconds: float = 60.0, what: str = "the server to get there"):
    """Wait for something the server does in the background. Returns what ``check`` returns once it is truthy."""
    deadline = time.monotonic() + seconds
    while True:
        found = check()
        if found:
            return found
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {seconds:.0f} s waiting for {what}")
        time.sleep(0.1)
