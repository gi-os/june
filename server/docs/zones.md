# Zones: who holds what on the home server

Without zones, everything June has runs as one account: the web server, the model's tool loop, the
Bitwarden session that can fill any saved password or card, the Claude API key, and the reader of the
Messages database with its Full Disk Access. One bug in the server, or one command that gets out of its
sandbox, reaches all of it.

With zones on, the home server has four parts:

| Zone | Runs as | Holds | Does not hold |
|---|---|---|---|
| **Core** | `junebox` | The server, the gate, the model loop, memory, the browser (for now) | The Bitwarden session, the Claude key, Full Disk Access |
| **Keys** | `junekeys` | The Bitwarden session and the Claude key, in `~junekeys/keys/secrets` (700) | Anything of Core's but a read-only look at its audit log |
| **Messages reader** | `junereader` | Full Disk Access, and a read rule on your Messages folder | Any secret, anything of Core's |
| **Workroom** | a VM | Commands, and later the browser (another piece of work: `workroom.md`) | |

Core reaches Keys and the reader through a socket each, in `/var/june/keys` and `/var/june/readers`.
Those folders let in only the group `junecore`, which has Core's account in it and no one else. On top of
that, Keys and the reader check the caller's user id on every connection (the kernel says who is at the
other end) and close any connection that isn't Core's.

## What Keys answers

A few exact requests, and nothing else. There is no "list everything" and no "give me the vault".

| Request | What it gives | What it checks |
|---|---|---|
| `status` | What is set up | Nothing secret in it |
| `accounts` | The logins saved for one https page: names and user names | The page is https |
| `cards` | The saved cards: names, brands, last four digits | |
| `login` | One password | The gate's record (below), that the login is saved for that very site, https, one use per record |
| `card` | One card | Both of Keys' own caps are set, the amount fits under them and under today's total, the gate's record for that amount and site, one use per record |
| `forward/<name>/…` | One request to the service a key is for, with the key put on in Keys | The key's name, its host, and the paths it is for (`/v1/messages`, `/v1/models` for Claude) |
| `outlook/trade` | Nothing back but which tenant and user signed in: Keys trades a work Microsoft 365 sign-in's code and keeps the tokens (issue 391) | The answer has exactly the four Graph read scopes, an ID token made for June's client id, and the pinned tenant and user. Its epoch is above Keys' floor and not older than the tokens Keys has |
| `outlook/graph/…` | One Graph read, `GET` only, with the account's token put on in Keys | The path is one of the read paths under `/v1.0/me` (mail folders, messages, calendar view, contacts), to `graph.microsoft.com` alone |
| `outlook/check`, `outlook/clear` | That a token works (refreshed if it had to be), or the tokens deleted | A clear carries the disconnect's epoch, raises Keys' floor to it, and removes the tokens only if they are at that epoch or older |

Every request is a line in Keys' own log (`~junekeys/keys/keys.log`), with who asked, what for and how it went,
never the secret. Core can't write that log.

## The gate's record

Every action June takes is checked by the gate in Core, and each check is a line in Core's audit log.
When Core asks Keys for a password or a card, it names that line. Keys reads the audit log (a read-only
rule the set-up adds) and checks that the line:

- is a check of the right kind (`browser.signin` for a login, `browser.checkout` for a card);
- is for the same site, and for a card the same amount;
- was allowed, or was asked and comes with the owner's approval;
- is less than a day old (`record_hours` in `keys.toml`);
- fits its hash and the line before it;
- has not been used for a fill before.

## Turning it on, and back

The set-up script prints what it would do and changes nothing unless you add `--apply`. `--apply`
needs `sudo`; it is yours to run on the home server.

```bash
sh server/deploy/dedicated-user.sh --apply
```

```bash
sh server/deploy/dedicated-user.sh --zones
```

```bash
sh server/deploy/dedicated-user.sh --zones --apply
```

The first makes Core's own account, if June doesn't have one yet. `--zones --apply` then does this, in order:

1. Makes the accounts `junekeys` and `junereader` (standard, hidden, no admin, no shell) and the group `junecore` with only `junebox` in it.
2. Makes the folders: `~junekeys/keys` with `secrets/` and `bitwarden/` (700, Keys'), `/var/june/keys` (710, Keys', group `junecore`), `/var/june/readers` (710, the reader's, group `junecore`), and `/usr/local/libexec/june` and `/Library/Application Support/June` (755, root's).
3. Installs June's code for Keys and the reader in `/usr/local/libexec/june`, owned by root, so Core can't change what they run. It makes `june-reader-python`, a copy of Python signed for this Mac only, so Full Disk Access names that program and no other.
4. Writes `keys.toml` (root, 644), with the spending caps from June's settings (amounts only). It does this once: later runs leave your edits alone.
5. Moves the Claude key file that `[claude] api_key_file` names into Keys' `secrets/`, and deletes Core's Bitwarden session. The key is read as Core's account and written as Keys': root never opens a path from June's settings, and a key file that is a link stops the script before anything changes. A key that comes from an environment variable, or sits in a folder Core's account can't change, is yours to move (below); the script stops and says so.
6. Adds read rules, each set by the account whose files they are: Keys may read Core's `audit.jsonl` (and pass through the folders above it); the reader may read your Messages folder. Your Terminal needs Full Disk Access for that step.
7. Keeps Keys' folder, and Core's `browser/` and `secrets/`, out of Time Machine (`tmutil addexclusion`, as the account each belongs to).
8. Installs and starts the two launch daemons, `io.github.gi-os.june-keys` and `io.github.gi-os.june-reader`.
9. Points June's settings at them (it keeps a `.bak` of the file, and a `chat_db` you had set as `[zones] chat_db_before`) and restarts June:

   ```toml
   [zones]
   keys_socket = "/var/june/keys/keys.sock"
   claude_key = "anthropic"

   [inbox]
   chat_db = "/var/june/readers/messages.sock"
   ```

