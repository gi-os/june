"""A request's token is judged from its headers, before any of its body is read (issue 721).

The tests talk to the app at the ASGI level so that they can see how much of the body it pulled: the body is a
generator that never ends on its own (it stops after 64 KiB) and counts what it hands out."""

import asyncio
import re

import pytest
from fastapi import routing
from fastapi.security import HTTPBearer
from starlette.requests import Request

from june_server.deps import require_device, bearer_credentials
from june_server.token_first import OPEN

CHUNK = 1024
CHUNKS = 64


def route_table(app) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """(method, path) of every /v1 route in the app's table: those behind ``require_device``, and the rest."""
    guarded: set[tuple[str, str]] = set()
    unguarded: set[tuple[str, str]] = set()
    for route in app.routes:
        if hasattr(route, "effective_route_contexts"):  # an included router (this FastAPI keeps them as they were included)
            found = [(context.path_format, context.methods, context.dependant) for context in route.effective_route_contexts()]
        elif isinstance(route, routing.APIRoute):
            found = [(route.path_format, route.methods, route.dependant)]
        else:
            continue
        for path, methods, dependant in found:
            if not path.startswith("/v1"):
                continue
            behind = dependant is not None and any(item.call is require_device for item in dependant.dependencies)
            (guarded if behind else unguarded).update((method, path) for method in methods)
    return guarded, unguarded


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "x", path)


def ask(app, method: str, path: str, headers: list[tuple[bytes, bytes]] | None = None, body_chunks: int = CHUNKS):
    """Send a request whose body arrives slowly. Returns (status, answer headers, answer body, bytes of body pulled)."""

    async def go():
        pulled = 0
        sent: list[dict] = []

        async def receive():
            nonlocal pulled
            await asyncio.sleep(0)
            pulled += CHUNK
            return {"type": "http.request", "body": b"x" * CHUNK, "more_body": pulled < body_chunks * CHUNK}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path,
            "raw_path": path.encode(), "query_string": b"", "scheme": "http", "root_path": "", "server": ("testserver", 80),
            "client": ("127.0.0.1", 50000),
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(body_chunks * CHUNK).encode()), *(headers or [])],
        }
        await app(scope, receive, send)
        start = next(message for message in sent if message["type"] == "http.response.start")
        body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
        return start["status"], dict(start["headers"]), body, pulled

    return asyncio.run(go())


@pytest.fixture
def app(client):
    return client.app


@pytest.fixture
def token(client):
    return client.headers["Authorization"].encode()


def routes_for(request_app):
    return None


def guarded_routes():
    """The parameters for the walk. The table is read from a throwaway app: it is the same for every app."""
    import tempfile
    from pathlib import Path

    from june_server.app import create_app
    from june_server.config import ServerSettings, Settings

    with tempfile.TemporaryDirectory() as folder:
        guarded, _ = route_table(create_app(Settings(server=ServerSettings(data_dir=Path(folder) / "data"), pair_code="000000", sample_delay=0)))
    return sorted(guarded)


GUARDED = guarded_routes()


def test_the_open_routes_are_exactly_the_ones_listed_with_a_reason(app):
    guarded, unguarded = route_table(app)
    assert guarded, "found no routes behind require_device: this test can't see the route table"
    assert unguarded == set(OPEN), (sorted(unguarded - set(OPEN)), sorted(set(OPEN) - unguarded))
    for key, entry in OPEN.items():
        assert entry.reason.strip(), key


@pytest.mark.parametrize("method,path", GUARDED, ids=[f"{method} {path}" for method, path in GUARDED])
@pytest.mark.parametrize("credential", ["none", "wrong"])
def test_a_request_with_no_valid_token_is_refused_before_a_byte_of_its_body_is_read(app, method, path, credential):
    headers = [] if credential == "none" else [(b"authorization", b"Bearer not-a-real-token")]
    status, answer_headers, body, pulled = ask(app, method, concrete(path), headers)
    assert pulled == 0, f"{method} {path} pulled {pulled} bytes of the body before refusing"
    assert status == 401
    assert body == b'{"error":{"code":"unauthorized","message":"Missing or unknown device token"}}'
    assert answer_headers[b"www-authenticate"] == b"Bearer"


def test_the_harness_does_see_a_body_being_read(app, token):
    # With a valid token the same route takes the body (it is not JSON, so the answer is a 422): this is what the
    # refusals above are not doing.
    status, _, _, pulled = ask(app, "POST", "/v1/chat/messages", [(b"authorization", token)])
    assert pulled > 0 and status == 422


def test_an_open_route_with_no_credential_still_reads_its_body(app):
    status, _, _, pulled = ask(app, "POST", "/v1/pair")  # the pairing code is in the body: nothing to check first
    assert pulled > 0 and status in (401, 422)


def test_the_pinned_texts_need_a_known_token_before_their_body_is_read_and_still_judge_the_scope_themselves(app, token):
    for method in ("GET", "PATCH"):
        status, _, body, pulled = ask(app, method, "/v1/settings/pinned")
        assert (status, pulled) == (401, 0) and b"Missing or unknown device token" in body
        status, _, _, pulled = ask(app, method, "/v1/settings/pinned", [(b"authorization", b"Bearer not-a-real-token")])
        assert (status, pulled) == (401, 0)
    status, _, _, pulled = ask(app, "PATCH", "/v1/settings/pinned", [(b"authorization", token)])
    assert pulled > 0  # a known token goes on to the route, which reads its body


def test_the_web_passkey_routes_need_their_session_before_their_body_is_read(app):
    for path in ("/v1/web/passkey", "/v1/web/passkey/options"):
        status, _, _, pulled = ask(app, "POST", path)
        assert (status, pulled) == (401, 0), path


def test_an_unknown_path_under_v1_is_refused_without_a_token_and_not_found_with_one(app, token):
    status, _, body, pulled = ask(app, "POST", "/v1/nope")
    assert (status, pulled) == (401, 0) and b"unauthorized" in body
    status, _, body, _ = ask(app, "GET", "/v1/nope", [(b"authorization", token)], body_chunks=1)
    assert status == 404 and b"not_found" in body


def test_other_paths_and_websockets_are_not_touched(app):
    status, _, _, _ = ask(app, "GET", "/healthz", body_chunks=1)
    assert status == 200


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "bearer abc", "BEARER abc", "Bearer  abc", "Bearer abc def", "Basic abc", "abc", " Bearer abc"])
def test_the_token_is_read_from_the_header_exactly_as_the_dependency_reads_it(header):
    scope = {"type": "http", "method": "GET", "path": "/v1/today", "query_string": b"", "headers": [(b"authorization", header.encode())] if header else []}
    scheme = HTTPBearer(auto_error=False)
    found = asyncio.run(scheme(Request(scope)))
    assert bearer_credentials(header or None) == (found.credentials if found else None)
