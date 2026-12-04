"""Pairing, device tokens and status."""

import dataclasses
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import TAILSCALE_FIRST, TAILSCALE_LAST, TAILSCALE_PAST, empty, fails, ok
from phone import Phone
from june_server.app import create_app
from june_server import devices
from june_server.cli import main
from june_server.devices import Devices, DevicesFileError
from june_server.errors import ApiError
from june_server.pair_page import plain_http_only

PROTECTED = [
    "/v1/status",
    "/v1/today",
    "/v1/days/2026-11-30",
    "/v1/days?from=2026-11-01&to=2026-11-30",
    "/v1/chat/messages",
    "/v1/wiki/pages",
    "/v1/wiki/pages/pg_sam",
    "/v1/map",
    "/v1/map/boards/bd_people",
    "/v1/map/places",
    "/v1/learned/nights",
    "/v1/agents",
    "/v1/tasks",
    "/v1/tasks/task_0001/events",
    "/v1/today/stream",
    "/v1/setup",
    "/v1/setup/questions",
    "/v1/setup/profile",
    "/v1/proposals",
    "/v1/proposals/prop_latte",
    "/v1/drafts/drf_cabin_photos",
    "/v1/settings/privacy",
    "/v1/meetings",
    "/v1/money",
]


@pytest.mark.parametrize("path", PROTECTED)
def test_no_token_no_answer(anon, path):
    response = anon.get(path)
    fails(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"


def test_writes_need_a_token_too(anon):
    fails(anon.post("/v1/chat/messages", json={"text": "hello"}), 401, "unauthorized")
    fails(anon.patch("/v1/wiki/pages/pg_sam", json={"summary": "x"}), 401, "unauthorized")
    fails(anon.post("/v1/tasks", json={"title": "t", "agent_id": "local", "prompt": "p"}), 401, "unauthorized")


def test_an_unknown_token_is_refused(anon):
    response = anon.get("/v1/today", headers={"Authorization": "Bearer not-a-real-token"})
    fails(response, 401, "unauthorized")


def test_pairing_gives_a_token_that_works(anon):
    body = ok(anon.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}), contract.PAIR)
    response = anon.get("/v1/status", headers={"Authorization": f"Bearer {body['token']}"})
    ok(response, contract.STATUS)


def reach(app, address="127.0.0.1", scheme="http"):
    """The same server, reached from ``address`` over http or https."""
    return TestClient(app, base_url=f"{scheme}://testserver", client=(address, 50000))


LOCAL = ("127.0.0.1", 50000)
PAIRS = {"code": PAIR_CODE, "device_name": "iPhone"}
NEEDS_PRIVATE = "Pairing needs Tailscale, https or this machine"


# A public address (the server tells a home network or a WireGuard tunnel from it by nothing), the first one past Tailscale's
# IPv4 block, and IPv6 ones: next to Tailscale's range and public.
@pytest.mark.parametrize("address", ["203.0.113.7", TAILSCALE_PAST, "fd7a:115c:a1e1::1", "2001:db8::1"])
def test_pairing_over_plain_http_from_the_network_is_refused(settings, address):
    """A pairing code read off the network must not be a paired device (contract, Basics: pairing needs Tailscale,
    https or this machine). Same error as the approval check."""
    app = create_app(settings)
    refused = fails(reach(app, address).post("/v1/pair", json=PAIRS), 403, "forbidden")
    assert refused["error"]["message"] == NEEDS_PRIVATE
    assert app.state.devices.records() == []


@pytest.mark.parametrize(
    ("address", "scheme"),
    [("127.0.0.1", "http"), ("::1", "http"), (TAILSCALE_FIRST, "http"), (TAILSCALE_LAST, "http"), ("fd7a:115c:a1e0::1", "http"), ("203.0.113.7", "https")],
)
def test_pairing_over_this_machine_tailscale_or_https_works(settings, address, scheme):
    app = create_app(settings)
    paired = ok(reach(app, address, scheme).post("/v1/pair", json=PAIRS), contract.PAIR)
    assert paired["token"] and paired["can_approve"] is True