Then three steps are yours: unlock Bitwarden as Keys (the script prints the line), give Full Disk Access
to `/usr/local/libexec/june/bin/june-reader-python` and take it away from whatever ran June before, and
restart the reader. Then check:

```bash
sudo -u junebox -H june doctor
```

```bash
sh server/deploy/dedicated-user.sh --check
```

`june doctor` has a **Zones** line (on or off, and whether each zone answers) and **Hardening** lines: each
zone runs as an account of its own, from code Core can't change, Keys can read the audit log and has both
caps, and no copy of what Keys holds is left in Core's folder.

To move back, `--undo-zones --apply` takes the settings out (and puts back a `chat_db` you had), stops and
removes the two services, moves the Claude key back to the file your settings name, and takes the read rules off. The accounts and folders stay until you remove them (the
script prints how). Unlock Bitwarden for June again afterwards. It also deletes Outlook's tokens from Keys' folder, since nothing can use them there once Keys is gone. Disconnect Outlook in Setup first; after the move, Outlook asks you to sign in again.

With nothing in `[zones]` and no `.sock` in `chat_db`, June works as she always has, and `june doctor`
says the split is off.

A Claude key the script couldn't move, or a new one, goes to Keys by hand and not through `june setup` (which would put it back in
Core's folder, and `june doctor` would say so). Paste it, then press Return and Control-D:

```bash
sudo -u junekeys sh -c 'umask 077; cat > ~/keys/secrets/anthropic_key'
```

## Honest limits

**What still passes through Core's memory.** A password, on its way into the sign-in page: Keys hands it to
Core, and Core types it into Chromium, which runs in Core. The same for a card at checkout. That stays so
until the browser moves into the workroom and Keys can type into it there itself. Claude's prompts and
answers pass through Core too (the key does not). So does June's browser profile, with every site she is
signed in to: Chromium under Playwright locks its cookies with a key anyone can know (Playwright's "mock
keychain"), so a copy of the profile is a set of working sign-ins. The set-up keeps it out of Time Machine and
`june doctor` warns when it is in a backup; the fix itself is the browser moving into the workroom, or
Chromium using a real Keychain key, which is a change to `browser.py` of its own. The mail accounts' app passwords (`secrets/mail.json`),
tool servers' header files and the phones' device tokens are still in Core: Keys doesn't serve them yet.

**What a bug in Core can still ask Keys for.**

- The names and user names of the logins saved for any https page, and the names and last four digits of the cards.
- A password for a site, if the audit log has a recent sign-in check for that site that no fill has used, and the login is saved for that very site.
- A card, if the audit log has a recent checkout check for that amount and site, and the amount fits under Keys' own caps.
- Any number of Claude requests on the key Keys holds, to `/v1/messages` and `/v1/models` only. Keys doesn't ask the gate for these.
- Any number of Graph reads of the Outlook account, `GET` on the read paths only. Keys doesn't ask the gate for these
  either: Core reads the account on its own clock, as it reads IMAP mail. A read token can't send, move or delete, and
  Core never gets the token itself, so a bug in Core can read the account while it runs, but can't take the account away.

Why the gate's record limits that: a bug that skips the gate gets no password and no card, because there
is no check line for it. But Core writes its own audit log, so Core taken over completely can write a line
that looks like a check. What it can't do is hide it: each fill is in Keys' log, which Core can't write,
and in the hash-chained audit log; logins only go to the site they are saved for; cards stop at Keys' own
daily cap. The next step is the phone-signed approvals (another piece of work): then Keys can check the
phone's signature on the approval itself, which Core can't forge.

**One kernel.** Core, Keys and the reader are accounts on one macOS kernel. A kernel bug, a way to root, or an
admin account taken over crosses every one of these fences. This is a fence between users, not a wall. Meta's
Muse kept its credential store outside the agent's container, and in November 2026 researchers still reached
it because both shared a kernel. The workroom VM is the stronger wall, for the parts that move into it.

**Full Disk Access belongs to a program, not to an account.** Give it to `june-reader-python` only. If Core's
Python had it too, the file permissions of your home folder still keep Core's account out, but take it away.

**Read rules on your Messages folder.** Messages may make new files that drop the reader's rule. `--check`
shows it. If it keeps happening, run the reader as yourself (`JUNE_READER_USER="$(id -un)"`): no read rules are
needed then, but the reader could read all your files. It still only answers its four requests.

**Updates.** Keys and the reader run their own root-owned copy. June's updater updates Core only: run
`--zones --apply` again after an update to bring them along. Running it again is safe: it reinstalls June's
code, reloads the two services, leaves `keys.toml` as you left it, and adds no read rule twice. It makes `june-reader-python` only once, since a
new copy would need Full Disk Access again.

**Not tried on the real machine yet.** The `--apply` steps were never run (they need `sudo` on the home server),
nor were Full Disk Access for a launch daemon with no one logged in, the inherited read rules in
`~/Library/Messages`, and `bw` under a hidden account. The code runs on Linux too (the peer check uses
`SO_PEERCRED` there), but the set-up script is for macOS only.
