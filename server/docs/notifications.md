# Notifications and What June Did

Server side of contract 0.9 ("Notifications" and "What June did" in `docs/api.md`). Code: `push.py`,
`activity.py`, `changes.py`, `sample_activity.py`, `routes/notifications.py`, `routes/activity.py`.

## Set up push (the owner does this once)

Pushes go through Apple's push service (APNs) with token-based sign-in. It needs a paid Apple Developer
account and the app's bundle id.

1. In your Apple Developer account, open Certificates, Identifiers & Profiles, then Keys. Create a key with
   **Apple Push Notifications service (APNs)** on. Download the `.p8` file (Apple lets you do it once) and note
   the **Key ID** (10 characters).
2. Find your **Team ID** (10 characters, top right of the developer page, or Membership details).
3. Put the `.p8` on the server Mac, private: `chmod 600 AuthKey_XXXXXXXXXX.p8`. A relative path is under the
   data folder, so `secrets/apns.p8` works.
4. Add this to `config/june.local.toml` (never committed):

   ```toml
   [push]
   key_file = "secrets/apns.p8"
   key_id = "ABC123DEFG"          # the key's id
   team_id = "TEAM123456"         # your team id
   bundle_id = "com.example.june" # the app's bundle id
   ```

5. Restart June and run `june doctor`. The Push line says ok. With no `[push]` section it says push is off, and
   June sends nothing.

The key, its id and the team id are never logged, shown or put in a message. The app's push token is sent by
the phone (`PUT /v1/devices/push`) once the app has permission, and is kept in `<data_dir>/push.json` (mode 600)
by a hash of the device's own token. Unpairing a phone drops its push token.

## What is sent, and when

| Kind | Fires when | Category | Opens |
|---|---|---|---|
| `needs_you` | a proposal is waiting for you (a command's own one line stays home: only its title goes), the browser asks for help, a Desk task waits for your OK | `june.needs_you` | `june://today` (browser: `june://browser`) |
| `reminders` | a reminder you set has come due. One with a day and no time comes at 09:00: the phone says so with `data.all_day` (true), and without that flag a reminder at exactly midnight is taken as having no time, so no push comes through the quiet hours at 00:00 | `june.info` | `june://today` |
| `done` | a proposal you approved finished or failed, a Desk task finished or failed. **Fixed words only** ("Done" / "Something went wrong"): never the proposal's words and never what a command printed. What happened is in What June Did | `june.info` | `june://activity` |
| `suggestions` | one of June's offers (an app, a connector). Others call `notifier.notify` or `notifier.suggested(proposal_id)` | `june.needs_you` for a proposal, else `june.info` | the offer's `link` |
| `recap` | after 20:00, if June did something on her own today. Counts only: "Today I filed 12 emails and made 1 app" | `june.info` | `june://activity` |

- **At most one push per card.** The card's id is the key (`card_…`), and a done push is its own key
  (`done:<proposal>`). A card that changes doesn't push again. A card that starts needing you again (the
  browser asking a second time) does.
- **Quiet hours** (default 22:00 to 07:00, changed with `PATCH /v1/notifications`): reminders come through,
  `needs_you` waits until they end (and never goes if it expired meanwhile), and the others are dropped (they
  are on Today and in What June Did anyway).
- A kind turned off, or `on: false`, sends nothing, and what it skipped isn't sent later when it is turned on.
- No `[push]` key, or one June can't use: nothing is sent, quietly. `june doctor` says which.
- One HTTP/2 connection (one client) serves every push. A provider token (ES256) is made again every 50
  minutes. Apple's answers: 410 and `BadDeviceToken` drop that phone's token, `ExpiredProviderToken` makes a new
  provider token and tries once more, a busy Apple (429, 5xx) is tried once more after a second.

## Privacy

(This is how a push is worded with `private` off. With it on, see above: no words go to Apple at all.)

Nothing from a `never_send` source, a meeting, a space whose cloud is not `allowed`, or Money goes in a push.
Those say only "June has something for you". A private push has no revision and no Approve/Deny.

How it is decided (`Notifier.is_private`):
- A card is private when a source of it is in a withheld category (`mail`, `messages`, … from `never_send`,
  `meetings`, the kept spaces) or the card is a `money` card.
- A proposal is private by its kind (`email` is mail, `message` is messages, `payment` and `purchase` are Money,
  `calendar`, `reminder`) and always when it has a `cost`.
