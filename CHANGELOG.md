# Changelog

What changed in June, newest first. A release is a signed tag `vX.Y.Z` (see [docs/releases.md](docs/releases.md)). The server version and the API contract version are listed for each release; the iPhone app has its own version.

## Unreleased

Nothing yet.

## 0.6.0 (2026-12-02)

Server 0.6.0, API contract 0.8. The first release made the way [docs/releases.md](docs/releases.md) describes.

### Added

- **Talk to June.** Chat with the local model with wiki memory, calls with speech on the phone and the first words in about a third of a second, and check-ins when something is worth saying.
- **Memory.** A wiki of markdown pages, a first import from the phone, place names for photos and visits, and the Today feed, Days and Map.
- **Desk.** June runs tasks and commands on the home server and asks first, builds on itself through pull requests, and keeps the local model busy when nobody is using it.
- **Claude as an option.** June can run on Claude through the API, act as an MCP client, and serve its memory to Claude as an MCP server.
- **Mail, Messages and meetings.** Read mail and Messages, tools for calendar, drafts and things for later, meetings from a notes service, and how you write.
- **Browser.** June's own browser with Bitwarden sign-ins, which you can watch and take over, and buying with a card saved in Bitwarden.
- **Setup.** `june setup`, `june doctor` and a one-line install; pairing by link, closed unless you open it with `june pair`, and paired devices you can list and remove; the home server installs only releases you sign.
- **Proposals that last.** Proposals are saved, run out on time, and record who approved them.
- **Measuring.** A memory test runner, a model bake-off and nightly evals ([server/docs/evals.md](server/docs/evals.md)).
- **Other networks.** Reaching June with Headscale or plain WireGuard, and running it on a rented machine ([server/docs/network.md](server/docs/network.md), [server/docs/own-cloud.md](server/docs/own-cloud.md)).
- **Open source.** Apache-2.0 for the code and CC BY 4.0 for the docs, with `SECURITY.md`, `CONTRIBUTING.md` and a weekly dependency audit.
- **App.** Every screen, Learned, Desk, Settings, accessibility audits in the tests, and the App Store build settings with `ios/release.sh`.

### Security

- Signed updates: the home server moves only to a `v*` tag signed by a key kept off that machine ([server/docs/deploy.md](server/docs/deploy.md), "Signed updates").
- Approved commands run in a sandbox, and `june doctor` checks the machine.
- The workroom, a small Linux VM and proxy for June's browser and tools, is built and tested; nothing runs in it yet ([server/docs/workroom.md](server/docs/workroom.md)).
- Injection tests: hostile text in pages, mail and tools can't make June leak or act ([server/tests/injection](server/tests/injection/README.md)).
- Sentinel, an audit log, redaction and a threat model ([docs/security.md](docs/security.md)).
- Approved browser sign-ins stay private and on the approved page.
- Stricter read-only command list (no link stops, `git --output` or `ps` environment reads).
- A check on every commit for personal data ([tools/README.md](tools/README.md)).

### Contract

- API contract 0.8, with the changes in the list at the end of [docs/api.md](docs/api.md): the unavailable error, the pairing link, voice on nights, calls, Live cards and proposals, meetings and work space, June on Claude, and learned writing style.

## 0.1.0 (2026-12-02)

A first signed tag on the same commit 0.6.0 starts from, made to try signed updates. The code in it already reported 0.6.0. Use 0.6.0.
