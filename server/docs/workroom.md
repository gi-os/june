# The workroom

A small Linux machine where June's hands work: the commands the owner approves, her browser and the programs behind her tools. June's core (the gate, the secrets, the wiki, the paired devices) stays on the home server. From inside the workroom there are no secrets, no folders from the server, no home network, and the internet only through a proxy the core runs, where the gate decides every request.

Code: [`rooms.py`](../src/june_server/rooms.py) (which hand runs where, the gate as the proxy's policy, the workspace in and out), [`workroom.py`](../src/june_server/workroom.py) (one room and its back ends), [`egress.py`](../src/june_server/egress.py) (the proxy), [`workroom/`](../workroom) (the image and its runner), [`deploy/workroom-check.sh`](../deploy/workroom-check.sh) (the escape check).

## Why a VM

Meta's Muse keeps its agent in a container, with its gate and credential store outside the container but inside the same VM. In November 2026 researchers broke it through the browser: the container shares a kernel with the rest of the VM, so one kernel bug reached the secrets. June puts a hypervisor in that spot. The hands run on one kernel, the secrets and the gate on another.

## What runs where

| Hand | With a workroom | Without one (`auto`, or `never`) |
|---|---|---|
| A command the owner approved (`command.run`) | The `commands` room | The command sandbox (Seatbelt or bubblewrap), no network |
| A read-only basic (`ls`, `cat`, `df`, `ps`, `uptime`, local `git status`, `git add`, `git commit`) | Here, as before | Here |
| June's browser | Chromium in the `browser` room | Chromium here, behind its SOCKS proxy (`browser_egress.py`) |
| A tool server June starts (MCP over stdio) | Its own room, `tool-<name>` | A program here |
| A tool server June reaches (MCP over https) | From here, through the proxy and the gate | From here, directly |
| A tool server on this machine (`http://` to loopback) | From here, directly | From here, directly |

The read-only basics stay here on purpose: they run with no shell and are checked word by word, some are about the server itself (`uptime`, `df`, `ps`), and running them here costs nothing.

```
home server (macOS or Linux)                               workroom: rooms, each with its own channel
┌──────────────────────────────────────────┐               ┌──────────────────────────────────────┐
│ June's core                               │  stdin/stdout │ commands   june-runner · sh · curl … │
│  Rooms ── Workroom("commands") ──────────────────────────► (workspace copied in and back)       │
│        ── Workroom("browser") ───────────────────────────► browser    Chromium on fds 3 and 4   │
│        ── Workroom("tool-notes") ────────────────────────► tool-notes the tool's program        │
│                                           │               │                                      │
│  EgressProxy ◄── each stream, named by    │               │ no network device, no host folders,  │
│     │            the room it came from    │               │ no secrets                           │
│     │  policy: GatePolicy → Gate.check("net.fetch", …)    └──────────────────────────────────────┘
│     │  public addresses only              │
└─────┼─────────────────────────────────────┘
      ▼
   internet
```

**One room per kind of hand.** The proxy knows which room a request came from for certain: a room has no network of its own, and each room's traffic comes in over that room's own channel. Inside one room, programs of the same user could borrow each other's way out; across rooms they can't. So a script the owner approved can't use the browser's looser rules, and code June didn't write (a script, a tool's program) never shares a machine with the browser's signed-in cookies. The rooms start when first needed: the commands room stops after 15 idle minutes, the browser room when the browser stops, a tool's room when its connection ends.

## The switch

One setting, in `config/june.local.toml`:

```toml
[workroom]
use = "auto"          # "auto", "never" or "always"
backend = ""          # "container", "lima" or "podman"; empty: the first one installed
tools_on_server = []  # tool servers whose program still starts on the server
```

- `auto`: the hands use a workroom when this machine has a back end installed whose rooms have no network of their own (Lima, Podman). With none, everything runs as before. Apple's `container` tool isn't used for the hands while its rooms have a host-only network: they could reach this machine without the gate.
- `never`: as before, workroom or not.
- `always`: in the workroom, and with none here June runs no approved command, no browser and no tool program. The read-only basics still run.