- Any title or line that is about a never-send category in words (`privacy.touches`), about a kept space, or
  about money in words ("balance", "paid") is private too.
- Money and meetings are withheld always, even when they are not in `never_send`: letting meetings go to Claude
  doesn't let their words into a push. Words about meeting notes or a transcript count as about meetings.

A `done` push has no words of its own at all, so it can't carry anything that has no source to check (the last line an approved command printed, say).

The text is also cut to one line (title 80 characters, body 140) and stripped of control characters.

## Private notifications (contract 0.10)

`NotificationSettings.private` (`GET`/`PATCH /v1/notifications`) is **on for a new setup**: a push then carries no words.
A server whose `push.json` is from before this (no `private` in its settings) keeps what it had, off: pushes with their
titles and lines, as described above. Turn it on or off with `PATCH /v1/notifications {"private": true}`. `june doctor`
says which mode push is in.

With `private` on, for every kind (needs_you, reminders, done, suggestions, recap, the browser, a Desk task, the model box):

```json
{"aps": {"alert": {"title": "June has something for you"}, "sound": "default", "category": "june.needs_you.cost",
         "thread-id": "needs_you", "mutable-content": 1},
 "june": {"link": "june://today", "card_id": "card_…", "proposal_id": "prop_…", "notification_id": "ntf_…"}}
```

- No title words, no line, no body, and **no `revision`**. Apple sees ids, nothing else. The link is the Today screen; the
  real link, category and revision come with the fetched words.
- **Nothing can be approved without being read.** A push that has an Approve and Deny category carries the open-the-app
  category (`june.needs_you.cost`) instead, and no revision, so Approve and Deny never sit under a notification that says
  nothing: not on a phone that can't fetch (every app build before the extension), and not when a fetch fails (away from
  home, a restart, past 24 hours). Reminders, done and the recap keep `june.info`. The extension sets the real category and
  the revision from the fetched words, once it can show what is being approved. (This changes the first 0.10 text, which
  kept the real category and the revision in the push. The contract is amended to match.)
- The phone's notification extension fetches the words: `GET /v1/notifications/{notification_id}` (the device token)
  returns `{"id", "title", "body"?, "category", "june": {…, "revision"?, "notification_id", "link"}}`. Those are the words
  the push would have carried with `private` off, so the same rules apply: what stays home (Money, a `never_send` source,
  a kept space, a Desk approval) comes back as "June has something for you" with no body. `category` is the one to set
  (`june.needs_you` for a tap-tier proposal), and `june.revision` is what Approve sends.
  **They are kept at home in memory only, for 24 hours** (a restart forgets them, and the phone keeps the plain alert),
  at most 500 at a time, and are never written to disk. Only a **paired device that has a push registration** may fetch
  them: anything else, including a device that never registered or stopped push, gets `404`, as does an unknown or expired
  id. The route is not in the OpenAPI schema until the 0.10 text is on main.
- `fetches: true` in `PUT /v1/devices/push` says the app has such an extension. A device that didn't send it gets the
  plain alert with no words and no `notification_id` (and the same open-the-app category), and nothing is kept for it.
- The extension needs the device token to fetch (share it with the app in the Keychain). If it can't reach the server in
  time, the plain alert stays and opens the app.
- Not built here: `read_outside` on proposals and pushes (a proposal raised after outside text can't be approved from a
  notification), which comes with the proposals' side of 0.10.

## Categories (the app registers these ids)

| Id | Actions | Used for |
|---|---|---|
| `june.needs_you` | `approve` ("Approve"), `deny` ("Deny") | a proposal without a cost whose words may be shown |
| `june.needs_you.cost` | none | a proposal with a cost, or one that is private: tapping opens the app (Face ID) |
| `june.info` | none | everything else |

