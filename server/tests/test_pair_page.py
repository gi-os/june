"""The pairing link and the page it opens (contract 0.3.2)."""

import re
from urllib.parse import parse_qs, urlsplit

from conftest import PAIR_CODE
from june_server.cli import main
from june_server.devices import Devices
from june_server.pair_page import base_address, pairing_link

TAILNET = "https://june.example.com"


def test_link_with_a_public_url():
    assert pairing_link("123456", TAILNET) == f"{TAILNET}/pair#code=123456"
    assert pairing_link("123456", TAILNET + "/june/") == f"{TAILNET}/june/pair#code=123456"
    # The address the phone uses is the base, not the API.
    assert pairing_link("123456", TAILNET + "/v1") == f"{TAILNET}/pair#code=123456"
    assert base_address(TAILNET + "/june/v1/") == TAILNET + "/june"


def test_app_link_on_a_network_address():
    link = pairing_link("042117", host="100.64.0.1", port=8787)
    parts = urlsplit(link)
    assert (parts.scheme, parts.netloc) == ("june", "pair")
    query = parse_qs(parts.query)
    assert query == {"server": ["http://100.64.0.1:8787"], "code": ["042117"]}
    assert "%3A%2F%2F" in link  # the server address is percent-encoded
    assert parse_qs(urlsplit(pairing_link("1", host="fd7a::1", port=8787)).query)["server"] == ["http://[fd7a::1]:8787"]


def test_no_link_without_an_address_a_phone_can_use():
    for host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::", ""):
        assert pairing_link("123456", host=host) is None, host


def test_the_page_never_holds_the_code(anon):
    page = anon.get("/pair")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert PAIR_CODE not in page.text
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["x-content-type-options"] == "nosniff"


def test_the_page_loads_nothing_from_outside(anon):
    page = anon.get("/pair")
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "unsafe-inline" not in policy.split("script-src")[1].split(";")[0]
    assert not re.search(r"""(src|href)=["']https?:""", page.text)
    assert "june://pair?server=" in page.text and "location.hash" in page.text


def test_the_page_needs_no_token_and_is_not_in_the_api(anon):
    assert anon.get("/pair").status_code == 200
    assert "/pair" not in anon.get("/openapi.json").json()["paths"]


def test_the_docs_can_be_turned_off(settings):
    import dataclasses

    from fastapi.testclient import TestClient

    from june_server.app import create_app
    from june_server.config import ServerSettings

    closed = dataclasses.replace(settings, server=ServerSettings(data_dir=settings.server.data_dir, docs=False))
    with TestClient(create_app(closed)) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path
        assert client.get("/healthz").status_code == 200


def test_a_new_code_is_announced(tmp_path):
    devices = Devices(tmp_path)
    heard = []
    devices.on_new_code = heard.append
    first = devices.code
    devices.pair(first, "Phone")
    assert heard == [devices.code] and devices.code != first
    for _ in range(5):
        try:
            devices.pair("wrong", "Phone")
        except Exception:
            pass
    assert len(heard) == 2 and heard[-1] == devices.code


def test_a_fixed_code_is_not_announced_again(tmp_path):
    devices = Devices(tmp_path, fixed_code=PAIR_CODE)
    heard = []
    devices.on_new_code = heard.append
    devices.pair(PAIR_CODE, "Phone")
    assert heard == []


def test_start_prints_the_link(tmp_path, monkeypatch, capsys):
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\npublic_url = "{TAILNET}"\n')
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    main(["--config", str(config), "--pair-code", PAIR_CODE])
    out = capsys.readouterr().out
    assert f"Pairing link: {TAILNET}/pair#code={PAIR_CODE}" in out


def test_start_without_an_address_says_how(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    monkeypatch.chdir(tmp_path)
    main(["--pair-code", PAIR_CODE])
    assert "Set [server] public_url" in capsys.readouterr().out
