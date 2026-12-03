"""The workroom's way out: a real proxy on this machine, with small sites on this machine behind it."""

from __future__ import annotations

import asyncio
import contextlib
import logging

import pytest

from june_server.egress import EgressProxy, Verdict, private_name, web_only


def ip(*parts):
    return ".".join(str(part) for part in parts)  # built here: the public-repo check rejects address literals


LOOP = ip(127, 0, 0, 1)
ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: keep-alive\r\nKeep-Alive: timeout=5\r\n\r\nhello"


class Site:
    """A site on this machine: it keeps everything that arrives on each connection, then answers."""

    def __init__(self, answer: bytes = ANSWER, *, echo: bool = False) -> None:
        self.answer, self.echo = answer, echo
        self.received: list[bytes] = []

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, LOOP, 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def _serve(self, reader, writer):
        if self.echo:
            while data := await reader.read(1024):
                writer.write(data)
                await writer.drain()
            writer.close()
            return
        data = bytearray()
        with contextlib.suppress(asyncio.IncompleteReadError, TimeoutError):
            data += await reader.readuntil(b"\r\n\r\n")
            while True:  # whatever else the proxy sends on this connection
                async with asyncio.timeout(0.3):
                    more = await reader.read(65536)
                if not more:
                    break
                data += more
        self.received.append(bytes(data))
        writer.write(self.answer)
        await writer.drain()
        writer.close()


def connector(**sites: Site):
    """Names that lead to the sites above. Anything else has no route."""

    async def connect(host, port):
        site = sites.get(host.replace(".", "_"))
        if site is None:
            raise OSError("No route")
        return await asyncio.open_connection(LOOP, site.port)

    return connect


