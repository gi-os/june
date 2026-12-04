# June

A quiet AI that lives at home.

June is a personal AI that runs on your own machines. It keeps a wiki of your life, fills in a Hobonichi-style day page, sends a short morning brief, learns your habits overnight, and can hand work to other agents (local models, Claude Code, Codex) from one desk. You talk to it in an iPhone app, by text or by voice.

Nothing leaves home unless you pick a cloud agent for a task.

## Pieces

| Folder | What | Runs on |
|---|---|---|
| `ios/` | SwiftUI iPhone app | iPhone, built on a Mac with Xcode |
| `server/` | June's backend: API, wiki memory, data import, nightly jobs | Home server (always on) |
| `docs/` | Plan, API contract, design notes, [security](docs/security.md) | |

## Machines (roles, not names)

- **GPU box:** runs the models (an AMD Ryzen AI Max laptop with 128 GB, 96 GB given to the GPU).
- **Home server:** always on. Runs the API, the wiki, the scheduled jobs.
- **Mac:** reads Apple data the iPhone can't (Messages, Notes, Mail) once given Full Disk Access.
- **iPhone:** the app, plus Calendar, Contacts, Photos, Health and Location with permission.

Everything talks over Tailscale. Real hostnames, addresses and keys live in `config/june.local.toml`, which is never committed. See `config/june.example.toml`.

## Set up the server

On the always-on Mac or Linux machine, in Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
```

It installs June, then `june setup` asks a few questions (where to keep data, which model June uses, how the phone reaches it) and ends with the phone paired. How the phone reaches June matters: over Tailscale or https it can pair and approve, but on home Wi-Fi alone (plain http) it can't do either, and only this machine can use June. It needs either an Anthropic API key or a model server on your network, and no GPU. [docs/setup.md](docs/setup.md) explains each step, and how to update and uninstall. `june doctor` checks that everything works.

## Install the app on your iPhone

Once, on the Mac:

1. Open Xcode, go to Settings > Accounts, and add your Apple ID. A free one works; the app then lasts 7 days per install.
2. Install XcodeGen if it isn't there: `brew install xcodegen`.
3. Plug the iPhone in by cable, unlock it and tap Trust. On the iPhone, turn on Settings > Privacy & Security > Developer Mode (it restarts).

Then, each time:

```bash
ios/install.sh
```

It builds a signed Release build, installs it and opens it. The first time, the iPhone may ask you to trust the developer: Settings > General > VPN & Device Management.

June opens with sample data. To use your own server, open Settings in the app, enter the server's address (its Tailscale name or another https address) and the pairing code that `june pair` shows. A phone can't pair over plain http, so an address on home Wi-Fi alone does not work.

If `june pair` shows a pairing link, open it on the iPhone instead (or paste it into the server field in Settings) and tap Pair. Behind `tailscale serve` the link is an https Tailscale address, so nothing needs typing.

## TestFlight and the App Store

To put the app out for other people, see [docs/app-store.md](docs/app-store.md): the steps in your Apple accounts, `ios/release.sh` (archive and upload), the listing text, and `ios/screenshots.sh`. The privacy policy is [docs/privacy.md](docs/privacy.md) and support is [docs/support.md](docs/support.md).

## Docs

- [docs/setup.md](docs/setup.md): set June up, for someone who isn't a developer
- [docs/PLAN.md](docs/PLAN.md): phases, owners, checks
- [docs/api.md](docs/api.md): the contract between the app and the server
- [docs/design.md](docs/design.md): look, colors, type, screens
- [docs/personality.md](docs/personality.md): how June's personality starts plain and grows with you
- [docs/app-store.md](docs/app-store.md): TestFlight, the App Store listing and review notes

## Paintings

The app's backgrounds are Claude Monet paintings in the public domain, from Wikimedia Commons: *The Water Lilies, Setting Sun*; *Impression, Sunrise*; *Water Lilies*; *Japanese Footbridge, Giverny (1895)*.

## License

The code is under the [Apache License 2.0](LICENSE). The docs, the README files and [SOUL.md](SOUL.md) are under [CC BY 4.0](LICENSE-docs). The Monet paintings above are in the public domain. Copyright 2026 The June authors.
