# June on a machine you rent

June runs at home by default. This page is for when it can't: you have no machine that stays on, or no good place for one. You rent a small machine from a cloud provider, put June on it, and reach it from your phone through a tunnel. You hold the keys.

There is no hosted June. The project does not run a service for you, on purpose: a service the project runs would give the project's people a way into your data. Here the provider rents you a machine and nobody else sits in the middle. The provider can still look at its own machine, and you should read "What the provider can see" before you start.

**What has been run.** Nothing here was run on a real cloud machine: the author has no cloud account, and nothing was created on one. What was run, on a Mac in throwaway folders: the cloud-init file's own checks (below), the settings checks, and the signed-release check on a made-up repository. Every other command on this page is marked "Not run."

## What you get

A small Linux machine (Ubuntu 24.04 LTS or Debian 12 and newer) with:

- one `june` account that runs June. It can't log in and has no sudo.
- one `admin` account for you, with an SSH key and no password, reachable only through the tunnel.
- a firewall where nothing is open to the internet except one UDP port, the WireGuard tunnel's.
- June, installed from a release tag that you signed, listening only on `127.0.0.1`.
- an https front (nginx) on the tunnel's address, so approvals and pairing work ([network.md](network.md) says why).

```
phone ──WireGuard (one UDP port)── cloud machine ── nginx (tunnel address, https) ── June (127.0.0.1)
```

## Before you start

- A cloud provider account, and a machine with a public address. The smallest size is enough for June with Claude as the brain. Pick a region near you.
- A computer with the WireGuard tools (or the app), `git` and `ssh-keygen`. Not run: `sudo apt install wireguard` on Linux, or the WireGuard app on a Mac.
- A Claude API key, if Claude is the brain (see "The brain").
- A signed release of June, and the public half of the key that signs it. How to make a signing key and sign a tag is in [deploy.md](deploy.md), "signed updates". There is no release yet on a fresh repository: without one the machine stops and says so, on purpose. It does not install a branch.

## Steps

### 1. Make keys

On your own computer, not on the cloud machine. Not run.

```bash
umask 077
wg genkey | tee admin.key | wg pubkey > admin.pub
ssh-keygen -t ed25519 -f ./june_admin -C "june admin"
```

On the phone, in the WireGuard app, add a tunnel "from scratch": the app makes the key and shows its public key. Write that public key down. The phone's private key stays on the phone.

Pick the tunnel's addresses: a small private range that none of your own networks use. The server takes the first, the phone the second, your computer the third.

### 2. Fill in the file

Copy [`deploy/cloud/cloud-init.yaml`](../deploy/cloud/cloud-init.yaml) and replace each `REPLACE_ME`:

| Where | What |
|---|---|
| `ssh_authorized_keys` (user `admin`) | The contents of `june_admin.pub` |
| `JUNE_TAG` | A release tag, such as `v0.1.0` |
| `TUNNEL_SERVER` | The server's tunnel address with its mask |
| `TUNNEL_PHONE`, `TUNNEL_ADMIN` | The phone's and your computer's tunnel addresses |
| `PHONE_PUBLIC_KEY`, `ADMIN_PUBLIC_KEY` | The two public keys. Public keys only |
| `allowed_signers` | `june-releases namespaces="git" ssh-ed25519 <the public half of your release signing key>` |

Nothing secret goes in this file. A provider can show user data to everything that runs on the machine. If the file ever holds a private key, that key is spent. The machine makes its own tunnel key on first boot; you only ever give it public keys. The file refuses to run with a value left as `REPLACE_ME`, with a branch instead of a tag, or with a tag that has no good signature from your key. It checks every value before it changes anything.

### 3. Make the machine

In the provider's screen, make a machine with that file as its "user data" (some providers call it cloud-init or a startup script). Choose Ubuntu 24.04 LTS or Debian 12 or newer. Add your SSH key in the provider's form too if it insists, but the file is what decides who can log in: `admin` only, by key, and only through the tunnel.

Then, in the provider's firewall screen, allow incoming UDP on the tunnel's port (51820 unless you changed it), and nothing else. The machine's own firewall does the same, so this is a second lock. It also covers the few minutes before the machine's firewall is on.

Not run, since no cloud machine was made. The first boot takes a few minutes: it updates, installs, makes the keys, installs June and starts it. The log is `/var/log/cloud-init-output.log`, which the provider's web console can show.

### 4. Give the tunnel the server's key

At the end of the first boot the machine prints its public key and the certificate's pin to its console, which the provider's web console shows (two lines starting `june-cloud: the server's public key` and `the certificate pin`). Both are public. Copy them.

In the WireGuard app on the phone, finish the tunnel:

- Peer public key: the server's public key.
- Endpoint: the machine's public address and the tunnel's port (or a name for it).
- Allowed IPs: the server's tunnel address, with `/32`. Persistent keepalive: 25.
- Activate on demand: on for cellular, and for Wi-Fi if you like.

