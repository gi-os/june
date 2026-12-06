"""The home Wi-Fi listener: https with the server's own key, plain http on 127.0.0.1 only (issue 475)."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import http.client
import json
import socket
import ssl
import threading
import time

import httpx2
import pytest
from fastapi import FastAPI, Request

from helpers import until
from june_server import home_tls
from june_server.cli import Server, log_config
from june_server.home_listener import CIPHERS, HOME, HomeOnly, Listeners
from june_server.routes.proposals import came_privately
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

LOCAL = ".local"
NEARBY = str(ipaddress.IPv6Address(0xFD00 << 112 | 7))  # a unique-local address, as on a home network
FAR = str(ipaddress.IPv6Address(0x2A00 << 112 | 7))  # a global one


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def echo_app() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/echo")
    def echo(request: Request) -> dict:
        return {"private": came_privately(request), "client": request.client.host, "scheme": request.url.scheme, "home": bool(request.scope.get(HOME))}

    return app


@pytest.fixture
def running(tmp_path):
    """The two listeners on a free port: the home one on ::1, standing in for a Wi-Fi address."""
    port, done = free_port(), threading.Event()
    listeners = Listeners(echo_app(), tmp_path, port, log_config(), Server, done.set, addresses=lambda: ["::1"], announce=lambda *_: None)
    thread = threading.Thread(target=lambda: asyncio.run(listeners.serve()), daemon=True)
    thread.start()
    until(lambda: listeners.pinned is not None and listeners.pinned.started and listeners.loopback.started)
    yield listeners, port, home_tls.ensure(tmp_path, ["::1"])
    listeners.stop()
    thread.join(10)
    assert not thread.is_alive() and done.is_set()


def pinned_get(port: int, path: str, headers: dict | None = None, version=None) -> tuple[int, dict, str]:
    """A request as the app makes it: the peer's key must hash to the pin; names and chain are not checked."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname, tls.verify_mode = False, ssl.CERT_NONE
    if version is not None:
        tls.minimum_version = tls.maximum_version = version
    connection = http.client.HTTPSConnection("::1", port, context=tls, timeout=10)
    connection.request("GET", path, headers=headers or {})
    der = connection.sock.getpeercert(binary_form=True)
    answer = connection.getresponse()
    return answer.status, {"peer": der}, answer.read().decode()


def test_the_network_gets_https_with_the_pinned_key_and_this_machine_plain_http(running):
    _, port, home = running
    status, seen, body = pinned_get(port, "/v1/echo")
    from cryptography import x509

    peer = x509.load_der_x509_certificate(seen["peer"])
    assert status == 200 and hashlib.sha256(home_tls.spki_of(peer)).hexdigest() == home.pin
    assert json.loads(body) == {"private": True, "client": "::1", "scheme": "https", "home": True}
    local = httpx2.get(f"http://127.0.0.1:{port}/v1/echo", timeout=10).json()
    assert local["home"] is False and local["scheme"] == "http" and local["private"] is True  # this machine, as before


def test_no_plain_http_on_the_network(running):
    _, port, _ = running
    with pytest.raises((httpx2.HTTPError, ConnectionError)):
        httpx2.get(f"http://[::1]:{port}/v1/echo", timeout=5)


@pytest.mark.filterwarnings("ignore:ssl.TLSVersion:DeprecationWarning")
def test_tls_older_than_1_2_is_refused_and_1_2_offers_forward_secret_suites_only(running):
    _, port, _ = running
    for old in (ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1):
        try:
            with pytest.raises((ssl.SSLError, OSError)):
                pinned_get(port, "/v1/echo", version=old)
        except ValueError:
            pass  # this OpenSSL can't even ask for it
    assert pinned_get(port, "/v1/echo", version=ssl.TLSVersion.TLSv1_2)[0] == 200
    assert all(part.startswith("ECDHE") for part in CIPHERS.split(":"))


def test_forwarding_headers_change_nothing_on_the_home_listener(running):
    _, port, _ = running
    forged = {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "http", "Forwarded": "for=127.0.0.1;proto=http"}
    status, _, body = pinned_get(port, "/v1/echo", forged)
    assert status == 200 and json.loads(body)["client"] == "::1" and json.loads(body)["scheme"] == "https"


def test_a_browser_and_web_pairing_are_refused_on_the_home_listener(real_settings):
    client = start(real_settings)
    try:
        from fastapi.testclient import TestClient

        home = TestClient(HomeOnly(client.app), base_url="https://june-test" + LOCAL, client=(NEARBY, 50000))
        for page in ("/web/", "/web/app.js", "/pair"):
            answer = home.get(page)
            assert answer.status_code == 403 and "Use the June app at home" in answer.text
        answer = home.post("/v1/web/session/options", json={})
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "forbidden"
        answer = home.post("/v1/pair", json={"code": "123456", "device_name": "Laptop", "client": "web"})
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "forbidden"
        assert home.get("/v1/status").status_code == 401  # the app's API is served (and asks for a token)
    finally:
        client.__exit__(None, None, None)


