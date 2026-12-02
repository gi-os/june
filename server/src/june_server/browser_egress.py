"""June's browser reaches the public internet only.

Chromium goes through this SOCKS5 proxy on the loopback address, and it opens
connections only to public addresses: never to the home network (the router,
the GPU box, other devices), never to this machine (June's own API). A page
can't use June's browser to reach what's behind the firewall.
"""

import asyncio
import contextlib
import ipaddress
import socket

_IPV6_TRANSLATION = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _public(host: str) -> bool:
    address = ipaddress.ip_address(host)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return _public(str(address.ipv4_mapped))
        if address.sixtofour or address.teredo or any(address in net for net in _IPV6_TRANSLATION):
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


async def _connect(host: str, port: int):
    loop = asyncio.get_running_loop()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        host = host.rstrip(".") + "."
    addresses = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for family, kind, proto, _, destination in addresses:
        if not _public(destination[0]):
            continue
        with contextlib.suppress(OSError):
            sock = socket.socket(family, kind, proto)
            sock.setblocking(False)
            try:
                # Connect to this vetted address, not to the name a second time.
                await loop.sock_connect(sock, destination)
                return await asyncio.open_connection(sock=sock)
            except BaseException:
                sock.close()
                raise
    raise OSError("No reachable public address")


async def _relay(reader, writer) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


class BrowserEgress:
    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task] = set()

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        return f"socks5://127.0.0.1:{port}"

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            server.close()
        connections = tuple(self._connections)
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        if server:
            await server.wait_closed()

    def _accept(self, client, writer) -> None:
        if self._server is None:
            writer.close()
            return
        task = asyncio.create_task(self._serve(client, writer))
        self._connections.add(task)
        task.add_done_callback(self._connections.discard)

    async def _serve(self, client, writer) -> None:
        upstream = None
        try:
            async with asyncio.timeout(10):
                version, count = await client.readexactly(2)
                if version != 5 or 0 not in await client.readexactly(count):
                    return
                writer.write(bytes((5, 0)))
                await writer.drain()
                version, command, reserved, address_type = await client.readexactly(4)
                if (version, command, reserved) != (5, 1, 0):
                    return
                if address_type == 3:
                    size = (await client.readexactly(1))[0]
                    host = (await client.readexactly(size)).decode("ascii")
                elif address_type in (1, 4):
                    host = str(ipaddress.ip_address(await client.readexactly(4 if address_type == 1 else 16)))
                else:
                    return
                if (not host or host.lower().rstrip(".").endswith((".local", ".localhost", ".internal", ".home.arpa"))
                        or ("." not in host and ":" not in host)):
                    return
                port = int.from_bytes(await client.readexactly(2))
                try:
                    remote, upstream = await _connect(host, port)
                except OSError:
                    writer.write(bytes((5, 2, 0, 1, 0, 0, 0, 0, 0, 0)))
                    await writer.drain()
                    return
                writer.write(bytes((5, 0, 0, 1, 0, 0, 0, 0, 0, 0)))
                await writer.drain()
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(_relay(client, upstream))
                tasks.create_task(_relay(remote, writer))
        except (OSError, ValueError, asyncio.IncompleteReadError, ExceptionGroup):
            pass
        finally:
            writer.close()
            if upstream:
                upstream.close()
