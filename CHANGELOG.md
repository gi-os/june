# Changelog

What changed in June, newest first. A release is a signed tag `vX.Y.Z` (see [docs/releases.md](docs/releases.md)). The server version and the API contract version are listed for each release; the iPhone app has its own version.

## Unreleased

What is on `main` today. The first release will be 0.6.0 (API contract 0.8).

### Added

- **Talk to June.** Chat with the local model with wiki memory, calls with speech on the phone and the first words in about a third of a second, and check-ins when something is worth saying.
- **Memory.** A wiki of markdown pages, a first import from the phone, place names for photos and visits, and the Today feed, Days and Map.
- **Desk.** June runs tasks and commands on the home server and asks first, builds on itself through pull requests, and keeps the local model busy when nobody is using it.
- **Claude as an option.** June can run on Claude through the API, act as an MCP client, and serve its memory to Claude as an MCP server.
- **Mail, Messages and meetings.** Read mail and Messages, tools for calendar, drafts and things for later, meetings from a notes service, and how you write.
- **Browser.** June's own browser with Bitwarden sign-ins, which you can watch and take over, and buying with a card saved in Bitwarden.
- **Setup.** `june setup`, `june doctor` and a one-line install; pairing by link; the server can update itself from `main`.
- **App.** Every screen, Learned, Desk, Settings, accessibility audits in the tests, and the App Store build settings with `ios/release.sh`.

### Security

- Sentinel, an audit log, redaction and a threat model ([docs/security.md](docs/security.md)).
- Approved browser sign-ins stay private and on the approved page.
- Stricter read-only command list (no link stops, `git --output` or `ps` environment reads).
- A check on every commit for personal data ([tools/README.md](tools/README.md)).

### Contract

- API contract 0.8, with the changes in the list at the end of [docs/api.md](docs/api.md): the unavailable error, the pairing link, voice on nights, calls, Live cards and proposals, meetings and work space, June on Claude, and learned writing style.
