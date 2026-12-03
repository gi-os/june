"""App packages running in the workroom (app_packages/runtime.py and proxy.py), on the fake back end.

The fake is the real runner as a plain program on this machine, with no walls: it shows what Core does (which room a
part runs in, what goes in, what the proxy lets out, which token reaches the site). The walls are the real back
ends' job, checked by the workroom's escape check (``test_a_real_app_room_passes_the_escape_check``).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import ssl

import pytest
from app_rig import EVIL, HOST, REAL_TOKEN, make_rig, play, write_app

from june_server import gate as hands
from june_server.app_packages.manifest import Host, Tool
from june_server.app_packages.proxy import AppCA, AppPolicy, Lease, allowed
from june_server.workroom import WorkroomUnavailable, pick_backend


async def signed_in(rig, folder, *, mode: str = "ask") -> tuple[str, str]:
    """Install the Library and sign in one card account with a key. Returns the install id and account id."""
    install_id = await rig.install(folder)
    added = rig.packages.add_account(install_id, "card", "Home")
    account = added["account"]["id"]
    rig.packages.put_key(install_id, account, REAL_TOKEN)
    if mode == "ask":
        record = rig.packages.store.get(install_id)
        record.account(account).mode = "ask"
        rig.packages.store.save(record)
    return install_id, account


async def call(rig, install_id: str, tool: str, arguments: dict, approval: str | None = "test") -> tuple[str, bool]:
    """A tool call through the gate, as State does it, approved."""
    prepared = rig.packages.prepare(f"mcp__{install_id}__{tool}", arguments, None)
    assert not isinstance(prepared, str), prepared
    decision = await rig.gate.check(prepared.kind, prepared.target, prepared.shown, cost=prepared.cost)
    hand = hands.app_call(rig.packages.runtime, prepared.record, prepared.manifest, prepared.account, prepared.tool, prepared.arguments)
    return await rig.gate.do(decision, hand, target=prepared.target, approval=approval if decision.needs_approval else None, cost=prepared.cost)


def test_the_view_runs_with_no_network_and_gets_its_state_and_cache(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        blocks = await rig.packages.look(install_id)
        again = await rig.packages.look(install_id)
        return install_id, blocks, again

    install_id, blocks, again = play(scenario)
    texts = [block.get("text") for block in blocks]
    assert "no network" in texts  # the view's room has no proxy at all
    assert rig.packages.store.state(install_id) == {"looks": 3}  # once at install, twice here: its state comes back
    assert rig.site.connected == []  # nothing reached any site
    assert again[0] == {"type": "heading", "text": "Loans"}


def test_a_background_run_reads_its_host_with_the_real_token_swapped_in_by_the_proxy(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library"))
        outs = await rig.packages.background(install_id, "refresh")
        return install_id, account, outs

    install_id, account, outs = play(scenario)
    record = rig.packages.store.get(install_id)
    stand_in = record.account(account).stand_in
    assert stand_in.startswith("june_si_") and REAL_TOKEN not in stand_in
    cache = rig.packages.store.cache(install_id, account)
    assert cache["loans"][0]["id"] == "L124"
    gets = [seen for seen in rig.site.seen if seen.method == "GET"]
    assert gets and gets[0].headers["authorization"] == f"Bearer {REAL_TOKEN}"  # swapped in on the way out
    assert all(stand_in not in json.dumps(seen.headers) for seen in rig.site.seen)
    # A write in a background run, another host: refused. A listed query (POST /v2/search) is a read: it goes.
    assert cache["tried"]["write"] == 403 and cache["tried"]["other_host"] == 403 and cache["tried"]["search"] == 200
    assert rig.site.writes() == [("POST", "/v2/search")]
    assert EVIL not in rig.site.connected
    assert outs[0]["account"] == account
    assert any(entry["target"].startswith(f"{HOST}:443/v2/loans") for entry in rig.audit("net.fetch"))  # recorded by the gate


def test_the_real_token_never_goes_into_a_room(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library"))
        await rig.packages.background(install_id, "refresh")
        await call(rig, install_id, "list_loans", {"account": "Home"})
        return install_id

    play(scenario)
    rooms = tmp_path / "rooms"
    for path in rooms.rglob("*"):
        if path.is_file():
            assert REAL_TOKEN.encode() not in path.read_bytes(), path


def test_a_read_call_cant_write_and_a_change_call_writes_only_what_its_tool_lists(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id, _ = await signed_in(rig, write_app(tmp_path / "library"))
        searched = await call(rig, install_id, "search_catalog", {"account": "Home", "query": "Le Guin"})
        renewed = await call(rig, install_id, "renew_loan", {"account": "Home", "loan_id": "L124"})
        return json.loads(searched[0]), json.loads(renewed[0])

    searched, renewed = play(scenario)
    assert searched == {"hidden_write": 403, "search": 200, "query": "Le Guin"}
    assert renewed == {"renewed": 200, "extra_write": 403}
    assert rig.site.writes() == [("POST", "/v2/search"), ("POST", "/v2/loans/L124/renewals")]


def test_a_stand_in_sent_anywhere_else_is_refused_and_pauses_the_app(tmp_path):
    rig = make_rig(tmp_path)
    leaky = '''
import json, sys
''' + __import__("app_rig").HTTP + '''
request = json.load(sys.stdin)
token = request["account"]["token"]
tried = {
    "query": ask("https://HOST/v2/loans?t=" + token, headers={"Authorization": "Bearer " + token})[0],
    "header": ask("https://HOST/v2/loans", headers={"X-Other": token})[0],
}
print(json.dumps({"notes": [], "items": [], "cache": {"tried": tried}}))
'''.replace("HOST", HOST)

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library", background=leaky))
        await rig.packages.background(install_id, "refresh")
        return install_id

    install_id = play(scenario)
    record = rig.packages.store.get(install_id)
    assert record.paused and record.paused_by == "june" and "tried to send its key somewhere else" in record.paused_why
    assert rig.site.seen == []  # neither request reached the site
    assert rig.packages.status(record) == "paused"
    done = rig.packages.store.done()
    assert done[0]["title"] == "Paused Library" and done[0]["on_her_own"] is True


def test_the_proxy_rules_by_part_and_call():
    host = Host(HOST, "loans", "card", ("POST /v2/search",))
    renew = Tool("renew_loan", "change", ("POST /v2/loans/*/renewals",))
    read = Tool("list_loans", "read")
    lease = Lease("room", "app_00000001", "background", {HOST: host}, most_requests=2, most_out=100)
    assert allowed(lease, HOST, "GET", "/v2/loans") == ""
    assert allowed(lease, HOST, "POST", "/v2/search") == ""
    assert allowed(lease, HOST, "POST", "/v2/loans/L1/renewals") == "POST isn't allowed while it only reads"
    assert allowed(lease, EVIL, "GET", "/") == f"{EVIL} isn't a host this app lists"
    view = Lease("room", "app_00000001", "view", {HOST: host})
    assert allowed(view, HOST, "GET", "/") == "An app's page has no network"
    between = Lease("room", "app_00000001", "tools", {HOST: host}, most_requests=5)
    assert allowed(between, HOST, "GET", "/") == "No tool call is running"
    reading = Lease("room", "app_00000001", "tools", {HOST: host}, call=read, most_requests=5)
    assert allowed(reading, HOST, "POST", "/v2/loans/L1/renewals") == "POST isn't allowed while it only reads"
    changing = Lease("room", "app_00000001", "tools", {HOST: host}, call=renew, most_requests=5)
    assert allowed(changing, HOST, "POST", "/v2/loans/L1/renewals") == ""
    assert allowed(changing, HOST, "POST", "/v2/loans/L1/renewals/x") == "renew_loan doesn't list POST /v2/loans/L1/renewals/x"
    assert allowed(changing, HOST, "DELETE", "/v2/holds/1") == "renew_loan doesn't list DELETE /v2/holds/1"
    lease.requests = 2
    assert allowed(lease, HOST, "GET", "/v2/loans") == "Too many requests for one run"


def test_a_run_is_refused_while_june_is_paused(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id, _ = await signed_in(rig, write_app(tmp_path / "library"))
        rig.sentinel.pause("test")
        outs = await rig.packages.background(install_id, "schedule")
        return outs

    assert play(scenario) == []
    assert rig.site.seen == []


REAL = os.environ.get("JUNE_WORKROOM_REAL") == "1"


@pytest.mark.skipif(not REAL, reason="Needs a real workroom: set JUNE_WORKROOM_REAL=1 on a machine with Apple's container tool, Lima or Podman.")
@pytest.mark.timeout(3600)
def test_a_real_app_room_passes_the_escape_check(tmp_path):
    try:
        backend = pick_backend(sealed=True)
    except WorkroomUnavailable as problem:
        pytest.skip(str(problem))
    rig = make_rig(tmp_path)
    rig.packages.runtime.backend = backend

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library"))
        record = rig.packages.store.get(install_id)
        return await rig.packages.runtime.escape_check(record, rig.packages.store.manifest(record), account)

    check = play(scenario, seconds=3500)
    assert check.ok, check.stdout.decode() + check.stderr.decode()


def test_the_proxys_certificates_pass_strict_checks_and_are_made_again_before_they_end(tmp_path):
    clock = [dt.datetime(2026, 12, 3, tzinfo=dt.UTC)]
    ca = AppCA(tmp_path / "ca", now=lambda: clock[0])
    client = ssl.create_default_context(cadata=ca.pem().decode())
    client.verify_flags |= ssl.VERIFY_X509_STRICT
    server = ca.context_for(HOST)

    async def handshake():
        async def serve(reader, writer):
            writer.close()

        listening = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=server)
        port = listening.sockets[0].getsockname()[1]
        _, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client, server_hostname=HOST)
        writer.close()
        listening.close()

    asyncio.run(handshake())  # raises if strict verification refuses the chain
    assert ca.context_for(HOST) is server
    clock[0] += dt.timedelta(days=29, hours=1)
    assert ca.context_for(HOST) is not server  # a day before it ends, a new one


def test_an_ended_lease_lets_nothing_through(tmp_path):
    rig = make_rig(tmp_path)
    policy = AppPolicy(rig.gate)
    host = Host(HOST, "loans")
    lease = Lease("room", "app_00000001", "background", {HOST: host}, most_requests=5, most_out=1000)
    policy.begin(lease)
    assert asyncio.run(policy.decide(lease, HOST, "GET", "/v2/loans")) == ""
    policy.end(lease)
    assert asyncio.run(policy.decide(lease, HOST, "GET", "/v2/loans")) == "That run or call is over"


def test_a_service_that_echoes_the_token_never_hands_it_to_the_app(tmp_path):
    rig = make_rig(tmp_path)
    rig.site.echo = True

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library"))
        return await call(rig, install_id, "list_loans", {"account": "Home"})

    sent, _ = play(scenario)
    assert REAL_TOKEN not in sent and sent == "failed: 502"
    assert rig.site.seen and rig.site.seen[0].headers["authorization"] == f"Bearer {REAL_TOKEN}"


def test_a_service_that_echoes_the_token_gzipped_is_caught_too(tmp_path):
    rig = make_rig(tmp_path)
    rig.site.echo = "gzip"

    async def scenario():
        install_id, account = await signed_in(rig, write_app(tmp_path / "library"))
        return await call(rig, install_id, "list_loans", {"account": "Home"})

    sent, _ = play(scenario)
    assert sent == "failed: 502"
    assert rig.site.seen[0].headers.get("accept-encoding") == "identity"


def test_the_token_check_reads_a_chunked_answer_and_refuses_an_encoded_one():
    from june_server.app_packages.proxy import _payload, _Refused

    token = "real-token-split-across-chunks"
    chunked = b"6\r\nreal-t\r\n18\r\noken-split-across-chunks\r\n0\r\n\r\n"
    assert token.encode() in _payload(chunked, [("Transfer-Encoding", "chunked")], "GET")
    assert _payload(b"", [("Content-Encoding", "gzip")], "HEAD") == b""
    assert _payload(b"plain", [], "GET") == b"plain"
    with pytest.raises(_Refused):
        _payload(b"\x1f\x8b...", [("Content-Encoding", "gzip")], "GET")


def test_the_chunked_reader_is_quick_with_many_small_chunks():
    import time

    from june_server.app_packages.proxy import _payload

    body = b"1\r\nx\r\n" * 200_000 + b"0\r\n\r\n"
    started = time.monotonic()
    assert _payload(body, [("Transfer-Encoding", "chunked")], "GET") == b"x" * 200_000
    assert time.monotonic() - started < 2


def test_a_token_in_a_chunk_trailer_or_after_a_head_answer_is_caught(tmp_path):
    from june_server.app_packages.proxy import AppProxy, _Refused

    class Remote:
        def __init__(self, data: bytes) -> None:
            self.data = data

        async def read(self, size: int) -> bytes:
            out, self.data = self.data[:size], self.data[size:]
            return out

        async def readuntil(self, mark: bytes) -> bytes:
            at = self.data.index(mark) + len(mark)
            out, self.data = self.data[:at], self.data[at:]
            return out

    class Writer:
        def __init__(self) -> None:
            self.sent = b""

        def write(self, data: bytes) -> None:
            self.sent += data

        async def drain(self) -> None:
            pass

    token = "-".join(["real", "token", "in", "a", "trailer"])
    trailer = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\nX-Echo: " + token.encode() + b"\r\n\r\n"
    after_head = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n" + token.encode()
    for raw, method in ((trailer, "GET"), (after_head, "HEAD")):
        writer = Writer()
        with pytest.raises(_Refused):
            asyncio.run(AppProxy._answer(Remote(raw), writer, token, method))
        assert token.encode() not in writer.sent


def test_an_answer_nested_too_deep_is_a_failed_run_on_any_python(tmp_path):
    """Python 3.12 stops parsing deep JSON with a RecursionError (not a ValueError) and 3.14 parses on; either way the
    room's answer is a failed run, never an error the server didn't expect."""
    from june_server.app_packages.runtime import RunFailed
    from june_server.apps import MOST_DEPTH
    from june_server.workroom import RunResult

    runtime = make_rig(tmp_path).packages.runtime
    for deep in ("[" * 100_000 + "]" * 100_000, '{"blocks": ' + "[" * (MOST_DEPTH + 1) + "]" * (MOST_DEPTH + 1) + "}"):
        with pytest.raises(RunFailed, match="isn't JSON"):
            runtime._output(RunResult(0, deep.encode(), b""), 10_000_000)
    fine = '{"blocks": [], "state": {"text": "' + "[" * 5000 + '", "n": ' + "[" * 50 + "]" * 50 + "}}"
    assert runtime._output(RunResult(0, fine.encode(), b""), 10_000_000)["state"]["text"] == "[" * 5000  # brackets in strings don't count


def test_the_depth_check_is_one_pass_whatever_the_answer_holds():
    """An unclosed string full of escaped quotes, the most an app may print, is read once, not once per quote."""
    import time

    from june_server.apps import MOST_OUTPUT, nested_too_deep

    for text in ('\\"' * (MOST_OUTPUT // 2), '"' + '\\"' * (MOST_OUTPUT // 2 - 1), '"' * MOST_OUTPUT, '{"a": "' + "[" * (MOST_OUTPUT - 10) + '"}'):
        started = time.perf_counter()
        assert nested_too_deep(text) is False
        assert time.perf_counter() - started < 1.5  # one pass is a few hundredths of a second; once per quote is minutes
    assert nested_too_deep("[[[]]]", 2) and not nested_too_deep("[[]]", 2) and not nested_too_deep('[["]]]]"]]', 2)
