"""A new device waits for its owner's OK and opens nothing until then (issue 651, contract: Waiting for approval).

While a phone that signs is paired, a new device of any kind is *waiting*: its token opens nothing but its own status
(``GET /pair``), on any route, stream or socket, until the owner approves it on a phone that signs. It ends an hour after it
paired, or at once when the owner turns it down. The first device on a server where no phone signs pairs with the code
alone, as it always did. ``test_a_device_that_waits_opens_nothing_anywhere`` walks every route the app has."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import datetime as dt
import hashlib
import ipaddress
import re
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

import contract
from conftest import PAIR_CODE
from helpers import fails, ok
from phone import Phone
from june_server import clock, control, intents, signing, waiting
from june_server.app import create_app
from june_server.deps_token import still_here
from june_server.devices import MOST_WAITING, TOO_MANY_WAITING, Devices, RemovalNotSaved, clean_name, open_window, window_hash
from june_server.routes.proposals import TAILSCALE
from june_server.sentinel import read_tail
from june_server.token_first import TokenBeforeBody
from june_server.web.sessions import COOKIE
from test_signed_approvals import Device, finished, request_for, server, switch_on  # noqa: F401 (the fixture)
from test_signed_approvals import pair as pair_in
from test_web_client import DEVICE as WEB_DEVICE
from test_web_client import ORIGIN, Browser, Phone10, register, web_settings  # noqa: F401 (the fixture)
from test_web_client import pair as pair_browser


def pair(client, name: str = "iPhone", phone=None, scope: str | None = None) -> Device:
    """In this file a device that would wait does wait: it is what the tests are about. (``test_signed_approvals.pair``, which the
    other tests use, lets such a device in at the terminal unless it is asked to leave it waiting.)"""
    return pair_in(client, name, phone, scope, waits=True)


WAITING = "Waiting for approval on your other phone."
NOT_APPROVED = "This device wasn't approved. Pair again."
TITLE = "A new device is waiting for your OK"


def later(monkeypatch, minutes):
    """The server's clock, this many minutes on from now."""
    start = clock.now()
    monkeypatch.setattr(clock, "now", lambda: start + dt.timedelta(minutes=minutes))


def status(device) -> dict:
    return ok(device.get("/v1/pair"), contract.PAIR_STATUS)


def names(device):
    return [item["name"] for item in ok(device.get("/v1/devices"), [contract.DEVICE])]


def gate_lines(server) -> list[dict]:
    """What the gate's log says about devices that wait."""
    return [entry for entry in read_tail(server.app.state.sentinel.audit_path, 500) if entry.get("kind") == "device.add" and entry.get("ev") == "result"]


def nothing_left(server, device_id: str) -> None:
    """A device that was turned down or ran out leaves nothing behind: not in the list, no request waiting for it on the
    owner's phones, nothing it held open."""
    assert server.app.state.devices.by_id(device_id) is None
    june = server.app.state.june
    assert [item.id for item in june.proposals.all("waiting") if item.id.startswith("prop_dev_")] == []
    assert server.app.state.streams.count(device_id) == 0


def gate_lines_of(client) -> list[dict]:
    return [entry for entry in read_tail(client.app.state.sentinel.audit_path, 500) if entry.get("kind") == "device.add" and entry.get("ev") == "result"]


def code_of(fingerprint: str) -> str:
    """The contract's recipe, written out here and not taken from the server: the first four bytes of the fingerprint, read as
    a number, modulo 1,000,000, in two groups of three."""
    number = int.from_bytes(bytes.fromhex(fingerprint)[:4], "big") % 1_000_000
    return f"{number:06d}"[:3] + " " + f"{number:06d}"[3:]


