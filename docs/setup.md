# Set up June

June runs on a computer at home and talks to the app on your iPhone. Setup takes about five minutes.

## What you need

- A Mac or Linux computer that stays on. A Mac mini, an old laptop or a small home server all work. This is where June runs.
- An iPhone with the June app (see "Install the app on your iPhone" in the [README](../README.md)).
- A brain for June. Pick one:
  - **An Anthropic API key.** The easiest choice. Make an account at [console.anthropic.com](https://console.anthropic.com), add a few dollars of credit, and create a key. You pay for what June uses. Set a monthly limit there if you want one.
  - **A model server on your network**, on this computer or another: [llama.cpp](https://github.com/ggml-org/llama.cpp) or [Lemonade](https://github.com/lemonade-sdk/lemonade) (both open source), LM Studio, or anything else that speaks the OpenAI API with tool calls. Nothing leaves your home. [server/docs/models.md](../server/docs/models.md) shows how to install each one and which models to start with.

## Install

Open Terminal on that computer and paste this line:

```bash
curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
```

It installs June, saves June's personality file (`SOUL.md`, from the same release) in `~/.june`, downloads the browser June uses, and starts the setup. It does not need `sudo`. On a Mac it may ask you to install Apple's command line tools first (`xcode-select --install`). On Linux it needs `git`.

## The setup

`june setup` asks six things. Each has a default: press Enter to keep it. You can run it again any time, and it shows what is set now.

1. **Where June keeps data.** Your wiki, photos and the list of paired phones. The default is `~/.june/data`. Back this folder up.
2. **Your name.** What June calls you. You can skip it.
3. **June's brain.**
   - *Claude:* paste your API key. You will not see it as you paste. June checks it with one small call and says "Key works". The key is saved only on this computer, in a file only you can read (`api_key_file` in the settings; June will not use a key file other people can read). Your messages go to Anthropic when Claude answers. What you keep home in Settings never does. See [server/docs/claude.md](../server/docs/claude.md).
   - *A model on this network:* pick the program that serves it (llama.cpp is the default; Lemonade shows up on a Ryzen AI machine or when it already answers; LM Studio and other servers work too). Setup suggests the usual address for it (`http://localhost:9931/v1` for llama.cpp, `http://localhost:13305/v1` for Lemonade, `http://localhost:1234/v1` for LM Studio), checks that the server answers, lists its models, and lets you pick the main model and a faster one for quick jobs. Setup downloads no models. If nothing answers, it tells you what to start, and [server/docs/models.md](../server/docs/models.md) has the settings June needs from the server.
4. **How the phone reaches June.**
   - *Home network only:* nothing to install. June makes a key of its own and serves only https on your Wi-Fi, under a name of its own, never your computer's. Your phone pins that key when it pairs (step 6), so it can pair and approve on your Wi-Fi, and nobody else on it can read or change what the phone and June say. Browsers aren't served on your Wi-Fi, and neither are outside apps (the Claude app): use Tailscale for those. `june tls show` prints the key's fingerprint; `june tls rotate` makes a new one, and every phone pairs again. Never forward a port on your router to June. In Docker, home network stays plain http, so a phone can't pair or approve there: pick Tailscale. Details: [server/docs/network.md](../server/docs/network.md).
   - *Tailscale:* works anywhere, the connection is private and encrypted, and the phone can pair and approve. Install [Tailscale](https://tailscale.com/download) on this computer and your iPhone and sign in to both. Setup finds this computer's address and turns it on.
   - *Tailscale or home Wi-Fi, and a Cloudflare tunnel for the Claude app:* the phone uses Tailscale, or your Wi-Fi as above. The tunnel carries only what the Claude app needs (`/mcp`, `/oauth/`, `/.well-known/`), never the phone's API. You need a Cloudflare account and a domain. Setup writes the tunnel's config next to your settings (`cloudflared.yml`); run the tunnel with it. If you made the tunnel in Cloudflare's dashboard, give June's hostname the path setup shows instead. `june doctor` checks from outside that nothing else gets through.
5. **Run in the background.** June starts when you log in and starts again if it stops. On a Mac this is a LaunchAgent. On Linux it is a systemd user service.
6. **Pair your phone.** Setup shows a QR code and a link. Scan the code with the iPhone camera, or open the link on the phone, and tap Pair. Setup waits until the phone is paired and says so. On home Wi-Fi the QR also carries the fingerprint of June's key (nothing secret), and under it is a short string: if you type the code instead of scanning, the phone shows the same string first, so check that they match. If June hasn't started with home Wi-Fi yet, or in Docker on home Wi-Fi, it shows only a code, for this computer, and says why.

## Every day

| Command | What it does |
|---|---|
| `june status` | Shows whether June is running and how many phones are paired |
| `june doctor` | Checks everything, and prints the command that fixes each problem |
| `june stop`, `june start`, `june restart` | Control the background service |
| `june logs` | Follows June's log |
| `june pair` | Shows a new pairing link and QR code, for another phone |
| `june setup` | Change any setting |

If something does not work, run `june doctor` first.

## Update

Run the install line again, and press Enter through the questions. Your settings and data stay. It installs the newest release, with the dependency versions in `server/uv.lock`. While no release exists yet it installs `main` and tells you so.

On a Mac that updates itself, June moves only to releases the owner signed. See "Signed updates" in [server/docs/deploy.md](../server/docs/deploy.md).

## Uninstall

```bash
june uninstall
```

```bash
uv tool uninstall june-server
```

The first removes the background service. The second removes the program. Your settings and data stay in `~/.june` until you delete that folder yourself. It holds your wiki and your API key, so back up anything you want to keep first.

## Docker

If your home server runs Docker, see [server/docs/deploy.md](../server/docs/deploy.md). The setup is the same: `docker compose run --rm june june setup`.

## Where things are

| What | Where |
|---|---|
| Settings | `~/.june/config/june.local.toml` |
| Data | `~/.june/data` |
| API key | `~/.june/data/secrets/anthropic_key`, readable only by you |
| June's personality | `~/.june/SOUL.md`, copied from the release by the install line. A copy you edited is kept |
| Log (Mac) | `~/Library/Logs/june-server.log` (moved aside at 5 MB, the last three kept) |
| Log (Linux) | `journalctl --user -u june` |

If you set `JUNE_HOME`, June uses that folder instead of `~/.june`.
