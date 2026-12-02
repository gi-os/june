# Putting June on the home machines

The server runs on the always-on home server and talks to the model server on the GPU box. Everything reaches everything else over Tailscale. This page uses roles, not names: real hostnames and addresses go in `config/june.local.toml` on the home server and nowhere else.

## The quick way: `june setup`

For one machine that runs everything, with Claude or a model server as the brain, use the installer and the guided setup. It asks a few questions, writes `config/june.local.toml` for you, starts June in the background and pairs the phone. [docs/setup.md](../../docs/setup.md) walks through it, and the rest of this page is the manual way, for several machines or for Docker.

```bash
curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
```

`june doctor` checks the result and prints the command that fixes each problem.

### With Docker

The same setup runs in the container. In the folder with `compose.yaml` (step 2 below), start with the wizard, which writes `config/june.local.toml` and the API key into `data/`:

```bash
docker compose run --rm june june setup
```

It skips the background step, because compose keeps June running. If the model server runs on the Docker host, give its address on your network, not `localhost`, which is the container itself. When it says June is not running, start it, then pair:

```bash
docker compose up -d
```

```bash
docker compose run --rm june june pair
```

The config folder is mounted so the wizard can write to it, and `data/` holds the key. Both must be writable by the container's user (see "`data/` must be writable" below). `docker compose run --rm june june doctor` checks everything.

## Before you start

| Machine | Needs |
|---|---|
| GPU box | The model server running and serving on the network (see `docs/PLAN.md`), Tailscale signed in |
| Home server | Docker with Compose, Tailscale signed in |
| Mac | Tailscale signed in, Remote Login on. Only needed once the import is built |
| Phone | Tailscale signed in |

## 1. Config

On the home server, make a folder for June with `config/` and `data/` inside it. Copy `config/june.example.toml` from the repository to `config/june.local.toml` there and fill in:

| Key | Value |
|---|---|
| `[server] host` | `0.0.0.0` (the container listens on everything; the compose file decides what reaches it) |
| `[server] data_dir` | `data` |
| `[machines.gpu] base_url` | The GPU box's Tailscale name, the model server's port, and `/v1` |
| `[machines.gpu] main_model`, `fast_model` | The ids exactly as the model server lists them |
| `[machines.mac] ssh_host` | The Mac's Tailscale name |
| `[checkins]` | Optional. How June checks your day by herself: `enabled` (`true`), `every_minutes` (`30`), `start` and `end` (`"08:00"`, `"22:00"`, the server's timezone), `most_per_day` (`4` posts), `most_looks_per_day` (`48` model looks, even without a post), `min_gap_minutes` (`120`). In the app only, never a push. Uses the local GPU model, or the fast Claude model on a server that runs on Claude. |

The Claude key is not in this file. `june setup` saves it to `data/secrets/anthropic_key`, readable only by you, and sets `[claude] api_key_file` to it. Or put `ANTHROPIC_API_KEY=...` in a `.env` file next to `compose.yaml`, also readable only by you. The file wins when both are set (see [claude.md](claude.md)).

## 2. Start it

Copy `server/deploy/compose.example.yaml` to `compose.yaml` in that folder and point its `build:` line at the `server/` folder of the repository.

```bash
docker compose up -d --build
```

```bash
docker compose logs june
```

Pairing is closed until you open it: run `june pair` to open it for ten minutes and see the code, link and QR code. The log never shows the code.

### On a Mac without Docker

A Mac that stays on can run June directly. It needs `uv` and `git` (Homebrew has both) and Tailscale.

```bash
git clone https://github.com/gi-os/june.git ~/code/june
```

```bash
cd ~/code/june/server && uv sync
```

Write `~/code/june/config/june.local.toml` with `host = "127.0.0.1"` (only `tailscale serve` needs to reach it), `port = 8787`, a `data_dir` outside the repository, and `public_url` from step 4. Then copy [`deploy/launchd.example.plist`](../deploy/launchd.example.plist) to `~/Library/LaunchAgents/io.github.gi-os.june-server.plist`, put your user name in it, and load it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.gi-os.june-server.plist
```

It starts at login and again if it stops. The log is `~/Library/Logs/june-server.log`. It never holds the pairing code: `june pair` shows that.

To have June update itself, copy [`deploy/update.example.plist`](../deploy/update.example.plist) the same way, as `io.github.gi-os.june-update`. Every 10 minutes it pulls `main`; when there's something new it installs it, runs the server tests and restarts June, and if the tests fail it stays on the version that was running. What it did is in `~/Library/Logs/june-update.log`. A merged pull request is live within about 10 minutes. To update, `git pull`, run `uv sync` again, then `launchctl kickstart -k gui/$(id -u)/io.github.gi-os.june-server`. Turn off sleep in Energy settings so June stays reachable.

### The browser in Docker

June's browser runs Chromium with its sandbox on, so a web page can't reach the rest of the container. Docker's default seccomp profile blocks the kernel calls that sandbox needs, so in Docker the browser can't start until you give the container [Playwright's seccomp profile](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json). Save it as `chromium-seccomp.json` next to `compose.yaml` and uncomment the `security_opt:` lines there. The host's kernel must allow user namespaces (most do).

If you can't use the profile, `JUNE_BROWSER_NO_SANDBOX=1` in `.env` turns Chromium's sandbox off. Pages then run with only the container around them, so only do that if you trust the sites June opens. On a Mac without Docker, none of this applies.

### Sign-ins and saved cards in Docker

Signing in with Bitwarden and paying with a saved card need the Bitwarden command-line tool (`bw`) and an unlocked vault, and the container doesn't have them yet. In Docker, June says so and stops before asking you anything. On a Mac without Docker, see "Passwords and saved cards" below.

### Passwords and saved cards

June signs in to sites and pays with cards from your Bitwarden vault. Her model never sees a password or a card number: the server takes it from Bitwarden and puts it straight into the page, only after you approve. On the Mac that runs June:

```bash
brew install bitwarden-cli
```

```bash
bw login
```

```bash
umask 077; mkdir -p DATA_DIR/secrets && bw unlock --raw > DATA_DIR/secrets/bw_session
```

`DATA_DIR` is the `data_dir` from your config. The session file must be readable only by you, or June won't use it. Run the last line again if Bitwarden locks itself.

## 3. Check it

```bash
docker compose exec june june-server check
```

It reads the config and looks at each machine:

```
June server 0.2.0, API contract v0.2
ok  Config       /srv/june/config/june.local.toml
ok  Data folder  /srv/june/data can be written
ok  GPU box      http://GPU-BOX:1234/v1 answers with 2 models
ok  Main model   gpt-oss-120b is there
!!  Fast model   qwen3-30b-a3b is not on the GPU box
--  Mac          not set up ([machines.mac] ssh_host)
--  Cloud agent  $ANTHROPIC_API_KEY is not set, so the cloud agent is off
1 thing to fix.
```

`ok` is fine, `!!` needs fixing, `--` is something you have not set up. With a config file in place, `GET /v1/status` reports the same thing to the app: which machines answer and which models are ready. Without one it shows sample machines.

## 4. Pair the phone

The easy way is a pairing link: `june pair` shows one next to the code, and opening it on the iPhone pairs June after you tap Pair. For that the server needs an https address the phone can open, which `tailscale serve` gives it with a real certificate.

On the home server:

```bash
tailscale serve --bg 8787
```

```bash
tailscale serve status
```

The status shows the address, `https://<home-server>.<tailnet>.ts.net`. The first time, Tailscale may ask you to turn on HTTPS certificates for the tailnet. Put that address in `config/june.local.toml`:

```toml
[server]
public_url = "https://<home-server>.<tailnet>.ts.net"
```

Restart June, then run `june pair`. It shows a link like `https://<home-server>.<tailnet>.ts.net/pair#code=123456`. Send it to the phone (AirDrop, Notes, a message to yourself) and open it there, or open June, go to Settings and paste it into the server field. The link works once, for ten minutes; run `june pair` again for the next phone. The code is after `#`, so the browser never sends it to the server.

Without `public_url` `june pair` shows a `june://pair` link when the server listens on a specific address, and nothing when it listens on `0.0.0.0`. You can always pair by hand: in Settings, enter the server's address (the https one, or the Tailscale name with port 8787), then the code from `june pair`.

If the phone can't open the https address (Safari says it can't find the server even with Tailscale on), its DNS isn't using Tailscale's: check **Use Tailscale DNS settings** in the Tailscale app and any DNS profile on the phone. Until that's fixed, June can listen on the home server's Tailscale address instead: set `host` to that address (`tailscale ip -4`) and leave out `public_url`. `june pair` then shows a `june://pair` link with `http://<address>:8787`, which the app accepts because it's a Tailscale address. Only tailnet devices can reach it.