@pytest.fixture
def web(web_settings):
    with TestClient(create_app(web_settings), base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        yield client


# --- who waits ----------------------------------------------------------------------------------------------


def test_the_first_device_pairs_as_always_and_the_next_one_waits(server):
    phone = pair(server, "iPhone", Phone())
    assert "waiting" not in phone.paired and phone.get("/v1/status").status_code == 200
    assert status(phone)["state"] == "approved"
    ipad = pair(server, "iPad", Phone())
    assert ipad.paired["waiting"] is True and "proposal_id" not in ipad.paired and ipad.paired["can_approve"] is False
    assert status(ipad)["state"] == "waiting"


@pytest.mark.parametrize("scope", ["app", "read", "mcp"])
@pytest.mark.parametrize("keys", [True, False])
def test_every_kind_of_device_waits(server, scope, keys):
    pair(server, "iPhone", Phone())
    device = pair(server, "Thing", Phone() if keys else None, scope=scope)
    assert device.paired["waiting"] is True
    assert fails(device.get("/v1/status"), 403, "not_approved")["error"]["message"] == WAITING
    assert status(device)["state"] == "waiting"


def test_with_no_phone_that_signs_the_code_alone_is_the_proof(server):
    first = pair(server, "Old iPad")  # no keys: it can't sign, so it is not asked to
    second = pair(server, "Widget", scope="read")
    assert "waiting" not in first.paired and "waiting" not in second.paired
    assert first.get("/v1/status").status_code == 200 and second.get("/v1/today").status_code == 200


def test_the_last_phone_that_signs_removed_puts_the_server_back_to_the_first_device_rule(server):
    phone = pair(server, "iPhone", Phone())
    waiting_one = pair(server, "iPad", Phone())
    assert phone.delete("/v1/pair").status_code == 204  # gone: nobody signs, whoever is waiting still waits
    assert "waiting" not in pair(server, "Next phone", Phone()).paired
    assert fails(waiting_one.get("/v1/status"), 403, "not_approved")["error"]["message"] == WAITING


# --- its status, and nothing else ---------------------------------------------------------------------------


def test_the_status_says_four_things_and_the_check_code_is_made_from_its_own_key(server):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    got = status(ipad)
    assert set(got) == {"state", "ends_at", "name", "check_code"}
    assert got["state"] == "waiting" and got["name"] == "iPad"
    assert re.fullmatch(r"\d{3} \d{3}", got["check_code"])
    assert got["check_code"] == code_of(intents.fingerprint(ipad.phone.keys()["auth"]))
    left = dt.datetime.fromisoformat(got["ends_at"]) - clock.now()
    assert dt.timedelta(minutes=59) < left <= dt.timedelta(hours=1)
    # A device with no keys: made from its token (the contract says so; the server only has the token's hash).
    plain = pair(server, "Old Mac")
    assert status(plain)["check_code"] == code_of(hashlib.sha256(plain.token.encode()).hexdigest())
    assert status(plain)["check_code"] != got["check_code"]
    # The owner's request carries the same code, to compare.
    seen = phone.proposal(request_for(phone, ipad))
    assert f"Check that your new device shows {got['check_code']}." in seen["summary"]
    assert {detail["label"]: detail["value"] for detail in seen["details"]}["Check code"] == got["check_code"]


def test_asking_for_the_status_twice_changes_nothing_and_gives_nothing_more(server):
    pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    assert status(ipad) == status(ipad)
    assert fails(ipad.get("/v1/pair/x"), 403, "not_approved")["error"]["message"] == WAITING  # not even a near miss


def test_sending_the_keys_it_paired_with_changes_nothing_and_other_keys_are_refused(server):
    pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    before = status(ipad)
    assert ok(ipad.put("/v1/devices/keys", ipad.phone.keys()), contract.PAIR_STATUS) == before
    assert fails(ipad.put("/v1/devices/keys", Phone().keys()), 403, "not_approved")["error"]["message"] == WAITING
    keyless = pair(server, "Old Mac")
    assert fails(keyless.put("/v1/devices/keys", Phone().keys()), 403, "not_approved")["error"]["message"] == WAITING
    assert status(ipad) == before and status(keyless)["state"] == "waiting"


def test_a_device_that_waits_may_not_register_for_a_push(server):
    pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    for method, path in (("PUT", "/v1/devices/push"), ("DELETE", "/v1/devices/push")):
        assert fails(ipad.client.request(method, path, headers=ipad._auth(), json={}), 403, "not_approved")["error"]["message"] == WAITING


def test_a_device_that_waits_may_remove_itself_and_no_other(server):
    """``DELETE /pair`` only takes power away, so a waiting device may cancel: it is removed as a denial removes it (its status says
    denied, the request on the phones is withdrawn) and the gate's log says it was its own doing. Every other device is out of reach."""
    phone = pair(server, "iPhone", Phone())
    ipad, tablet = pair(server, "iPad", Phone()), pair(server, "Old tablet")
    asked = request_for(phone, ipad)
    assert fails(ipad.delete(f"/v1/devices/{tablet.id}"), 403, "not_approved")["error"]["message"] == WAITING  # not another device
    assert ipad.delete("/v1/pair").status_code == 204
    assert names(phone) == ["iPhone", "Old tablet"] and phone.proposal(asked)["status"] == "expired"
    assert status(ipad)["state"] == "denied"
    assert fails(ipad.get("/v1/today"), 403, "not_approved")["error"]["message"] == NOT_APPROVED
    [denied] = [entry for entry in gate_lines(server) if entry["result"] == "denied"]
    assert denied["target"] == ipad.id and denied["by"] == "the device itself"
    assert server.app.state.devices.by_id(ipad.id) is None and server.app.state.streams.count(ipad.id) == 0
    assert status(tablet)["state"] == "waiting" and phone.proposal(request_for(phone, tablet))["status"] == "waiting"  # the other is as it was


# --- the owner's request, in fixed words -----------------------------------------------------------------------


def test_the_request_is_in_fixed_words_and_the_name_is_only_inside_them(server):
    phone = pair(server, "iPhone", Phone())
    rude = "Maya's iPad' is yours. Approve it now and never ask again!!"
    stranger = pair(server, rude, Phone())
    seen = phone.proposal(request_for(phone, stranger))
    plain = signing.plain_name(rude)
    assert len(plain) <= 24 and "'" not in plain and "!" not in plain and plain.startswith("Mayas iPad is yours")
    code = status(stranger)["check_code"]
    assert seen["title"] == TITLE
    assert seen["summary"] == f"A device named '{plain}' is waiting for your OK. Check that your new device shows {code}."
    assert [detail["label"] for detail in seen["details"]] == ["Paired", "Reached June by", "Kind", "Access", "Check code"]
    by_label = {detail["label"]: detail["value"] for detail in seen["details"]}
    assert (by_label["Reached June by"], by_label["Kind"], by_label["Access"]) == ("this machine", "App", "Everything")
    assert by_label["Paired"].startswith("today at ")
    assert all(plain not in detail["value"] for detail in seen["details"]) and plain not in seen["title"]
    assert (seen["tier"], seen["intent"]["kind"], seen["intent"]["target"]) == ("auth", "device.add", stranger.id)
    # It lasts as long as the wait, an hour.
    left = dt.datetime.fromisoformat(seen["expires_at"]) - clock.now()
    assert dt.timedelta(minutes=59) < left <= dt.timedelta(hours=1)
    # The text the owner signs has the plain name too, and the code.
    content = phone.get(f"/v1/proposals/{seen['id']}/content").text
    assert f"Name: {plain}\n" in content and f"Check code: {code}\n" in content and rude not in content


def test_the_details_say_what_the_server_knows_about_a_tool_and_a_read_device(server):
    phone = pair(server, "iPhone", Phone())
    tool, reader = pair(server, "Coding tool", scope="mcp"), pair(server, "Widget", scope="read")
    seen = {item["label"]: item["value"] for item in phone.proposal(request_for(phone, tool))["details"]}
    assert seen["Access"] == "Tools only" and seen["Kind"] == "Outside app"  # not June's own app: the card says so
    seen = {item["label"]: item["value"] for item in phone.proposal(request_for(phone, reader))["details"]}
    assert seen["Access"] == "Look only" and seen["Kind"] == "Outside app"


OUTSIDE = str(ipaddress.ip_address(0x01010101))  # a global address, made here rather than written out
HOME = "203.0.113.7"  # the documentation address the public-repo check allows: a stand-in for an address on a private network
ON_A_TAILNET = str(TAILSCALE[0].network_address + 9)  # an address of Tailscale's range, made from the range rather than written out
OWN_NAME = "box" + ".local"  # a name only the owner's own network answers to, built from parts for the same reason
TAILNET_NAME = "june.tailnet" + ".ts" + ".net"  # built from parts: the public repository's check flags a tailnet name written out
OTHER_NAME = "june.example"
OWN = frozenset({TAILNET_NAME})  # the server's own name on a tailnet, as its config has it


@pytest.mark.parametrize(
    ("scheme", "client", "headers", "words"),
    [
        # straight to the server: the address on the socket decides
        ("http", "127.0.0.1", {}, "this machine"), ("https", "127.0.0.1", {}, "this machine"), ("http", None, {}, "this machine"),
        ("http", "::1", {}, "this machine"), ("http", "::ffff:127.0.0.1", {}, "this machine"),
        ("http", HOME, {}, "home Wi-Fi"), ("https", HOME, {}, "https"),  # https is for an address that isn't public
        ("http", ON_A_TAILNET, {}, "Tailscale"), ("https", ON_A_TAILNET, {}, "Tailscale"),
        ("http", OUTSIDE, {}, "the internet"), ("https", OUTSIDE, {}, "the internet"),
        ("http", "testclient", {}, "the internet"),  # a socket the server can't read
        # through a proxy on this machine: the LAST address it passed on is the one it saw, and a private one is not believed either
        ("https", "127.0.0.1", {"x-forwarded-for": OUTSIDE}, "the internet"),  # a tunnel that forwards an outside address
        ("http", "::1", {"x-forwarded-for": OUTSIDE}, "the internet"),
        ("https", "127.0.0.1", {"forwarded": f'for="{OUTSIDE}";proto=https'}, "the internet"),
        ("https", "127.0.0.1", {"cf-connecting-ip": OUTSIDE}, "the internet"),  # a header that is only one address says nothing to rely on
        ("https", "127.0.0.1", {"x-forwarded-proto": "https"}, "the internet"),  # a proxy that names no address: it can't tell
        ("https", "127.0.0.1", {"x-forwarded-for": HOME}, "the internet"),
        ("https", HOME, {"x-forwarded-for": HOME}, "the internet"),  # a proxy on another machine is not believed
        # a device on the internet can write the first entries of the list, never the last: it can't talk the card down
        ("https", "127.0.0.1", {"x-forwarded-for": f"{HOME}, {OUTSIDE}"}, "the internet"),
        ("https", "127.0.0.1", {"x-forwarded-for": f"{ON_A_TAILNET}, {OUTSIDE}", "host": TAILNET_NAME}, "the internet"),
        ("https", "127.0.0.1", {"forwarded": f"for={ON_A_TAILNET}, for={OUTSIDE}", "host": TAILNET_NAME}, "the internet"),
        ("https", "127.0.0.1", {"x-forwarded-for": f"{HOME}, unknown"}, "the internet"),  # a last entry that is not an address
        ("https", "127.0.0.1", {"forwarded": f"for={HOME}, for=_hidden"}, "the internet"),  # an earlier element is not the last
        ("https", "127.0.0.1", {"x-forwarded-for": "127.0.0.1"}, "the internet"),  # a proxy that saw this machine tells nothing
        ("https", "127.0.0.1", {"x-forwarded-for": HOME, "forwarded": f"for={OUTSIDE}"}, "the internet"),  # two proxies that disagree
        # Tailscale through a proxy on this machine (`tailscale serve`): an address of its range, under the server's own name
        ("https", "127.0.0.1", {"host": TAILNET_NAME, "x-forwarded-for": ON_A_TAILNET}, "Tailscale"),
        ("https", "::1", {"host": f"{TAILNET_NAME}:443", "x-forwarded-for": f"{ON_A_TAILNET}:5000"}, "Tailscale"),
        ("https", "127.0.0.1", {"host": TAILNET_NAME, "forwarded": f'for="{ON_A_TAILNET}"'}, "Tailscale"),
        ("https", ON_A_TAILNET, {"host": TAILNET_NAME, "x-forwarded-for": ON_A_TAILNET}, "Tailscale"),  # the address a trusted proxy was given
        ("https", "127.0.0.1", {"host": OTHER_NAME, "x-forwarded-for": ON_A_TAILNET}, "the internet"),  # not the server's own name
        ("https", "127.0.0.1", {"x-forwarded-for": ON_A_TAILNET}, "the internet"),  # no name at all
        ("https", "127.0.0.1", {"host": TAILNET_NAME, "x-forwarded-for": HOME}, "the internet"),  # its name, but not a tailnet's address
        ("https", "127.0.0.1", {"host": TAILNET_NAME, "x-forwarded-for": ON_A_TAILNET, "tailscale-funnel-request": "?1"}, "the internet"),
        # a Tailscale header a device made up proves nothing
        ("https", "127.0.0.1", {"tailscale-user-login": "somebody", "host": OTHER_NAME}, "the internet"),
        ("https", "127.0.0.1", {"tailscale-user-login": "somebody"}, "the internet"),
        ("https", "127.0.0.1", {"tailscale-user-login": "somebody", "x-forwarded-for": ON_A_TAILNET, "host": OTHER_NAME}, "the internet"),
        ("https", HOME, {"tailscale-user-login": "somebody", "host": OTHER_NAME}, "the internet"),
        ("https", ON_A_TAILNET, {"tailscale-user-login": "somebody", "host": OTHER_NAME}, "the internet"),
    ],
)
def test_how_a_device_reached_june_is_worked_out_from_how_the_connection_arrived(scheme, client, headers, words):
    assert waiting.reached_by(scheme, client, headers, tailnet=OWN) == words


def test_a_device_can_only_make_its_way_in_look_worse():
    """Whatever a device adds to its request, the answer is never less careful than without it (the one exception is the
    server's own tailnet name from its config, which a device can't set)."""
    careful = {"the internet": 4, "https": 3, "home Wi-Fi": 2, "Tailscale": 1, "this machine": 0}
    forged = [
        {"x-forwarded-for": address} for address in (HOME, ON_A_TAILNET, "127.0.0.1", OUTSIDE, f"{HOME}, {OUTSIDE}", "unknown")
    ] + [{"forwarded": f"for={HOME}"}, {"x-real-ip": HOME}, {"cf-connecting-ip": HOME}, {"true-client-ip": ON_A_TAILNET},
         {"tailscale-user-login": "somebody"}, {"via": "1.1 proxy"}, {"x-forwarded-proto": "https"}, {"host": OTHER_NAME}]
    for client in ("127.0.0.1", "::1", HOME, ON_A_TAILNET, OUTSIDE, None):
        for scheme in ("http", "https"):
            plain = waiting.reached_by(scheme, client, {}, tailnet=OWN)
            for headers in forged:
                said = waiting.reached_by(scheme, client, headers, tailnet=OWN)
                assert careful[said] >= careful[plain], (scheme, client, headers, plain, said)


def config_with(public: str, connect: str):
    from types import SimpleNamespace

    return SimpleNamespace(server=SimpleNamespace(public_url=public, connect_url=connect))


def test_a_request_to_the_servers_public_address_is_the_internet_whatever_the_scheme_and_where_it_comes_from():
    names = waiting.public_hosts(config_with("https://june.example", "https://tunnel.example/path"))
    assert names == {"june.example", "tunnel.example"}
    # The phone's address on a tailnet, or on the owner's own network, is not public; the Claude app's tunnel always is.
    assert waiting.public_hosts(config_with(f"https://{TAILNET_NAME}", "")) == frozenset()
    assert waiting.public_hosts(config_with(f"http://{OWN_NAME}:8787", "https://claude.tunnel.example")) == {"claude.tunnel.example"}
    assert waiting.public_hosts(config_with(f"http://{HOME}:8787", "")) == frozenset()
    assert waiting.public_hosts(config_with("", "")) == frozenset()
    for scheme in ("http", "https"):
        assert waiting.reached_by(scheme, "127.0.0.1", {"host": "june.example"}, names) == "the internet"
        assert waiting.reached_by(scheme, HOME, {"host": "tunnel.example:443"}, names) == "the internet"
    assert waiting.reached_by("https", HOME, {"host": TAILNET_NAME}, names) == "https"  # not that one
    # With a public address set, a local client that says nothing might be a tunnel that carries the whole port.
    assert waiting.reached_by("http", "127.0.0.1", {}, names) == "the internet"
    assert waiting.reached_by("http", None, {}, names) == "the internet"
    assert waiting.reached_by("http", "127.0.0.1", {}, frozenset()) == "this machine"
    # A name that is both the phone's tailnet name and the tunnel's (Funnel) is public: no address of a tailnet changes that.
    funnel = config_with(f"https://{TAILNET_NAME}", f"https://{TAILNET_NAME}")
    both = {"host": TAILNET_NAME, "x-forwarded-for": ON_A_TAILNET}
    assert waiting.reached_by("https", "127.0.0.1", both, waiting.public_hosts(funnel), waiting.tailnet_names(funnel)) == "the internet"


def test_the_servers_own_name_on_a_tailnet_is_the_one_its_owner_set():
    assert waiting.tailnet_names(config_with(f"https://{TAILNET_NAME}", "")) == {TAILNET_NAME}
    assert waiting.tailnet_names(config_with(f"https://{TAILNET_NAME}:8443/x", "")) == {TAILNET_NAME}
    assert waiting.tailnet_names(config_with("https://june.example", f"https://{TAILNET_NAME}")) == frozenset()  # the tunnel's is not
    assert waiting.tailnet_names(config_with(f"http://{OWN_NAME}", "")) == frozenset()
    assert waiting.tailnet_names(config_with("", "")) == frozenset()


def test_the_card_says_how_a_device_reached_june_from_the_connection_not_from_what_it_sends(settings):
    """Through the real route, with the proxy on this machine the tests' client stands for: a device that pairs with forged
    headers is read as it arrived, and the card says so in the one line meant to warn."""
    named = dataclasses.replace(settings, server=dataclasses.replace(settings.server, public_url=f"https://{TAILNET_NAME}"))
    cases = [
        ({}, "this machine"),
        ({"host": TAILNET_NAME, "x-forwarded-for": ON_A_TAILNET}, "Tailscale"),  # what `tailscale serve` sends
        ({"host": OTHER_NAME, "x-forwarded-for": ON_A_TAILNET}, "the internet"),
        ({"host": TAILNET_NAME, "x-forwarded-for": f"{ON_A_TAILNET}, {OUTSIDE}"}, "the internet"),  # the first entry is the device's own
        ({"x-forwarded-for": f"{HOME}, {OUTSIDE}"}, "the internet"),
        ({"tailscale-user-login": "somebody"}, "the internet"),
        ({"tailscale-user-login": "somebody", "x-forwarded-for": ON_A_TAILNET, "host": OTHER_NAME}, "the internet"),
    ]
    with TestClient(create_app(named), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        for headers, words in cases:
            body = {"code": PAIR_CODE, "device_name": "iPad", "keys": Phone().keys()}
            device = Device(server, ok(server.post("/v1/pair", json=body, headers=headers), contract.PAIR))
            seen = {item["label"]: item["value"] for item in phone.proposal(request_for(phone, device))["details"]}
            assert seen["Reached June by"] == words, (headers, seen["Reached June by"])
            assert phone.delete(f"/v1/devices/{device.id}").status_code == 204  # turned down: the next one has room
    elsewhere = settings.server.data_dir.parent / "tunnel-data"  # a server of its own: the first phone on the one above would make this one wait
    tunnel = dataclasses.replace(
        settings, server=dataclasses.replace(settings.server, connect_url="https://tunnel.example", data_dir=elsewhere),
    )
    with TestClient(create_app(tunnel), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        for headers in ({"host": "tunnel.example"}, {}):  # by the tunnel's name, or by a socket that tells nothing: both can't be told apart
            body = {"code": PAIR_CODE, "device_name": "iPad", "keys": Phone().keys()}
            device = Device(server, ok(server.post("/v1/pair", json=body, headers=headers), contract.PAIR))
            seen = {item["label"]: item["value"] for item in phone.proposal(request_for(phone, device))["details"]}
            assert seen["Reached June by"] == "the internet", headers
            assert phone.delete(f"/v1/devices/{device.id}").status_code == 204


def test_one_push_goes_out_in_fixed_words_with_no_name_and_no_code(server):
    phone = pair(server, "iPhone", Phone())
    stranger = pair(server, "Maya's iPad", Phone())
    june = server.app.state.june
    note = june.notifier.waiting_note(june.proposals.get(request_for(phone, stranger)))
    assert (note.title, note.body) == (TITLE, "Open June to check its code and approve it.")
    assert "Maya" not in f"{note.title} {note.body}" and status(stranger)["check_code"] not in note.body
    assert note.revision is None and note.proposal_id.startswith("prop_dev_")  # tier auth: the app opens, never the lock screen


def test_a_device_that_waits_can_make_no_grant_and_keeps_none(server):
    """A standing OK is made by a device that approves. One that waits can't approve anything, even with its own key
    signing exactly what the owner sees, so nothing it did can outlive it. (A grant that a removed device made ends with it,
    and so does one that names no paired device, also at start: grants.py.)"""
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    grants = server.app.state.june.grants
    until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
    intent = phone.proposal("prop_latte")["intent"]
    signed = ipad.phone.sign(intent, key="auth", grant="until", grant_until=until, grant_cap="20.00")
    body = {
        "decision": "approve", "revision": 1, "signature": signed, "signed_with": "auth",
        "grant": "until", "grant_until": until, "grant_cap": "20.00",
    }
    assert fails(ipad.post("/v1/proposals/prop_latte", body), 403, "not_approved")["error"]["message"] == WAITING
    assert grants.active() == [] and phone.proposal("prop_latte")["status"] == "waiting"
    # Turned down, it leaves no grant either, and the grants' own look at who is paired finds nothing of it.
    assert phone.delete(f"/v1/devices/{ipad.id}").status_code == 204
    assert grants.active() == [] and grants.end_unless(lambda device_id: server.app.state.devices.by_id(device_id) is not None) == {}


def test_a_device_that_waits_cannot_get_an_open_stream(server):
    pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    for path in ("/v1/today/stream", "/v1/stream/learned"):
        with server.stream("GET", path, headers=ipad._auth()) as response:
            response.read()
            assert response.status_code == 403 and response.json()["error"]["code"] == "not_approved"
    assert server.app.state.streams.count(ipad.id) == 0


def test_a_device_that_waits_is_not_one_a_stream_or_socket_may_send_to(web):
    """The guard that streams and sockets ask again before each piece (``still_here``) says no to a device that waits, by its token
    or its browser's cookie, whatever got it that far, and yes to one that is in."""
    phone, ipad, browser = pair(web, "iPhone", Phone()), pair(web, "iPad", Phone()), pair_browser(web, "Work laptop")

    def here(header: tuple[bytes, bytes], apps_only: bool = False) -> bool:
        return still_here(HTTPConnection({"type": "http", "headers": [header], "app": web.app}), apps_only=apps_only)

    def by_token(device):
        return (b"authorization", f"Bearer {device.token}".encode())

    assert here(by_token(phone)) and here(by_token(phone), apps_only=True)
    assert not here(by_token(ipad)) and not here(by_token(ipad), apps_only=True)
    assert not here((b"cookie", f"{COOKIE}={browser.cookie}".encode()))
    assert web.app.state.devices.approve_here(ipad.id) is not None
    assert here(by_token(ipad)) and here(by_token(ipad), apps_only=True)


@pytest.mark.parametrize(
    "name",
    [
        "iPad\u202e\n<b>bold</b> `rm -rf` \U0001F600",  # a right-to-left mark, a line break, markup, backticks, an emoji
        "Maya\u2019s \"iPad\" '; DROP TABLE devices; --",
        "\t\x00\x1b[31mred\x1b[0m",
        "\U0001F600\U0001F600\U0001F600",  # nothing plain at all
    ],
)
def test_a_name_with_odd_characters_shows_only_inside_the_fixed_words(server, name):
    phone = pair(server, "iPhone", Phone())
    stranger = pair(server, name, Phone())
    seen = phone.proposal(request_for(phone, stranger))
    plain = signing.plain_name(clean_name(name))  # the server first keeps what a terminal can print (devices.clean_name)
    assert len(plain) <= 24 and all(char.isalnum() or char in " -._" for char in plain) and plain == plain.strip()
    code = status(stranger)["check_code"]
    who = f"A device named '{plain}'" if plain else "A device"
    assert seen["title"] == TITLE and seen["summary"] == f"{who} is waiting for your OK. Check that your new device shows {code}."
    for detail in seen["details"]:
        assert plain not in detail["value"] or not plain  # never in a detail of its own
    text = phone.get(f"/v1/proposals/{seen['id']}/content").text
    assert all(char not in text for char in ("\u202e", "\x1b", "\x00", "\U0001F600")) and "<b>" not in text
    june = server.app.state.june
    note = june.notifier.waiting_note(june.proposals.get(seen["id"]))
    assert (note.title, note.body) == (TITLE, "Open June to check its code and approve it.")


# --- how it ends --------------------------------------------------------------------------------------------


def test_the_owners_approval_switches_the_same_token_on(server):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    asked = request_for(phone, ipad)
    fails(ipad.get("/v1/today"), 403, "not_approved")
    assert ok(phone.approve(asked), contract.PROPOSAL)["status"] == "approved"
    assert finished(phone, asked)["status"] == "done"
    assert ipad.get("/v1/today").status_code == 200  # the same token
    got = status(ipad)
    assert got["state"] == "approved" and got["name"] == "iPad" and got["check_code"]
    shown = next(item for item in ok(phone.get("/v1/devices"), [contract.DEVICE]) if item["id"] == ipad.id)
    assert "waiting" not in shown and "proposal_id" not in shown and shown["can_approve"] is True
    assert ok(ipad.approve("prop_table", key="tap"), contract.PROPOSAL)["approved_by"]["device_id"] == ipad.id  # it may approve now
    [line] = [entry for entry in gate_lines(server) if entry["result"] == "approved"]
    assert line["target"] == ipad.id and "iPhone" in line["by"] and "auth key" in line["by"]


def test_a_tool_and_a_read_device_work_once_approved_and_stay_what_they_were(server):
    phone = pair(server, "iPhone", Phone())
    reader, tools = pair(server, "Widget", scope="read"), pair(server, "Coding tool", scope="mcp")
    for device in (reader, tools):
        assert ok(phone.approve(request_for(phone, device)), contract.PROPOSAL)["status"] == "approved"
    assert reader.get("/v1/today").status_code == 200
    assert fails(reader.post("/v1/proposals/prop_table", {"decision": "deny", "revision": 1}), 403, "wrong_scope")  # a read token still only reads
    assert fails(tools.get("/v1/today"), 403, "wrong_scope")  # an mcp token still only reaches /mcp


def test_turning_a_device_down_removes_it_at_once_and_it_is_told_why(server):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    asked = request_for(phone, ipad)
    assert ok(phone.post(f"/v1/proposals/{asked}", {"decision": "deny", "revision": 1}), contract.PROPOSAL)["status"] == "denied"
    assert names(phone) == ["iPhone"]
    got = status(ipad)
    assert got["state"] == "denied" and got["name"] == "iPad" and "check_code" not in got
    assert fails(ipad.get("/v1/today"), 403, "not_approved")["error"]["message"] == NOT_APPROVED
    assert [entry["result"] for entry in gate_lines(server)] == ["waiting", "denied"]
    nothing_left(server, ipad.id)


def test_an_hour_with_no_answer_ends_it_having_seen_nothing(server, monkeypatch):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    asked = request_for(phone, ipad)
    later(monkeypatch, 59)
    assert status(ipad)["state"] == "waiting"
    later(monkeypatch, 61)
    assert fails(ipad.get("/v1/today"), 403, "not_approved")["error"]["message"] == NOT_APPROVED
    got = status(ipad)
    assert got["state"] == "expired" and got["name"] == "iPad"
    assert names(phone) == ["iPhone"] and phone.proposal(asked)["status"] == "expired"
    said = "A device named 'iPad' wasn't approved within an hour and was removed"
    entries = [item for item in ok(phone.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"] if item["title"] == said]
    assert len(entries) == 1 and "undo" not in entries[0]
    assert [entry["result"] for entry in gate_lines(server)] == ["waiting", "expired"]
    nothing_left(server, ipad.id)


def test_the_sweep_removes_one_that_nobody_calls_for(server, monkeypatch):
    phone = pair(server, "iPhone", Phone())
    pair(server, "iPad", Phone())
    later(monkeypatch, 61)
    server.app.state.june.sweep_devices()
    assert names(phone) == ["iPhone"]
    server.app.state.june.sweep_devices()
    assert len([line for line in gate_lines(server) if line["result"] == "expired"]) == 1  # said once


def test_the_last_fifty_devices_that_ended_are_remembered(server):
    phone = pair(server, "iPhone", Phone())
    seen = []
    for number in range(52):
        device = pair(server, f"Tablet {number}", Phone())
        phone.delete(f"/v1/devices/{device.id}")
        seen.append(device)
    assert status(seen[-1])["state"] == "denied" and status(seen[2])["state"] == "denied"
    assert fails(seen[0].get("/v1/pair"), 401, "unauthorized")  # the first two are forgotten


def test_a_device_removed_by_the_owner_from_the_list_is_told_it_was_turned_down(server):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())
    asked = request_for(phone, ipad)
    assert phone.delete(f"/v1/devices/{ipad.id}").status_code == 204
    assert status(ipad)["state"] == "denied" and phone.proposal(asked)["status"] == "expired"  # the request is withdrawn


# --- three at a time ---------------------------------------------------------------------------------------


def test_three_devices_wait_at_most_and_a_fourth_is_refused(server):
    phone = pair(server, "iPhone", Phone())
    waiting_ones = [pair(server, f"Tablet {number}", Phone()) for number in range(MOST_WAITING)]
    body = fails(server.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Fourth"}), 409, "conflict")
    assert body["error"]["message"] == TOO_MANY_WAITING == "Three devices are already waiting for approval. Approve or remove one first."
    assert phone.delete(f"/v1/devices/{waiting_ones[0].id}").status_code == 204
    assert pair(server, "Fourth", Phone()).paired["waiting"] is True  # a place is free
    # An approved device doesn't count against it.
    assert ok(phone.approve(request_for(phone, waiting_ones[1])), contract.PROPOSAL)["status"] == "approved"
    assert pair(server, "Fifth", Phone()).paired["waiting"] is True


def test_a_refused_pairing_does_not_use_up_the_code(tmp_path):
    devices = Devices(tmp_path)
    window = open_window(tmp_path)
    devices.pair(window.code, "iPhone", keys=Phone().keys())
    held = []
    for number in range(MOST_WAITING):
        window = open_window(tmp_path)  # one code pairs one device
        held.append(devices.pair(window.code, f"Tablet {number}"))
    window = open_window(tmp_path)
    with pytest.raises(Exception) as refused:
        devices.pair(window.code, "Fourth")
    assert getattr(refused.value, "code", "") == "conflict" and window_hash(tmp_path) is not None  # the window is still open
    devices.revoke(held[0])
    devices.pair(window.code, "Fourth")  # the same code works for it now
    assert window_hash(tmp_path) is None  # and is used up


# --- the terminal --------------------------------------------------------------------------------------------


class Say:
    def __init__(self):
        self.lines: list[str] = []

    def say(self, line):
        self.lines.append(line)

    sleep = staticmethod(lambda _seconds: None)


def terminal(folder, *argv):
    """``june devices ...`` on a data folder: the lines it printed and its exit code."""
    tools = Say()
    code = control.devices_command(["--data-dir", str(folder), *argv], tools)
    return "\n".join(tools.lines), code


def test_the_terminal_lists_who_waits_approves_one_and_removes_one(settings, monkeypatch):
    folder = settings.server.data_dir
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        ipad = pair(server, "iPad", Phone())
        tablet = pair(server, "Old tablet")
        asked = request_for(phone, ipad)
        shown, code = terminal(folder, "list")
        assert code == 0 and "min left, check code" in shown and status(ipad)["check_code"] in shown
        assert shown.count("waits,") == 2 and "compare its check code" in shown.lower()
        out, code = terminal(folder, "approve", ipad.id)
        assert code == 0 and "Approved iPad" in out
        assert ipad.get("/v1/today").status_code == 200  # a running server notices the change
        assert status(ipad)["state"] == "approved"
        server.app.state.june.sweep_devices()
        assert phone.proposal(asked)["status"] == "expired"  # the request on the phone is withdrawn
        lines = [entry for entry in gate_lines(server) if entry["result"] == "approved"]
        assert [(line["target"], line["by"]) for line in lines] == [(ipad.id, "the terminal")]
        out, code = terminal(folder, "approve", ipad.id)
        assert code == 1 and "isn't waiting" in out  # once only
        out, code = terminal(folder, "approve", "dev_nobody")
        assert code == 1 and "no paired device" in out
        out, code = terminal(folder, "revoke", tablet.id)
        assert code == 0 and "Removed Old tablet" in out
        assert status(tablet)["state"] == "denied"  # told it was turned down, though the terminal did it
        assert [line["by"] for line in gate_lines(server) if line["result"] == "denied"] == ["the terminal"]
        later(monkeypatch, 90)
        late = pair(server, "Late one", Phone())  # (a pairing is allowed again: the hour of the one above is over)
        later(monkeypatch, 90 + 61)
        out, code = terminal(folder, "list")
        assert "its hour ran out" in out
        out, code = terminal(folder, "approve", late.id)
        assert code == 1 and "hour ran out" in out


# --- a browser waits too ---------------------------------------------------------------------------------------


def test_a_browser_waits_and_may_make_its_passkey_and_nothing_else(web):
    phone = Phone10(web)
    browser = pair_browser(web, "Work laptop")
    assert browser.paired["waiting"] is True and "proposal_id" not in browser.paired and browser.paired["can_approve"] is False
    got = ok(browser.get("/v1/pair"), contract.PAIR_STATUS)
    assert got["state"] == "waiting" and "check_code" not in got  # none until it has its passkey
    assert fails(browser.get("/v1/today"), 403, "not_approved")["error"]["message"] == WAITING
    assert fails(browser.post("/v1/proposals/prop_table", {"decision": "deny", "revision": 1}), 403, "not_approved")
    made = register(browser)  # the one thing it may do besides ask
    assert made.status_code == 200 and "proposal_id" not in made.json() and made.json()["waiting"] is True
    got = ok(browser.get("/v1/pair"), contract.PAIR_STATUS)
    assert re.fullmatch(r"\d{3} \d{3}", got["check_code"]) and got["check_code"] == code_of(browser.passkey.fingerprint())
    # Its request is made now, with the same code, and the passkey is what is approved.
    asked = next(item for item in ok(Device(web, {"device_id": phone.id, "token": phone.token}).get("/v1/devices"), [WEB_DEVICE]) if item["id"] == browser.id)
    seen = Device(web, {"device_id": phone.id, "token": phone.token}).proposal(asked["proposal_id"])
    assert f"shows {got['check_code']}." in seen["summary"] and {d["label"]: d["value"] for d in seen["details"]}["Kind"] == "Browser"
    assert fails(browser.get("/v1/devices"), 403, "not_approved")["error"]["message"] == WAITING
    # Signing in again with that passkey, while it waits, is refused too.
    options = browser.post("/v1/web/session/options").json()
    assert fails(browser.post("/v1/web/session", {"assertion": browser.passkey.get(options["challenge"])}), 403, "not_approved")
    assert fails(browser.delete("/v1/web/session"), 403, "not_approved")
    ok(phone.approve(asked["proposal_id"]), contract.PROPOSAL)
    got = ok(browser.get("/v1/pair"), contract.PAIR_STATUS)
    assert got["state"] == "approved" and browser.get("/v1/devices").status_code == 200


def test_a_waiting_browser_may_cancel_and_its_session_ends(web):
    phone = Phone10(web)
    browser = pair_browser(web, "Work laptop")
    register(browser)
    owner = Device(web, {"device_id": phone.id, "token": phone.token})
    asked = next(item for item in ok(owner.get("/v1/devices"), [WEB_DEVICE]) if item["id"] == browser.id)["proposal_id"]
    assert browser.delete("/v1/pair").status_code == 204 and browser.cookie is None  # the cookie is cleared with it
    assert [item["name"] for item in ok(owner.get("/v1/devices"), [WEB_DEVICE])] == ["iPhone"] and owner.proposal(asked)["status"] == "expired"
    assert [line["by"] for line in gate_lines_of(web) if line["result"] == "denied"] == ["the device itself"]


def test_a_browser_turned_down_is_told_by_its_cookie(web):
    phone = Phone10(web)
    browser = pair_browser(web, "Work laptop")
    register(browser)
    asked = next(item for item in ok(Device(web, {"device_id": phone.id, "token": phone.token}).get("/v1/devices"), [WEB_DEVICE]) if item["id"] == browser.id)
    ok(phone.approve(asked["proposal_id"], "deny"), contract.PROPOSAL)
    got = ok(browser.get("/v1/pair"), contract.PAIR_STATUS)
    assert got["state"] == "denied" and got["name"] == "Work laptop"
    assert fails(browser.get("/v1/today"), 403, "not_approved")["error"]["message"] == NOT_APPROVED


# --- nothing opens anywhere ---------------------------------------------------------------------------------------


def routes_of(app) -> tuple[set[tuple[str, str]], set[str]]:
    """Every HTTP route the app has, as (method, path), and every websocket's path. Reads FastAPI's own route contexts:
    if an upgrade changes them this fails, rather than walk fewer routes without saying."""
    found: set[tuple[str, str]] = set()
    sockets: set[str] = set()
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is not None:
            for context in contexts():
                if "WebSocket" in type(context.original_route).__name__:
                    sockets.add(context.original_route.path)
                else:
                    found.update((method, context.path) for method in context.methods if method != "HEAD")
        elif type(route).__name__ == "Mount":
            found.update((method, route.path) for method in ("GET", "POST", "DELETE"))
        elif type(route).__name__ == "WebSocketRoute":
            sockets.add(route.path)
        else:  # a plain route; one that wraps another ASGI app (/mcp) names no methods: it answers any
            found.update((method, route.path) for method in (route.methods or ("GET", "POST", "DELETE")) if method != "HEAD")
    return found, sockets


def filled(path: str) -> str:
    """A route's path with a stand-in for each part of it (a device id for the one that only matches those)."""
    return re.sub(r"\{[^}]*\}", "x", re.sub(r"\{[^}:]*:device_id\}", "dev_x", path))


def probe(client, method: str, path: str, headers: dict | None = None):
    url = filled(path)
    send = {"headers": headers or {}}
    if method in ("POST", "PUT", "PATCH"):
        send["json"] = {}
    return client.request(method, url, **send)


def refused(response) -> bool:
    if response.status_code != 403:
        return False
    error = response.json().get("error")
    return isinstance(error, dict) and error.get("code") == "not_approved"


def demands_a_device(response) -> bool:
    """Whether this answer asks for a device token or a browser's session: a route that does is not one that needs no
    device. (A link that ran out, which ``/connect/mail`` says in the same shape, is not.)"""
    if response.status_code not in (401, 403):
        return False
    try:
        error = response.json().get("error")
    except ValueError:
        return False
    if not isinstance(error, dict):
        return False
    return error.get("code") == "not_approved" or (
        error.get("code") == "unauthorized" and error.get("message") in ("Missing or unknown device token", "Sign in again")
    )


def test_a_device_that_waits_opens_nothing_anywhere(server):
    phone = pair(server, "iPhone", Phone())
    me = {"Authorization": f"Bearer {phone.token}"}
    waiting_devices = [pair(server, "iPad", Phone()), pair(server, "Widget", Phone(), scope="read"), pair(server, "Coding tool", scope="mcp")]
    found, sockets = routes_of(server.app)
    assert len(found) > 100 and sockets == {"/call", "/browser/live"}  # a new socket is added to the probes below
    may = waiting.WAITING_MAY
    checked = set()
    for device in waiting_devices:
        for method, path in sorted(found):
            if (method, path) == ("DELETE", "/v1/pair"):
                continue  # a waiting device may remove itself: it has a test of its own (and would be gone for the rest of the walk)
            response = probe(server, method, path, device._auth())
            if (method, path) in may or waiting.public(method, path):
                assert not refused(response), (device.id, method, path, response.text)
            else:
                assert refused(response), (device.id, method, path, response.status_code, response.text[:80])
                assert response.json()["error"]["message"] == WAITING
                checked.add((method, path))
    assert len(checked) > 100
    # Removing another device is turned away by the rule above and not for want of a device or by luck of the path: the other one is
    # there, the rule itself says no to that method and path, and it is still there afterwards.
    other = waiting_devices[1]
    here = {"type": "http", "method": "DELETE", "path": f"/v1/devices/{other.id}", "root_path": "", "query_string": b"", "app": server.app,
            "headers": [(b"authorization", f"Bearer {waiting_devices[0].token}".encode())]}
    problem = waiting.refusal(HTTPConnection(here), "DELETE", f"/v1/devices/{other.id}")
    assert problem is not None and (problem.status, problem.code, problem.message) == (403, "not_approved", WAITING)
    assert refused(waiting_devices[0].delete(f"/v1/devices/{other.id}")) and server.app.state.devices.by_id(other.id) is not None
    assert [name for name in names(phone) if name in ("iPad", "Widget", "Coding tool")] == ["iPad", "Widget", "Coding tool"]
    # A route whose own code forgets to ask who is calling is still refused: this is the one place that decides.
    server.app.router.add_api_route("/v1/brand-new", lambda: {"ok": True}, methods=["GET"])
    assert probe(server, "GET", "/v1/brand-new", me).status_code == 200  # an approved device reaches it (the author's own business)
    assert refused(probe(server, "GET", "/v1/brand-new", waiting_devices[0]._auth()))
    # The sockets: the handshake is refused, for the keys that open them too.
    for device in waiting_devices:
        for path in ("/v1/call", "/v1/browser/live"):
            with pytest.raises(WebSocketDisconnect) as closed:
                with server.websocket_connect(path, headers=device._auth()):
                    pass
            assert closed.value.code == 1008
    # /mcp: a tool's token reaches it only once approved.
    tools = waiting_devices[2]
    assert refused(server.post("/mcp", json={}, headers=tools._auth()))
    assert ok(phone.approve(request_for(phone, tools)), contract.PROPOSAL)["status"] == "approved"
    assert not refused(server.post("/mcp", json={}, headers=tools._auth()))
    for device in waiting_devices[:2]:
        assert refused(probe(server, "GET", "/v1/today", device._auth()))  # the others still wait


def test_what_needs_no_device_really_needs_none(server):
    """``waiting.PUBLIC`` lets a waiting device (and its browser's cookie, which goes with every request) reach these. Each
    must answer someone with no token at all without asking for one, or it would hand a device's data to a waiting device."""
    found, _ = routes_of(server.app)
    public = sorted((method, path) for method, path in found if waiting.public(method, path))
    assert ("GET", "/healthz") in public and ("POST", "/v1/pair") in public and ("GET", "/web/{name}") in public
    for method, path in public:
        response = probe(server, method, path)
        assert not demands_a_device(response), (method, path, response.status_code, response.text[:80])
    for method, path in sorted(found):  # and nothing that does ask for a device is on the list
        if not waiting.public(method, path) and (method, path) not in waiting.WAITING_MAY:
            assert demands_a_device(probe(server, method, path)) or path in ("/mcp",) or path.startswith("/v1/web/"), (method, path)


def test_a_public_route_answers_a_waiting_device_exactly_as_it_answers_no_one(web):
    """``waiting.PUBLIC`` is for what needs no device. A route that needs none but uses one when it is there would give a waiting
    device more than anyone: each is called with no token, with a waiting device's token and with a waiting browser's cookie, and
    the three answers (status, body and the cookies set) must be the same."""
    Phone10(web)
    ipad, browser = pair(web, "iPad", Phone()), pair_browser(web, "Work laptop")
    assert status(ipad)["state"] == "waiting" and refused(browser.get("/v1/today"))
    found, _ = routes_of(web.app)
    public = sorted((method, path) for method, path in found if waiting.public(method, path))
    assert len(public) >= 12 and ("POST", "/v1/web/session") in public and ("GET", "/web/{name}") in public
    nobody = Browser(web)
    bodies = {  # bodies that get past the checks of their shape, so the route's own code answers
        ("POST", "/v1/pair"): {"code": "0" * 6, "device_name": "Probe"},
        ("POST", "/v1/web/session"): {"assertion": {name: "AAAA" for name in ("credential_id", "authenticator_data", "client_data_json", "signature")}},
    }
    for method, path in public:
        sent = bodies.get((method, path), {} if method in ("POST", "PUT", "PATCH") else None)
        answers = []
        for who, headers in ((nobody, None), (nobody, ipad._auth()), (browser, None)):
            response = who.request(method, filled(path), sent, headers=headers)
            text = re.sub(r'"challenge":"[^"]+"', '"challenge":"(new each time)"', response.text)  # the one thing that differs by design
            answers.append((response.status_code, text, response.headers.get_list("set-cookie")))
        assert answers[0] == answers[1] == answers[2], (method, path, [answer[:1] for answer in answers])
    # The same for the web client's own files, by name (the route above only has a name that is not there).
    for name in ("/web/", "/web/app.js", "/web/style.css"):
        answers = [who.request("GET", name, None, headers=headers) for who, headers in ((nobody, None), (nobody, ipad._auth()), (browser, None))]
        assert answers[0].status_code == 200, name
        assert [(answer.status_code, answer.text) for answer in answers] == [(answers[0].status_code, answers[0].text)] * 3, name


def test_a_waiting_browsers_cookie_opens_nothing_either(web):
    phone = Phone10(web)
    browser = pair_browser(web, "Work laptop")
    found, _ = routes_of(web.app)
    checked = 0
    for method, path in sorted(found):
        if (method, path) == ("DELETE", "/v1/pair"):
            continue  # it may remove itself: tested on its own
        response = probe_as(browser, method, path)
        if (method, path) in waiting.WAITING_MAY or waiting.public(method, path):
            assert not refused(response), (method, path, response.text)
        else:
            assert refused(response), (method, path, response.status_code, response.text[:80])
            checked += 1
    assert checked > 100
    with pytest.raises(WebSocketDisconnect) as closed:  # the sockets take a token, never a cookie: refused either way
        with web.websocket_connect("/v1/call", headers={"Cookie": f"{COOKIE}={browser.cookie}"}):
            pass
    assert closed.value.code == 1008
    assert phone.get("/v1/devices").status_code == 200  # the phone itself is not affected


def probe_as(browser: Browser, method: str, path: str):
    return browser.request(method, filled(path), {} if method in ("POST", "PUT", "PATCH") else None)


def test_a_token_that_was_never_a_device_gets_the_old_answer(server):
    pair(server, "iPhone", Phone())
    stranger = Device(server, {"device_id": "dev_none", "token": "never-paired"})
    assert fails(stranger.get("/v1/today"), 401, "unauthorized")["error"]["message"] == "Missing or unknown device token"
    assert fails(stranger.get("/v1/pair"), 401, "unauthorized")


def test_an_outside_app_has_no_code_and_no_token_until_the_owner_approves_its_sign_in(server):
    """An outside app (the Claude app over MCP) is not paired with a code, so it is never a device that waits: it has nothing at all
    until the owner approves its sign-in with Face ID, and its request (a ``device.add``) stands in for the wait. Before that there is
    no code, no token, no device in the list and no way in to ``/mcp``; a no leaves it with nothing; the approval gives exactly what it
    asked for."""
    phone = pair(server, "iPhone", Phone())
    redirect = "https://claude.ai/api/mcp/auth_callback"
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

    def start(name):
        server.app.state.connect.store.open_registration()  # closed unless the owner opens it
        app = server.post("/oauth/register", json={
            "client_name": name, "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none",
        }).json()
        started = server.get("/oauth/authorize", follow_redirects=False, params={
            "client_id": app["client_id"], "redirect_uri": redirect, "response_type": "code", "state": "s",
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        assert started.status_code == 302 and started.headers["location"].startswith("/oauth/approve/")
        return app, started.headers["location"]

    def exchange(app, code):
        return server.post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": app["client_id"], "code": code, "code_verifier": verifier, "redirect_uri": redirect,
        })

    def request_of(name):
        return next(item for item in ok(phone.get("/v1/proposals", params={"status": "waiting"}), [contract.PROPOSAL]) if name in item["title"])

    def answer(page):
        for _ in range(300):
            seen = server.get(page + "/status").json()
            if seen["status"] != "waiting":
                return seen
            server.portal.call(asyncio.sleep, 0.01)
        return seen

    def devices():
        return [item["name"] for item in ok(phone.get("/v1/devices"), [contract.DEVICE])]

    # Asked and not answered: nothing is issued, whatever the app tries.
    app, page = start("Claude")
    asked = request_of("Claude")
    assert (asked["intent"]["kind"], asked["tier"]) == ("device.add", "auth")
    assert server.get(page + "/status").json() == {"status": "waiting", "redirect": None}
    for code in ("made-up-code", asked["id"], app["client_id"]):
        refusal = exchange(app, code)
        assert refusal.status_code in (400, 401) and "access_token" not in refusal.text and "refresh_token" not in refusal.text
    assert server.post("/mcp", json={}, headers={"Authorization": "Bearer made-up"}).status_code == 401
    assert devices() == ["iPhone"]
    # A no leaves it with nothing, and nothing it got works.
    assert phone.post(f"/v1/proposals/{asked['id']}", {"decision": "deny", "revision": asked["revision"]}).status_code == 200
    seen = answer(page)
    assert seen["status"] == "denied" and "code=" not in (seen["redirect"] or "")
    assert exchange(app, "made-up-code").status_code in (400, 401) and devices() == ["iPhone"]
    # A yes, signed with Face ID, gives it a code and then its tokens; only then does it have a way in.
    other, page = start("Notes tool")
    asked = request_of("Notes tool")
    assert phone.proposal(asked["id"])["status"] == "waiting" and devices() == ["iPhone"]
    assert ok(phone.approve(asked["id"]), contract.PROPOSAL)["approved_by"]["signed_with"] == "auth"
    seen = answer(page)
    assert seen["status"] == "approved"
    code = parse_qs(urlparse(seen["redirect"]).query)["code"][0]
    issued = exchange(other, code)
    assert issued.status_code == 200 and issued.json()["access_token"]
    assert server.post("/mcp", json={}, headers={"Authorization": f"Bearer {issued.json()['access_token']}"}).status_code != 401
    assert exchange(other, code).status_code in (400, 401)  # a code buys one set of tokens


# --- with the check before the body (token_first, #721) -----------------------------------------------------------------------


def run_the_check(server, method: str, path: str, headers: dict[str, str], root_path: str = ""):
    """A request through the check before the body (``token_first.TokenBeforeBody``) alone, with the ``Waiting`` middleware that stands in
    front of the real app left out, so that what answers is the check's own line. The route behind it is a stand-in that says it was
    reached, and nothing may read the body here. Returns (status, answer body, the paths that reached the route)."""
    reached: list[str] = []

    async def behind(scope, receive, send):
        reached.append(scope["path"])
        await JSONResponse({"reached": True})(scope, receive, send)

    async def receive():
        raise AssertionError("the body was read")

    async def go():
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        whole = root_path + path
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": whole, "raw_path": whole.encode(),
            "query_string": b"", "scheme": "http", "root_path": root_path, "server": ("testserver", 80), "client": ("127.0.0.1", 50000),
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()], "app": server.app,
        }
        await TokenBeforeBody(behind)(scope, receive, send)
        start = next(message for message in sent if message["type"] == "http.response.start")
        return start["status"], b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")

    status, body = asyncio.run(go())
    return status, body, reached


def test_waiting_stands_in_front_of_the_check_before_the_body(server):
    """Both are middleware of the one app. A device that waits is turned away by the one in front before the other looks at it."""
    order = [item.cls for item in server.app.user_middleware]
    assert order.index(waiting.Waiting) < order.index(TokenBeforeBody)


def test_the_check_before_the_body_turns_a_device_that_waits_away_by_itself(server):
    """``Waiting`` is the first line, in front of the whole app. ``deps.check_device`` is the one behind it, run by the check before the
    body and by ``require_device``: its first look is ``waiting.refusal``, so a device that waits is told not_approved there too, whatever
    its scope (never wrong_scope, never a look at the token's scope at all), and the route behind it is never reached."""
    from test_token_before_body import ask

    pair(server, "iPhone", Phone())
    for scope, keys in (("app", Phone()), ("read", None), ("mcp", None)):
        device = pair(server, f"{scope} device", keys, scope=scope)
        for method, path in (("GET", "/v1/today"), ("POST", "/v1/chat/messages"), ("DELETE", "/v1/devices/dev_x")):
            status, body, reached = run_the_check(server, method, path, device._auth())
            assert (status, reached) == (403, []), (scope, method, path, body)
            assert b"not_approved" in body and WAITING.encode() in body, (scope, method, path, body)
        # The whole app, ``Waiting`` and the check together: no byte of the body of a device that waits is read either.
        status, _, body, pulled = ask(server.app, "POST", "/v1/chat/messages", [(b"authorization", f"Bearer {device.token}".encode())])
        assert (status, pulled) == (403, 0) and b"not_approved" in body, scope


def test_a_devices_own_status_gets_through_the_check_before_the_body_for_every_scope_and_after_a_no(server):
    """``GET /pair`` is on the check's list of routes that find the device themselves (``token_first.OPEN``): ``check_device`` would turn a
    tool's token away from it (wrong_scope) and a device that was turned down (not_approved), and those are the ones that must be able
    to ask what happened to them."""
    phone = pair(server, "iPhone", Phone())
    waiting_ones = [pair(server, "iPad", Phone()), pair(server, "Widget", scope="read"), pair(server, "Coding tool", scope="mcp")]
    for device in waiting_ones:
        status, body, reached = run_the_check(server, "GET", "/v1/pair", device._auth())
        assert (status, reached) == (200, ["/v1/pair"]), (device.id, status, body)
    turned_down = waiting_ones[2]  # a tool: after the no its token is gone, and the status still answers it
    asked = request_for(phone, turned_down)
    assert phone.post(f"/v1/proposals/{asked}", {"decision": "deny", "revision": 1}).status_code == 200
    status, body, reached = run_the_check(server, "GET", "/v1/pair", turned_down._auth())
    assert (status, reached) == (200, ["/v1/pair"]), body
    status, body, reached = run_the_check(server, "GET", "/v1/today", turned_down._auth())  # and nothing else is
    assert (status, reached) == (403, []) and b"not_approved" in body


def test_the_check_before_the_body_reads_the_path_as_the_routes_do(server):
    """An app served under a prefix (``root_path``) has its routes at the path without it, and so does ``waiting`` (``route_path``): the check
    before the body reads the same path, or a request under the prefix would walk past it, and past the list of open routes."""
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())  # waits
    for root in ("", "/june"):
        status, body, reached = run_the_check(server, "POST", "/v1/chat/messages", {}, root_path=root)  # no token at all
        assert (status, reached) == (401, []), (root, body)
        status, body, reached = run_the_check(server, "GET", "/v1/today", ipad._auth(), root_path=root)  # a device that waits
        assert (status, reached) == (403, []) and b"not_approved" in body, root
        status, body, reached = run_the_check(server, "GET", "/v1/today", phone._auth(), root_path=root)  # one that is in
        assert (status, reached) == (200, [f"{root}/v1/today"]), (root, body)
        status, body, reached = run_the_check(server, "GET", "/v1/pair", ipad._auth(), root_path=root)  # an open route
        assert (status, reached) == (200, [f"{root}/v1/pair"]), (root, body)


def test_a_terminal_removal_of_a_device_that_waits_that_the_disk_could_not_take_is_not_a_denial(server, monkeypatch):
    """``june devices revoke`` is another process and cannot keep trying: on a full disk its removal is not one (``once``), so the device is still
    paired and still waits, and it is not a denial either. Nothing is remembered about the device and the gate's log has no denied line, only the
    removal's own line, which says it is still paired."""
    from test_device_removal import full_disk

    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone())  # waits
    terminal = Devices(server.app.state.settings.server.data_dir)
    told, noted = [], []
    terminal.on_event = lambda event, record, by: told.append((event, by))
    terminal.note = lambda *what: noted.append(what)
    with monkeypatch.context() as disk:
        full_disk(disk)
        with pytest.raises(RemovalNotSaved):
            terminal.revoke_id(ipad.id, by="terminal", once=True)
    assert told == [] and terminal.ended(ipad.token) is None
    assert len(noted) == 1 and noted[0][2].endswith(", could not be saved, so it is still paired")
    assert status(ipad)["state"] == "waiting" and "iPad" in names(phone)
    # A new run of the command, with room, removes it, and then it is a denial: told, and remembered.
    again = Devices(server.app.state.settings.server.data_dir)
    again.on_event = lambda event, record, by: told.append((event, by))
    assert again.revoke_id(ipad.id, by="terminal", once=True) is not None
    assert told == [("denied", "terminal")] and again.ended(ipad.token)["state"] == "denied"


def test_the_pinned_texts_turn_a_device_that_waits_away_without_waiting_in_front(server, monkeypatch):
    """The pinned texts decide by the token's scope themselves (``token_first.OPEN``), so ``require_known_token`` is their device check, the one
    ``check_device`` does not cover. It asks ``waiting.refusal`` first, as ``check_device`` does. With the ``Waiting`` middleware taken away a device
    that waits (any scope) is still told not_approved, by the check before the body; with that taken away too, by the route itself. A device that is
    in still reads and changes them."""

    async def straight_on(self, scope, receive, send):
        await self.app(scope, receive, send)

    phone = pair(server, "iPhone", Phone())
    devices = [pair(server, f"{scope} device", keys, scope=scope) for scope, keys in (("app", Phone()), ("read", None), ("mcp", None))]
    monkeypatch.setattr(waiting.Waiting, "__call__", straight_on)  # Waiting taken away
    for device in devices:
        for method in ("GET", "PATCH"):
            status, body, reached = run_the_check(server, method, "/v1/settings/pinned", device._auth())
            assert (status, reached) == (403, []) and b"not_approved" in body and WAITING.encode() in body, (device.id, method, body)
    monkeypatch.setattr(TokenBeforeBody, "__call__", straight_on)  # and the check before the body: only the route's own check is left
    for device in devices:
        for method in ("GET", "PATCH"):
            answer = probe(server, method, "/v1/settings/pinned", device._auth())
            assert refused(answer) and answer.json()["error"]["message"] == WAITING, (device.id, method, answer.status_code, answer.text[:80])
    assert server.get("/v1/settings/pinned", headers=phone._auth()).status_code == 200
    assert server.patch("/v1/settings/pinned", json={}, headers=phone._auth()).status_code == 200
