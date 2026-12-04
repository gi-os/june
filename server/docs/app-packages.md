# App packages on the server

How the server reads, installs and runs app packages (contract 0.11, "App packages"). The design is
[`docs/app-packages.md`](../../docs/app-packages.md); this page says what is built and where it differs.

The code is in `server/src/june_server/app_packages/`; the catalog in `server/src/june_server/app_catalog/`. The 0.9 apps June writes (`apps.py`, [`docs/apps.md`](apps.md))
live beside it, not inside it.

## What a package is

A folder with `app.toml` and up to four parts: a view, tools (an MCP program, or a remote MCP server), a background
part and a skill. `manifest.py` reads it and checks every field of the design's table. A field it doesn't know fails
the check.

- Plain files only: a link, a device file or a name that leaves the folder is refused. At most 500 files and 50 MB.
- **The digest** names a package exactly: `sha256:` and the SHA-256 of one line per file, `<path>\0<sha256>\0<mode>\n`,
  sorted by path, leaving out `.git/` and the top-level `AGENTS.md`.
- **Install ids.** `con_<name>` for a package that is only a remote tool server, else `app_` and 8 random hex digits.
- **Tool classes.** A tool reads only when its manifest says `read`, its name has no write word in it (`renew`,
  `pay`, `send`…) and its server's hints agree. A tool with `money` spends. One marked `sends_as_you`, or whose name
  holds a sending word, sends as the owner. Each can only make a tool ask more.

## On disk

```
<data_dir>/packages/
  app_3f2a91c4/
    package/       the installed files
    app.json       the install record: version, digest, from, mode, pause, settings, hosts, pinned tools, accounts
    state.json     the view's own data
    cache/<account>.json   what the background part fetched
    view.json      the last good view
    runs.jsonl     one line per run or call: time, part, exit, seconds, sizes, the proxy's lines. Never shown to a model
    versions/      the last two versions, for roll back
  .keys/<install id>/<account>   real tokens, mode 600. Never in a room, and no route returns them
  .removed/        removed apps, kept 7 days for Undo
  .pending/        packages whose install card is waiting, copied so the source can't change under it
  .ca/             the app rooms' certificate authority (its key stays here)
  did.jsonl        the app's What June Did lines (the package's own record, for its limits); each also goes in What June Did
```

`packages/` is beside `apps/` (the 0.9 apps), so neither store reads the other's folders.

## Running in the workroom

Each part runs in its own room (`runtime.py`), on the workroom's sealed back end (`rooms.py` picks it).

| Part | Room | Network | What goes in |
|---|---|---|---|
| View | A fresh room per run, no proxy at all | None | Its own state, every account's cache, the settings, and the kinds of the owner's data it was granted |
| Background | A fresh room per run and per account | Its approved hosts, reads only, in an app that lists hosts. Otherwise none | Its cache, settings and its account's stand-in. The owner's data only in an app that reaches nothing |
| Tools | One room per account, stopped after 10 idle minutes | Its approved hosts during a call: reads for a read call, and the writes the tool lists for a change call. Nothing between calls | Its account's stand-in |

Code runs as `python3 -I -B` with a memory cap set before the app's own code starts. The package's files go in with
`put`; nothing comes back but what the program prints (one JSON object, size-capped) or the tool's answer.

## The app proxy

`proxy.py`. Workroom rooms for June's own hands keep `egress.py`'s proxy, which passes https tunnels through unread.
App rooms get their own, which reads inside https:

- A room trusts one certificate authority, made for app rooms only (`.ca/`). The proxy answers a room's `CONNECT` with
  a certificate for that host, reads the one request inside, and opens its own TLS to the real host with the normal
  checks. Plain `http://` is refused, and so is a tunnel to any host the app doesn't list, before anything inside it
  is read.
- One request per tunnel, with `Connection: close`, so every request is checked.
- The room's lease says what it may do now: the hosts the owner approved; `GET`, `HEAD` and the host's listed
  `queries` in a background run or a read call; also the tool's `requests` (`*` matches one path segment) in a change
  call; nothing between calls; 100 requests and 256 KB sent out per run, 50 and 256 KB per call.