def test_the_listener_moves_when_the_addresses_change(tmp_path):
    port, seen = free_port(), [["::1"]]
    listeners = Listeners(echo_app(), tmp_path, port, log_config(), Server, lambda: None, addresses=lambda: seen[0], announce=lambda *_: None)
    import june_server.home_listener as module

    module_look, module.LOOK_EVERY = module.LOOK_EVERY, 0.2
    thread = threading.Thread(target=lambda: asyncio.run(listeners.serve()), daemon=True)
    try:
        thread.start()
        until(lambda: listeners.pinned is not None and listeners.pinned.started)
        first = listeners.pinned
        seen[0] = []  # off the Wi-Fi: no address to listen on
        until(lambda: listeners.pinned is not first)
        time.sleep(0.5)
        with pytest.raises((ssl.SSLError, OSError)):
            pinned_get(port, "/v1/echo")
        assert httpx2.get(f"http://127.0.0.1:{port}/v1/echo", timeout=10).status_code == 200
    finally:
        module.LOOK_EVERY = module_look
        listeners.stop()
        thread.join(10)


def test_only_private_addresses_are_bound():
    from june_server.home_listener import wifi_addresses

    doc_v4 = str(ipaddress.ip_address("203.0.113.7"))
    tailscale = str(ipaddress.ip_address(100 << 24 | 64 << 16 | 1))  # in Tailscale's range, built from parts
    link_local = str(ipaddress.IPv6Address(0xFE80 << 112 | 7))
    found = wifi_addresses(lambda: [FAR, NEARBY, doc_v4, tailscale, link_local, "::1", "not an address"])
    assert found == [NEARBY, doc_v4]  # a global IPv6 address is never bound


def test_a_connection_from_a_public_address_is_refused(real_settings):
    from fastapi.testclient import TestClient

    client = start(real_settings)
    try:
        for far in (FAR, "testclient"):
            home = TestClient(HomeOnly(client.app), base_url="https://june-test" + LOCAL, client=(far, 50000))
            answer = home.get("/v1/status")
            assert answer.status_code == 403 and answer.json()["error"]["code"] == "forbidden"
        near = TestClient(HomeOnly(client.app), base_url="https://june-test" + LOCAL, client=(NEARBY, 50000))
        assert near.get("/v1/status").status_code == 401  # served: it asks for a token
    finally:
        client.__exit__(None, None, None)


# Every route outside /v1, and what the home listener does with it. A new route fails this test until it is added here.
OUTSIDE_V1 = {
    "/healthz": "serve", "/connect/mail": "serve",
    "/mcp": "outside", "/oauth/authorize": "outside", "/oauth/token": "outside", "/oauth/register": "outside",
    "/oauth/revoke": "outside", "/oauth/approve/{pending_id}": "outside", "/oauth/approve/{pending_id}/status": "outside",
    "/.well-known/oauth-authorization-server": "outside", "/.well-known/oauth-protected-resource": "outside",
    "/.well-known/oauth-protected-resource/mcp": "outside",
    "/pair": "browser", "/web": "browser", "/web/": "browser", "/web/{name}": "browser", "/connectors/callback": "browser",
    "/docs": "browser", "/docs/oauth2-redirect": "browser", "/redoc": "browser", "/openapi.json": "browser",
}


def served_paths(routes, prefix=""):
    for route in routes:
        if hasattr(route, "original_router"):
            yield from served_paths(route.original_router.routes, prefix + route.original_router.prefix)
        elif hasattr(route, "path"):
            yield prefix + route.path


def test_every_route_outside_v1_is_decided_for_the_home_listener(real_settings):
    from june_server.home_listener import decide

    client = start(real_settings)
    try:
        paths = set(served_paths(client.app.routes))
    finally:
        client.__exit__(None, None, None)
    outside = {path for path in paths if not (path == "/v1" or path.startswith("/v1/"))}
    assert outside == set(OUTSIDE_V1)
    assert {path: decide(path) for path in outside} == OUTSIDE_V1
    assert {decide(path) for path in paths - outside} <= {"serve", "browser_api"}
    assert all(decide(path) == "browser_api" for path in paths if path.startswith("/v1/web"))


def test_no_home_listener_in_a_container(monkeypatch, real_settings):
    import dataclasses

    from june_server import cli, home

    settings = dataclasses.replace(real_settings, server=dataclasses.replace(real_settings.server, home_wifi=True, public_url=""))
    monkeypatch.setattr(cli, "in_container", lambda: False)
    assert cli.serves_home_wifi(settings)
    monkeypatch.setattr(cli, "in_container", lambda: True)
    assert not cli.serves_home_wifi(settings)  # behind published ports the server can't tell who calls
    path = real_settings.source
    path.write_text("[server]\nhome_wifi = true\n")
    monkeypatch.setattr(home, "in_container", lambda: True)
    assert home.load_view(path).home_wifi is False


def test_a_pairing_over_the_home_listener_says_home_wifi():
    from types import SimpleNamespace

    from june_server.routes.pairing import _reached

    request = SimpleNamespace(scope={"june_home": True}, url=SimpleNamespace(scheme="https"), client=SimpleNamespace(host=NEARBY), headers={})
    assert _reached(request) == "home Wi-Fi"  # from the listener's mark, never a header