@pytest.mark.parametrize(
    "address",
    ["203.0.113.7", TAILSCALE_FIRST, TAILSCALE_LAST, TAILSCALE_PAST, "127.0.0.1", "::1", "fd7a:115c:a1e0::1", "fd7a:115c:a1e1::1", "2001:db8::1"],
)
def test_setup_and_the_doctor_say_a_phone_cannot_pair_exactly_when_the_server_refuses(settings, address):
    """The words in `june setup` and `june doctor` come from the same rule as the route: if they say a phone at this
    address can't pair over plain http, the server answers it 403, and the other way round."""
    refused = reach(create_app(settings), address).post("/v1/pair", json=PAIRS).status_code == 403
    name = f"[{address}]" if ":" in address else address
    assert plain_http_only(f"http://{name}:8787", "0.0.0.0") is refused


def test_a_refused_pairing_spends_no_guess_and_tells_nothing_about_the_code(settings):
    """The place is checked before the code: a wrong code gets the same 403 as the right one, and none of them
    counts as a wrong guess, so the same address can still pair over https afterwards."""
    app = create_app(settings)
    outside = reach(app, "203.0.113.7")
    for code in (PAIR_CODE, "000000", "999999") * 4:  # more than the five wrong codes that pause an address
        fails(outside.post("/v1/pair", json={**PAIRS, "code": code}), 403, "forbidden")
    ok(reach(app, "203.0.113.7", "https").post("/v1/pair", json=PAIRS), contract.PAIR)


def test_a_second_device_with_keys_needs_a_private_link_too(settings):
    """Keys, a second device and a re-pair all go through ``POST /pair``: one check covers them."""
    app = create_app(settings)
    fails(reach(app, "203.0.113.7").post("/v1/pair", json={**PAIRS, "keys": Phone().keys()}), 403, "forbidden")
    assert app.state.devices.records() == []


def test_a_wrong_code_is_refused(anon):
    fails(anon.post("/v1/pair", json={"code": "000000", "device_name": "iPhone"}), 401, "invalid_code")


def test_pairing_needs_both_fields(anon):
    fails(anon.post("/v1/pair", json={"code": PAIR_CODE}), 422, "invalid_request")
    fails(anon.post("/v1/pair", json={"device_name": "iPhone"}), 422, "invalid_request")


def test_a_paired_device_survives_a_restart(settings):
    with TestClient(create_app(settings), client=LOCAL) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    with TestClient(create_app(settings), client=LOCAL) as second:
        ok(second.get("/v1/status", headers={"Authorization": f"Bearer {token}"}), contract.STATUS)


def test_the_token_itself_is_not_stored(settings):
    with TestClient(create_app(settings), client=LOCAL) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    saved = (settings.server.data_dir / "devices.json").read_text()
    assert token not in saved


def pair_body(code, name="iPhone"):
    return {"code": code, "device_name": name}


def closed_server(settings):
    """A server with no fixed code: pairing is closed until a window is opened."""
    return create_app(dataclasses.replace(settings, pair_code=None))


# --- pairing is closed unless the owner opens it -------------------------------------------------------------------


def test_pairing_is_closed_by_default(settings):
    with TestClient(closed_server(settings), client=LOCAL) as client:
        response = client.post("/v1/pair", json=pair_body("123456"))
        fails(response, 401, "invalid_code")
        assert "june pair" in response.json()["error"]["message"]
        assert not (settings.server.data_dir / "pairing.json").exists()