- Each request that passes the app's rules is also a gate decision (`net.fetch`, target `host:443/path`), recorded,
  so the owner's rules and a pause apply.
- **Stand-ins.** An account holds `june_si_` and 32 random characters. On a request to the host bound to that account,
  in the header its manifest's `inject` names, the proxy swaps in the real token from `.keys/`. A stand-in anywhere
  else in a request (another header, the address, the body) is refused, and June pauses the app: "Library tried to
  send its key somewhere else". Resuming it is the owner's signed `policy.change`.
- An answer is read whole before it goes back into the room. One that holds the real token (a service that echoes
  it) is replaced by a `502`, so the token never reaches the room.
- A connection opened during one run or call carries nothing once that run or call is over.
- Its certificates carry key identifiers, so strict checks (Python 3.13's default) accept them. A host's certificate
  lasts 30 days and is made again a day before it ends; an older authority without key identifiers is replaced.
- It logs per request: app, part, call, method, host, path, status and size. Never queries, bodies or headers.

## Installing, updating, removing

- **Install** is an `app.install` proposal: tier `auth`, once only. Its content is the install card's text (what it
  reads, reaches, its accounts, tools and schedule), the digest and every file's SHA-256. The package is copied
  aside when the card is made; approving it checks that copy's digest, installs it, lists and pins the tools'
  descriptions (a tool the manifest lists that the program doesn't fails the install), and runs the view once. What
  June Did: "Installed Library", with Undo.
- **The card's files.** While an install or update card waits, `GET /proposals/{id}/files` lists the files of the copy
  it pins and `GET /proposals/{id}/files/{path}` returns one. Only a path on that list is read, only a text file is
  served (as plain text that a browser won't run), and bytes that no longer match the listed SHA-256 are `409`. An
  update's list marks each file `added`, `changed` (its bytes or its mode) or `removed`, and `?old=true` returns the
  installed version's text. Once the card ends, its copy is gone and so are its files (`404`).
- **Nothing half-done is kept.** The copy goes when its card ends: denied, installed, failed, or run out (on the next
  round, within seconds). An install is saved with `installing` until its first runs finish, and one that fails goes
  with any key an account got meanwhile. At start, every staged copy goes (a restart ends the cards), and so do an app
  folder with no `app.json` and an install still `installing`, each with its keys, and keys that no app folder owns:
  after a restart the app is in the list, or nothing is. A folder whose `app.json` can't be read, or isn't a record, is
  left with its keys, with a warning. An app removed before its install finished can't be put back.
- **Updates.** A catalog app whose new version reaches no further (the same kinds, hosts, queries, accounts, scopes,
  tool classes, requests, runs, links and skill text) and keeps its name updates on its own, keeping the old version
  for roll back. A new name asks, like more reach: the name says who speaks on its cards, and the card shows both.
  A tool whose description changed in such an update is held until the owner approves it. Anything that reaches
  further, and every update of an app from outside the catalog, is an `app.install` proposal whose content shows only
  what is new. A lower version is refused.
- **Remove** is `app.remove`. The owner's own delete is the approval. Its rooms stop, its keys are deleted, its grants
  end, and the folder waits in `.removed/` for 7 days. Its note cards leave Today, a kept one too, and what still waits
  to act on it (a call of its tools, a link, an update, a mode change) is withdrawn, with its card. Put back brings its
  note cards again, a kept one kept; June asks again for a tool call it still needs.
- **Through the 0.9 routes.** `GET /apps` lists installed packages beside the apps June made, most recently updated
  first, each with `parts`, `publisher`, `version` and `from`. `GET /apps/{id}`, `refresh` and `actions` run a
  package's view as `app.run` (like a 0.9 app, also while June is paused) and answer with `about`. A paused package,
  one without a view, or one that needs a workroom this server lacks shows its last good view without running; a
  paused one's actions are `409`. `DELETE /apps/{id}` is the remove above.

## Modes, pauses and accounts

- An app's own mode starts at `ask`; a new account starts `read_only`. The stricter wins.
- Doing less applies at once: an account or the app to read only, a pause, muting notes. Doing more (to `ask`,
  resuming an app June paused) is a `policy.change` proposal (tier `auth`, target the install id, with
  `@<account id>` for an account).
- **"Allow changes".** `POST /apps/{id}/accounts` with `allow_changes: true` makes the account read only and answers
  with a `policy.change` proposal that sets it to `ask` once signed. The switch is a signed change, not a request's
  word.
- `key` accounts work: `PUT /apps/{id}/accounts/{account}/key` (over Tailscale, https or this machine) keeps the key
  in `.keys/`. Signing in with OAuth to an app's own service isn't built yet (`409`): June has no OAuth client for
  local hosts on `main`.

## Tools and the gate

- The model sees an app's tools as `mcp__<install id>__<tool>` (a long name is cut and ends in a short hash, so it fits
  64 characters and still names one tool), in the same function shape as other tool servers' tools, with an
  `account` argument (the account labels; `june_account` when the tool has an `account` of its own) when the app has
  accounts. Labels are unique in an app, and account ids are never used again, so an old card can't reach a newer
  account. Left out: a paused app, a held tool, and a tool that changes things when no account is in `ask`.
- Just before a call runs, after its card waited or not, the app is checked again: paused, removed, the tool held, the
  account gone or set to read only, and it doesn't run.
- In a Desk task, a call that needs Face ID or spends money goes on a card of its own, so its tier and cost are
  signed.
- A call is `app.read`, `app.change` or `app.spend`, or `message.send` for a tool that sends as the owner. The target
  is `<install id>/<tool>@<account id>`. No autonomy group covers them, and only a grant lifts an `ask`.
  `app.change` is tier `tap` with an `undo`, `auth` without; `app.spend` is `auth` with its money argument as the
  cost.
- **The exit rule.** After outside text, every read asks first, tier `auth`, showing its arguments. A free pass for
  arguments made only of the owner's own words or this app's earlier answers (`from_owner_or_app`) is off: its word
  test read only some scripts and skipped short words and single digits. Anything that looks like a secret in the
  arguments is refused.
- What a tool returns is outside text: it taints the turn and is fenced as from that app.
- `app.run` gates each background run: a pause stops it. At most 96 runs a day per app.

## Gate kinds

| Kind | Default | Floor | Limit |
|---|---|---|---|
| `app.read` | allow (a "reads" kind) | | |
| `app.change` | ask | | 60 an hour |
| `app.spend` | ask | ask | 10 a day |
| `app.run` | allow (a "reads" kind) | | 96 a day per app, counted by the app store |
| `app.install` | ask | ask | 10 a day |
| `app.remove` | ask | ask | 10 an hour |
| `app.write` | ask | ask | 20 an hour |

`app.read`, `app.run`, `app.remove` and `app.write` are the 0.9 apps' kinds, defined once in `sentinel.py` and used by
both. A "reads" kind is allowed while June is paused, so the app store refuses an app tool read and a
background run itself while she is paused. `app.change` here is an app tool that changes something (contract 0.11);
0.11 calls June changing one of her own apps `app.write`.

`app.spend` is money to `intents.py` and `grants.py`: Face ID, and a grant needs a cap. `app.install` is once only.

## The catalog

`catalog.py`. Reviewed packages that come with each release, in `server/src/june_server/app_catalog/` until `AGENTS.md` gives pond the
top-level `catalog/` (a line only the owner adds).

```
server/src/june_server/app_catalog/
  README.md        how to add an app, and the review checklist
  index.toml       serial, and each [[app]]: id, version, digest, path, reviewed. [[withdrawn]] pulls versions
  index.toml.sig   the release key's signature (ssh-keygen -Y sign -n june-catalog), made by each release
  apps/<id>/       each app, whole
```

- June trusts the index only when its signature checks against the allowed-signers file the updater uses
  (`JUNE_ALLOWED_SIGNERS`, by default `~/.june/allowed_signers`). She keeps the highest `serial` she has seen in
  `<data_dir>/packages/.catalog-serial` and refuses a lower one. A catalog that fails a check counts as empty, and
  `june app catalog` says why. The repository has no `index.toml.sig` yet: a release signs it.
- Each entry's package must match the digest the index pins when it is installed or updated.
- `GET /apps/catalog` lists the newest version of each app, with what its install card would show. `POST /apps/install`
  makes the install card for one.
- At start and every 6 hours, each installed catalog app whose newer version reaches no further updates by itself;
  one that reaches further asks. A withdrawn version is paused by June, with the catalog's reason.
- Two sample apps: `june.countdown` (a view, no data, no network) and `june.spending-watch` (reads `money`, a
  background part that notes a category over its limit, no network). `tests/test_app_catalog.py` checks every entry's
  digest and runs each app on its samples.

## The developer kit

`kit.py`, as `june app`:

| Command | What it does |
|---|---|
| `june app new <dir> [--view] [--tools] [--background]` | A package from a template that passes `check`, with `sample/` and an `AGENTS.md` guide for a coding agent (left out of the digest). The tools template is an MCP server written with the standard library, since the workroom has no MCP package |
| `june app check <dir> [--catalog] [--no-run]` | Everything an install checks, plus: secrets in its files (the kind, never the line), addresses in its code that aren't listed hosts, read tools whose names say they change things, a run of the view and background part on the samples, and a start of the tools program that lists its tools, as an install does first. When the program stops, the check shows its last error; an install, the owner and the model hear only that it stopped. Prints the install card. 0 only when clean |
| `june app run <dir> [view\|background\|tool NAME] [--catalog] [--args JSON] [--action ID --values JSON]` | One part on the samples (`--catalog` for a catalog app, as the bundled examples are), with the real app proxy: hosts, methods, `requests`, budgets and stand-ins, playing answers from `sample/http.jsonl` over TLS |
| `june app install <dir>` | Leaves the package in `<data_dir>/packages/.inbox/`; the running June makes its install card within seconds, and the command waits up to 12 seconds to say so, or says why she can't (a package that needs the workroom, on a server with none). Always an outside app |
| `june app logs <install id> [--part P]` | Each run and call, with the proxy's lines and the app's own error output |
| `june app import-truffle <file or folder> [--out DIR]` | See below |
| `june app catalog` | What the catalog holds, and whether its signature checks |

It runs in the workroom when this machine has one, else as a plain program with a line saying it isn't fenced.

## The Truffle importer

`truffle.py`. Truffle's format is public: the SDK repository (github.com/deepshard/truffile, MIT) and its docs
(github.com/deepshard/docs, `sdk/accounts.mdx`), read in November 2026. Only remote connectors are imported
(`truffile_version: 5` with `metadata.foreground.connector.upstream_url`); an app with a process or a background part
needs Truffle's runtime and is refused. The result is a connector package, version `0.1.0`, publisher "Imported from
Truffle", an outside app. The sign-in step's scopes all go to `scopes_write`, since Truffle doesn't split them, so the
card says the token can write even in read only. Client ids and secrets, env vars, the redirect address, other steps,
the icon, identity mapping and transport settings are dropped and listed by name, never by value. The server has no
YAML library, so the importer reads the block YAML these manifests use and refuses the rest, with the line number.

## Notes from apps

`notes.py`. A background part has no hands: it prints notes, the items each rests on, and its cache. After each run
June checks every note:

- **Shape and sizes**: 20 notes and 200 items a run, a key per note, 280 characters of text, 1 to 10 items, up to 3
  links, an act's arguments up to 2 KB. A run that doesn't fit fails as a whole; the last notes stay.
- **Clean text**: control and direction characters go, and `redact` runs on texts, titles and fields.
- **Links**: `https` to a host the app lists and the owner approved, with no user or password. Others are dropped.
- **Grounding**: every item it points at is from this run; every number (`$84.20` is `84.20`) and date (`Dec 4` is
  `…-12-04`) in its text is in those items; its act names one of the app's tools, and every value in the act is in
  the items (an id or a part of one, a title, a field), the tool's own list of values, or a money tool's fixed
  currency. A note that fails is kept with `checked: false`, without its act, and nothing acts on it.
- **Repeats**: the same key in the last 7 days replaces the old note: the same card, and no new push. A note with a new key but the same words, from the same account, is not a new card while the card of the first is on Today.
- **Expiry**: 7 days unless the app says less, at most 30. Notes are kept 30 days in the app's `notes.json`.

A note is outside text: it reaches a prompt only fenced as from its app. `normal` and `high` notes make a Today card
that speaks as the app (its name and pebble, the text, its links); `low` ones wait for the check-in or the recap. A
`high` note also makes an `apps` push, at most 2 per app a day. With `notes_muted`, notes are kept but make no cards,
pushes or actions. At most 50 notes per app a day.

Pushes go to `<data_dir>/packages/outbox.jsonl` for the push sender (PR 119). In quiet hours (`[worker]
quiet_hours`) a push gets `not_before`, the end of the quiet hours; an action a grant covers runs anyway.

## Links and acting on notes

`acting.py`. The owner's answer: a background app may make June act. The app has no hands; June acts, through the
gate.

- **Links.** A link lets one app's notes lead June to one tool: one of the same app's tools (run as the note's own
  account) or another app's (`<install id>/<tool>@<account id>`). Nothing crosses without one. `POST /apps/{id}/links`
  makes an `app.link` proposal, once only and signed with Face ID (stricter than the contract's tap for a plain link,
  as the build plan asked); `DELETE` applies at once; `GET` lists them, and so does `AppAbout.links`. Three denied
  proposals from one app's notes in 7 days pause its links, and a card says so; making the same link again turns it
  back on. Links to June's own hands (`reminder.write`, `mail.file`, `mail.draft`) are refused for now: they come
  with the autonomy settings, which aren't on `main`.
- **The notes turn.** When a run's checked notes come from an app with links, June runs one short turn on the model
  at home (never a cloud model: nobody is there to answer a consent question). The prompt holds the notes fenced as
  outside text and nothing else: no memory, wiki, files, browser or commands. The tools are only the linked ones,
  each with a `note` argument naming the note it is for. At most 3 calls, one model call, and it ends. With no link,
  or the model down, nothing is called and the notes are cards.
- **The gate's order**, for each call: June or the app paused: refused. Not linked, or not the note's own account:
  refused. A secret in the arguments: refused. A kind that never runs from a note (sending as the owner, sign-ins,
  installs, links, policy, secrets, commands, typing and checkout in the browser, any kind whose floor is ask except
  a payment under a grant): a proposal. A note that isn't checked, or arguments that aren't from its items: a proposal.
  A second call for one note, or a call to the same app's tool that isn't the note's own act: a proposal. Past a limit
  (3 a run, 5 per app and 20 across apps a day, 2 payments a day), or the same call already run from a note this week:
  a proposal. Then a read runs, and so does a call a grant covers when the grant was made from that app's notes
  (`trigger` `app`, `source` the app) and the call holds no free text (a grant can't fix an argument yet, so it
  covers only ids from the note's items, numbers and the schema's values). Money runs only under an `app.spend` grant
  with a cap. Anything else is a proposal with `trigger` `app`, "From Library's note: …", and one `needs_you` push
  per run; at most 5 such proposals per app a day.
- What a covered call did is in What June Did with `trigger` `app`, `source` the app, `note_id` and the grant.

## Not built yet

- The note card's act button (`act_note`), Keep and Not now: they come with the one stream (issue 115). Low notes in the check-in and the recap.
- A grant's fixed argument values, so a grant made from notes could cover free text it fixes.
- Links to June's own hands, and Just do it for the groups that stay home: they need the autonomy settings.
- The install card's link switches (`background.links`) as editable details.

- A package's own Python dependencies (`pyproject.toml` with `uv.lock`) aren't installed in its room. Its code may use
  the standard library and what the workroom image has. The image has no `mcp` package, so a local tools part speaks
  MCP itself, as the kit's tools template does with the standard library.
- Data kinds other than `money` are handed in empty. `money` comes from `State.app_data`, the same numbers a 0.9 app
  and `GET /money` see.
- The install card's switches (links, settings) as editable proposal details; settings are set with `PATCH` after
  install for now.
- Re-listing tools every ten minutes to hold changed descriptions: descriptions are pinned at install and checked
  again at each update.