To reach June without Tailscale, put it behind a tunnel to your own domain (Cloudflare Tunnel, for one): point a hostname at `http://localhost:8787`, keep `host = "127.0.0.1"`, set `public_url` to the tunnel's https address, and set `docs = false` under `[server]` so the API docs aren't public. Device tokens and the pairing-code limit are then June's front door.

`tailscale serve` here serves June at the root of the address. Serving it under a path (`--set-path`) is not tested yet: Tailscale's documentation doesn't say whether the path reaches June. `tailscale serve reset` turns it all off.

## Good to know

- **It is plain http.** That is fine over Tailscale, which encrypts. Don't open port 8787 to the internet. To make the server listen on Tailscale only, put the home server's Tailscale address in front of the port in `compose.yaml`.
- **Behind `tailscale serve`, requests come from the machine itself.** Only devices on your tailnet can reach that address, so the cost check below lets them through, as it would over Tailscale directly. That only works with `network_mode: host`: with a published port the container sees Docker's gateway instead.
- **Approving a cost needs the server to see who is asking.** The server only approves a proposal that costs money when the request came over Tailscale, over https, or from the machine itself. A container with a published port sees every request as coming from its own gateway, so it refuses them all. To approve costs, run the container on the host's network: in `compose.yaml`, replace the `ports:` lines with `network_mode: host`. Nothing real is charged yet, so this only matters for trying the samples.
- **June's personality is a file.** The server reads `SOUL.md` and gives it to the models. The compose example mounts it from the repository into the container; `june-server check` says whether it was found.
- **`data/` must be writable by the container.** It runs as user id 1000. If the folder belongs to another user, as it often does on a home server, set `user:` in `compose.yaml` to that folder's owner. `june-server check` tells you when the folder cannot be written.
- **`data/` is the only thing to back up.** Paired devices, uploaded images and the wiki are in it. For now the wiki holds sample pages, under `data/sample/`.
- **Updating:** pull the repository, then `docker compose up -d --build`. Paired phones stay paired.
- **The answers are still sample data.** This server speaks to the GPU box only to report its status. Chat with the real model comes in phase 1.