def test_an_open_window_lets_one_phone_pair_with_its_code(settings):
    with TestClient(closed_server(settings), client=LOCAL) as client:
        window = devices.open_window(settings.server.data_dir)  # what `june pair` does, with no server involved
        assert len(window.code) == 6 and window.code.isdigit()
        body = ok(client.post("/v1/pair", json=pair_body(window.code)), contract.PAIR)
        ok(client.get("/v1/status", headers={"Authorization": f"Bearer {body['token']}"}), contract.STATUS)
        # The code worked once, and the window closed with it.
        fails(client.post("/v1/pair", json=pair_body(window.code, "iPad")), 401, "invalid_code")
        assert not (settings.server.data_dir / "pairing.json").exists()
        assert not (settings.server.data_dir / "secrets" / "pairing_code").exists()


def test_the_window_runs_out_after_ten_minutes(tmp_path):
    epoch = Clock()
    registry = Devices(tmp_path, epoch=epoch)
    window = devices.open_window(tmp_path, epoch=epoch)
    assert window.until == epoch.time + 600
    epoch.time += 599
    assert registry.pair(window.code, "iPhone")
    window = devices.open_window(tmp_path, epoch=epoch)
    epoch.time += 601
    refused(registry, window.code)
    # An old code does not stay on disk either.
    assert not (tmp_path / "pairing.json").exists() and not (tmp_path / "secrets" / "pairing_code").exists()


def test_opening_again_gives_a_new_code_and_the_old_one_stops(tmp_path):
    registry = Devices(tmp_path)
    first = devices.open_window(tmp_path)
    second = devices.open_window(tmp_path)
    if first.code != second.code:
        refused(registry, first.code)
    assert registry.pair(second.code, "iPhone")


def test_closing_the_window_removes_the_code(tmp_path):
    registry = Devices(tmp_path)
    window = devices.open_window(tmp_path)
    devices.close_window(tmp_path)
    refused(registry, window.code)
    assert not (tmp_path / "secrets" / "pairing_code").exists()


def test_the_server_learns_about_a_window_without_a_restart(settings):
    app = closed_server(settings)
    with TestClient(app, client=LOCAL) as client:
        fails(client.post("/v1/pair", json=pair_body("000000")), 401, "invalid_code")
        window = devices.open_window(settings.server.data_dir)
        ok(client.post("/v1/pair", json=pair_body(window.code)), contract.PAIR)


def test_the_code_is_never_logged(settings, caplog):
    caplog.set_level(logging.DEBUG)
    with TestClient(closed_server(settings), client=LOCAL) as client:
        window = devices.open_window(settings.server.data_dir)
        wrong = "000000" if window.code != "000000" else "111111"
        for _ in range(devices.MAX_WRONG_PER_ADDRESS - 1):
            client.post("/v1/pair", json=pair_body(wrong))
        ok(client.post("/v1/pair", json=pair_body(window.code)), contract.PAIR)
    # Pausing an address and closing the window are logged too, without any code.
    registry = Devices(settings.server.data_dir)
    window = devices.open_window(settings.server.data_dir)
    for number in range(devices.MAX_WRONG_IN_WINDOW):
        with pytest.raises(ApiError):
            registry.pair(wrong, "x", f"stranger-{number % 4}")
    assert "paused" in caplog.text and "closed" in caplog.text
    assert window.code not in caplog.text and wrong not in caplog.text


