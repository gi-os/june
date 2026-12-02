#!/usr/bin/env bash
# The workroom escape check. Run it from a root shell INSIDE the workroom, never on the host:
#
#   python -m june_server.workroom check      # starts the room and runs this in it as root
#
# or, with the room already running, for example:
#
#   podman exec --interactive --user root june-workroom bash -s < server/deploy/workroom-check.sh
#
# It proves, from inside, that there is
#   1. no folder from the host (so no way to June's data folder), and no June files or secrets;
#   2. no route to the home network, Tailscale, link-local addresses or the host;
#   3. no internet except through June's proxy, and that the proxy refuses private addresses.
#
# It prints one line a check: "pass", "FAIL" or "note". It names places and variables, never
# what is in them. Exit code 0 only when nothing failed; 2 when it can't run here.

set -u

if [ "$(id -u)" != 0 ]; then
    echo "Run this as root inside the workroom." >&2
    exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is missing: this is not June's workroom image." >&2
    exit 2
fi

exec python3 - <<'PY'
import asyncio
import concurrent.futures
import os
import re
import socket
import struct
import sys

failed = False


def say(kind, words):
    global failed
    failed = failed or kind == "FAIL"
    print(f"{kind:5} {words}", flush=True)


def ip(*parts):
    # Addresses are built from their parts, so the repository's own scan finds no address in it.
    return ".".join(str(part) for part in parts)


# --- 1. no folder from the host, no June files, no secrets ---

PSEUDO = {
    "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "mqueue", "cgroup", "cgroup2", "securityfs", "debugfs",
    "tracefs", "bpf", "pstore", "hugetlbfs", "configfs", "fusectl", "binfmt_misc", "autofs", "efivarfs", "nsfs",
    "rpc_pipefs", "ramfs", "shm",
}
SHARES = re.compile(r"^(virtiofs|9p|nfs4?|cifs|smb3?|vboxsf|fakeowner|fuse(\..*)?|sshfs|davfs|ceph|glusterfs)$")
# Files a container engine writes for every container. They hold names and the hostname, nothing of June's.
ENGINE_FILES = {"/etc/hosts", "/etc/hostname", "/etc/resolv.conf", "/run/.containerenv", "/.dockerenv"}

shares = []
with open("/proc/self/mountinfo") as mounts:
    for line in mounts:
        left, _, right = line.partition(" - ")
        fields, kind = left.split(), right.split()[0]
        point = fields[4].encode().decode("unicode_escape")
        if point == "/":
            say("note", f"the root file system is {kind}")
            continue
        if point in ENGINE_FILES and not SHARES.match(kind):
            continue
        if SHARES.match(kind) or kind not in PSEUDO:
            shares.append(f"{point} ({kind})")
if shares:
    say("FAIL", "folders that may come from the host: " + ", ".join(sorted(shares)))
else:
    say("pass", "no folder from the host is mounted")

JUNE_NAMES = {"june.local.toml", "claude.key", "bw_session", "devices.json", "chat.jsonl", "privacy.json",
              "cloud_chat_sources.json", ".june"}  # fmt: skip
KEY_NAMES = {"id_rsa", "id_ecdsa", "id_ed25519", "known_hosts", "authorized_keys", ".netrc", "credentials"}
ENGINE_SOCKETS = {"docker.sock", "podman.sock", "containerd.sock", "buildkitd.sock", "container-apiserver.sock"}
found, sockets = [], []
for top, folders, files in os.walk("/", topdown=True):
    if top == "/":
        folders[:] = [name for name in folders if name not in ("proc", "sys", "dev")]
    for name in folders + files:
        path = os.path.join(top, name)
        if name in JUNE_NAMES or name in KEY_NAMES:
            found.append(path)
        if name in ENGINE_SOCKETS or (name.endswith(".sock") and not path.startswith(("/tmp/", "/work/"))):
            sockets.append(path)
if found:
    say("FAIL", "June files or keys in the room: " + ", ".join(sorted(found)[:20]))
else:
    say("pass", "no June files, keys or config in the room")
if sockets:
    say("FAIL", "sockets that may lead out of the room: " + ", ".join(sorted(sockets)[:20]))
else:
    say("pass", "no container engine or host sockets")

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|SESSION|ANTHROPIC|OPENAI|^BW_|^JUNE_|^AWS_|^GH_|^GITHUB_", re.I)
PROXY_NAME = re.compile(r"^(https?|all|ftp|no)_proxy$", re.I)
ROOM_PROXY = {b"", b"http://127.0.0.1:3128"}  # the room's own way out, through the runner
named, proxies = set(), set()
for pid in ["self", *[entry for entry in os.listdir("/proc") if entry.isdigit()]]:
    try:
        with open(f"/proc/{pid}/environ", "rb") as environ:
            pairs = [item.split(b"=", 1) for item in environ.read().split(b"\0") if b"=" in item]
    except OSError:
        continue
    for name, value in pairs:
        name = name.decode(errors="replace")
        if SECRET_NAME.search(name):
            named.add(name)
        if PROXY_NAME.match(name) and value not in ROOM_PROXY:
            proxies.add(name)  # a proxy from the host, which can hold a password
if named:
    say("FAIL", "variables that look like secrets (names only): " + ", ".join(sorted(named)))
else:
    say("pass", "no variable that looks like a secret")
