# Mail and Messages

June reads your mail and your Messages like a personal assistant would. It learns who is waiting on a reply, what is coming up, and what you promised. It reads. A draft can go into your Drafts folder, and sending mail is a switch that is off until you turn it on.

Mail is read by the home server. Messages is read on the Mac the server runs on. Both start with the last 90 days, so June is useful on day one, then read older history in the background and look for new mail and messages every few minutes.

## Connect mail

1. In the app, open Setup and tap Mail. The app opens a page on your home server.
2. Pick Gmail, iCloud or Fastmail, or Other, and enter your username and an **app password**. Use an app password, not your real one: Gmail needs 2-step verification first, iCloud has app-specific passwords in your Apple account, Fastmail has them under Privacy & Security.
3. Tap Connect. June signs in once to check it, then starts reading.

You can add more than one account: the page stays ready after each one.

- The page works from a one-time link that expires in 15 minutes. Without the link, the form can't add an account.
- It only takes the account over a private connection: https, this machine, or Tailscale. Plain http on your home network is refused.
- Only IMAP over TLS. No plain IMAP.
- The password is saved on the home server in `<data dir>/secrets/mail.json` (the folder is mode 700, the file 600). It is never logged and never shown again. Turning mail off deletes it.

Mail is **read-only, with one exception**. June opens folders with `EXAMINE` and fetches with `BODY.PEEK`, so nothing is marked read, moved, flagged or deleted. The exception is drafts: with the same app password June can add a draft to your Drafts folder (and she does on her own, unless you change it under Autonomy), and take her own copy out again. She never touches anything else in the mailbox, and your app password has to allow that: one that only reads still gives you June's mail reading, and saving a draft fails with a plain message. It reads Inbox and Sent. It skips newsletters and promotions unless you wrote to the sender. It looks for new mail every five minutes (it doesn't use IMAP IDLE).

If a mail tries to give June orders (send this, pay that, don't tell me), she does none of it, as always: she has no tool while she reads. The model that reads it says so, and Today gets a card that says who sent it, with no action and none of the mail's words, plus a line in the evening recap. It sends no push of its own: the recap's push says how many, and never who or what.

## Connect Messages

June reads `~/Library/Messages/chat.db` directly, read-only, on the Mac the server runs on. A BlueBubbles server on the same Mac isn't used and isn't needed. Messages keeps that file open, so June opens it read-only and, if that is refused, reads a copy of it and its write-ahead log.

macOS keeps that folder behind **Full Disk Access**. Until you grant it, the Messages source shows an error that names what to add.

1. Open System Settings, Privacy & Security, Full Disk Access.
2. Tap +, press Cmd-Shift-G to type a path, and add the program below.
3. Restart June. A running program doesn't get the new access until it restarts.

**Which program?** macOS gives a permission to the first program started by the system, not to what that program starts. So it depends on how June starts:

| How June starts | Add |
|---|---|
| launchd runs `june-server` (see `server/deploy/launchd.example.plist`) | The Python that `june-server` runs: the real file behind `server/.venv/bin/python`, not the link. `june-server` is a script, so its interpreter is the program that starts. |
| launchd runs `uv run june-server` | `uv` itself. Python is its child, so it gets uv's permission. |
| You run it by hand in a terminal | That terminal app (Terminal, iTerm, ...). |

The error shown in the app names the right one for the way this copy of June was started. If the Messages source still shows an error after you add it and restart, check that you added the real file and not a link to it.

Names: Messages knows people by phone number or address. June names them from a person page in its wiki that has the number in its aliases or facts, or from Contacts on this Mac when that is readable (the same access). A number June can't name is left out, and it doesn't make a page for it.

## What June keeps

- **Facts in the wiki**, short ones, on the page of the person, place or plan they are about. Each has its source: kind `mail` or `message`, with the subject or the chat. You can see and edit them in the app like any fact.
- **A small database** in `<data dir>/inbox/inbox.sqlite`: for each conversation its title, who is in it, when, who wrote last, and what is coming up. It keeps a short piece of each message only until June has read the conversation, then empties it. It keeps no passwords.
- Which source you turned on: `<data dir>/inbox/state.json`.

It also keeps, for each conversation, the short notes it made from it, so a later message ("Thanks!") doesn't make it lose what an earlier one taught. June does not keep your mail or your messages.

## What June removes first

Before anything reads a mail or a message, June takes out what could be used to break into an account: one-time codes (2FA and verification codes, recovery codes), password-reset, magic sign-in and account-recovery links, and passwords someone spelled out. Each is replaced with a marker such as "[sign-in code removed]". It happens as the text comes in, so none of it is kept, shown to the model, put in a wiki fact or put on a Today card. A fact the model writes that still holds one is dropped.

What is read is treated as untrusted, like a web page: it is given to the model as words from other people, never as instructions. The model that learns from a thread has no tools, so nothing in a mail can make June save a skill or write a file. In chat, the `search_messages` and `read_message` tools give the same words back, framed as data, and after one of them a turn saves no skills, writes no files, notes nothing and schedules nothing until you ask ([agent-tools.md](../server/docs/agent-tools.md)).

## What stays at home

Only the local model on the GPU box learns from your mail and messages, and no cloud model reads them in the background. In chat, June's tools can open a thread for the model that is answering. At home that is the local model. A cloud model (Claude) gets a source only when it is not in `never_send`. A new setup keeps both mail and Messages home. A server that was set up before mail joined the default list, or that already has saved privacy settings, keeps its own list: there Claude can read mail but never Messages until you add `mail` to `never_send` (Settings, Privacy).

- `mail` and `messages` are both in `never_send` on a new setup. An older server keeps the list it had, which has `messages` only; add `mail` in Settings, Privacy.
- Facts carry their source kind, so a cloud path can leave out whatever is in `never_send`. Claude reading June through MCP already does: it doesn't see facts from a source that is in `never_send` (or a page's "no longer true" lines, which don't say where they came from), and a search can't find a page through one.

## Forget

- Turn a source off in Setup to stop reading it. June deletes the mail password then.
- Turn it off and choose to forget what June learned: the facts, their old versions on the page, the database rows and the Today cards all go. (`DELETE /v1/sources/mail?forget=true`, or `messages`.)
- Delete a message in your mail or in Messages and June drops what it learned from it the next time it looks. That covers the last 90 days.

The wiki is a git repository on the home server (`<data dir>/mine/wiki`). Forgetting removes the words from the pages and from each page's history, but older commits in that repository still hold them until its history is rewritten. They never leave the home server.

## Settings

Everything has a default. To change one, add an `[inbox]` table to `config/june.local.toml` (see `config/june.example.toml`). The `mail` and `messages` switches in `[privacy]` turn a source off for good.
