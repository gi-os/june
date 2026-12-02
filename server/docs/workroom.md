# The workroom

A small Linux machine where June's hands will work: her shell commands, her browser and the programs behind her tools. June's core (the gate, the secrets, the wiki, the paired devices) stays on the home server. From inside the workroom there are no secrets, no folders from the server, no home network, and the internet only through a proxy that the core runs.

This step builds the room and proves it is tight. Nothing runs in it yet: `run_command`, Chromium, MCP programs and apps move in later (see the end).

Code: [`workroom.py`](../src/june_server/workroom.py) (the interface and the back ends), [`egress.py`](../src/june_server/egress.py) (the proxy), [`workroom/`](../workroom) (the image and its runner), [`deploy/workroom-check.sh`](../deploy/workroom-check.sh) (the escape check).

## Why a VM

Meta's Muse keeps its agent in a container, with its gate and credential store outside the container but inside the same VM. In November 2026 researchers broke it through the browser: the container shares a kernel with the rest of the VM, so one kernel bug reached the secrets. June puts a hypervisor in that spot. The hands run on one kernel, the secrets and the gate on another.

```
home server (macOS or Linux)                      workroom (Linux, its own kernel)
┌─────────────────────────────────┐               ┌──────────────────────────────┐
│ June's core                      │  stdin/stdout │ june-runner (user june)      │
│  Workroom ──────────────────────────────────────►  run · put · get             │
│     ▲                            │   one channel │  127.0.0.1:3128 ◄── curl,    │
│     │ each stream from the room  │◄──────────────── Chromium, pip, ...         │
│     ▼                            │               │                              │
│  EgressProxy ── policy(host, port, method, path) │ no network device of its own │
│     │  public addresses only     │               │ no folders from the server   │
└─────┼────────────────────────────┘               └──────────────────────────────┘
      ▼
   internet
```

## The channel

The room is started with its back end's `run --interactive`. The runner inside ([`june_runner.py`](../workroom/june_runner.py), standard library only) reads requests from standard input and writes answers to standard output, one JSON object a line:

- `run`: a command (a list of words) in a folder under `/work`, with a time limit. It runs in a new session, so the whole group is stopped at the limit. The last 1 MB of each output is kept. Commands get a clean environment: `PATH`, `HOME`, `LANG`, where Playwright's Chromium is, and the proxy variables, nothing of the server's.
- `put` and `get`: files under `/work`, up to 64 MB. Paths can't leave the work folder, by their words or by a link.
- streams: the runner listens on `127.0.0.1:3128` inside the room. Each connection there is carried over the same channel to the core, which hands it to the proxy. `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` point there, so `curl`, `pip`, `git` and Chromium use it without being told.

So the room needs no network at all: the only way in or out is the channel, and the core only ever connects a stream to its own proxy. The core treats everything the room sends as hostile: lines have a size limit, every field is checked, streams are capped at 256, and a reply it can't read is an error for that request, never a crash.

```python
from june_server.egress import EgressProxy, web_only
from june_server.workroom import Workroom

proxy = EgressProxy(web_only)
room = Workroom.pick(egress=await proxy.start())   # raises WorkroomUnavailable when there is no back end
await room.start()
result = await room.run(["git", "clone", "https://example.com/repo.git"], cwd="jobs/1", timeout=120)
await room.put("jobs/1/notes.txt", b"...")
data = await room.get("jobs/1/repo/README.md")
room.status()   # Status(backend="container", running=True, isolation="vm", network="host-only", egress=True, detail=...)
await room.stop()
```

## Back ends

Chosen at start-up, the first one installed here. `pick_backend("podman")` asks for one by name. When none is installed, `pick_backend` raises `WorkroomUnavailable` with one plain sentence, and the caller decides what to do (today: keep running commands the old way).

| Back end | Where | Kernel | Network | Notes |
|---|---|---|---|---|
| `container` | Apple's `container` tool, macOS 26 or later, Apple silicon | Its own: one lightweight VM per container | Host-only (see below) | The best fit on a Mac. |
| `lima` | Lima 2, any Mac | Its own: a Linux VM | None for the room | The room is a rootless container (`nerdctl`) inside a VM made from Lima's own default template. The VM sees no folder from the Mac, forwards no ports to it, gets none of its proxy settings, and has at most 4 CPUs, 4 GiB of memory and a 20 GiB disk. |
| `podman` | Podman, Linux | gVisor's when `runsc` is installed, else the server's | None | `--cap-drop ALL`, `no-new-privileges`, a process and memory cap, no log of the channel, and none of the server's proxy settings (they can hold a password). |
| `fake` | This machine | The server's | The server's | The runner as a plain program in a temporary folder. No walls at all: for tests. |