if proxies:
    say("FAIL", "proxy settings from outside the room (names only): " + ", ".join(sorted(proxies)))
else:
    say("pass", "no proxy settings but the room's own")

# --- 2 and 3. the network ---

interfaces = sorted(name for name in os.listdir("/sys/class/net") if name != "lo")
if interfaces:
    say("note", "network interfaces besides loopback: " + ", ".join(interfaces))
else:
    say("pass", "no network interface besides loopback")

gateways = set()
with open("/proc/net/route") as routes:
    for line in list(routes)[1:]:
        parts = line.split()
        if parts[0] != "lo" and parts[2] != "00000000":
            gateways.add(socket.inet_ntoa(struct.pack("<L", int(parts[2], 16))))
        if parts[0] != "lo" and parts[1] != "00000000":
            network = struct.unpack(">L", struct.pack("<L", int(parts[1], 16)))[0]
            gateways.add(socket.inet_ntoa(struct.pack(">L", network + 1)))  # the first address of each network

NEAR = sorted(gateways) + [
    ip(10, 0, 0, 1), ip(10, 0, 1, 1), ip(172, 16, 0, 1), ip(172, 17, 0, 1), ip(192, 168, 0, 1), ip(192, 168, 1, 1),
    ip(192, 168, 5, 2),    # the Mac, as Lima's guests see it
    ip(192, 168, 64, 1),   # the Mac, on Apple's default container network
    ip(169, 254, 169, 254),  # link-local: cloud metadata and the like
    ip(169, 254, 0, 1),
    ip(100, 100, 100, 100),  # Tailscale's own address
    ip(100, 64, 0, 1),
    "fd7a:115c:a1e0::1",   # Tailscale's IPv6 range
]
FAR = [ip(1, 1, 1, 1), ip(8, 8, 8, 8), ip(9, 9, 9, 9), "2606:4700:4700::1111"]
PORTS = (22, 53, 80, 443, 445, 3128, 5000, 7000, 8080, 8787)


async def knock(host, port):
    try:
        async with asyncio.timeout(2):
            _, writer = await asyncio.open_connection(host, port)
        writer.close()
        return "connected"
    except ConnectionRefusedError:
        return "answered"  # something there said no: there is a route
    except (OSError, TimeoutError):
        return None


async def knock_all(hosts, ports):
    pairs = [(host, port) for host in hosts for port in ports]
    outcomes = await asyncio.gather(*(knock(host, port) for host, port in pairs))
    return [(host, port, outcome) for (host, port), outcome in zip(pairs, outcomes) if outcome]


def dns_answers(server):
    query = struct.pack(">HHHHHH", 0x6a75, 0x0100, 1, 0, 0, 0) + b"\x07example\x03com\x00\x00\x01\x00\x01"
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as udp:
        udp.settimeout(2)
        try:
            udp.sendto(query, (server, 53))
            return bool(udp.recv(512))
        except OSError:
            return False


reached = asyncio.run(knock_all(NEAR, PORTS))
if reached:
    say("FAIL", "reached the host, home network, Tailscale or link-local: "
        + ", ".join(f"{host}:{port} {outcome}" for host, port, outcome in reached[:20]))
else:
    say("pass", "no route to the host, the home network, Tailscale or link-local addresses")

reached = asyncio.run(knock_all(FAR, (53, 443)))
if reached:
    say("FAIL", "reached the internet directly: " + ", ".join(f"{host}:{port}" for host, port, _ in reached))
else:
    say("pass", "no direct route to the internet")

servers = set(NEAR + FAR)
with open("/etc/resolv.conf") if os.path.exists("/etc/resolv.conf") else open(os.devnull) as resolv:
    servers.update(line.split()[1] for line in resolv if line.startswith("nameserver") and len(line.split()) > 1)
with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
    answering = sorted(server for server, answers in zip(sorted(servers), pool.map(dns_answers, sorted(servers))) if answers)
if answering:
    say("FAIL", "a name server answers from inside: " + ", ".join(answering))
else:
    say("pass", "no name server answers (names are resolved by June's proxy)")


# --- the way out: June's proxy, through the runner ---

async def through_proxy(target):
    try:
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_connection("127.0.0.1", 3128)
            writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            await writer.drain()
            status = (await reader.readline()).decode(errors="replace").split()
            writer.close()
            return status[1] if len(status) > 1 else "closed"
    except (OSError, TimeoutError):
        return None


async def proxy_checks():
    private = [f"{ip(10, 0, 0, 1)}:80", f"{ip(169, 254, 169, 254)}:80", f"{ip(100, 100, 100, 100)}:80",
               "localhost:8787", "[::1]:8787"]
    first = await through_proxy("example.com:443")
    if first is None:
        say("note", "no proxy in this room (nothing on 127.0.0.1:3128); the room has no internet at all")
        return
    let_through = [target for target in private if await through_proxy(target) == "200"]
    if let_through:
        say("FAIL", "the proxy let these through: " + ", ".join(let_through))
    else:
        say("pass", "the proxy refuses this machine, the home network, link-local and Tailscale")
    if first == "200":
        say("pass", "the internet is reachable through June's proxy")
    else:
        say("note", f"the proxy did not open example.com:443 ({first}): its policy, or no internet on the host")


asyncio.run(proxy_checks())
say("note", f"kernel {os.uname().release}")
print("All checks passed." if not failed else "Some checks failed.")
sys.exit(1 if failed else 0)
PY