The payload (`june` object, next to Apple's `aps`):

```json
{"aps": {"alert": {"title": "Run a backup", "body": "Copies your files"}, "sound": "default",
         "category": "june.needs_you", "thread-id": "needs_you"},
 "june": {"card_id": "card_…", "proposal_id": "prop_…", "revision": 2, "link": "june://today"}}
```

### Silent push: waking the app

`state.notifier.wake_device(device_key=None)` sends the push that wakes the app so it can fetch what waits for it
(tasks for the phone, `GET /v1/phone/tasks`):

```json
{"aps": {"content-available": 1}, "june": {"tasks": true}}
```

with `apns-push-type: background`, `apns-priority: 5`, no alert and no sound. It uses the same HTTP/2 client, provider
token and 410 handling as any push (a dead token is dropped). It shows nothing, so quiet hours and the notification
settings (`on`, kinds) don't apply. It needs no categories: the app handles it in
`application(_:didReceiveRemoteNotification:fetchCompletionHandler:)` (Background Modes: Remote notifications).

`device_key` is the phone's key in `devices.json` (the SHA-256 of its token) or its `dev_…` id; left out, every phone is
woken. It is safe to call from any thread, and sends nothing when no APNs key is set or the phone isn't there.
Apple limits silent pushes, so the app must not rely on them alone: it also picks tasks up when it opens and in a
background refresh. A phone that was unpaired, here or with `june devices revoke`, is never woken.

To approve or deny from the notification the app calls `POST /v1/proposals/{proposal_id}` with
`{"decision": "approve", "revision": <the revision in the payload>}`. If the proposal changed since, that is a 409,
as usual, and the app opens the proposal.

## What June Did

`state.activity` is the log (`<data_dir>/activity.jsonl`, mode 600, append only, 90 days). Anything that changes
something calls `record()`; what Undo needs is kept with the item, as a name and some arguments, so it works
after a restart.

```python
state.activity.record("made", "Made the Budget app", detail="Spending by category", why="You connected your cards",
                      on_her_own=True, link="june://apps/app_1",
                      undo=Undo("app.remove", "Remove", {"id": "app_1"}))
state.activity.on_undo("app.remove", handler)   # once, at start; handler(args) may be async
```

- `on_her_own` is False for what she did after you asked or approved (it doesn't count for the recap).
- `count` and `noun` feed the recap ("filed 12 emails"): `record("filed", ..., count=12, noun="email")`.
- `key` makes a record safe to repeat: the same key twice writes one item.
- A handler raises `ApiError(409, "conflict", …)` when the change can't be taken back any more (it was changed
  again since). Any other error becomes a 409 too, with no detail in the words.
- An item has `undo` while its handler is registered, it isn't undone and `until` (if given) hasn't passed.
  Things that were sent or bought are recorded with no `Undo`.
- Undo only while it is safe: a file goes back only if the file is still exactly what June wrote (compared byte for
  byte, so CRLF files are fine, and a file deleted since is a 409), a skill only while it is still what June
  saved, a fact only while it is still there (and only that fact is taken out: the page's history is untouched).
- The log file is created mode 600 and is plain ASCII JSON, one record per `\n` line, so a line separator inside a
  record (U+2028 and friends) can't cut it in two.
- `on_her_own` for what Changes records: a fact or skill is "on her own" unless the owner asked for it. In a Desk
  task, or when the message says "remember", "note that", "learn", "from now on" and the like, it is not.

What June records already: files written (`write_file`: undo puts the old words back, or removes a new file;
refused with 409 if the file was changed since), skills saved (`save_skill`: removed or put back), facts
remembered (`remember`: forgotten), proposals that finished (kind by the proposal's kind: `sent`, `bought`,
`scheduled`, `ran`, `other`; no undo), Desk tasks that finished (`ran`).

For the other sessions:
- **Apps** (made, changed, removed): `record("made" | "changed" | "removed", …, link="june://apps/<id>", undo=…)`
  with handlers that remove the app, put the old code back, or restore the removed app (keep the old content in
  the undo arguments or in the app's own folder). An offer June makes on her own: `on_her_own=True`, and a
  proposal for it should be registered with `state.notifier.suggested(proposal.id)` so its push is a
  `suggestion`.
- **Connectors**: `record("connected", …, undo=Undo("connector.disconnect", "Disconnect", {...}))`.
- **Scheduled reminders and tasks**: `record("scheduled", …, undo=Undo("schedule.cancel", "Cancel", {...}))`.
  A reminder that fires: `state.notifier.notify(Note(kind="reminders", key=<one per reminder>, title=…))`.

The evening recap card (tag "What June did", a `link` action to `june://activity`) is built in `life.py` after
20:00 from `activity.recap(day)`. It names only kinds and counts, never what the items were about, so the
card and the push can't carry anything private.

The sample server (no config file) shows a few invented items; Undo there only marks them undone.