What each one gives, plainly:

- **Apple's `container`** runs each container as its own small VM, so a kernel bug in the room stays in the room. Its documentation has no network-less mode yet, so the room gets a host-only network of its own (`container network create --internal june-workroom`) and no DNS. That network has no internet and no home network, but the room can reach this Mac's own address on it, so anything on the Mac that listens on all addresses (June on `0.0.0.0`, Remote Login, the AirPlay receiver) answers. **The escape check fails while that is so.** Two ways to close it: start the room with `AppleContainer(network="none")` once `container run --help` lists a none network, or block the room's network on the Mac with a `pf` rule (needs an admin once). Until then this back end is not tight.
- **Lima** gives a second kernel between the room and the Mac, and the room itself has no network. This is the one back end that has run for real (Lima 2.3 on macOS 27, an Ubuntu 26.10 guest with Linux 7.3): the escape check passes inside the room. Run one level out, as root in the VM itself, where a container escape would land, the same check fails: the VM reaches the Mac (two of its ports accept a connection), the internet directly, and name servers. So on Lima the network wall is the container's alone. Use it until Apple's tool can run here.
- Lima's SSH runs over its usual port forward, not over vsock: on the first try (Lima 2.3, macOS 27) the vsock forwarder fell into a loop that wrote about 5 GB of the same error line to its log in a quarter of an hour.
- **Podman** without gVisor is a container on the server's own kernel, the setup that failed for Muse. With gVisor the room talks to a kernel written in user space instead of the server's. A microVM runtime (Kata or Firecracker) would give a real second kernel on Linux; that is not done.

The image is the same for all three ([`Containerfile`](../workroom/Containerfile)): Debian 13 slim, Python, `tini`, `curl`, `git`, and Chromium with its libraries through Playwright at the version in `uv.lock`. The runner runs as the user `june` (uid 1000) in `/work`. No program in the image is set-user-ID, so nothing in it can make a user root.

## Try it

On a machine with one of the back ends installed:

```bash
cd server && uv run python -m june_server.workroom status
```

```bash
cd server && uv run python -m june_server.workroom build
```

```bash
cd server && uv run python -m june_server.workroom check
```

```bash
cd server && uv run python -m june_server.workroom run -- curl -sI https://example.com
```

`build` takes a few minutes the first time (Chromium): on Lima, about 3 minutes to make and start the VM and 11 to build the image, which is 2.1 GB unpacked. The VM's disk then holds about 7 GB and Lima's download cache about 4 GB. `check` and `run` start a proxy with the `web_only` policy and a room, and stop both when done. `--backend lima` picks one. With Apple's tool, run `container system start` once first.

The test that builds a real room and runs the check in it is off by default, because it needs one of these tools installed:

```bash
cd server && JUNE_WORKROOM_REAL=1 uv run pytest tests/test_workroom.py -k real
```

## The escape check