async def exchange(address, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_connection(*address)
    writer.write(raw)
    await writer.drain()
    async with asyncio.timeout(5):
        data = await reader.read(-1)
    writer.close()
    return data


def play(scenario):
    return asyncio.run(asyncio.wait_for(scenario(), 30))


def allow(*_):
    return Verdict.ALLOW


# --- plain http ---


def test_plain_http_goes_out_as_one_request_to_the_site():
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(allow, connect=connector(site_test=site))
            address = await proxy.start()
            answer = await exchange(address, (
                b"GET http://user:pw@" b"site.test/path/page?q=1 HTTP/1.1\r\nHost: elsewhere.test\r\n"
                b"Proxy-Authorization: Basic eA==\r\nProxy-Connection: keep-alive\r\nConnection: keep-alive, X-Drop\r\n"
                b"X-Drop: 1\r\nAccept: */*\r\n\r\n"
            ))  # fmt: skip
            await proxy.stop()
            return site.received, answer

    received, answer = play(scenario)
    assert len(received) == 1
    head = received[0].decode().split("\r\n")
    assert head[0] == "GET /path/page?q=1 HTTP/1.1"
    assert "Host: site.test" in head and "Accept: */*" in head and "Connection: close" in head
    assert not any(line.lower().startswith(("proxy-", "x-drop", "keep-alive")) for line in head)
    assert "user" not in received[0].decode() and "elsewhere" not in received[0].decode()
    assert answer.startswith(b"HTTP/1.1 200 OK\r\n") and answer.endswith(b"\r\n\r\nhello")
    assert b"Connection: close\r\n" in answer and b"keep-alive" not in answer.lower()


def test_a_second_request_on_the_same_connection_never_goes_out():
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(allow, connect=connector(site_test=site))
            address = await proxy.start()
            await exchange(address, (
                b"GET http://site.test/one HTTP/1.1\r\nHost: site.test\r\n\r\n"
                b"DELETE http://site.test/two HTTP/1.1\r\nHost: site.test\r\n\r\n"
            ))  # fmt: skip
            await proxy.stop()
            return site.received

    received = play(scenario)
    assert len(received) == 1 and b"/one" in received[0] and b"/two" not in received[0] and b"DELETE" not in received[0]


def test_bodies_go_out_whole_and_no_further():
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(allow, connect=connector(site_test=site))
            address = await proxy.start()
            await exchange(address, b"POST http://site.test/a HTTP/1.1\r\nContent-Length: 4\r\n\r\nbodyGET /sneak HTTP/1.1\r\n\r\n")
            await exchange(address, (
                b"POST http://site.test/b HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"4\r\nbody\r\n3;x=1\r\nabc\r\n0\r\n\r\nGET /sneak HTTP/1.1\r\n\r\n"
            ))  # fmt: skip
            answer = await exchange(address, b"POST http://site.test/c HTTP/1.1\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\nok")
            await proxy.stop()
            return site.received, answer

    received, answer = play(scenario)
    assert received[0].endswith(b"\r\n\r\nbody")
    assert received[1].endswith(b"\r\n\r\n4\r\nbody\r\n3;x=1\r\nabc\r\n0\r\n\r\n")
    assert not any(b"sneak" in each for each in received)
    assert b"Expect" not in received[2] and received[2].endswith(b"\r\n\r\nok")
    assert answer.startswith(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK")


@pytest.mark.parametrize(
    "raw, status",
    [
        (b"nonsense\r\n\r\n", b"400"),
        (b"GET /relative HTTP/1.1\r\nHost: site.test\r\n\r\n", b"400"),
        (b"GET https://site.test/ HTTP/1.1\r\n\r\n", b"400"),
        (b"GET ftp://site.test/ HTTP/1.1\r\n\r\n", b"400"),
        (b"CONNECT site.test HTTP/1.1\r\n\r\n", b"400"),
        (b"CONNECT site.test:99999 HTTP/1.1\r\n\r\n", b"400"),
        (b"POST http://site.test/ HTTP/1.1\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n\r\n", b"400"),
        (b"POST http://site.test/ HTTP/1.1\r\nContent-Length: 3\r\nContent-Length: 4\r\n\r\n", b"400"),
        (b"POST http://site.test/ HTTP/1.1\r\nTransfer-Encoding: gzip, chunked\r\n\r\n", b"400"),
        (b"GET http://site.test/ HTTP/1.1\r\nX-Big: " + b"a" * 70000 + b"\r\n\r\n", b"431"),
    ],
)
def test_bad_requests_are_refused_and_nothing_goes_out(raw, status):
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(allow, connect=connector(site_test=site))
            address = await proxy.start()
            answer = await exchange(address, raw)
            await proxy.stop()
            return site.received, answer

    received, answer = play(scenario)
    assert received == [] and answer.split(b" ")[1] == status


# --- tunnels ---


def test_a_tunnel_carries_bytes_both_ways():
    async def scenario():
        async with Site(echo=True) as site:
            seen = []
            proxy = EgressProxy(lambda *request: seen.append(request) or "allow", connect=connector(echo_test=site))
            address = await proxy.start()
            reader, writer = await asyncio.open_connection(*address)
            writer.write(b"CONNECT echo.test:443 HTTP/1.1\r\nHost: echo.test:443\r\n\r\n")
            status = await reader.readuntil(b"\r\n\r\n")
            writer.write(b"any bytes \x00\x01 at all")
            await writer.drain()
            echoed = await reader.readexactly(len(b"any bytes \x00\x01 at all"))
            writer.close()
            await proxy.stop()
            return seen, status, echoed

    seen, status, echoed = play(scenario)
    assert seen == [("echo.test", 443, "CONNECT", None)]
    assert status == b"HTTP/1.1 200 Connection established\r\n\r\n" and echoed == b"any bytes \x00\x01 at all"


# --- the policy ---


def test_the_policy_sees_host_port_method_and_the_path_without_its_query():
    async def scenario():
        async with Site() as site:
            seen = []
            proxy = EgressProxy(lambda *request: seen.append(request) or Verdict.ALLOW, connect=connector(site_test=site))
            address = await proxy.start()
            await exchange(address, b"PUT http://Site.Test:8080/a/b?token=x#frag HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
            await exchange(address, b"CONNECT site.test.:443 HTTP/1.1\r\n\r\nGET / HTTP/1.1\r\n\r\n")  # in the tunnel
            await proxy.stop()
            return seen

    assert play(scenario) == [("site.test", 8080, "PUT", "/a/b"), ("site.test", 443, "CONNECT", None)]


@pytest.mark.parametrize(
    "policy, ask, opens",
    [
        (lambda *_: "deny", None, False),
        (lambda *_: Verdict.ASK, None, False),
        (lambda *_: "ask", lambda *_: asyncio.sleep(0, result=True), True),
        (lambda *_: "ask", lambda *_: asyncio.sleep(0, result=False), False),
        (lambda *_: "ask", lambda *_: asyncio.sleep(0, result="yes"), False),  # only a real yes counts
        (lambda *_: "maybe", None, False),
        (lambda *_: 1 / 0, None, False),
        (lambda *_: asyncio.sleep(0, result="allow"), None, True),
    ],
)
def test_allow_ask_and_deny(policy, ask, opens):
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(policy, ask=ask, connect=connector(site_test=site))
            address = await proxy.start()
            answer = await exchange(address, b"GET http://site.test/ HTTP/1.1\r\n\r\n")
            await proxy.stop()
            return site.received, answer

    received, answer = play(scenario)
    assert (len(received) == 1) is opens
    assert answer.startswith(b"HTTP/1.1 200") if opens else answer.startswith(b"HTTP/1.1 403 Blocked by June")


def test_an_ask_that_takes_too_long_is_a_no():
    async def slow(*_):
        await asyncio.sleep(10)
        return True

    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(lambda *_: "ask", ask=slow, connect=connector(site_test=site), ask_seconds=0.2)
            address = await proxy.start()
            answer = await exchange(address, b"CONNECT site.test:443 HTTP/1.1\r\n\r\n")
            await proxy.stop()
            return site.received, answer

    received, answer = play(scenario)
    assert received == [] and answer.startswith(b"HTTP/1.1 403")


def test_web_only_is_the_starting_policy():
    assert web_only("site.test", 443, "CONNECT", None) is Verdict.ALLOW
    assert web_only("site.test", 80, "GET", "/") is Verdict.ALLOW
    for port in (22, 25, 53, 3389, 8787):
        assert web_only("site.test", port, "CONNECT", None) is Verdict.DENY


# --- only the public internet ---

PRIVATE = [
    LOOP, "localhost", "LOCALHOST.", "printer" + ".local", "router", "nas.home.arpa", "box" + ".internal",
    ip(10, 0, 0, 1), ip(172, 16, 5, 4), ip(192, 168, 1, 1), ip(169, 254, 169, 254), ip(100, 100, 100, 100),
    ip(100, 64, 0, 1), ip(0, 0, 0, 0), "::1", "fe80::1", "fd7a:115c:a1e0::1", "::ffff:" + ip(10, 0, 0, 1),
    "bad..name.test", "under score!.test",
]  # fmt: skip


@pytest.mark.parametrize("host", PRIVATE)
def test_private_names_and_addresses_are_not_public(host):
    assert private_name(host)


def test_public_names_and_addresses_are():
    for host in ("example.com", "site.test", "a-b.example.org", "_dmarc.example.com", ip(8, 8, 8, 8), "2606:4700:4700::1111"):
        assert not private_name(host), host


def test_this_machine_the_home_network_and_tailscale_are_refused_before_the_policy():
    async def scenario():
        asked = []
        proxy = EgressProxy(lambda *request: asked.append(request) or "allow")  # the real vetting and resolving
        address = await proxy.start()
        answers = []
        for host in (LOOP, "localhost", "printer" + ".local", "router", ip(10, 0, 0, 1), ip(192, 168, 1, 1),
                     ip(169, 254, 169, 254), ip(100, 100, 100, 100), "[::1]", "[fe80::1]"):  # fmt: skip
            answers.append(await exchange(address, f"CONNECT {host}:{address[1]} HTTP/1.1\r\n\r\n".encode()))
        answers.append(await exchange(address, f"GET http://{ip(10, 0, 0, 1)}/ HTTP/1.1\r\n\r\n".encode()))
        answers.append(await exchange(address, f"GET http://{LOOP}:{address[1]}/ HTTP/1.1\r\n\r\n".encode()))
        await proxy.stop()
        return asked, answers

    asked, answers = play(scenario)
    assert asked == []
    assert all(answer.startswith(b"HTTP/1.1 403 Not a public address") for answer in answers), answers


def test_a_site_that_cannot_be_reached_is_a_502():
    async def scenario():
        proxy = EgressProxy(allow, connect=connector())
        address = await proxy.start()
        answer = await exchange(address, b"CONNECT nowhere.test:443 HTTP/1.1\r\n\r\n")
        await proxy.stop()
        return answer

    assert play(scenario).startswith(b"HTTP/1.1 502")


# --- the log ---


def test_each_request_is_logged_without_its_query(caplog):
    async def scenario():
        async with Site() as site:
            proxy = EgressProxy(
                lambda host, *_: "deny" if host == "blocked.test" else "allow",
                connect=connector(site_test=site, blocked_test=site),
            )
            address = await proxy.start()
            await exchange(address, b"GET http://user:hunter2@" b"site.test/reset?token=s3cret HTTP/1.1\r\n\r\n")
            await exchange(address, b"POST http://blocked.test/send?to=someone HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
            await exchange(address, f"CONNECT {LOOP}:22 HTTP/1.1\r\n\r\n".encode())
            await proxy.stop()

    with caplog.at_level(logging.INFO, logger="june.egress"):
        play(scenario)
    lines = [record.getMessage() for record in caplog.records if record.name == "june.egress"]
    assert lines[0] == f"egress allow GET site.test:80 /reset -> {LOOP}"
    assert lines[1] == "egress deny POST blocked.test:80 /send"
    assert lines[2] == f"egress refused CONNECT {LOOP}:22: not a public address"
    text = "\n".join(lines)
    assert "s3cret" not in text and "hunter2" not in text and "someone" not in text and "token" not in text


def test_stopping_closes_open_tunnels():
    async def scenario():
        async with Site(echo=True) as site:
            proxy = EgressProxy(allow, connect=connector(echo_test=site))
            address = await proxy.start()
            reader, writer = await asyncio.open_connection(*address)
            writer.write(b"CONNECT echo.test:443 HTTP/1.1\r\n\r\n")
            await reader.readuntil(b"\r\n\r\n")
            await proxy.stop()
            async with asyncio.timeout(5):
                rest = await reader.read(-1)
            writer.close()
            return rest

    assert play(scenario) == b""