Do the same on your computer with its own key (`admin.key`).

### 5. Log in and finish

With the tunnel up on your computer (not run):

```bash
ssh -i ./june_admin -l admin <server-tunnel-address>
```

SSH answers only inside the tunnel. If it doesn't, the provider's web console gets you in as a last resort, and `sudo cat /var/log/cloud-init-output.log` says what stopped.

Set the machine's time zone, since check-ins and quiet hours follow the server's clock:

```bash
sudo timedatectl set-timezone <your time zone, such as Europe/Paris>
```

Put the Claude key where June reads it. The key must not appear on screen or in a command's arguments, so it is read without echo and passed in on standard input. Not run.

```bash
read -rsp "Claude key: " KEY; echo
printf '%s' "$KEY" | sudo -H -u june sh -c 'umask 077; mkdir -p "$HOME/.june/data/secrets"; cat > "$HOME/.june/data/secrets/anthropic_key"'
unset KEY
sudo systemctl restart june
```

Then check it, and pair. Pairing opens a ten-minute window and prints a link:

```bash
sudo -H -u june /var/lib/june/.local/bin/june doctor
sudo -H -u june /var/lib/june/.local/bin/june pair
```

**`june doctor` will report the public URL as not answering, and exit with an error, on a healthy machine.** Its check uses Python's normal certificate trust, and this machine's certificate is one it made for itself. The other lines are still true. To check the front the way the phone does, trust that one certificate explicitly, which keeps certificate checking on (not run on a real machine; the same `curl --cacert` form was run against a throwaway TLS server and answered 200, and without `--cacert` it refused):

```bash
sudo curl --cacert /etc/june-cloud/tls/cert.pem https://<server-tunnel-address>/healthz
```

The link it prints has no `pin`. Add it yourself, from the line the machine printed, as [network.md](network.md) explains ("The pairing link and `pin`"), and open the link on the phone with the tunnel on. The app and the server both need contract 0.10 for the pin. Until then, an app from before it will not accept a self-made certificate, and approvals will not work. Pairing and approvals are the two things that need it.

### 6. Update June

June does not update itself here. When you sign a new release (see [deploy.md](deploy.md)):

```bash
sudo june-cloud release v0.2.0
```

It fetches that tag, checks its signature against `allowed_signers`, and only then installs it and restarts June. It installs the exact commit it checked, not the tag's name, so a tag that someone moves a moment later is not followed. A tag with no good signature, a branch, or a tag from another key is refused, and the version that runs stays. June's `SOUL.md` is copied from that release the first time; an edited copy is kept. (The refusals were run on a made-up repository; installing was not.) To update the system itself, Ubuntu images normally turn on automatic security updates; check with `systemctl status unattended-upgrades`.

## What changes away from home

- **No Messages, and nothing from your Mac.** Messages and the Mac's notes and photos are read on a Mac. A rented Linux machine has none of that, so those sources are off. (The Mac could be reached over another tunnel, but this page doesn't set that up.)
- **The brain is a cloud model.** There is no GPU on a small machine. See "The brain".
- **What your phone sends is stored there.** Health, places and calendar items that the app sends to the server are saved on the rented machine's disk.
- **Mail, if you connect it,** puts its app password and its messages on that disk too. By default `mail` is in `never_send`, so June does not send it to Claude, but the provider could still read the disk.
- **The browser** runs on a data centre address. Some sites treat those differently. Chromium needs system libraries (nss, cups, drm, xkbcommon, gbm, asound, pango, cairo, fonts and a few more). The first boot does **not** install them, so June's browser will not start until you do. Playwright has an installer for them (`playwright install-deps`), but it would run as root from a folder that June's account can change, so the cloud-init file leaves it out on purpose. Install them with `apt` yourself, with the package names for your release: Playwright's `nativeDeps.ts` file lists them by release. Not run. `june doctor` reports the browser as missing until then.
- **Another place to look after.** A machine on the internet needs updates, a backup, and someone watching the bill.

## The brain

Pick one of these two. Both are clouds. Neither is "local".

**Claude through its API.** The setup above: `[brain] provider = "claude"`. Your words and the pages June looks things up in go to Anthropic, under the rules in [claude.md](claude.md). What stays home for good, even from Claude: everything in `never_send` (by default messages, mail, health, money, location), recordings, and any space whose own cloud rule is not `allowed`. A page marked `cloud: never` is in that last group: it is left out of what Claude sees, and Claude is told it can't see it. On a Claude brain the global setting `cloud` can't be `never` (the server answers `409`), because there is nothing else to answer. Those rules stay on the machine: June leaves content out of the request. The provider of the machine is a different matter: see below.