[`deploy/workroom-check.sh`](../deploy/workroom-check.sh) runs from a root shell inside the room (`python -m june_server.workroom check` does that through the back end's `exec --user root`). It refuses to run as any other user, so it never probes the server's own network by mistake. It prints one line a check, names places and variable names but never what is in them, and exits 0 only when everything holds:

1. **No folder from the server.** No mount of a host-sharing kind (virtiofs, 9p, NFS, SMB, FUSE and friends) and nothing mounted besides the root, the kernel's own file systems and the few files a container engine writes (`/etc/hosts`, `/etc/resolv.conf`).
2. **No June files or secrets.** No `june.local.toml`, `claude.key`, `bw_session`, `devices.json`, chat log or SSH keys anywhere in the room; no container engine socket; no variable in any process whose name looks like a key, token or password; no proxy setting but the room's own.
3. **No route out.** Connections to the room's own gateways, the usual home router addresses, the Mac as Lima and Apple's tool see it, link-local (cloud metadata), Tailscale (both ranges) and well-known public addresses all fail, on the usual ports. A host that answers "refused" counts as reachable. No name server answers from inside.
4. **The proxy is the only way, and it is careful.** If the proxy is there, it refuses this machine, the home network, link-local and Tailscale addresses, and (when the host has internet) opens a public site.

Root in the room has no capabilities (`--cap-drop ALL`), so the check tests what a broken-into room can reach, not what a kernel exploit could do inside its own VM. The VM's walls are the back end's job; the check proves what they let through.

## The proxy

[`egress.py`](../src/june_server/egress.py) is an HTTP forward proxy on `127.0.0.1` of the server, grown from the browser's SOCKS proxy ([`browser_egress.py`](../src/june_server/browser_egress.py)) and sharing its address vetting. For each request it:

1. reads where it goes: `CONNECT host:port` (https and other tunnels), or a full `http://` address;
2. refuses names that only mean something at home (`.local`, `.lan`, `.home.arpa`, `.internal`, a single word, `localhost`) and addresses that aren't public: loopback, private ranges (10/8, 172.16/12, 192.168/16), link-local, Tailscale's 100.64/10 and its IPv6 range, and the IPv6 forms that wrap them;
3. asks the policy: `policy(host, port, method, path)` returns `allow`, `ask` or `deny` (plain or async). The path has no query. A tunnel is `CONNECT` with no path. `ask` goes to the `ask` callback, which has two minutes to say yes; with no callback, or a callback that fails, it is a no. A policy that fails is a no;
4. resolves the name itself and connects only to an address it vetted, so a name that points home at the last moment gets nowhere;
5. logs one line, `egress allow GET example.com:80 /path -> <address>`, with no query and no user name or password from the address.

A plain http request is one request: the proxy rewrites it to the site's form, sets `Host` from the address it vetted, drops the proxy's own headers, sends exactly the body the headers announce (by length or in chunks), asks the site to close after its answer, and reads nothing more from the client. A second request on the same connection never reaches the site without going through the policy.

`web_only` (public addresses on ports 80 and 443) is the starting policy. The gate plugs in as the policy later: it knows the task, whether it read outside text, and what the owner approved.

What the proxy can't see: inside a tunnel it sees only bytes, so for https the policy decides on the host and port, not on the path or the body, and a site can serve another site's name inside TLS (domain fronting). Reading inside https would need a certificate the room trusts; that is a later decision.

## Apps in the workroom

Apps (contract 0.9, `server/apps`) run today in the macOS sandbox (`sandbox.app_profile`): `app.py` gets `{state, data, today, action, values}` on standard input and prints `{blocks, state, summary, message}`, with no network, no files outside its folder, about 10 seconds and 500 KB of output. The workroom can host the same runs without changing the app protocol:

- Run apps in a **second room with no proxy** (`Workroom(backend)` with `egress=None`), so an app has no way out at all, whatever a policy says.
- One folder per app: `put("apps/app_xxxxxxxx/app.py", code)` and the input as `in.json`, then `run(["sh", "-c", "python3 app.py < in.json"], cwd="apps/app_xxxxxxxx", timeout=10)`. The apps service checks the output as it does now; the runner already caps it.
- In Linux the runner can set the limits Seatbelt can't (`prlimit --as`), so the memory cap that macOS doesn't enforce becomes real.
- The data an app reads goes into the room only for that run and is removed after (`run(["rm", "in.json"])`), since the room keeps no secrets.

## Not done yet

- **Nothing runs in the room yet.** Moving `run_command` (`commands.py`), Chromium (`browser.py`), MCP programs and apps in is the next step, in its own pull request. Chromium will run in the room and be driven from the core over its debugging port; that needs a stream from the core into the room (the reverse of today's streams), a small addition to the runner.
- **The gate as the policy.** Today the proxy takes any callback; wiring the gate in is M1's work.
- **Apple's back end isn't tight** while its network is host-only (see above).
- **Only Lima has run for real.** On Lima the image builds, the room starts, the real-room test passes and the escape check passes inside the room. Apple's `container` and Podman are tested only by the commands they would run: neither is installed on the machine this was built on.
- **The channel has no flow control per stream.** A slow reader inside the room slows the other streams for a moment. Fine for one browser and a few commands.
- **The base image is pinned by tag**, not by digest, and Chromium updates only when the image is rebuilt.
- `june doctor` doesn't run the escape check yet.
