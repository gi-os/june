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

It starts at login and again if it stops. The log is `~/Library/Logs/june-server.log`. It never holds the pairing code: `june pair` shows that. The server moves the file aside at 5 MB (to `june-server.log.1`, the older ones one number up) and keeps the last three, so the log takes at most about 20 MB.

To have June update itself, copy [`deploy/update.example.plist`](../deploy/update.example.plist) the same way, as `io.github.gi-os.june-update`, after you set up signed updates (next section). Every 10 minutes it looks for a new release, which is a tag named `v1.2.3` that you signed. When there is one it installs the locked dependencies, runs the server tests and restarts June, and if the tests fail it stays on the version that was running. Commits on `main` that nobody tagged and signed are never installed. What it did is in `~/Library/Logs/june-update.log`. To update by hand, check out a signed tag, run `uv sync --locked` again, then `launchctl kickstart -k gui/$(id -u)/io.github.gi-os.june-server`. Turn off sleep in Energy settings so June stays reachable.

### Signed updates

Without this, anyone who can push to `main` runs code on the home server within 10 minutes. With it, the home server runs a version only when a key you keep off that machine has signed it. The checks are these:

- The updater takes the newest tag `v*` whose signature is good, and only if it is newer than what runs now. An unsigned tag, a tag signed by another key, and an old signed tag published under a new name are all ignored, with one line in the log for each (also when an older good release is installed in the same run).
- `uv sync --locked` installs the exact versions in `server/uv.lock`, and stops if the lock file doesn't match `pyproject.toml`.
- The server tests then run as a sanity check. They can't vouch for the code, which has run by then. The signature is the protection.
- The installer (`install.sh`) uses the newest release the same way, and checks its signature when the allowed-signers file is there.

What it does not cover: someone who already runs commands as June's account on the home server can change the files June's account owns, including `update.sh`. Running June as her own account with little access ([`deploy/dedicated-user.sh`](../deploy/dedicated-user.sh)) limits that.

**1. Make a signing key, on your own computer, not the home server.** A key that sits on the home server can be taken with it. A hardware key is best: `ed25519-sk` needs a security key and asks you to touch it for each signature.

```bash
ssh-keygen -t ed25519-sk -f ~/.ssh/june_release -C "june releases"
```

Without a security key, use a normal key and give it a passphrase:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/june_release -C "june releases"
```

**2. Put the public key in an allowed-signers file on the home server.** One line: a name, `namespaces="git,june-catalog"`, then the whole contents of `~/.ssh/june_release.pub`. `git` is for the release tags; `june-catalog` lets the same key sign the app catalog's index (`server/src/june_server/app_catalog/`), which the server checks against this file too.

```
june-releases namespaces="git,june-catalog" ssh-ed25519 AAAA...
```

The file and the folder it is in must belong to root, or to another user, and not be writable by the account June runs as. If June's account can rewrite the file, it can allow any key. On a Mac:

```bash
sudo mkdir -p /usr/local/etc/june
```

```bash
sudo sh -c 'cat > /usr/local/etc/june/allowed_signers' < allowed_signers
```

```bash
sudo chown -R root:wheel /usr/local/etc/june && sudo chmod 755 /usr/local/etc/june && sudo chmod 644 /usr/local/etc/june/allowed_signers
```

`update.example.plist` points at that path with `JUNE_ALLOWED_SIGNERS`. If you leave the variable out, the updater reads `~/.june/allowed_signers`, which is easier but only as safe as that folder. Without the file the updater changes nothing and says so in the log.

**3. Sign and push a release, from your own computer.** Merge what you want to ship to `main`, then tag the tip. The tag name must start with `v` and be higher than the last one.

```bash
git switch main && git pull
```

```bash
git -c gpg.format=ssh -c user.signingkey=~/.ssh/june_release tag -s v0.1.0 -m "June 0.1.0"
```

```bash
git push origin v0.1.0
```

Check it first with `git -c gpg.ssh.allowedSignersFile=<your copy of the file> verify-tag v0.1.0`. In 10 minutes at most the home server takes it. Protect the tags on GitHub too: in the repository's Settings, Rules, make a ruleset for tags matching `v*` that only you can create, change or delete. The signature already stops a stranger's tag, and the rule stops anyone else from pushing a stale one.

**4. Roll back.** The clean way is forward: check out the last good commit on your computer, tag it with the next number (`v0.1.2`), sign and push. The updater never moves to an older tag by itself, so a rollback is always a new, higher tag. To go back by hand on the home server, stop the updater first, or it moves forward again to the newest release within 10 minutes:

```bash
launchctl bootout gui/$(id -u)/io.github.gi-os.june-update
```

```bash
cd ~/code/june && git checkout --detach v0.1.0 && cd server && uv sync --locked
```

```bash
launchctl kickstart -k gui/$(id -u)/io.github.gi-os.june-server
```

To start the updater again, run `launchctl bootstrap` for its plist as above, after `git switch main` in the checkout.

**Going back to a version before Autonomy (0.6.0 or earlier, after 0.7.0 or later has started once).** The first start on 0.7.0 moved the profile, verdicts and caps out of `sentinel.json` into `autonomy.json` and rewrote `sentinel.json` without them, keeping the old file next to it as `sentinel.json.before-autonomy` in the data folder. 0.6.0 doesn't read `autonomy.json`, so if you go back without the next steps it runs on the default profile with no caps, and nothing tells you. By hand, in this order (`<data folder>` is the `data_dir` in your config):

1. Stop the updater (the `launchctl bootout` above) and stop June: `launchctl bootout gui/$(id -u)/io.github.gi-os.june-server`.
2. Put the kept file back as the policy file, keeping it private:

```bash
cp -p "<data folder>/sentinel.json.before-autonomy" "<data folder>/sentinel.json"
```

3. Check out the old tag and sync, as above (`git checkout --detach v0.6.0`, then `cd server && uv sync --locked`).
4. Start June again: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.gi-os.june-server.plist`.

