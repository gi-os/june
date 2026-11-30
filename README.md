# June

A quiet AI that lives at home.

June is a personal AI that runs on your own machines. It keeps a wiki of your life, fills in a Hobonichi-style day page, sends a short morning brief, learns your habits overnight, and can hand work to other agents (local models, Claude Code, Codex) from one desk. You talk to it in an iPhone app, by text or by voice.

Nothing leaves home unless you pick a cloud agent for a task.

## Pieces

| Folder | What | Runs on |
|---|---|---|
| `ios/` | SwiftUI iPhone app | iPhone, built on a Mac with Xcode |
| `server/` | June's backend: API, wiki memory, data import, nightly jobs | Home server (always on) |
| `docs/` | Plan, API contract, design notes | |

## Machines (roles, not names)

- **GPU box:** runs the models (an AMD Ryzen AI Max laptop with 128 GB, 96 GB given to the GPU).
- **Home server:** always on. Runs the API, the wiki, the scheduled jobs.
- **Mac:** reads Apple data the iPhone can't (Messages, Notes, Mail) once given Full Disk Access.
- **iPhone:** the app, plus Calendar, Contacts, Photos, Health and Location with permission.

Everything talks over Tailscale. Real hostnames, addresses and keys live in `config/june.local.toml`, which is never committed. See `config/june.example.toml`.

## Docs

- [docs/PLAN.md](docs/PLAN.md): phases, owners, checks
- [docs/api.md](docs/api.md): the contract between the app and the server
- [docs/design.md](docs/design.md): look, colors, type, screens

## Paintings

The app's backgrounds are Claude Monet paintings in the public domain, from Wikimedia Commons: *The Water Lilies, Setting Sun*; *Impression, Sunrise*; *Water Lilies*; *Japanese Footbridge, Giverny (1895)*.