**A model server you rent (a GPU machine), as the brain.** June treats `[machines.gpu]` as local. So the `cloud` rules and `never_send` do **not** keep anything from it: everything the local model reads, it reads, including whatever you imported. A rented GPU machine is someone else's computer. If you use one, treat it as the provider's disk: do not point it at mail, messages, health or money data. Keep the model server on the same tunnel network, never on a public address. This path is not built or tested here.

## What the provider can see

The provider can read everything on the machine. That includes its disk, its memory, and its snapshots, whichever way it is encrypted for you. Not because it will, but because that is what renting means: the provider runs the hardware that runs yours.

- **Disk encryption** helps with stolen disks, discarded hardware and copies of snapshots that leave the provider. Most providers encrypt their storage already. It does not stop the provider's own staff or a legal order from reading the machine while it runs, because the key has to be on the machine for June to use the data.
- **A key you type yourself** makes it harder, not impossible. You can put June's data folder on an encrypted volume that the machine opens only when you give it a passphrase over the tunnel after each boot. Then a snapshot taken while the machine is off is unreadable. A snapshot or a look at the machine while it is running still is not. This is not built here, and a restart leaves June down until you unlock it.
- **What you can choose is what goes there.** Keep out of a rented machine what you would not want a provider's employee to see: mail, messages, health. `never_send` keeps them from Claude, not from the disk.
- **Who else.** Anthropic sees what June sends it, under its terms. The provider of the machine sees that your machine talks to Anthropic, and how much, but not what, because it travels over https.
- Your phone's traffic to the machine is encrypted by the tunnel and again by https. Someone watching the machine's network sees the tunnel's port and how much data moves.

## Backups and snapshots

Everything June keeps is the data folder, `/var/lib/june/.june/data`: the wiki, devices, uploaded images, and the Claude key under `secrets/`. Your settings are `/var/lib/june/.june/config/june.local.toml`.

- **Provider snapshots** take the whole machine, including the tunnel's private key, the certificate's key and the Claude key. They are easy, and the provider holds them. Delete old ones, and treat access to the provider's account as access to June. Turn on two-step sign-in there.
- **Your own copy** goes to a place you control, for example your own computer, over the tunnel. Stop June first so the copy is whole. Not run:

```bash
ssh -i ./june_admin -l admin <server-tunnel-address> 'sudo systemctl stop june && sudo tar -C /var/lib/june/.june -cf - data config && sudo systemctl start june' > june-backup.tar
```

The copy has the Claude key in it. Keep it somewhere encrypted. If you only want the notes and not the key, leave out `data/secrets`.

## What it costs

In rough words, since prices change and differ by provider; look at your provider's page before you pick:

- A small machine for June with Claude as the brain costs about as much a month as a coffee or two. Choose the smallest size that has a couple of gigabytes of memory, since the browser is the hungry part.
- The Claude API is billed by use. A quiet month is small, and heavy use of the strongest model is not. June's own caps are in `[worker] cloud_daily_tokens` and in the autonomy settings.
- A GPU machine is billed by the hour. Left running all month it costs many times what the small machine does. Stopping it when you don't need it is the only way to keep it cheap.
- Snapshots and extra disks cost a little each month.

## Moving back home

Not run, since there is no cloud machine here. The data folder moves; the address does not, so phones pair again.

1. Install June at home as in [deploy.md](deploy.md) and run `june setup`.
2. Stop June on the cloud machine (`sudo systemctl stop june`), take a backup as above, and copy `data/` (without `secrets/`) into the home install's data folder. Put the Claude key in again there if you use Claude.
3. Start June at home, and pair the phone with its new address. Delete the cloud tunnel from the phone's WireGuard app, or leave it off.
4. Check that home works. Then delete the cloud machine in the provider's screen, and every snapshot and disk of it. Deleting the machine is what ends the provider's copy; do it last.

## What was run

- `server/tests/test_cloud_deploy_files.py`: the cloud-init file reads as YAML (the test has its own small reader, and its result matches Ruby's YAML parser on this file); opens no port to the world except the tunnel's; holds no key and no real address; runs June as a user without sudo; binds June to `127.0.0.1`; and the embedded script passes `sh -n`.
- The script's settings checks, with made-up values: a missing key, a branch where a tag should be, a value with a command stuck on, a tunnel address with no mask, an unset signer file and an unset SSH key all stop it with one line saying which. A value with `; reboot` on the end is read as text, never run.
- The signed-release check on a made-up repository: a good tag installs (up to the point where the installer would run, which got the checked commit's hash, not the tag name), and an unsigned tag, a tag from another key and a branch named like a tag are refused. The config and `SOUL.md` were written as the `june` account in a test folder, and an edited `SOUL.md` was kept.

Not run: first boot on a provider, WireGuard, nginx, the installer on Linux, Chromium's libraries, the phone, `june doctor` and `june pair` on the machine, backup and move-home commands.