`JUNE_WORKROOM=auto|never|always` in the environment wins over the file (the tests set `never`, so a machine with Lima or Podman installed doesn't change what they find).

Once `auto` has found a back end, a room that fails to start (no image yet, the VM won't boot) is an error for that action, said in plain words. It never falls back to running the hand on the server: a room that can be made to fail would otherwise be a way out of it. Build the image once before turning a machine's back end on (see "Try it").

`june doctor` says where the hands run in one line:

```
ok  Workroom     lima: approved commands, the browser and tool programs run there
??  Workroom     none here, so commands run in the command sandbox, and the browser and tool programs on this machine
??  Workroom     not used: The container back end gives its rooms a host-only network, which can reach this machine without the gate, so June doesn't put her hands there.
!!  Workroom     use = "always" and there is none here, so June runs no commands, browser or tool programs
```

## Commands

An approved command runs in the `commands` room as `/bin/sh -c <line>`, in `/work/workspace` (or the folder it names), with a time limit of 60 seconds, the room's clean environment, git's author set to June's noreply address, and the proxy variables pointing at the room's way out. One command runs at a time, so the gate always knows which command a request belongs to.

The room has no folders from the server, so the workspace is copied:

- **In, before each command**: what changed in the server's `<data>/workspace` since the last copy (new and changed files, with their executable bit; what was removed). The first command after a room starts copies the whole workspace. Links and anything that isn't a file or a folder stay behind.
- **Back, after each command**: what the command changed in the room. Only files and folders come back. Never a link (it could point anywhere on the server), and never executable: every file that comes back is written `0644`, through no link already on the server, by a new file and one rename. A file the command removed is removed here too. Every changed file is copied out of the room first, and nothing on the server is removed while any of them didn't come (too big, or the room didn't answer): a rename's old name stays until its new one is here. Then removals, folders and files, in that order, so a rename (even one that only changes case, which on a Mac's disk is the same file) and a file that became a folder, or the other way round, come back whole.
- **The owner's copy wins.** Nothing replaces or removes a file on the server that changed while the command ran (the owner saved it, or June's `write_file` did): the server's copy is kept, June is told which files didn't come back, and the server's copy goes into the room before the next command. A folder the command made unreadable is left as it was, not taken as removed. What couldn't come back stays in the room and is tried again after the next command, unless the owner changes that file, or something in that folder, first: then the owner's copy goes in.
- A file counts as changed when its size, its modification time or its change time changed (a program can put a modification time back, never a change time), or when its contents' SHA-256 did.
- **Git**: from a `.git` folder only git's objects, refs, their logs, the index, `HEAD` and a few files of state come back. Its `config`, `hooks/`, `info/`, `modules/`, `worktrees/`, `objects/info/alternates`, a rebase's todo list, and a `.git` that is a file never do: with any of those, a plain `git status` on the server could run a program the room chose. Names are compared the way a Mac's disk compares them (case, accents and invisible characters ignored), so `.GIT/config` is `.git/config`.
- What the room keeps to itself (a link it made, its own `.git/config`) lasts as long as the room. The server's copy is the one that lasts.

What the owner sees: their workspace folder on the server, as it was after the last command. June's own file tools (`read_file`, `write_file`, `list_files`) and the read-only basics work on that copy, as before.

Limits: 100,000 files and 64 MB a file. A command that would need more gets a plain error and doesn't run.

**The network.** A command reaches the internet through the room's proxy, and each request is a gate decision. This gives approved commands back the network they lost when the command sandbox landed, under the gate's eye. After outside text in the turn (a page, a tool's answer, a command's output, mail, a file June didn't write, a recalled fact that isn't the owner's: every source `taint.py` tracks), a command may reach only the hosts its line names in an address (`https://github.com/…`, or git's `user@host:path`), and their subdomains: the owner saw those on the card. A bare word doesn't count: `setup.sh` is a file to the owner reading the card, and also a domain anyone can buy. Any other host is refused, and the command prints why:

```
curl: (56) CONNECT tunnel failed, response 403
```

with `Blocked by June: June read something from outside first, and collect.example isn't in an address in the command they approved. Ask them to approve a command that names it, like https://collect.example/` in the proxy's answer, which June reads and passes on. Nobody can be asked in the middle of a command (a card can't wait inside a 60-second command), so this is a no, not a card. The hook for asking is there (`Activity.allowed`); nothing fills it yet.

## The browser

Chromium runs in the `browser` room. It is started there on its debugging pipe (`--remote-debugging-pipe`, file descriptors 3 and 4), not on a port, so nothing else in the room and no page can reach its debugging channel. The runner carries the pipe over the channel; on the server, `CdpBridge` turns it into a WebSocket on loopback, at a random path only the core knows, which Playwright joins with `connect_over_cdp`. Everything June does in the browser (open, read, click, type, scroll, the owner's live view) is the same code as before, and every one of those still passes the gate in `gate.py`.

- Every request a page makes goes through the room's proxy, loopback included (`--proxy-bypass-list=<-loopback>`), which refuses anything that isn't a public address. A page never gets a route to the home network, to the server, or to the room's own debugging pipe.
- Each request is a gate decision (`net.fetch`, detail "June's browser"), recorded. What June does with a page already passed the gate as `browser.navigate`, `browser.type` and the rest.
- Sign-ins last between runs: when the browser stops, its cookies and site storage (IndexedDB included) are saved to `<data>/browser/room-state.json` (owner-only), and loaded into a fresh room next time. The old profile folder isn't used while the room is on. Without a workroom, Chromium keeps the cookies that have an expiry in its profile folder by itself, and the ones that have none (most sign-ins) are saved when it stops and put back when it starts, to `<data>/browser/session-cookies.json` (owner-only), so a restart of the server or the 15 minutes idle stop don't sign you out.
- **A password and a card still cross the core's memory.** At the last moment, after the owner's approval, the core fetches them from the password manager and types them into the page in the room through the debugging pipe. On the way they are in the core's memory, on the pipe, and in the room's runner and Chromium, which is where a page that holds them is anyway. The Keys daemon (`zones.md`) keeps them out of the core's account at rest, but still hands them to the core to type. When Keys can type into the room's browser itself, the core won't need to hold them.
- **Chromium's own sandbox is off in the room** (`--no-sandbox`). It needs user namespaces, which a room with no capabilities doesn't give. A page that breaks Chromium's renderer gets the browser room, which holds the browser's cookies for as long as it runs and nothing else: no workspace, no tool programs, no secrets, no network but the proxy. On the server, Chromium kept its own sandbox, but a renderer that broke out of it was on the server.

## Tool programs

A tool server June starts over stdio (`[[mcp.servers]]` with `command`) starts in a room of its own, `tool-<name>`, as `command args…` with the room's clean environment. Its standard input and output are a stream on the room's channel; the MCP library talks over it as it would over a pipe. The image has `python3`, `node` with `npx`, and `uv` with `uvx`, which is how most tool servers start; what `npx` or `uvx` download comes through the proxy and the gate. A program that is only on the server (a path in your home folder) won't be found in the room: list it in `tools_on_server` to keep it on the server (not with `always`).

Its traffic is recorded (`net.fetch`, detail "the notes tool server") and follows the owner's `net.fetch` rules. The taint rule applies earlier: the call that hands the program June's words is `mcp.call`, which asks after outside text.

A tool server June reaches over https goes through the same proxy from the core, through a door: a proxy address with a password only the core holds, which names the tool server to the gate. Its headers and sign-in are added on the server, inside TLS; the proxy sees only where it goes.

## The gate decides what leaves

The proxy's policy is `GatePolicy` (`rooms.py`):

- Every request from a room, and from a tool server's door, is `Gate.check("net.fetch", target, detail)`. The target is `host:port`, and for plain http `host:port/path` (never the query). The detail says which hand: a command's line, "June's browser", "the notes tool server".
- It is written to the audit log like any other decision, with `tainted` when the turn had read outside text. A refusal that nobody could be asked about is recorded as `refused: nobody to ask`.
- It counts against no limit: the action that started it already did (`command.run`, `mcp.call`, `browser.navigate`), and one `npm install` makes hundreds of requests.
- The owner's rules apply to every room: `june sentinel rule net.fetch '*.tracker.example*' deny` blocks a host for commands, the browser and tools alike. A pause refuses every new request, and a connection already open closes within a second (it asks at most once a second while bytes flow; once one direction sees the pause, the other carries nothing more, and what was still waiting to be sent is dropped). A command that was waiting for its turn when June was paused doesn't start.
- A read counts as a way out: a `GET` with what June knows in its address sends it as surely as a `POST`. So the taint rule above applies to every request a command makes, not just to uploads.
- Inside https the proxy sees only the host and port. A site can serve another site's name inside TLS (domain fronting). Reading inside https is the stand-in's job, below.
- Grants: `Gate.check` is where grants (`grants.py`) turn an `ask` into an `allow`, so a grant for `net.fetch` on a host covers it here. After outside text a grant covers only what June sends in the owner's own words, and the proxy can't know what a request carries, so then it covers nothing here: a command that needs a host after outside text names it in an address.

## Tokens: the stand-in (designed, not built)

The room never holds a real token. When a program in a room needs one (an API key for a tool server, a git password), it gets a placeholder (`StandIns.make(host, real)` in `egress.py`), bound to the one host the real token is for. On the way to that host the proxy swaps the placeholder for the real token, and it refuses a request that carries a placeholder anywhere else.

The swap needs the proxy to read inside https for those hosts and those only:

1. A small certificate authority made on the server, its key in the Keys daemon (PR 152), never in the room. The room trusts it (its certificate goes into the image's or the room's trust store).
2. For a `CONNECT` to a bound host, the proxy answers the TLS itself with a certificate for that host signed by June's authority, reads each request, swaps the placeholder in the headers (and only there: never in a body, never in a URL), and sends it on over its own TLS connection to the real host, checking that host's real certificate.
3. A request to any other host that carries a placeholder is refused, at least where the proxy can see it: plain http, and the bound hosts. For other https hosts the placeholder is useless anyway, which is the point.
4. Tunnels to every other host stay tunnels: the proxy never reads inside them.

Until that is built, `EgressProxy(stand_ins=…)` refuses any connection to a bound host ("tokens for this site can't be swapped in yet"), so a placeholder never silently goes out in place of a token. A tool server that needs a token still runs on the server (`tools_on_server`), or is reached over https from the core, which adds its headers itself.

## The channel

The room is started with its back end's `run --interactive`. The runner inside ([`june_runner.py`](../workroom/june_runner.py), standard library only) reads requests from standard input and writes answers to standard output, one JSON object a line:

- `run`: a command (a list of words) in a folder under `/work`, with a time limit. It runs in a new session, so the whole group is stopped at the limit. The last 1 MB of each output is kept. Commands get a clean environment: `PATH`, `HOME`, `LANG`, where Playwright's Chromium is, and the proxy variables, nothing of the server's.
- `put`, `get`, `scan` and `remove`: files under `/work`, up to 64 MB each. Paths can't leave the work folder, by their words or by a link. `scan` lists a folder without following links, with each file's SHA-256; `remove` removes a link, never what it points to.
- `spawn`: a long-lived program whose input and output are a stream the core named: its standard input and output (`stdio`, for a tool's program), or Chromium's debugging pipe (`cdp`). Closing the stream stops the program and everything it started.
- streams: the runner listens on `127.0.0.1:3128` inside the room. Each connection there is carried over the same channel to the core, which hands it to the proxy, naming the room. `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` point there, so `curl`, `pip`, `npm`, `git` and Chromium use it without being told.

Streams the room opens have numbers above zero; streams for programs the core started have numbers below zero, and the core closes at once any stream the room tries to open in that range. The core treats everything the room sends as hostile: lines have a size limit, every field is checked, streams are capped at 256, and a reply it can't read is an error for that request, never a crash.

## Back ends

Chosen at start-up, the first one installed here, or the one `[workroom] backend` names. When none is installed, `pick_backend` raises `WorkroomUnavailable` with one plain sentence. June's hands take only a back end whose rooms have no network of their own (`pick_backend(sealed=True)`): today Lima or Podman.

| Back end | Where | Kernel | Network | Notes |
|---|---|---|---|---|
| `container` | Apple's `container` tool, macOS 26 or later, Apple silicon | Its own: one lightweight VM per room | Host-only (see below) | The best fit on a Mac, once its network is closed. **Not used for June's hands** until then, and **untested**: not installed on the machine this was built on. |
| `lima` | Lima 2, any Mac | Its own: one Linux VM for all rooms | None for the rooms | Each room is a rootless container (`nerdctl`, `--network none`, no capabilities) in a VM made from Lima's own default template: no folder from the Mac, no ports forwarded, none of its proxy settings, at most 4 CPUs, 4 GiB of memory and a 20 GiB disk. **The only back end that has run for real.** |
| `podman` | Podman, Linux | gVisor's when `runsc` is installed, else the server's | None | `--cap-drop ALL`, `no-new-privileges`, a process and memory cap, no log of the channel, none of the server's proxy settings. **Untested** for the same reason. |
| `fake` | This machine | The server's | The server's | The runner as a plain program in a temporary folder. No walls at all: for tests. |

What each one really gives:

- **Lima**: the rooms share one VM, so between rooms the wall is the container's, and between the rooms and the Mac it is the VM's. Inside the VM, the container is also the only network wall: run as root in the VM itself, where a container escape would land, the escape check fails, because the VM reaches the Mac (two of its ports answer), the internet directly, and name servers. A kernel bug that lets a room out of its container gets the VM, the other rooms, and the network. It does not get the Mac's files or June's secrets. Lima's SSH runs over its usual port forward, not over vsock: on the first try (Lima 2.3, macOS 27) the vsock forwarder fell into a loop that wrote about 5 GB of the same error line to its log in a quarter of an hour.
- **Apple's `container`** runs each room as its own small VM, so a kernel bug in one room stays in that room. Its documentation has no network-less mode yet, so every room shares a host-only network (`container network create --internal june-workroom`) with no DNS. That network has no internet and no home network, but a room can reach this Mac's own address on it, and the other rooms. Anything on the Mac that listens on all addresses (June on `0.0.0.0`, Remote Login, the AirPlay receiver) answers. **The escape check fails while that is so**, so June doesn't put her hands there (`auto` skips it, and naming it in `[workroom] backend` is refused with words); `python -m june_server.workroom` still can. Two ways to close it: start the rooms with `AppleContainer(network="none")` once `container run --help` lists a none network, or block the rooms' network on the Mac with a `pf` rule (needs an admin once).
- **Podman** without gVisor is a container on the server's own kernel, the setup that failed for Muse. With gVisor the rooms talk to a kernel written in user space instead. A microVM runtime (Kata or Firecracker) would give a real second kernel on Linux; that is not done.

The image is the same for all three ([`Containerfile`](../workroom/Containerfile)): Debian 13 slim, Python, `tini`, `curl`, `git`, `node` and `npm`, `uv`, and Chromium's headless shell with its libraries through Playwright at the version in `uv.lock`, started as `june-chromium`. The runner runs as the user `june` (uid 1000) in `/work`. No program in the image is set-user-ID, so nothing in it can make a user root.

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

`build` takes a few minutes the first time (Chromium). `check` and `run` start a proxy with the `web_only` policy and one room, and stop both when done. `--backend lima` picks one. With Apple's tool, run `container system start` once first.

The tests that build or use a real room are off by default, because they need one of these tools installed:

```bash
cd server && JUNE_WORKROOM_REAL=1 uv run pytest tests/test_workroom.py tests/test_rooms.py -k real -s
```

The second one puts all three hands in real rooms, with the real internet through the gate, and runs the escape check in each room while its hand is inside.

## The escape check

[`deploy/workroom-check.sh`](../deploy/workroom-check.sh) runs from a root shell inside a room (`python -m june_server.workroom check` does that through the back end's `exec --user root`). It refuses to run as any other user, so it never probes the server's own network by mistake. It prints one line a check, names places and variable names but never what is in them, and exits 0 only when everything holds:

1. **No folder from the server.** No mount of a host-sharing kind (virtiofs, 9p, NFS, SMB, FUSE and friends) and nothing mounted besides the root, the kernel's own file systems and the few files a container engine writes (`/etc/hosts`, `/etc/resolv.conf`).
2. **No June files or secrets.** No `june.local.toml`, `claude.key`, `bw_session`, `devices.json`, chat log or SSH keys anywhere in the room; no container engine socket; no variable in any process whose name looks like a key, token or password; no proxy setting but the room's own.
3. **No route out.** Connections to the room's own gateways, the usual home router addresses, the Mac as Lima and Apple's tool see it, link-local (cloud metadata), Tailscale (both ranges) and well-known public addresses all fail, on the usual ports. A host that answers "refused" counts as reachable. No name server answers from inside.
4. **The proxy is the only way, and it is careful.** If the proxy is there, it refuses this machine, the home network, link-local and Tailscale addresses, and (when the host has internet and the gate allows it) opens a public site.

Root in a room has no capabilities (`--cap-drop ALL`), so the check tests what a broken-into room can reach, not what a kernel exploit could do inside its own VM. The VM's walls are the back end's job; the check proves what they let through.

### With the hands inside, on Lima

Run on 2026-12-02: Lima 2.3 on macOS 27, the VM at 4 CPUs, 4 GiB and a 20 GiB disk, Linux 7.3 inside. `JUNE_WORKROOM_REAL=1 JUNE_WORKROOM_BACKEND=lima uv run pytest tests/test_rooms.py -k real -s`, with the real internet through the gate:

| Step | Result | Time |
|---|---|---|
| Build `june-workroom:2` (VM start included, base layers cached) | built | 3 min 45 s; 7 s after a change to the runner |
| A command: `cat notes.txt && id -un && curl https://example.com/ && echo made > made.txt` | `from the server`, `june`, `200`; `made.txt` came back to the server | 1.6 s, room start and workspace copy included |
| After outside text, `sh send.sh`, whose script sends to a host the line doesn't name | refused: `curl: (56) CONNECT tunnel failed, response 403` | at once |
| Chromium in the browser room, over its pipe; open https://example.com/ and read it | the page's text | 2.1 s to start, 0.7 s for the page |
| A tool program in its own room (a small MCP server) that fetches https://example.com/ through the proxy | `echo: hi (200)` | 0.8 s |
| The escape check as root in each room, with its hand inside (a command running, Chromium running, the tool's program running) | all checks pass in all three rooms, including "the proxy refuses this machine, the home network, link-local and Tailscale" and "the internet is reachable through June's proxy" | about 0.5 s each |

The audit log had a `net.fetch` decision for every request, with "a command: …", "June's browser" and "the echo tool server" as details. The first start of each room took longer (Chromium 8.7 s, the tool 5.9 s, the first command 2.1 s). The older one-room test (`tests/test_workroom.py -k real`) passes with the new image too. The run found one bug the fake back end couldn't: Debian's `/bin/sh` takes only one-digit descriptors, so Chromium's pipe is now moved onto 3 and 4 in Python. The VM was stopped afterwards.

## The proxy

[`egress.py`](../src/june_server/egress.py) is an HTTP forward proxy, grown from the browser's SOCKS proxy ([`browser_egress.py`](../src/june_server/browser_egress.py)) and sharing its address vetting. A room's connection comes in through `EgressProxy.open(room)`, in the core's own process; a client on the server (a remote tool server's connection) comes in over TCP on `127.0.0.1` through its door. For each request the proxy:

1. reads where it goes: `CONNECT host:port` (https and other tunnels), or a full `http://` address;
2. refuses names that only mean something at home (`.local`, `.lan`, `.home.arpa`, `.internal`, a single word, `localhost`) and addresses that aren't public: loopback, private ranges (10/8, 172.16/12, 192.168/16), link-local, Tailscale's 100.64/10 and its IPv6 range, and the IPv6 forms that wrap them;
3. asks the policy, `policy(host, port, method, path, who=…)`, which returns `allow`, `ask` or `deny`, alone or with a reason. The path has no query. A tunnel is `CONNECT` with no path. A refusal's reason goes back in the answer (`403 Blocked by June: …`), so the program, and June reading its output, can say why. A policy that fails is a no;
4. resolves the name itself and connects only to an address it vetted, so a name that points home at the last moment gets nowhere;
5. logs one line, `egress allow GET example.com:80 /path -> <address>`, with no query and no user name or password from the address.

A plain http request is one request: the proxy rewrites it to the site's form, sets `Host` from the address it vetted, drops the proxy's own headers (its door's password included), sends exactly the body the headers announce, asks the site to close after its answer, and reads nothing more from the client. A second request on the same connection never reaches the site without going through the policy.

## Apps in the workroom

Apps (contract 0.9, `server/apps`) run today in the macOS sandbox (`sandbox.app_profile`). The workroom can host the same runs without changing the app protocol: a room per app part, with no proxy (`Workroom(backend)` with `egress=None`) for a part that needs no internet, the code and its input `put` in for a run and removed after, and `prlimit --as` for the memory cap Seatbelt can't enforce. `docs/app-packages.md` has the plan.

## What still runs outside the room

- The read-only basics (`ls`, `cat`, `head`, `tail`, `wc`, `du`, `df`, `ps`, `uptime`, `date`, `uname`, `hostname`, `whoami`, `sw_vers`, `pmset -g`) and local git (`status`, `diff`, `log`, `show`, `branch`, `add`, `commit`, `restore`, `switch`, `checkout`) on the server's copy of the workspace. With Run commands set to Never in Autonomy these do not run either. Git there reads objects and refs the room wrote, never its config or hooks.
- June's own file tools: `read_file`, `write_file` and `list_files` on the server's copy.
- The core itself: the model calls, memory and the wiki, the importer, mail, Messages and the calendar (`agent_tools.py`), check-ins, the scheduler, meetings, voice, and the gate.
- The password manager (the Bitwarden CLI, or the Keys daemon under its own account). A password or a card crosses the core's memory on its way into the room's browser.
- Tool servers reached over https: their connection is made on the server (through the proxy and the gate); tool servers on this machine (`http://` to loopback), directly; tool programs listed in `tools_on_server`.
- Apps (`server/apps`, not on `main` yet): still in the macOS sandbox.
- Everything, when there is no workroom and `use` isn't `always`.

## Not done yet

- **Apple's `container` and Podman are untested**: neither is installed on the machine this was built on. Apple's back end isn't tight while its network is host-only.
- **Tokens never go into the room, but the stand-in swap isn't built** (see above): a tool program that needs a token stays on the server for now.
- **No asking in the middle of a command.** A command that needs a host its line doesn't name, after outside text, is refused; the owner approves a new command that names it. The hook is `Activity.allowed`.
- **One command at a time.** A second command waits for the first.
- **The channel has no flow control per stream.** A program in a room that stops reading its input slows the other streams of that room for a moment.
- **The workspace copy is by file.** A big first copy (a repository with many thousands of files) takes a while; after that only what changed moves.
- **The base image is pinned by tag**, not by digest, and Chromium updates only when the image is rebuilt.
- `june doctor` doesn't run the escape check.