def test_the_server_prints_no_code_when_it_starts(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    monkeypatch.chdir(tmp_path)
    devices.open_window(tmp_path / "data")  # the code file exists, but the server must not show it
    code = (tmp_path / "data" / "secrets" / "pairing_code").read_text().strip()
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    main(["--config", str(config)])
    out = capsys.readouterr()
    assert code not in out.out + out.err and "Pairing code" not in out.out


# --- wrong codes ----------------------------------------------------------------------------------------------------


def test_wrong_codes_pause_only_the_address_that_sent_them(tmp_path):
    clock = Clock()
    registry = Devices(tmp_path, now=clock)
    window = devices.open_window(tmp_path)
    wrong = "000000" if window.code != "000000" else "111111"
    for _ in range(5):
        with pytest.raises(ApiError):
            registry.pair(wrong, "Stranger", "stranger-address")
    # The stranger is paused, even with the right code.
    with pytest.raises(ApiError, match="Wait a little"):
        registry.pair(window.code, "Stranger", "stranger-address")
    # The owner, from another address, is not.
    assert registry.pair(window.code, "iPhone", "owner-address")


def test_an_address_gets_a_longer_pause_each_time(tmp_path):
    clock = Clock()
    registry = Devices(tmp_path, now=clock)
    window = devices.open_window(tmp_path)
    wrong = "000000" if window.code != "000000" else "111111"

    def five_wrong_codes():
        for _ in range(5):
            with pytest.raises(ApiError):
                registry.pair(wrong, "x", "stranger-address")

    five_wrong_codes()
    clock.time += 59
    with pytest.raises(ApiError, match="Wait a little"):
        registry.pair(window.code, "x", "stranger-address")
    clock.time += 2
    five_wrong_codes()  # the second time: two minutes
    clock.time += 61
    with pytest.raises(ApiError, match="Wait a little"):
        registry.pair(window.code, "x", "stranger-address")
    clock.time += 60
    assert registry.pair(window.code, "iPhone", "stranger-address")


def test_many_wrong_codes_from_many_addresses_close_the_window(tmp_path):
    registry = Devices(tmp_path)
    window = devices.open_window(tmp_path)
    wrong = "000000" if window.code != "000000" else "111111"
    for number in range(devices.MAX_WRONG_IN_WINDOW):
        with pytest.raises(ApiError):
            registry.pair(wrong, "x", f"stranger-{number}")
    assert not (tmp_path / "pairing.json").exists() and not (tmp_path / "secrets" / "pairing_code").exists()
    refused(registry, window.code)
    # The owner opens it again and pairs at once: no hour of waiting.
    again = devices.open_window(tmp_path)
    assert registry.pair(again.code, "iPhone", "owner-address")


def test_the_http_route_counts_wrong_codes_per_address(settings):
    with TestClient(closed_server(settings), client=LOCAL) as client:
        window = devices.open_window(settings.server.data_dir)
        wrong = "000000" if window.code != "000000" else "111111"
        for _ in range(5):
            fails(client.post("/v1/pair", json=pair_body(wrong)), 401, "invalid_code")
        # Every request here comes from one address (the test client's), so it is paused as a whole.
        assert "Wait a little" in client.post("/v1/pair", json=pair_body(window.code)).json()["error"]["message"]


def test_a_fixed_code_is_always_open_and_turns_off_after_many_wrong_codes(tmp_path):
    registry = Devices(tmp_path, fixed_code=PAIR_CODE)
    for number in range(devices.MAX_WRONG_IN_WINDOW):
        with pytest.raises(ApiError):
            registry.pair("000000", "x", f"stranger-{number}")
    with pytest.raises(ApiError, match="Restart"):
        registry.pair(PAIR_CODE, "iPhone", "owner-address")
    assert Devices(tmp_path, fixed_code=PAIR_CODE).pair(PAIR_CODE, "iPhone", "owner-address")


def test_addresses_are_remembered_only_up_to_a_limit(tmp_path):
    registry = Devices(tmp_path)
    devices.open_window(tmp_path)
    for number in range(devices.MAX_ADDRESSES + 50):
        with pytest.raises(ApiError):
            registry.pair("x", "x", f"a{number}")
        if not (tmp_path / "pairing.json").exists():
            devices.open_window(tmp_path)  # twenty wrong codes closed it; keep it open for this test
    assert len(registry._addresses) <= devices.MAX_ADDRESSES


class Clock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.time = 1000.0

    def __call__(self):
        return self.time


def refused(registry, code):
    with pytest.raises(ApiError) as error:
        registry.pair(code, "iPhone")
    assert (error.value.status, error.value.code) == (401, "invalid_code")


def test_one_code_pairs_one_device_even_when_two_ask_at_once(tmp_path):
    registry = Devices(tmp_path)
    code = devices.open_window(tmp_path).code

    def attempt(name):
        try:
            return registry.pair(code, name, "owner-address")
        except ApiError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        tokens = [token for token in pool.map(attempt, [f"Phone {number}" for number in range(8)]) if token]
    assert len(tokens) == 1


# --- seeing and removing devices ------------------------------------------------------------------------------------


def test_each_device_has_an_id_a_name_and_a_last_seen_time(tmp_path):
    epoch = Clock()
    registry = Devices(tmp_path, epoch=epoch)
    token = registry.pair(registry_code(tmp_path), "Sam's iPhone", "owner-address")
    (one,) = registry.listing()
    assert one["id"].startswith("dev_") and one["device_name"] == "Sam's iPhone"
    assert one["paired_at"] and one["last_seen"]
    # Neither the token nor its hash is ever in the listing.
    assert token not in json.dumps(registry.listing()) and devices._digest(token) not in json.dumps(registry.listing())


def registry_code(folder):
    return devices.open_window(folder).code


def test_last_seen_is_written_at_most_every_few_minutes(tmp_path):
    epoch = Clock()
    registry = Devices(tmp_path, epoch=epoch)
    token = registry.pair(registry_code(tmp_path), "iPhone", "owner-address")
    path = tmp_path / "devices.json"
    first = json.loads(path.read_text())
    stamp = path.stat().st_mtime_ns
    for _ in range(20):
        epoch.time += 10
        assert registry.knows(token)
    assert path.stat().st_mtime_ns == stamp  # 200 seconds of use: nothing written
    epoch.time += devices.LAST_SEEN_EVERY
    assert registry.knows(token)
    assert json.loads(path.read_text()) != first
    [record] = json.loads(path.read_text()).values()
    assert record["last_seen"] > list(first.values())[0]["last_seen"]


def test_revoking_by_id_needs_no_server_and_the_token_stops_working(settings):
    with TestClient(closed_server(settings), client=LOCAL) as client:
        token = client.post("/v1/pair", json=pair_body(registry_code(settings.server.data_dir))).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        ok(client.get("/v1/today", headers=headers), contract.TODAY)
        # A second process, as `june devices revoke` is, while the server runs.
        offline = Devices(settings.server.data_dir)
        (one,) = offline.listing()
        assert offline.revoke_id(one["id"])["device_name"] == "iPhone"
        fails(client.get("/v1/today", headers=headers), 401, "unauthorized")
    assert Devices(settings.server.data_dir).listing() == []


def test_revoking_an_unknown_id_changes_nothing(tmp_path):
    registry = Devices(tmp_path)
    registry.pair(registry_code(tmp_path), "iPhone", "owner-address")
    assert registry.revoke_id("dev_nope") is None and len(registry.listing()) == 1


def test_a_phone_paired_before_ids_existed_gets_a_steady_one(tmp_path):
    (tmp_path / "devices.json").write_text(json.dumps({"ab" * 32: {"device_name": "Old phone", "paired_at": "2026-11-01T10:00:00+00:00"}}))
    first = Devices(tmp_path).listing()
    assert first[0]["id"] == "dev_abababab" and first == Devices(tmp_path).listing()


def test_forget_this_phone(client, settings):
    ok(client.get("/v1/status"), contract.STATUS)
    empty(client.delete("/v1/pair"))
    # The token stops working at once, and is gone from disk.
    fails(client.get("/v1/status"), 401, "unauthorized")
    fails(client.delete("/v1/pair"), 401, "unauthorized")
    assert json.loads((settings.server.data_dir / "devices.json").read_text()) == {}


def test_forgetting_one_phone_leaves_the_others(anon):
    def pair(name):
        return anon.post("/v1/pair", json={"code": PAIR_CODE, "device_name": name}).json()["token"]

    phone, tablet = {"Authorization": f"Bearer {pair('iPhone')}"}, {"Authorization": f"Bearer {pair('iPad')}"}
    empty(anon.delete("/v1/pair", headers=phone))
    fails(anon.get("/v1/today", headers=phone), 401, "unauthorized")
    ok(anon.get("/v1/today", headers=tablet), contract.TODAY)


def test_a_damaged_devices_file_is_explained_in_one_line(settings, tmp_path, monkeypatch, capsys):
    settings.server.data_dir.mkdir(parents=True)
    (settings.server.data_dir / "devices.json").write_text("{ not json")
    with pytest.raises(DevicesFileError, match="damaged"):
        create_app(settings)

    # The command says so and stops, without a traceback.
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main([])
    assert "devices.json is damaged" in str(stopped.value.code)


def test_status(client, settings):
    body = ok(client.get("/v1/status"), contract.STATUS)
    assert {machine["role"] for machine in body["machines"]} == {"gpu", "server", "mac"}
    ids = {model["id"] for model in body["models"]}
    # Model names come from config, never from code.
    assert {settings.gpu.main_model, settings.claude.default_model, settings.claude.hard_model} <= ids


def test_a_slow_last_seen_write_cannot_bring_back_a_removed_device(tmp_path):
    server = Devices(tmp_path, epoch=Clock())
    token = server.pair(registry_code(tmp_path), "iPhone", "owner-address")
    digest = devices._digest(token)
    stale = dict(server._devices[digest])  # what the server held before `june devices revoke` ran
    (one,) = Devices(tmp_path).listing()
    assert Devices(tmp_path).revoke_id(one["id"])
    server._seen(digest, stale)  # the server notes the device was used, with the old registry still in memory
    assert Devices(tmp_path).listing() == []
    assert not server.knows(token)


def test_device_names_are_made_safe_to_print(tmp_path):
    registry = Devices(tmp_path)
    nasty = "Sam\x1b[2J\x1b[1;1H\nFake row\r\x07 " + "x" * 200
    registry.pair(registry_code(tmp_path), nasty, "owner-address")
    (one,) = registry.listing()
    assert not any(ord(char) < 32 or ord(char) == 127 for char in one["device_name"])
    assert len(one["device_name"]) <= devices.MAX_NAME and one["device_name"].startswith("Sam")
    # An old file with a bad name is cleaned when listed, too.
    saved = json.loads((tmp_path / "devices.json").read_text())
    for record in saved.values():
        record["device_name"] = "Old\x1b[31m phone"
    (tmp_path / "devices.json").write_text(json.dumps(saved))
    assert "\x1b" not in Devices(tmp_path).listing()[0]["device_name"]
    assert devices.clean_name(None) == "" and registry.pair(registry_code(tmp_path), "\x1b\x07", "owner-address")


def test_a_lock_that_cannot_be_taken_never_fails_a_request(tmp_path, monkeypatch):
    epoch = Clock()
    registry = Devices(tmp_path, epoch=epoch)
    token = registry.pair(registry_code(tmp_path), "iPhone", "owner-address")
    epoch.time += devices.LAST_SEEN_EVERY + 1  # a last_seen write is due

    def broken(*args, **kwargs):
        raise PermissionError("devices.lock is not writable")

    monkeypatch.setattr(devices.os, "open", broken)
    assert registry.knows(token)  # still known; only the best-effort note is skipped


def test_waiting_for_another_process_gives_up_after_a_while(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setattr(devices, "LOCK_WAIT", 0.2)
    registry = Devices(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    with open(tmp_path / "devices.lock", "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)  # another process is changing devices.json
        with pytest.raises(TimeoutError):
            registry.revoke("some-token")


def test_the_lock_file_is_private(tmp_path):
    registry = Devices(tmp_path)
    registry.pair(registry_code(tmp_path), "iPhone", "owner-address")
    import stat

    assert stat.S_IMODE((tmp_path / "devices.lock").stat().st_mode) == 0o600