Anything you changed under Autonomy since 0.7.0 first started (a group's choice, a cap, the Just do it limit) is **not** carried back: the restored file is what the server had before the update. Check what 0.6.0 will enforce in `sentinel.json` before you rely on it. Leave `autonomy.json` where it is; a later update forward reads it again, and a restored entry counts then only if it is stricter ([`docs/autonomy.md`](../../docs/autonomy.md)). If there is no `sentinel.json.before-autonomy`, 0.7.0 never moved anything on that server and there is nothing to put back. `june doctor` shows a "Rollback" line on a server that has the file.

**If a release fails its tests** on the home server, the updater stays on the version that ran, says so in the log with the last lines of the failed run, and doesn't try that tag again. Fix it and publish a higher tag. The tests run in a folder of the updater's own, so the copy June runs from doesn't change while they run. That folder is `release` inside `JUNE_UPDATE_WORK` (default `~/.june/update-work`), with a marker file in it: the updater removes only a folder that has the marker, never anything else you keep in `JUNE_UPDATE_WORK`, and refuses to start at all if `JUNE_UPDATE_WORK` is your home folder, `/` or the repository.

**Before it restarts**, the updater runs the new release's own config check (`june-server config-check`) against the config June really starts with: it reads the folder, the `--config` and the `JUNE_*` variables from June's own launchd file (`~/Library/LaunchAgents/io.github.gi-os.june-server.plist`, or `JUNE_SERVER_PLIST`), so it checks the file the service uses, not another one. A release that refuses that config (a setting it no longer accepts) is not installed: the log says why in one line, June keeps running on the old version, and the next check tries again once the config is fixed. (The check exits 78 for a refusal; any other failure is logged as "couldn't run the check", never as your config being wrong, and doesn't stop the update.)

After the restart it waits up to 90 seconds (`JUNE_UPDATE_READY_SECONDS`) for June to answer `/healthz`. A June that is alive and still starting is waited for, up to 10 minutes in all (`JUNE_UPDATE_READY_MAX_SECONDS`); one that launchd keeps restarting is not. If June still doesn't answer, the updater goes back to the previous version and restarts it **only if the new version never started**. The server writes a stamp (`server-started.json` in the data folder: its version and commit) as the very first thing it does, before it opens or changes anything. If that stamp is the new release's, the new version may already have changed the data it keeps, and old code over that data could loosen settings, so the updater leaves the new version where it is and logs "not going back by myself because it may have changed its data; look at its log". Then you decide: look at the log, fix it, and publish a higher tag, or go back by hand (see "Going back to a version before Autonomy" above if it is 0.7.0 or later). A copy with changes that aren't committed (`git status` shows them) is never updated; the log says so once.

**If the updater is cut off** (a power cut, a reboot) after it moved the copy and before June restarted, it knows: it writes down the commit June was last restarted on (`~/.june/update-state.running`). The next run sees that the copy is ahead of it, says "an update didn't finish", and tries the copy's version and restarts, or goes back to the one that ran. It does this only for the commit of a signed release (the same three checks as a new release: an annotated tag, the name inside matches, a good signature from an allowed key). A copy somebody moved by hand to any other commit is neither tested nor restarted: the log says "this copy is on a commit that isn't a signed release; leaving it, look at it by hand", once.

### A separate GitHub account for June's own pull requests

If June opens pull requests with your login, she can do anything you can, including approving them, because the repository's branch rules let admins skip the checks. Give her an account of her own that can propose changes and can't approve or merge them.

1. Make a new GitHub account for June (its own sign-in, with an email address you control). Turn on two-step sign-in.
2. In the repository, Settings, Collaborators, add that account with the role **Write**. Not Maintain, not Admin: those can skip rules.
3. In Settings, Rules, check the ruleset for `main`. It should require a pull request with at least one approval from someone other than the author, block force pushes, and have an empty bypass list, or one that has only you. If it lets the Admin role bypass, remove that, or the owner's own pushes can skip review too.
4. Add the tag ruleset from step 3 of the previous section, so her Write role can't create `v*` tags.
5. As the June account, make a fine-grained token (Settings, Developer settings): this repository only, with Contents and Pull requests set to read and write, and nothing else. Give it a short expiry.
6. On the home server, sign in as that account for the user June runs as, with `gh auth login --with-token`, typing or pasting the token yourself. Never put the token in the repository, in `config/june.local.toml`, or in a chat.
7. Check it: as that account, `git push` to `main` must be refused, and a pull request she opens must show "Review required" until you approve it.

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
