# Set up June

June runs on a computer at home and talks to the app on your iPhone. Setup takes about five minutes.

## What you need

- A Mac or Linux computer that stays on. A Mac mini, an old laptop or a small home server all work. This is where June runs.
- An iPhone with the June app (see "Install the app on your iPhone" in the [README](../README.md)).
- A brain for June. Pick one:
  - **An Anthropic API key.** The easiest choice. Make an account at [console.anthropic.com](https://console.anthropic.com), add a few dollars of credit, and create a key. You pay for what June uses. Set a monthly limit there if you want one.
  - **A model server on your network**, like LM Studio or Ollama, on this computer or another. It must speak the OpenAI API (both do). Nothing leaves your home.

## Install

Open Terminal on that computer and paste this line:

```bash
curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
```

It installs June, downloads the browser June uses, and starts the setup. It does not need `sudo`. On a Mac it may ask you to install Apple's command line tools first (`xcode-select --install`). On Linux it needs `git`.

## The setup

`june setup` asks six things. Each has a default: press Enter to keep it. You can run it again any time, and it shows what is set now.

1. **Where June keeps data.** Your wiki, photos and the list of paired phones. The default is `~/.june/data`. Back this folder up.
2. **Your name.** What June calls you. You can skip it.
3. **June's brain.**
   - *Claude:* paste your API key. You will not see it as you paste. June checks it with one small call and says "Key works". The key is saved only on this computer, in a file only you can read (`api_key_file` in the settings; June will not use a key file other people can read). Your messages go to Anthropic when Claude answers. What you keep home in Settings never does. See [server/docs/claude.md](../server/docs/claude.md).
   - *A model on this network:* enter the server's address (LM Studio is `http://localhost:1234/v1`, Ollama is `http://localhost:11434/v1`), then pick the main model and a faster one for quick jobs.
4. **How the phone reaches June.**
   - *Home network only:* works on your Wi-Fi at home, with nothing to install. The phone and this computer must be on the same Wi-Fi.
   - *Tailscale:* works anywhere, and the connection is private and encrypted. Install [Tailscale](https://tailscale.com/download) on this computer and your iPhone and sign in to both. Setup finds this computer's address and turns it on.
   - *Tailscale or home Wi-Fi, and a Cloudflare tunnel for the Claude app:* the phone uses Tailscale, or your Wi-Fi without it. The tunnel carries only what the Claude app needs (`/mcp`, `/oauth/`, `/.well-known/`), never the phone's API. You need a Cloudflare account and a domain. Setup writes the tunnel's config next to your settings (`cloudflared.yml`); run the tunnel with it. If you made the tunnel in Cloudflare's dashboard, give June's hostname the path setup shows instead. `june doctor` checks from outside that nothing else gets through.
5. **Run in the background.** June starts when you log in and starts again if it stops. On a Mac this is a LaunchAgent. On Linux it is a systemd user service.
6. **Pair your phone.** Setup shows a QR code and a link. Scan the code with the iPhone camera, or open the link on the phone, and tap Pair. Setup waits until the phone is paired and says so.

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

Run the install line again, and press Enter through the questions. Your settings and data stay.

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
| Log (Mac) | `~/Library/Logs/june-server.log` |
| Log (Linux) | `journalctl --user -u june` |

If you set `JUNE_HOME`, June uses that folder instead of `~/.june`.
