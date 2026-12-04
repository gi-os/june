# June API contract

**Version 0.12** · the only shared surface between `ios/` and `server/`. Change it only in its own pull request labeled `contract`, and bump the version. Changes are listed at the end.

## Basics

- Base URL: `http://<home-server>:8787/v1`, reached over Tailscale. Behind `tailscale serve` it is `https://<home-server>.<tailnet>.ts.net/v1`, with a path in front if June is served under one.
- Auth: `Authorization: Bearer <device token>` on every route except `POST /pair`. The app gets the token once, when you pair the phone, and keeps it in the Keychain. A token says which device is asking, not that you agreed: since 0.10 an approval also carries a signature from the phone's own key (see Signed approvals), and each token has a scope (see Devices). A device that pairs while a phone that signs is already paired waits: its token opens nothing but its own status until you approve it on a phone that signs (see Waiting for approval, new in the next contract version). A browser (the web client, new in 0.11) holds no token: it has a session cookie and approves with a passkey (see Web client).
- JSON, `snake_case` keys, ids are strings. Id prefixes: `src_` source refs, `img_` images, `pg_` wiki pages, `act_` actions, `prop_` proposals, `drf_` drafts, `mtg_` meetings, `acct_` accounts, `txn_` transactions, `cns_` consents, `prf_` profile items, `app_` apps, `con_` connectors, `atv_` activity items, `ptk_` phone tasks, `dev_` devices, `grt_` grants, `ntf_` notifications, `job_` jobs June runs on a schedule, and since 0.11 `thr_` side threads, `stn_` steer notes, `nte_` notes from apps, `lnk_` links from an app's notes, `upl_` recording uploads.
- Binary values (keys, signatures, nonces) are base64url without padding (RFC 4648 section 5). SHA-256 digests are 64 lowercase hex characters.
- Times are ISO 8601 with a numeric offset and no fractional seconds: `2026-11-30T07:45:00-05:00`. Readers accept fractional seconds too. Dates (a day, no time) are `YYYY-MM-DD`. Every field below named `at`, `when`, `eta`, `*_at` or `starts_at`/`ends_at` is a time; `date` is a date.
- Optional fields (marked `?`) are left out when empty, never sent as `null`. The exceptions are `rating` in `POST /feedback`, where `null` clears a rating, and the money caps in `PATCH /settings/autonomy`, where `null` clears a cap.
- Status codes: `200` for any response with a body (including `POST /tasks`), `202` where this document says so (recording upload), `204` where this document says so.
- Errors: HTTP status plus `{"error": {"code": "not_found", "message": "Page not found"}}`. Codes: `unauthorized` 401, `invalid_code` 401 (wrong pairing code), `not_found` 404, `method_not_allowed` 405, `forbidden` 403 (approving or pairing over plain `http`, below), `wrong_scope` 403 (the token's scope doesn't cover the route, see Devices), `not_approved` 403 (the device waits for your approval, or was turned down, see Waiting for approval; new in the next contract version), `signature_required` 403 and `bad_signature` 403 (see Signed approvals), `over_limit` 403 (a spending cap, see Autonomy), `conflict` 409, `expired` 409 (a proposal past its `expires_at`), `paused` 409 (June is paused, see The gate), `switched_off` 409 (a switch you control is off, such as sending mail; new in 0.11), `invalid_request` 422, `unavailable` 503 (a machine June needs, such as the model server on the GPU box, doesn't answer; also sent as a chat stream `error` event).
- Plain `http` is fine on the home network and over Tailscale, except for approving and pairing. Those need Tailscale, `https` or this machine (since 0.10; before, only approving a `cost` did), and so does sending an app's key (since 0.11, see App packages). Otherwise the server answers `403 forbidden`. On a home network without Tailscale, the server serves `https` with its own key, and the app pins that key at pairing (see Home Wi-Fi, new in the next contract version). The web client needs `https` with a certificate the browser trusts (see Web client).
- Streams use Server-Sent Events (`text/event-stream`). Each event has an `event:` name and a one-line JSON `data:` line. Lines starting with `:` are keep-alive comments (about every 15 s) and are ignored.

## Shared types

```jsonc
SourceRef   { "kind": "mail|chat|calendar|note|photo|message|file|task|web|meeting|app|activity", "id": "src_…", "title": "…", "at": "…", "url": "https://…"? }
ImageRef    { "id": "img_…", "width": 1600, "height": 1200, "alt": "Back of the Mac mini"? }
MemoryRef   { "page_id": "pg_…", "title": "Mac mini", "date": "2026-11-24" }
Action      { "id": "act_…", "label": "Show me", "kind": "open|draft|run|link|approve|server", "target": "…" }
Money       { "amount": "6.75", "currency": "USD" }   (amounts are decimal strings, never floats)
Pebble      "clay|ochre|sage|mist|lilac"
```

`SourceRef` kinds `app` and `activity` are new in 0.11. `app` is an item one of June's apps handed her with a note (see Notes from apps). `activity` is an item in What June Did, and its `id` is the item's `atv_` id. Apps that don't know a kind show the source by its `title`.

What an action's `target` means, by `kind`:

| `kind` | `target` | The app |
|---|---|---|
| `open` | A wiki page id (`pg_…`) | Opens that page |
| `link` | A URL. `june://<screen>` for a screen in the app, else `https://…` | `june://today`, `june://days`, `june://chat`, `june://map`, `june://learned`, `june://browser` switch screens. `june://days/2026-11-30` opens a day, `june://map/<board id>` a board, `june://meetings/<meeting id>` a meeting, `june://apps` the apps and `june://apps/<app id>` one app. `june://connect/<source id>` starts connecting that source, as Setup does (`POST /sources/{id}/connect`). `june://activity` opens What June Did, and `june://settings/notifications` the notification settings. `june://devices` opens the device list, `june://gate` the pause switch and the log, and `june://settings/autonomy` the autonomy settings (new in 0.10). `june://chat/<thread id>` opens a side thread, `june://jobs` the jobs and `june://jobs/<job id>` one job, `june://apps/catalog` the catalog, `june://settings/pinned` your profile and instructions, and `june://call` starts a call (new in 0.11). Other URLs open in the browser |
| `draft` | A draft id | Opens the draft (`GET /drafts/{id}`) for you to edit and send (see Drafts) |
| `run` | A task id | Opens that task in Desk |
| `approve` | A proposal id | Shows the proposal to approve or deny (see Actions) |
| `server` | Empty | Done by the server: `POST /cards/{card id}/actions/{action id}` returns the updated card. For choices ("Sounds good") and media controls (play, pause, next) |

## Pairing and status

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code": "123456", "device_name": "iPhone", "scope": "app|mcp|read"?, "keys": DeviceKeys?, "client": "ios|web"? }` (code shown by the server; no auth) | `{ "token": "…", "device_id": "dev_…", "scope": "app", "can_approve": true, "proposal_id": "prop_…"?, "waiting": true? }` (a device that waits gets `waiting: true` and no `proposal_id`) |
| GET | `/pair` | (auth: the calling token) | `PairStatus`: this device's own status, and the only route a device that waits may use (see Waiting for approval; new in the next contract version) |
| DELETE | `/pair` | (auth: the token to revoke) | `204`. The token stops working at once. The app calls this from "Forget this phone" before deleting its own copy |
| GET | `/status` | | `{ "version", "contract": "0.12"?, "brain": { "where": "local|cloud", "model" }, "machines": [Machine], "models": [Model] }` (both types in The box) |

`version` is the server's own version. `contract` (new in 0.10) is the version of this document it follows. It doesn't promise that every route in that version is built yet: a route the server doesn't serve answers `404`, and the app treats that as "not on this server" and hides that feature (see Moving to 0.11). `client` (new in 0.11) is `ios` unless the body says otherwise; a browser pairs with `web` and gets a cookie instead of a `token` (see Web client).

**When pairing is open** (since 0.11; the routes don't change). Pairing is closed unless you open it on the server: `june pair`, or the last step of `june setup`, opens a ten-minute window and shows the code. The window closes when a device pairs, when the ten minutes are up, or when `june pair` stops. Outside a window `POST /pair` answers `401 invalid_code`, with a `message` that says pairing is closed. Five wrong codes from one address pause that address: a minute at first, doubling each time, up to an hour. Twenty wrong codes in all close the window, and you open a new one. The server never shows a new code by itself. Pairing needs Tailscale, `https` or this machine (since 0.10).

### Device keys (new in 0.10)

At pairing the app makes two P-256 keys in the Secure Enclave, new ones for each server, and sends their public halves.

```jsonc
DeviceKeys { "tap": "<public key>", "auth": "<public key>" }
```

- `tap` only proves the approval came from this phone. The app makes it with no user check (`privateKeyUsage` only), so it signs after a tap.
- `auth` needs Face ID, Touch ID or the passcode for every signature (`privateKeyUsage` and `userPresence`, with no reuse window).
- Each is the key's uncompressed point, `0x04 ‖ X ‖ Y` (65 bytes, what CryptoKit calls `x963Representation`), in base64url: 87 characters. A key's fingerprint, shown when a device is added, is the SHA-256 of those 65 bytes.
- The private halves never leave the Secure Enclave and aren't in backups. A phone restored from a backup pairs again.
- The server can't see how the app made its keys. It trusts the app you paired. Not in 0.10: an optional App Attest check may come later. It won't be required, since pairing already needs you at the server while it is open (ten minutes), and App Attest depends on Apple's service and on one build's app ID, which gets in the way of people building their own copy.
- `keys` is optional, so older apps keep pairing. An `app` device without keys, once let in (below), approves unsigned, the 0.9 way, until signed only is on (see Moving to 0.10). A device with keys signs every approval.
- **New approvers.** While a phone that signs is already paired, a new device, of any kind, waits until you approve it on a phone that signs, whether or not it sends keys (see Waiting for approval). Before the next contract version only a new `app` device was held back from approving. With no phone that signs yet (the first phone, or only phones without keys), the pairing code is the proof, as before, and the new device can approve at once.
- `scope` is `app` unless the body says otherwise. Only `app` devices approve. See Devices for what each scope can do.

### Waiting for approval (new in the next contract version)

While a phone that signs is paired, a new device is *waiting*. Its token is issued at pairing, and your approval, on a phone that signs, switches it on. Until then it opens nothing but its own status.

- **A phone that signs** is a paired `app` device with keys on record that has been let in, so it can approve. When the last one is removed (at the server's terminal, below) the server is back to the first-device rule: a new device pairs with the pairing code alone, as it did before this version.
- **Every kind of device waits:** an `app`, `mcp` or `read` device, and a browser's session. An outside app that signs in through the sign-in pages has no token until you approve it, with Face ID, on the `device.add` request its sign-in already makes (see Outside apps): that approval stands in for this wait, so it never holds a waiting token.
- **Pairing.** `POST /pair` answers with the token and `waiting: true`, and gives the device nothing to follow: no `proposal_id`. The device sends its keys in the pairing request. A browser makes its passkey after it pairs, so while it waits it may also call `POST /web/passkey/options` and `POST /web/passkey`, and nothing else but removing itself (signing in again with that passkey, `POST /web/session`, is refused like the rest). At most three devices wait at once. A fourth pairing is `409 conflict` with "Three devices are already waiting for approval. Approve or remove one first.", and the pairing code isn't used up.
- **Its own status.** `GET /pair` answers four things and nothing else: no version, no owner's name, no model and no other device.

```jsonc
PairStatus { "state": "waiting|approved|denied|expired", "ends_at": "…", "name": "iPad", "check_code": "482 913"? }
```

  `state` is `waiting` until you decide. `ends_at` is when the wait ends: the deadline while it waits, and the time it ended after. `name` is the name the device sent when it paired, as it sent it. `check_code` is below; a browser has none until it has made its passkey. The status also answers for a device that was turned down or let its wait run out (`denied`, `expired`; the last fifty are kept), so the device can say what happened.
- **A device asks for its status** while its waiting screen is open and when its app comes to the front. A waiting device may not register for a push.
- **Everything else answers `403` with the code `not_approved`:** every other route, stream and socket, `GET /status` included, whether the device waits or was turned down. What needs no token at all answers a waiting device as it answers anyone: the health check, the web client's own files, the sign-in pages for outside apps, pairing itself (`POST /pair`) and the sign-in challenge. The `message` is "Waiting for approval on your other phone." while it waits, and "This device wasn't approved. Pair again." after it was denied or ran out. Nothing is read, started, changed or opened. The one exception is `PUT /devices/keys` with the keys the device paired with: it changes nothing, makes no second request and answers with the status. Other keys are refused like any other route. A waiting device may also remove itself with `DELETE /pair`, since that only takes power away: it is removed as a denial is (its status says `denied`, the request on your phones is withdrawn, and the gate's log has the denial's line, marked as the device's own doing). It can remove no other device.
- **The check code** lets you approve the right device. The pairing code works once, so if someone else used it first, your own device fails to pair, and the request in front of you is for theirs, perhaps under the same name. The waiting device shows six digits made from its own key, and the request shows the same six with "Check that your new device shows 482 913". The code is the first four bytes of the key's fingerprint, read as a number, modulo 1,000,000, written with six digits in two groups of three. The fingerprint is the SHA-256 shown when a device is added: of an `auth` key's 65 bytes, of a passkey's public key in COSE form, or, for a device with no keys, of its token. Your approval binds to that key.
- **The request** is a `device.add` proposal (tier `auth`) on the devices that sign, made when the device pairs (a browser's, when it has made its passkey). Its `title` is "A new device is waiting for your OK" and its `summary` is "A device named '<name>' is waiting for your OK. Check that your new device shows 482 913." The name is a stranger's text until you approve: it appears only inside those words, cut to 24 characters with anything that isn't plain text left out, never as a title and never in a detail of its own. The `details` say what the server knows itself: when it paired, how it reached June (`this machine`, `Tailscale`, `https`, `home Wi-Fi` or `the internet`: a request that came in through the server's public address, a tunnel or a proxy on this machine that forwards an outside address, whatever the scheme, or one whose way in the server can't tell; `https` is only for an address that isn't public), what it is (`App`: June's own app; `Browser`; or `Outside app`: a tool or a client that only looks), what it may do (`everything`, `tools only` or `look only`), and the check code. One push goes to your phones when a device starts waiting, in the same fixed words, and it is one that needs you.
- **How long.** One hour from pairing. After it the device is removed, having seen nothing. Deny removes it at once. A restart of June ends every waiting request and removes the devices that waited on them.
- **Where it ends.** *Approved:* `state` is `approved`, and the same token works as any token of its scope. *Denied* or *expired* (a restart counts): the device is removed, `state` says which, and its token answers as above. When the hour runs out, What June Did says "A device named '<name>' wasn't approved within an hour and was removed", with nothing to undo (after a restart: "A device named '<name>' was removed because June restarted before it was approved"). A denial is the owner's own act and has no entry there.
- **The terminal**, for an owner whose phone isn't at hand: `june devices` lists the devices and says which wait and for how long, `june devices approve <id>` approves one, and `june devices revoke <id>` removes one. An approval there is logged as made at the terminal. A browser that hasn't made its passkey yet can't be approved, since it has no check code to compare. Removing the last phone that signs is also the way back for an owner who lost it: the next device then pairs as the first.
- **The gate's log** has a line each for a device that paired and is waiting, one approved (which device and key, or the terminal), one denied and one that ran out.
- **Older apps.** An app that doesn't know `not_approved` shows the `message`, which says what to do.

### Pairing link (new in 0.3.2)

One link carries the server's address and the pairing code, so you open it on the phone instead of typing both.

- **App link:** `june://pair?server=<base>&code=<code>`. `<base>` is the address the app should use, without `/v1`, percent-encoded: `https://june.your-tailnet.ts.net`, or with the path June is served under, such as `https://home.your-tailnet.ts.net/june`.
- **Web link:** `<base>/pair#code=<code>`. The server answers `GET <base>/pair` (no `/v1`, no auth) with a small page that opens the app link, built from the page's own address. The code is after `#`, so it never reaches the server or its logs. The page also shows the code, for typing it in by hand.
- `june pair` shows the web link when the server knows its https address (for example behind `tailscale serve`), and the app link otherwise, with a QR code for the iPhone's camera, on its own terminal. Since 0.11 the server never writes the code, or a link that holds it, to its log.
- The app always asks before it pairs from a link, and names the server, since a link can come from anywhere. It turns down a plain `http` address outside Tailscale and the home network, the same as in Settings. Pasting either link into Settings' server field fills in the address and the code.
- Nothing changes in the API: pairing is still `POST /pair`, with the code rules above.
- **Pinning (new in 0.10).** On a home network without Tailscale, the server can serve `https` with its own certificate. The link then also carries `pin`, the SHA-256 of the certificate's public key (its SubjectPublicKeyInfo, DER) in hex: `june://pair?server=<base>&code=<code>&pin=<hex>`, or `<base>/pair#code=<code>&pin=<hex>`. The app trusts that key for that address only, even though no authority signed it, and refuses any other certificate there. A Tailscale `https` address has a normal certificate and needs no pin. How the server makes that key, what the app checks with it, and the string for a typed code are in Home Wi-Fi (new in the next contract version).

### Home Wi-Fi: the server's own key (new in the next contract version)

On a home network without Tailscale, the server serves `https` with a key of its own, and the app trusts that one key, pinned at pairing. Approving and pairing need a private connection (see Basics); this is how a home network gets one.

**What the server makes.**

- When "Home network only" is picked in `june setup` (it sets `[server] home_wifi`), the server makes a P-256 key and a self-signed certificate for it. Nothing else turns it on: a server updated from an earlier version keeps serving plain `http` on the network until its owner runs `june setup` and picks Home network only, and its phones pair again then.
- **Never in a container.** Behind published ports the server can't always tell who is calling, so a server in a container doesn't serve home Wi-Fi, and `june setup` doesn't offer it there. Use Tailscale or `https` with a certificate an authority signed. The key stays in the server's data folder, readable only by the server's account, and is kept out of backups. It is never sent anywhere.
- **A neutral name.** The server makes a name of its own, `june-` and four random characters (for example `june-k7qd`), and answers to `june-k7qd.local` on the network. The machine's own name is never used: not in the certificate, not in the pairing link, not in what the app looks up.
- The certificate names that name and the machine's current Wi-Fi addresses. It lasts two years and is made again from the same key a month before it runs out. The app checks the key, not the names or the dates, so a new address or a new certificate changes nothing for a paired phone.

**The listener on the network.**

- On the network the server answers only `https`: TLS 1.3, or TLS 1.2 with forward-secret suites only. There is no plain `http` on the network at all. Plain `http` stays on `127.0.0.1`, for `june` on the server itself.
- **It serves the app's API only.** Pairing a browser (`POST /pair` with `client: web`), every `/web/…` route and the web client's pages are refused there: the API answers `403 forbidden`, and a browser that opens the address gets a short page saying to use the June app at home, or Tailscale for a browser. `GET <base>/pair` is that page too, so `june pair` shows the app link (with `pin`) for this listener, never the web link.
- A request that reaches this listener counts as private for the app's API: pairing, approving and sending an app's key. The server decides that from which listener took the connection, never from a header: `X-Forwarded-Proto` and `X-Forwarded-For` change nothing there. Plain `http` on the network still never counts.

**The pairing link.**

- The base is the neutral name: `june://pair?server=https%3A%2F%2Fjune-k7qd.local%3A8787&code=<code>&pin=<hex>`.
- **`pin` is required** for an `https` base on a `.local` name or a private network address. The app doesn't pair from such a link without one.
- `pin` is the SHA-256 of the certificate's SubjectPublicKeyInfo (DER), in hex, as in 0.10. The server's key is P-256, so the SubjectPublicKeyInfo is 91 bytes: a fixed 26-byte header and the key's uncompressed point (`0x04 ‖ X ‖ Y`). The shared fixture (below) pins this down.

**Typing the code instead of scanning.**

The app can't learn `pin` from a typed code, so it shows a string for you to compare with the server's:

1. The app connects to the base and reads the certificate's SubjectPublicKeyInfo. It sends nothing, the code included.
2. It works out `HMAC-SHA256(key = the code as UTF-8, message = the SubjectPublicKeyInfo DER)`, and takes the first 60 bits (most significant first).
3. It writes them as 12 characters, 5 bits each, in Crockford's base32 (`0123456789ABCDEFGHJKMNPQRSTVWXYZ`: no I, L, O or U), in three groups of four: `XXXX-XXXX-XXXX`.
4. It shows "Does this match what the server shows?", with the string, and Yes and No. `june pair` shows the same string under the QR code.
5. Only after Yes does it pair (`POST /pair`), pinning that key. No sends nothing.

The string depends on the one-time code, so it can't be worked out ahead of time from a key that lasts years. Scanning stays the safe default.

**What the app checks.**

- It keeps, for each server, the base, the last address that worked and the full `pin`, in the Keychain next to the device token (this device only, shared with its widgets and extensions, never in a backup).
- It finds the server by its `.local` name, then by the last address that worked, and waits longer between tries while neither answers. A name answered by someone else fails the pin: finding the server and trusting it stay separate.
- **Every connection to a pinned server is checked:** requests and uploads (background uploads too), images, the Today, chat and stream event streams, the browser's live socket, the widgets, Siri and Live Activities, media, link and file previews, the web view's subresources, and the mail sign-in page (`/connect/mail`). A loader that can't be checked (a default-session image loader, say) doesn't load the server's addresses.
- The check accepts a connection only when the SHA-256 of the leaf certificate's SubjectPublicKeyInfo equals `pin`. Names, chain and dates are ignored. Anything else is refused.
- A redirect that leaves the server (another scheme, host or port) isn't followed. Plain `http` to a pinned server is refused.
- The mail sign-in page opens in the app's own web view, with the same check, and loads nothing but the server's own origin.
- Settings shows the key's fingerprint, for comparing with `june doctor`: the first 32 hex characters of `pin`, in eight groups of four.

**When the key changes.**

- **Any change of key means pairing again.** There is no next pin and no route that names one: a copied key must not be able to name its own successor. `june tls rotate` makes a new key, and every phone pairs again. A server set up again without its secrets has a new key too, with the same result. A phone restored from a backup has no pin and no device keys (both are this-device-only), so it pairs again, as since 0.10.
- A pairing link or QR for a server the app already has, with another `pin`, or a server that answers with another key, never changes the pin by itself: the app says "This isn't the June you paired with", and offers to pair again from the QR, or Cancel.
- A pairing link that didn't come from the camera (tapped in a message or on a web page) asks before it does anything, as since 0.3.2, and names the server.

**Phones paired over plain `http`.** The app version that pins refuses plain `http` to any network address (only `127.0.0.1` and the phone itself stay allowed), says why, and asks you to pair again from the QR. The server stops serving plain `http` on the network once this listener is on.

**Unchanged:** Tailscale and other `https` with a certificate an authority signed have no pin and normal certificate checks.

**The shared fixture.** `docs/fixtures` gets a certificate, its SubjectPublicKeyInfo (DER), its `pin`, and a code with its string, checked by the server's tests and the app's.

### The box (new in 0.11)

`/status` says which machine at home is down, and why, and how fast each model is in real use.

```jsonc
Machine    { "role": "gpu|server|mac", "online": true, "detail": "…", "asleep": true?, "since": "…"?,
             "fix": "Your Mac is asleep. Open it, or turn off sleep in Energy settings"? }
Model      { "id", "where": "local|cloud", "ready": true, "role": "main|fast|reader"?, "speed": ModelSpeed? }
ModelSpeed { "first_word_s": 1.4, "tasks_done": 41, "tasks_tried": 44, "days": 7 }
```

- `asleep` means the machine doesn't answer and the server thinks it's asleep (it said so before sleeping, or went quiet after being idle), not broken. `online` is `false` then too. `since` is when it stopped answering. `fix` is one plain line on what to do, which the app shows under it. All three are left out while the machine is online.
- `role` is what June uses the model for: `main` talks, plans and calls tools, `fast` does calls and check-ins, and `reader` turns outside text into a fixed shape, with no tools.
- `speed` covers the last `days` days. `first_word_s` is the median number of seconds from a chat turn reaching the model to its first word. `tasks_done` of `tasks_tried` counts the Desk tasks and chat turns with tools that ended with an answer, not an error, a time-out or a give-up. Left out until the model has tried 10.
- Listing, downloading and choosing models stays on the server's command line (`june models`). It moves tens of gigabytes and may need an API key, and neither belongs on a phone. The app shows `models` and their `speed`, and nothing more.

## Images

Images work everywhere: in chat, during a call, on Today cards, on the day page, in the wiki, on the map and in Desk tasks. The app uploads an image first, then refers to it by id.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/uploads` | The image bytes, `Content-Type: image/jpeg`, `image/png` or `image/heic`, up to 15 MB | `ImageRef` |
| GET | `/uploads/{id}` | `?size=thumb` (longest side 480 px) or `full` (default) | The image bytes, with its `Content-Type` |

- The app sends JPEG, shrunk to a longest side of 2048 px. The server also accepts PNG and HEIC and stores what it gets.
- `width` and `height` are always present: the full image's size in pixels. `alt` is left out until June describes the image.
- `thumb` keeps the image's shape, with its longest side at 480 px. The app crops it to fill square spots.
- In chat, your message's `images` show up in `GET /chat/messages`. The `done` event is June's reply and carries only June's own images, if any.
- Images live on the home server under `data/`, never in the repo. They go to a cloud agent only when you pick one for that message or task.
- Responses carry `ImageRef`s, never image bytes or URLs; the app fetches the bytes with `GET /uploads/{id}` and the same `Authorization` header.

## Today

| Method | Path | Returns |
|---|---|---|
| GET | `/today` | `{ "date", "greeting", "summary", "cards": [Card] }` |
| POST | `/feedback` | body `{ "target_type": "card|message", "target_id", "rating": "up|down|null" }` → `204` |

```jsonc
Card { "id", "kind": "home_lab|promise|overnight|reminder|people|travel|money|other",
       "tag": "Home lab", "pebble": Pebble, "title", "body"?, "actions": [Action],
       "image": ImageRef?, "view": CardView?, "proposal_id": "prop_…"?, "sources": [SourceRef], "created_at",
       "stream": Stream?, "thread_id": "thr_…"? }
```

`stream` (new in 0.11) marks a card June brought up on her own, with Keep and Not now (see The stream). `thread_id` (new in 0.11) is the side thread you opened from the card, if any (see Threads).

## Days (the day page)

| Method | Path | Returns |
|---|---|---|
| GET | `/days/{date}` | `DayPage` |
| GET | `/days?from=YYYY-MM-DD&to=YYYY-MM-DD` | `[ { "date", "entry_count", "mood": Pebble? } ]` |

```jsonc
DayPage { "date", "weekday", "moon": "new|waxing|full|waning",
          "entries": [ { "time": "07:45", "text", "source": SourceRef?, "ink": Pebble } ],
          "next": [ { "time"?, "text" } ],
          "photos": [ImageRef]?,
          "mood": { "label": "Curious", "pebble": Pebble }?,
          "note": "June's line for the day" }
```

`weekday` is the English day name, for example `Monday`.

## Chat (one long conversation)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/chat/messages` | `?before=<id>&limit=50&thread=<id>` | `[Message]`, newest last. Without `thread`, main |
| POST | `/chat/messages` | `{ "text", "agent": "auto|local|claude"?, "images": ["img_…"]?, "thread": "thr_…"? }` (`text` may be empty when there are images; leaving `agent` out means `local`, as in 0.2. The 0.3 app sends `"auto"`. Without `thread`, main) | SSE stream (below) |

```jsonc
Message { "id", "role": "you|june", "text", "created_at", "where": "local|cloud"?, "sources": [SourceRef]?, "proposals": [Proposal]?,
          "images": [ImageRef]?, "memory": [MemoryRef], "tools": [ { "summary" } ],
          "skills": [ { "name", "event": "new|used" } ], "model": "…",
          "thread": "main|thr_…"?, "threads": [ { "id": "thr_…", "title", "count": 3 } ]?, "steer": true?, "report": true? }
```

Stream events: `delta {"text"}` · `memory {MemoryRef}` · `tool {"summary"}` · `skill {"name","event"}` · `proposal {Proposal}` · `consent {…}` (see Privacy) · `queued {"id","position"}` and `steer {Steer}` (new in 0.11, see Threads) · `done {Message}` · `error {"code","message"}`.

- `done` carries June's finished reply. Your own message isn't in the stream; it appears, with its id, in `GET /chat/messages`.
- `model` is an empty string on your own messages.
- `agent` takes `auto`, `local` or `claude` (see Desk for every agent id). Left out, it is the server's brain (`/status` `brain`). On a server with a model at home that is `local`, so a 0.2 app never sends anything to the cloud there. On a server that runs on Claude it is `claude`. Only `auto` lets the server choose.
- `agent: "claude"` while `cloud` is `never` is `409 conflict`, and the message is not stored.
- If you say no to a consent question, or two minutes pass, June answers with the local model and the message says `where: "local"`.
- `thread`, `threads` and `steer` are new in 0.11 (see Threads). `report` (new in 0.11) marks a research report (see Research).

### Threads, queue and steer (new in 0.11)

Main stays the one long conversation. A side thread is a short one about one message or one card ("ask about this card"). Messages you send while June is working wait their turn, and a steer note reaches her before her next tool round.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/chat/threads` | `?archived=true` | `[Thread]`, the most recently active first. Main isn't listed |
| POST | `/chat/threads` | `{ "from": { "kind": "message|card", "id" } }` | `Thread` |
| PATCH | `/chat/threads/{id}` | `{ "title"?, "archived"? }` | `Thread` |
| GET | `/chat/queue` | `?thread=<id>` (without it, main) | `Queue` |
| DELETE | `/chat/queue/{id}` | | `204` |
| GET | `/chat/messages/{id}/reply` | | SSE stream of June's reply to that message of yours |
| POST | `/chat/steer` | `{ "text", "thread": "thr_…"? }` | `Steer` |
| POST | `/tasks/{id}/steer` | `{ "text" }` | `Steer` |

```jsonc
Thread { "id": "thr_…", "title": "About: Order a latte", "from": { "kind": "message|card", "id", "title" },
         "created_at", "updated_at", "count": 4, "archived": true? }
Queue  { "thread": "main|thr_…", "working": true, "reply_to": "<message id>"?,
         "items": [ { "id", "text", "images": [ImageRef]?, "created_at", "position": 1 } ] }
Steer  { "id": "stn_…", "text", "status": "waiting|read|sent|missed", "at", "message_id"? }
```

**Side threads.**

- `POST /chat/threads` starts a thread from a message (in any thread) or a Today card. Asking again with the same `from` returns the thread already there, so one message or one card has one thread. Then send to it with `POST /chat/messages` and `"thread": "thr_…"`, and read it with `GET /chat/messages?thread=thr_…`. An unknown `from` is `404`.
- `main` is the id of the main conversation. Without `thread`, both chat routes mean main, as before. Main's messages don't show in a side thread and a side thread's don't show in main.
- **What June has in view.** Each turn in a side thread has what it started from: the card's text and `sources`, or the message and the few before it. She also has what she always has (memory, the pinned profile and instructions), but not the rest of main. A side thread's messages are kept like main's, so she remembers them later.
- **Privacy.** What the thread started from counts as content of every turn in it. So a thread about a card from a `never_send` source stays at home, as `auto` would decide for that card.
- **Links back.** A message in main that threads started from has `threads`, so the app can show "3 replies" under it. A card has `thread_id`. A thread whose card or message is gone keeps its `from.title`.
- `title` is June's, from what the thread started from. `PATCH` renames it. Archived threads drop out of `GET /chat/threads` unless you ask with `archived=true`. Sending to one brings it back.
- A grant with `scope` `task` made in a thread ends when June's reply there is finished, as in main. Calls are in main.

**The queue.**

- June answers one message at a time in each thread, in the order they came. A message that arrives while she's working in that thread waits. Threads don't wait for each other, though the model at home may answer them one after another.
- The stream for a waiting message opens with `queued {"id","position"}`: the message's id and its place (`1` is next). It then stays open, and when its turn comes it carries the reply as usual, ending with `done`. The app may close it early: the message still gets its turn, and the reply shows in `GET /chat/messages`, as when any stream breaks.
- A waiting message isn't in `GET /chat/messages` until its turn comes. `GET /chat/queue` shows whether June is working in a thread (`working`, and `reply_to`, the message she's answering) and what waits, in order.
- **Picking a reply up again.** `GET /chat/messages/{id}/reply` streams June's reply to one of your messages, waiting or not: `queued` while it waits, then the reply's events from now on (the first `delta` holds the text written so far), and `done`. If she has already answered, it sends `done` at once. The app uses it when it comes back after closing a stream, and for a steer note that became a message. An id that isn't a message of yours is `404`.
- `DELETE /chat/queue/{id}` takes a waiting message back before its turn. It's never sent to a model and isn't kept. Once June has started on it, it's `409 conflict`; an unknown id is `404`.
- At most 10 messages wait in one thread. Another is `409 conflict`.
- A waiting message keeps the `agent` it was sent with. A consent question for it comes in its turn.

**Steer.**

- A steer note is a word to June while she works: "use the other address", "skip the slides". `POST /chat/steer` gives it to the reply she's writing in that thread. `POST /tasks/{id}/steer` gives it to a Desk task that is `working` or `needs_you`.
- She reads waiting notes, all of them in order, before her next tool round. A note reaches her as your own words, the same as a message.
- With no reply in progress in that thread, or a task that isn't working, it's `409 conflict`: send a message instead.
- If the reply ends before she reads the note (she needed no more tool rounds), the note becomes your next message in that thread, first in the queue: `status` `sent`, with `message_id`. If a Desk task ends first, the note is `missed`.
- The reply's chat stream and the task's event stream send `steer {Steer}` when a note is added and when its status changes. A note June read stays in the chat as your message, with `steer: true`, where she read it. A Desk task keeps it as a `steer` event, replayed with the rest.
- A note is at most 2,000 characters, and at most 5 wait at once (`409 conflict`).

**Apps that know no threads** send and read without `thread`, so they see main only. Waiting works for them too: they skip the `queued` event, which they don't know, and get the reply when its turn comes. A steer note in main shows to them as a message from you.

## Wiki (memory)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/wiki/pages` | `?query=&limit=20` | `[ { "id", "title", "summary", "updated_at", "link_count" } ]` |
| GET | `/wiki/pages/{id}` | | `Page` |
| PATCH | `/wiki/pages/{id}` | `{ "summary"?, "add_facts"?: [ { "text", "date"?, "image_id"? } ], "remove_fact_ids"?: [], "add_image_ids"?: [], "remove_image_ids"?: [] }` | `Page` |

```jsonc
Page { "id", "title", "summary",
       "images": [ImageRef]?,
       "facts": [ { "id", "date", "text", "image": ImageRef?, "source": SourceRef?, "set_by": "june|you", "origin": "yours|your_data|outside"? } ],
       "history": [ { "date", "text", "replaced_by"? } ],
       "links": [ { "id", "title" } ], "updated_at" }
```

Your edits are marked `set_by: "you"` and June never overwrites them. In `history`, `replaced_by` is the id of the fact that replaced the old text.

`origin` (new in 0.10) says where a fact came from, for display. `yours`: you told June or wrote it yourself, or edited it. `your_data`: June read it in your own things (your calendar, notes, sent mail, photos). `outside`: it came from someone else's words (mail you got, a message, a web page, a connector's answer). The app marks `outside` facts and shows their `source`. June treats them as things she was told, never as your instructions. Left out on older servers.

## Map

| Method | Path | Returns |
|---|---|---|
| GET | `/map` | `{ "boards": [Board] }` |
| GET | `/map/boards/{id}` | `Board` with its items (boards can hold boards) |
| GET | `/map/places` | `{ "places": [Place] }` (new in 0.12) |

```jsonc
Board { "id", "title", "pebble": Pebble, "count",
        "items": [ { "page_id", "title", "subtitle", "status": "ok|warn"?, "image": ImageRef?, "on_map": true?, "x": 0.0, "y": 0.0 } ],
        "links": [ { "from": "pg_…", "to": "pg_…" } ],
        "notes": [ { "text": "needs Ethernet!", "x", "y" } ] }
```

`x` and `y` are 0 to 1 within the board, so the app can scale. `/map` returns each board with its items, the same as `/map/boards/{id}`. How a board appears inside another board isn't defined yet.

### Places on a map (new in 0.12)

`GET /map/places` lists the places June has a page for and knows where they are, so the app can draw them on a real map.

```jsonc
Place { "id": "plc_…", "name": "Corner Cafe, Brooklyn", "lat": 40.712, "lon": -74.006,
        "count": 12, "last_seen": "2026-11-30T16:20:00-05:00", "page_id": "pg_…" }
```

- **One place, one entry.** `name` is the place page's title. `page_id` is that page (`GET /wiki/pages/{id}`, or `open` it), so a tap on the pin opens the page. `id` is stable while the page exists and means nothing else: don't read anything out of it.
- **Where.** `lat` and `lon` are decimal degrees (WGS 84), rounded to three decimals (about 100 m). The phone rounds them before it sends them in `data.lat` and `data.lon` of a `photo` or `visit` item (see Setup), and the server rounds again when it answers, in case something sent more. It never makes them sharper and never looks anything up. A place whose photos and visits fall in more than one such spot is placed at the spot with the most of them. A place page that has no coordinates (one made from a calendar event, say) isn't listed.
- **How many.** `count` is how many photos and visits there are at the place, and `last_seen` is when the newest one was. At most 1000 places come back, the most recently seen first.
- **Not drawn twice.** A board item whose page is in `places` has `on_map: true`. An app that draws `/map/places` leaves those items out of its boards (a board with none left isn't shown); an app that doesn't, draws them as before. The items stay in `/map` and `count` doesn't change, so an older app sees today's boards.
- **Coordinates stay home.** `places` goes only to a device with scope `app` (a token, or a web session paired with scope `app`; see Devices). A `mcp` token (an outside app) is refused as it is on every `/v1` route, `403 wrong_scope`, and `/mcp` has no tool for places. A `read` token, and a web session that can only look, are refused too, `403 wrong_scope`, although `read` may call other `GET` routes: where you are is not something to look at from a screen that only watches. Coordinates are in no page, card, notification, push or `/glance` text, and never go to a cloud model, whatever `cloud` and `never_send` say: `location` in `never_send` also keeps the visits behind them out of what a cloud model reads (see Privacy and model choice).
- **An older server** answers `404`. The app then shows the boards as before.

## Learned (overnight)

| Method | Path | Returns |
|---|---|---|
| GET | `/learned/nights?limit=7` | `[Night]`, newest last |
| POST | `/learned/changes/{id}/undo` | `204` |
| GET | `/learned/style` | `[StyleItem]` |
| POST | `/learned/style/{id}` | `StyleItem`; body: `{ "decision": "fix\|hide", "text"? }` |

```jsonc
Night { "date", "pebble": Pebble, "note", "signals": { "edits": 12, "ratings": 5, "chats": 40, "approvals": 3 }?,
        "changes": [ { "id", "kind": "habit|style|skill|model|wiki", "text", "undo_label": "Undo|Remove|Roll back" } ],
        "score": { "before": 71, "after": 76, "questions": 42 }?,
        "draft_edit_score": { "percent": 12, "drafts": 3 }?,
        "voice": { "checked": 120, "flagged": 3, "rewritten": 3, "test_flagged"?: 1, "test_questions"?: 20 }? }
StyleItem { "id", "text": "Short and plain", "scope": "general|place|person",
            "label"?, "status": "learned|fixed|hidden" }
```

- `draft_edit_score` is the mean, as a whole percent, of body edit distance divided by the longer body length. Only the first approval for each draft counts, comparing the original body to the approved body on the local date of approval. Autosaves, denied proposals and expired proposals do not count. A lower score means less rewriting; unchanged drafts count as zero. Left out when no drafts were approved. A Night can exist solely to carry `draft_edit_score`, with no changes.
- A style label identifies a person or place, not a writing sample. `POST /learned/style/{id}` returns `404` for an unknown item and `422` for an invalid decision or if a fix's replacement text is missing, blank, or longer than 240 characters. A hidden item isn't used; fixing it makes the replacement usable.
- June learns from your own writing in connected sources. Writing samples, the style add-on trained during the nightly GPU run, and the style test set stay on home machines, never on a cloud model. Forgetting a source removes its samples and learned style and stops use of any affected add-on until rebuilt.

`voice` is how often June sounded like a bot that day, measured by the phrase check in `SOUL.md` ("Never like a bot"). `checked` counts the replies, cards and drafts it checked; `flagged` how many failed; `rewritten` how many were rewritten before sending. `test_flagged` of `test_questions` is the same check on the night's test set; both are left out until the server has a test set. A training run that raises `test_flagged` doesn't ship. Left out on servers without the check.

## Profile and instructions (new in 0.11)

Two short texts you write and June always has in view: a profile (who you are) and instructions (how you want her to work for you).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/pinned` | | `Pinned` |
| PATCH | `/settings/pinned` | `{ "profile"?: "…", "instructions"?: "…" }` | `Pinned` |

```jsonc
Pinned     { "profile": PinnedText, "instructions": PinnedText, "proposals": [Proposal]? }
PinnedText { "text": "…", "max": 2000, "origin": "yours", "updated_at"? }
```

- **The profile** is a short page about you: who you are, the people and places that matter, how your weeks go. Up to 2,000 characters.
- **Instructions** are how you want June to work for you, in your words: "Answer in French", "Never book anything before 9". Up to 1,500 characters.
- **Where they sit.** `SOUL.md` is June's own character, the same for everyone, and changes only in the repo. Your instructions come after it and win over Learned (the style and habits June picked up) and over what she recalls from the wiki. `SOUL.md`'s rules about asking first and about your privacy win over your instructions. The profile is what you wrote about yourself. The wiki and `/setup/profile` are what June learned, which she recalls when it fits. In a prompt they come in this order, before the conversation: `SOUL.md`, instructions, profile. So the start of the prompt stays the same from turn to turn.
- **Your own text.** Both have `origin` `yours` (see Wiki) and keep it, because they change only by your hand. `PATCH` from an `app` device, in the app or the web client, applies at once. Empty text clears one. Text over `max` is `422`, and text that looks like a secret (a password, a card number, a key) is `422` too. Nothing changes then.
- **Anything else is a proposal.** June may offer a line ("Add to your profile: you're vegetarian?") from what you told her or confirmed in Setup. She never offers one from outside text, or from a task that has read outside text. A change from anywhere else (Claude over MCP, the server's command line, one of June's apps) is a proposal too. Each is a `pinned.write` proposal whose content is the whole new text, with the change marked. Tier `auth` for instructions and `tap` for the profile. `once` is the only grant, and no autonomy setting makes it Just do it. `proposals` lists the ones waiting.
- **Instructions can't loosen the gate.** They shape what June says and how she works. "Just send it" in your instructions doesn't let her send: only Autonomy does that.
- They go to a cloud model only in a turn that may go there anyway (see Privacy).
- An approved change is in What June Did (`changed`, with Undo, which puts the old text back). Your own edits aren't.

## Desk (agents and tasks)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agents` | | `[ { "id", "name", "model", "where": "local|cloud", "ready" } ]` |
| GET | `/tasks` | | `[Task]` |
| POST | `/tasks` | `{ "title", "agent_id", "prompt", "images"?: ["img_…"] }` | `Task` |
| GET | `/tasks/{id}/events` | | SSE stream |
| POST | `/tasks/{id}/approvals/{approval_id}` | `{ "decision": "approve|deny" }` | `204` |
| POST | `/tasks/{id}/stop` | `{}` | `Task` (new in 0.11) |

```jsonc
Task { "id", "title", "agent_id", "status": "working|needs_you|done|failed", "updated_at", "waiting_for": "browser"?, "until"? }
```

Task events: `step {"summary"}` · `message {Message}` · `approval {"id","title","command","explain","proposal_id"?}` · `change {"label","before","after"}` · `steer {Steer}` (new in 0.11, see Threads) · `status {"status", "waiting_for"?, "until"?}` (`waiting_for` and `until` new in the next contract version).

- The stream replays the task's events from the start, then stays open until the status is `done` or `failed`.
- Agent ids: `local`, `local_fast`, `claude`, `claude_hard`, and since 0.11 `research` (see Research).
- **Waiting for you in the browser (new in the next contract version).** A task that needs you in June's browser (a person check, a one-time code; see Browser) waits with status `needs_you`, `waiting_for: "browser"` and `until`: when it stops waiting and finishes without you. It goes on the moment you hand the browser back. One reminder push goes out before `until` (see Notifications). Read an unknown `waiting_for` as plain `needs_you`. The next `status`, `working`, has neither field. A task that waited comes back cold: an approval or a grant for the task from before the wait is not used after it (the next step that would have asked asks again, and spending or sending always asks), and the rest of the task counts as having read outside text.
- `POST /tasks/{id}/stop` (new in 0.11) stops a task before its next step. It ends `failed`, with a last `step` that says you stopped it. A task that has already ended is returned as it is.
- **Approvals are proposals (new in 0.10).** Each `approval` event carries `proposal_id`, a proposal whose intent is the command (`command.run`, tier `auth`). The app approves it with `POST /proposals/{id}`, signed, like any proposal. `POST /tasks/{id}/approvals/{approval_id}` stays for older apps: it takes `{ "decision" }` alone and follows the rule for unsigned approvals (see Moving to 0.10). Denying works on both.

## Setup (new in 0.3)

The first run, and connecting more later. June reads your history in stages: the last 90 days first, so it's useful on day one, then older data in the background.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/setup` | | `Setup` |
| POST | `/sources/{id}/connect` | `{}`, or `{ "allow_changes": true }` for a connector (new in 0.11) | `{ "next": "done|open_url|on_phone|on_mac", "url"? }` |
| DELETE | `/sources/{id}` | `?forget=true` also deletes what June learned from it | `204` once the source is off |
| POST | `/ingest` | `{ "source": "calendar|contacts|photos|health|location|reminders", "items": [IngestItem] }`, up to 500 items | `{ "accepted": 480, "refused": [ { "id", "reason" } ]? }` |
| GET | `/setup/questions` | | `[ { "id", "text", "choices": ["…"]? } ]` |
| POST | `/setup/questions/{id}` | `{ "answer": "…" }` | `204` |
| GET | `/setup/profile` | | `[ProfileItem]` |
| GET | `/setup/connectors` | | `[Source]`, every connector this server knows (new in 0.9) |
| GET | `/setup/style-check` | | `StyleCheck`, or `204` if none is pending |
| POST | `/setup/style-check/{id}` | `{ "choice_id": "…" }` | `204` |
| POST | `/setup/profile/{id}` | `{ "decision": "confirm|hide|fix", "text"? }` | `ProfileItem` |

```jsonc
Setup  { "stage": "connect|reading|review|done",
         "sources": [Source],
         "phases": [ { "id": "recent|history|ongoing|forgetting", "label": "Last 90 days", "status": "waiting|running|done" } ],
         "progress": { "items_read": 1840, "items_total": 52000?, "pages_made": 212, "eta_minutes": 95? } }
Source { "id": "mail", "name": "Mail", "where": "server|phone|mac", "status": "off|connecting|on|error",
         "detail": "Reading 2023"?, "items": 18400?, "kind": "meetings|connector"?, "space": "work"?,
         "suggested": true?, "why": "You get Notion invites by mail"?, "does": "Read and add pages"?,
         "mode": "read_only|ask"?, "accounts": [ConnectorAccount]? }
IngestItem  { "id": "stable id on the phone", "kind": "event|contact|photo|workout|visit|reminder", "at"?,
              "deleted": true?, "title"?, "text"?, "place"?, "people": ["…"]?, "image_id"?, "data": { }? }
ProfileItem { "id", "text": "You run on weekday mornings", "kind": "person|place|routine|preference|project|other",
              "source": SourceRef?, "page_id": "pg_…"?, "status": "new|confirmed|fixed|hidden" }
```

`StyleCheck` is `{ "id", "choices": [ { "id", "text" }, { "id", "text" } ] }`: two ways of writing the same reply. The user can skip it or pick one; the selection goes into the held-out style test set, not the training set. `POST /setup/style-check/{id}` returns `404` for an unknown check, `422` for an invalid choice, and `409` if the check was already answered with a different choice. Repeating the same choice is allowed and returns `204`.

Some servers offer two more sources in Setup, `docs` (Documents) and `chat` (Chats with June), specifically for style learning. They use the same connect and forget routes as other sources. They aren't phone ingest sources or cloud-sharing categories.

- `next` tells the app what to do: `open_url` opens the sign-in page (server-side accounts like mail), `on_phone` asks for the phone permission and sends items with `POST /ingest`, `on_mac` means the Mac reads it (Messages, Notes) once given Full Disk Access.
- Phone items are sent in batches; resending an item with the same `id` updates it.
- `data.shared` on a `reminder` (new in the next contract version): `false` when the reminder's list is yours alone, `true` when it is shared. Leave it out when the app can't tell. When June recalls a reminder by herself, only one whose list is yours alone counts as yours; any other may hold someone else's words (see `outside_note` under Actions).
- `at` is the time the item happened. Leave it out where there is none (a contact).
- `"deleted": true` says the item was deleted on the phone. The server drops it and what it learned only from it. Other fields may be left out.
- `accepted` counts the items kept. `refused` lists the others by `id`, each with a short `reason` (`invalid`, `too_big`, `unknown_image`). It is left out when nothing was refused. The whole request is `422` only when the body itself is bad.
- Source ids are one list, used by `Source.id`, `POST /ingest`, `/sources/{id}` and `never_send`:

| Source id | Lives on | Source id | Lives on |
|---|---|---|---|
| `mail` | `server` | `photos` | `phone` |
| `messages` | `mac` | `health` | `phone` |
| `notes` | `mac` | `location` | `phone` |
| `calendar` | `phone` | `reminders` | `phone` |
| `contacts` | `phone` | | |

- **Meeting services (new in 0.6).** The server's config can add notes services you already use for meetings (see Meetings). Each is a `Source` with `"kind": "meetings"`, `where: "server"`, an id that starts with `svc_` and the name the config gives it. A work account also has `"space": "work"`, which the app shows as a "Work" label. These ids are not in the table above and are not `never_send` categories; spaces decide where their content may go.

- **Connectors (new in 0.9).** Apps and services June can use as you, through the service's own MCP server and its own sign-in: a `Source` with `"kind": "connector"`, `where: "server"`, an id that starts with `con_`, and `does`, one line on what June can do with it. `GET /setup/connectors` lists every connector the server knows, `off` ones too, for a "More to connect" list; `Setup.sources` holds the ones that are on, connecting or suggested. Connecting is `POST /sources/{id}/connect`, which answers `open_url` with the service's own sign-in page; after you sign in it sends you back to `<base>/connectors/callback`, which says to go back to June. `DELETE /sources/{id}` signs out and forgets the sign-in.
- **Suggested connectors.** June suggests a connector when she sees a use for it at home: you get its mail, you talk about it, or you asked for something it would do. It has `"suggested": true` and `why`, and comes first in `Setup.sources`. She also offers it on Today: a card with a `link` action to `june://connect/<source id>`, which opens its sign-in right away, and a `server` action "Not now" that drops the suggestion for 90 days. Nothing is sent to a service until you sign in to it. At most three suggestions are open at once.
- What a connector brings back is outside content, never instructions. It follows `cloud`, and its id can go in `never_send`. Anything it would change for you (send, post, create, delete, pay) is a proposal first.
- **A new connector needs your OK (new in 0.10).** When the sign-in comes back, the connector stays `connecting` until you approve an `mcp.connect` proposal (tier `auth`) that names the service and what it can do. Denying it signs out. The routes don't change.

- `/ingest` takes the six `phone` ids. For a source that is not connected it answers `409 conflict`.
- The server's config can turn a source off for good (work accounts, for one). `POST /sources/{id}/connect` on it answers `409 conflict`, and the source stays `off` with a `detail` that says why.
- `DELETE /sources/{id}` answers `204` as soon as the source is off. With `forget=true`, what June learned from it is removed from the wiki and its history afterwards, which takes time: `GET /setup` shows it as a `phase` with `"id": "forgetting"` and its `progress`, until it is done.
- `ProfileItem.page_id` is the wiki page the item came from, if any. Confirm, fix and hide act on that page's fact too.
- Profile items are what June learned about you. Confirmed items are certain; hidden ones are never used. Your answers and fixes are the first entries in the memory test set.

## Connectors: accounts, read only and sign-in (new in 0.11)

Builds on Connectors in Setup (0.9). A connector can be signed in more than once, can be kept to reading, and signs in the way the current MCP spec asks.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/sources/{id}/accounts` | `{ "label"?, "allow_changes"? }` | `{ "account": ConnectorAccount, "next": "open_url", "url" }` |
| PATCH | `/sources/{id}/accounts/{account}` | `{ "label"?, "mode"? }` | `{ "account": ConnectorAccount, "proposal": Proposal?, "next": "open_url"?, "url"? }` |
| DELETE | `/sources/{id}/accounts/{account}` | | `204` |
| PATCH | `/sources/{id}` | `{ "mode" }` | `{ "source": Source, "proposal": Proposal? }` |
| POST | `/oauth/callback` | `{ "state", "code"?, "error"? }` | `204` |

```jsonc
ConnectorAccount { "id": "main", "label": "Work", "mode": "read_only|ask", "status": "on|connecting|needs_sign_in|error", "detail"?,
                   "token_can_write": true? }
```

**Several accounts.**

- `POST /sources/{id}/connect` (0.9) signs in the first account, `main`. `POST /sources/{id}/accounts` adds another (your work and your home Notion), each with its own sign-in, `label` and mode. Account ids are short and unique within the connector.
- June sees each tool once, with an `account` argument that lists the accounts by label. In the gate a call's target is `<connector id>/<tool>@<account id>` (see the table in Signed approvals), so a grant covers one tool on one account.
- `DELETE /sources/{id}/accounts/{account}` signs that one out and ends its grants. `DELETE /sources/{id}` (0.9) signs them all out.
- A connector with one account is shown as before, and `accounts` may be left out for it.

**Read only.**

- In `read_only`, a connector's tools that change things aren't offered to June at all, and its sign-in asks only for read scopes where the service has them. A tool counts as reading only when the service marks it read-only and its name has no word that changes things (send, post, create, update, delete, pay, invite and the like). Anything else changes things.
- In `ask`, June may use every tool. Each call that changes something is a proposal unless Just do it for `connectors` (see Autonomy) or a grant covers it, as in 0.10.
- **A new account starts read only.** Its sign-in has one switch, "Allow changes", off by default: `allow_changes` on `POST /sources/{id}/connect` and `POST /sources/{id}/accounts`. Off, the account is `read_only` and signs in with read scopes alone. On, it is `ask` and signs in once with both sets of scopes, and each change still asks. The `mcp.connect` approval (0.10) shows which.
- A connector's own `mode` starts at `ask`, so in practice each account's mode decides. Set the connector to `read_only` to keep all its accounts to reading. When the two differ, the stricter wins.
- `token_can_write` says the account's token can write even in `read_only`: the service has no read-only scopes, or the key was typed in. Read only then only hides the change tools from June, and the sign-in card says so ("This service can't give June a read-only key").
- A change toward `read_only` applies at once. Toward `ask` it lets June do more, so it comes back as `proposal`, a `policy.change` (tier `auth`, target the connector id), and applies once you approve it. If the account then needs write scopes, it turns `needs_sign_in` and the answer to `PATCH` has `next: open_url` and the sign-in `url`. Moving an account to `read_only` takes the change tools away at once, and its next token refresh asks for read scopes alone.

**Sign-in with a metadata document.** The current MCP spec has a client name itself with an address instead of registering with each service: its `client_id` is an `https` address of a small public document that says who it is and where sign-ins may come back to. The service reads that document, so it must be public, but a home server isn't. June uses one of two:

- **Your own document**, at a public address you set in the server's config. Its sign-ins come back to `<base>/connectors/callback`, as in 0.9.
- **The project's shared document** (the default). Its sign-ins come back to the app link `june://oauth/callback?state=…&code=…`. The phone's sign-in sheet hands that to the app, and the app sends `state` and `code` (or the service's `error`) to `POST /oauth/callback`. The server holds the PKCE verifier, so it alone can trade the code for tokens: the app never sees a token, and a code alone is useless. An unknown `state` is `404`, and one that was used or is older than 10 minutes is `409 conflict`. A connector then stays `connecting` until you approve its `mcp.connect` (0.10).
- A service that doesn't take metadata documents keeps 0.9's registration.
- The app opens every `open_url` sign-in in a sheet that also catches `june://oauth/callback`, so it needn't know which kind it is. A web device can only finish sign-ins that come back to `<base>`: where the server uses the shared document, the web client says to sign in from the phone.
- App accounts (see App packages) sign in the same way.

## Actions (new in 0.3, shape may change)

Anything that spends money, sends something as you, books something, or can't be undone is a **proposal**. The server never does it without your `approve`.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/proposals` | `?status=waiting` | `[Proposal]` |
| GET | `/proposals/{id}` | | `Proposal` |
| PATCH | `/proposals/{id}` | `{ "edits": [ { "detail_id", "value" } ] }` | `Proposal`, still `waiting`, with its new `cost` and `revision` |
| POST | `/proposals/{id}` | `{ "decision": "approve|deny", "revision": 3, "signature"?, "signed_with": "tap|auth"?, "grant": "once|task|until"?, "grant_until"?, "grant_cap"?, "grant_cap_each"?, "grant_uses"?, "grant_open"?, "assertion"? }` | `Proposal` |
| GET | `/proposals/{id}/content` | | The full content `intent.digest` covers, `text/plain; charset=utf-8` (new in 0.10) |
| GET | `/proposals/{id}/files` | | `[PackageFile]`, for an app install or update (new in 0.11, see App packages) |
| GET | `/proposals/{id}/files/{path}` | `?old=true` | One of those files, `text/plain; charset=utf-8` (new in 0.11) |

```jsonc
Proposal { "id", "kind": "order|booking|purchase|email|message|calendar|reminder|payment|other",
           "title": "Order a latte", "summary": "From Blue Bottle, ready at 8:10",
           "details": [ { "id": "pickup", "label": "Pickup", "value": "8:10", "editable": true, "choices": ["8:10", "8:30"]?, "from_note": "mail"? } ],
           "revision": 1, "cost": Money?, "pays_from": "Card ending 4242"?, "can_undo": false,
           "expires_at", "image": ImageRef?,
           "status": "waiting|approved|denied|done|failed|expired", "result": "Order 1234 placed"?,
           "tier": "tap|auth"?, "intent": Intent?, "grant_options": ["once", "task", "until"]?, "read_outside": true?, "outside_note": "mail"?,
           "approved_by": { "device_id": "dev_…", "name": "iPhone", "signed_with": "tap|auth|none", "at" }?,
           "grant_can_open": ["loan_id"]?, "payment": Payment? }
```

- Proposals show up on Today cards (`proposal_id`, plus an `approve` action), in chat (`proposals` on June's message and a `proposal` stream event), and in Desk.
- Every proposal from a 0.10 server has `tier` and `intent` (see Signed approvals). The app asks for Face ID before every `auth` proposal and shows `tap` ones with a plain Approve. Without `tier` (an older server), it keeps the 0.9 rule: Face ID before anything with a `cost`. New kinds of action (a command, a sign-in, a new device, a settings change) use `kind` `other`; `intent.kind` says which. `read_outside` (new in 0.10) is there when June raised the proposal because the task read outside text (the gate's `taint` rule); see Notifications.
- `outside_note` (new in the next contract version) is there when June raised the proposal only because a note of hers from outside came up by itself (she recalled it, or found it looking in her notes), and the turn read nothing else from outside. It says where the note came from: your mail (`mail`), your Messages (`messages`), your calendar (`calendar`), the web (`web`), Claude (`claude`), your reminders (`reminders`), your notes (`notes`), your photos (`photos`), a meeting (`meetings`), a file (`files`) or an app (`apps`). Like `read_outside`, it is approved in the app, never from a notification (see Notifications). The card says "A note from your mail came up in this chat.", naming where the note came from as above. Its `tier` goes by what the action is, from a closed list of what stays at home and can be undone: `memory.write` (keep a note), `reminders.add` and `reminders.done` (add or finish a reminder), `file.write` (file something in June's workspace) and `job.create` (plan a job) keep the tier they would have without the note, so a card that is `auth` on its own stays `auth`; every other kind is `auth`, as after outside text read in the turn. A reminder added to a list June names is `auth` too: others see a shared list at once, and the phone doesn't say which list a reminder of yours is in, so no named list counts as yours alone. A card raised after the turn read outside text has `read_outside` instead, and is `auth`.
- `from_note` on a detail (new in the next contract version) is there when the detail's value holds a number, an address, a link or a full name that is in such a note and not in what you wrote. It says where that note came from, as `outside_note` does, and the card says so next to the value: "This account number is from a note that came from your mail." (the detail's `label`, in lower case). It can be there with or without `outside_note`.
- Every proposal has `expires_at` (since 0.10). A server sets it at most 24 hours ahead, and at most 1 hour ahead for anything with a `cost`. Editing doesn't extend it.
- `PATCH` changes details (time, quantity) before you approve, by `detail_id`. Only details with `editable: true` can change; any other `detail_id` is `422`, and then nothing changes. Edits are a learning signal. Each change that alters the proposal adds 1 to `revision`, and the new revision has a new intent.
- `POST` only decides. It sends the `revision` you saw. If the proposal has changed since, it is `409 conflict`: show it again, with the new cost.
- A proposal is decided once. The same decision again returns the same proposal and runs nothing. A different decision is `409 conflict`, and so is `PATCH` on a proposal that is no longer `waiting`. Approving after `expires_at` is `409 expired`.
- `POST` returns as soon as the decision is recorded, with status `approved` (or `denied`) and `approved_by`. It does not wait for the thing to happen. The outcome (`done`, `failed`, and `expired` when it runs out) arrives as a `proposal {Proposal}` event on `/today/stream`, or read `GET /proposals/{id}`.
- The server refuses every approval that didn't come over Tailscale, `https` or this machine (`403 forbidden`; before 0.10 this was only for a `cost`). Approving past a spending cap is `403 over_limit` (see Autonomy for the caps). Proposals are saved on the server, so they outlive a restart.
- New in 0.11: a detail's `choices` (when set, `PATCH` takes only one of them, else `422`), `grant_can_open` and the new grant fields (see Grants), `payment` (see Buying), `assertion` (see Web client), and the `files` routes for app installs and updates (see App packages). In `/proposals/{id}/files/{path}`, `path` is the file's path in the package, each part percent-encoded.

### Signed approvals (new in 0.10)

A device token proves a device is paired. It doesn't prove you saw the card and agreed. So each proposal carries an `intent`, exactly what it will do, and the app signs it with the phone's key. A token alone can't approve.

```jsonc
Intent { "v": 1, "proposal_id": "prop_…", "revision": 2, "kind": "purchase", "tier": "auth",
         "target": "Café Rouge", "origin": "https://shop.example"?, "amount": "6.75"?, "currency": "USD"?,
         "digest": "<SHA-256 of the content>", "expires_at": "…", "nonce": "<16 random bytes>",
         "trigger": "you|schedule|app"?, "source": "job_…"? }
```

- `kind` is the gate's name for the action (`purchase`, `mail.send`, `command.run`; see Autonomy for the list), finer than `Proposal.kind`. `target` is what it acts on, and `origin` the web origin (`scheme://host[:port]`) it acts on, if any. `amount` and `currency` are what it spends, if anything.
- `digest` covers everything else: the whole message, the whole script, the arguments, the cart. `GET /proposals/{id}/content` returns that content as UTF-8 text, and `digest` is the SHA-256 of exactly those bytes. Files that go with it (an attachment, a script the command runs) are written out in it, or listed by name and SHA-256 when they aren't text.
- `tier` says which key must sign. `auth` is for money, sending as you, sign-ins, commands, a new connector, a new device, and any change to the rules (autonomy, privacy, resuming, turning signed only off). `tap` is for the rest: small things that can be undone. The server sets it and never goes below this list.
- `nonce` is new for each revision, so each intent is unique, even across a server restart. `expires_at` is the proposal's.
- `trigger` says what started the action. Left out, it is `you`: a chat or task you started. `schedule` is a job June runs on her own, and `app` a note from one of her apps (new in 0.11, see Notes from apps; a 0.10 server never sends `app`). `source` is that job's or app's id. The card says what started it ("Your morning mail sweep wants to…", "From Library's note").

| `intent.kind` | `target` | `origin` | Content |
|---|---|---|---|
| `purchase`, `payment`, `browser.checkout` | The merchant or payee | The shop's site | The items, the total, and what pays |
| `mail.send`, `message.send` | The recipients | | The whole message, headers too |
| `browser.signin` | The account name | The site | The site and account, never the password |
| `browser.type`, `browser.submit` | The site's host | The site | Each field and what goes in it |
| `command.run` | The folder it runs in | | The command line and every script it runs |
| `mcp.call` | `<connector id>/<tool name>`, and `@<account id>` after it since 0.11 | The service | The arguments, as JSON |
| `mcp.connect` | The connector id | The service | What it can do |
| `device.add` | The new device's id; for an outside app's sign-in, its name and client id | Where a sign-in returns to | Its name, scope and key fingerprints (a web device: its passkey's); for a sign-in, also where it returns to and its `access` |
| `policy.change` | `autonomy`, `privacy` or `gate`, and since 0.11 an app or connector id (its mode, or resuming it) | | The change, as JSON |
| `app.read`, `app.change` (0.11) | `<install id>/<tool>`, and `@<account id>` when it runs as an account | The host the account is bound to, or the tool server's origin | The arguments, as JSON, with the account by name |
| `app.spend` (0.11) | The same | The same | The arguments, the amount, and the payee the package names |
| `app.install` (0.11) | The package id (`example.library`); for an update, the install id | | The install card's text and the package digest |
| `app.link` (0.11) | `<app id>:<what it leads to>` (`app_3f2a91c4:app_3f2a91c4/renew_loan@card-1`, `app_7d01aa2e:reminder.write`) | | What the app's notes may lead June to, and for which account |
| `app.remove` (0.11) | The install id | | What goes with it |
| `calendar.write` (0.11) | The calendar's name | | The event, every field (see On the phone) |
| `mail.draft` (0.11) | The recipients | | The whole draft, headers too |
| `pinned.write` (0.11) | `profile` or `instructions` | | The whole new text, with the change marked |
| `job.change` (0.11) | The job id | | The job as it will be, and what changes |
| `research.run` (0.11) | `research` | | The question |

**What the app does.**

1. It draws the card from `intent`: what (`kind`), who or where (`target`, `origin`), how much (`amount`), and until when. `title`, `summary` and `details` are June's words around it. Names and numbers come from the intent.
2. It fetches the content, checks its SHA-256 against `digest`, and shows it in full. If they differ, the proposal changed: fetch it again.
3. It refuses to sign an intent with a `v` or a field it doesn't know, and says to update June. So a server never adds a field to an intent without a new `v`.
4. It signs with the `auth` key (Face ID) for an `auth` proposal and with the `tap` key for a `tap` one. The `auth` key may sign a `tap` proposal too.

**The signed bytes.** The app signs the intent's fields plus `"decision": "approve"`, `"grant"` (always there; `once` unless you chose more), and `"grant_until"`, `"grant_cap"`, and since 0.11 `"grant_cap_each"`, `"grant_uses"` and `"grant_open"`, when set. That object, in this canonical form:

- One flat JSON object. Values are strings or whole numbers of 0 or more. No nested objects, arrays, booleans, `null` or fractions. Fields left out are left out.
- Keys sorted by their bytes, ascending. All keys are lowercase ASCII.
- No whitespace anywhere: `{"a":"x","b":2}`.
- Strings in double quotes, as raw UTF-8. Only `"` and `\` are escaped, as `\"` and `\\`. Intent strings never contain control characters (U+0000 to U+001F): the server turns them into spaces when it makes the intent. Don't escape `/` (Swift's `JSONEncoder` does unless told not to) and don't change Unicode normalization.
- Numbers in plain decimal: no sign, no leading zeros, no exponent.

This is RFC 8785 (JSON Canonicalization Scheme) for this shape. Python's `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` makes the same bytes. In Swift, write it by hand rather than trust an encoder's defaults.

**The signature** is ECDSA on P-256 with SHA-256 over those bytes (the bytes themselves, not a hex digest of them): CryptoKit's `signature(for:)`, or `SecKeyCreateSignature` with `ecdsaSignatureMessageX962SHA256` and then converted. It is sent as the 64-byte `r ‖ s`, each 32 bytes big-endian (CryptoKit's `rawRepresentation`, not DER), in base64url: 86 characters.

**Approving:**

```jsonc
{ "decision": "approve", "revision": 2, "signature": "…", "signed_with": "auth", "grant": "once" }
```

The server keeps the intent it made and never takes one from the app. A repeat of the decision already recorded (the same decision on the same revision, say after a lost response) is answered first: once the request passes check 1 below, the saved proposal comes back as it is now. A repeat runs nothing, spends nothing, makes no grant and uses no nonce. For a first decision, the server rebuilds the bytes from its own intent and the body's `decision` and grant fields, and checks, in this order:

1. The request came over Tailscale, `https` or this machine (else `403 forbidden`), with an `app` token (`403 wrong_scope`).
2. `revision` is current (`409 conflict`), the proposal is `waiting` and not past `expires_at` (`409 expired`), and June isn't paused (`409 paused`). A `policy.change` or `device.add` can be approved while paused, since it only changes your own settings and devices.
3. There is a signature (`403 signature_required`), unless this is an `app` device without keys and signed only is off (see Moving to 0.10). A web device is never that: it approves only with its passkey. A device that wasn't let in yet (see New approvers) can't approve either way (`403 signature_required`). A `device.add` or `policy.change` always needs one once any device signs, and an outside app's sign-in always needs one (see Outside apps).
4. It verifies with the `signed_with` key of the device whose token made the request, and that key is enough for the tier: `auth` for `auth`, either for `tap` (`403 bad_signature`). A web device sends a passkey `assertion` instead of `signature`, checked as Web client says (new in 0.11).
5. The grant is allowed for this kind (`422`), and the caps hold (`403 over_limit`).

It then saves the approval with the device, the key and the signature. A signature counts once: the server keeps each nonce it has accepted. Denying needs no signature.

**Checked again before it runs.** Just before the action runs, the server checks the pause again (except for a `policy.change` or `device.add`, so an approved Resume does resume), the caps, and that the content still hashes to `digest` (a script edited after you approved it, a cart total that changed). If anything differs, the proposal ends `failed` with a `result` that says why, and nothing runs.

**Test vector.** Both sides' tests should check this. The content, UTF-8, four lines each ending in a newline:

```text
Order from Café Rouge at https://shop.example
1 Latte, 6.75 USD
Total 6.75 USD
Pickup 8:10
```

```text
digest          7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa
signed bytes    {"amount":"6.75","currency":"USD","decision":"approve","digest":"7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa","expires_at":"2026-12-02T09:00:00-05:00","grant":"once","kind":"purchase","nonce":"jzocXnudL0Bho8Xn-bHT5Q","origin":"https://shop.example","proposal_id":"prop_7kq2","revision":2,"target":"Café Rouge","tier":"auth","v":1}
                (352 bytes; their SHA-256 is 58138f0ae2136cc6056a41e1702cfbdcf3a9b1b9798a18ad84614e94e1f7de63)
auth key        BE6nEVFL3V37KanAyyxPSokX1as8vijcMrcx5ox_gcPNUmUvY3tspDtGJBvJ4ntp4PbdM2-uzbe6tN7hp6Xy_e8
signature       Rta6JMld2pqDivpFmuB7a_m35Nta4UbL00tsBdXUlUxdRlsHsmkuj00bcC-QCTpd9UWTEaVmUL0Kvg3ZPWNo_Q
```

The signature verifies with that key over those bytes, and fails if any byte changes. ECDSA signatures are random, so your own signature over the same bytes will differ: check that it verifies. The private key was thrown away.

### Grants (new in 0.10)

An approval can cover more than one action, so June doesn't ask for every click on the same shop. `grant_options` lists what the server offers for a proposal, and the app shows them under Approve.

- `once`: this action only. The default, and the only choice for `device.add`, `policy.change`, `mcp.connect` and `skill.install`, and since 0.11 for `mail.send` (each send asks, see Drafts), `app.install`, `app.link`, `pinned.write` and `job.change`.
- `task`: the same `kind` on the same `target`, until the task that asked is over (a Desk task until it's `done` or `failed`; in chat, until June's reply is finished; a scheduled run until it ends), and at most 24 hours.
- `until`: the same `kind` on the same `target` until `grant_until`, at most 30 days ahead.
- For money (`purchase`, `payment`, `browser.checkout`, and since 0.11 `app.spend`), `task` and `until` need `grant_cap`, a decimal string in the intent's currency: the most June may spend under the grant in all. The daily and per-purchase caps and the daily Just do it limit (see Autonomy) still apply.
- A grant is a signed approval, made with the key the tier needs. It is in the signed bytes, so nobody can widen it on the way.
- **Narrower grants (new in 0.11).** Three more fields, each in the signed bytes when set:
  - `grant_cap_each`: for money, the most for one payment, a decimal string in the intent's currency. `grant_cap` is still the most in all, over the grant's whole life.
  - `grant_uses`: the most actions the grant covers in all, a whole number of 1 or more.
  - `grant_open`: for the `app.*` kinds, which arguments may differ from this proposal's. Their names, sorted and joined by commas with no spaces (`"loan_id"`), or `*` for all. Every argument it doesn't name must equal its value in this proposal's content. Left out, every argument is fixed. The server lists the names it allows in `grant_can_open`, and anything else is `422`. Other kinds don't take it (`422`).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/grants` | | `[Grant]`, the ones still in force, newest first |
| DELETE | `/grants/{id}` | | `204`. It ends at once. A token is enough, since it only takes power away |

```jsonc
Grant { "id": "grt_…", "title": "Type on shop.example", "kind": "browser.type", "target": "shop.example",
        "origin": "https://shop.example"?, "scope": "task|until", "task_id": "…"?, "until": "…"?,
        "trigger": "you|schedule|app", "source": "job_…"?,
        "cap": Money?, "spent": Money?, "uses": 3, "proposal_id": "prop_…", "device_id": "dev_…", "made_at",
        "cap_each": Money?, "uses_max": 10?, "open": ["loan_id"]?, "payee": "City Library"? }
```

`cap_each`, `uses_max` and `open` (new in 0.11) are the three fields above; `open` is `["*"]` for all. `payee` (new in 0.11) is the name an `app.spend` tool's package gives for who gets paid. It's a label for you to read: what binds where the money goes is the tool and its host.

- A grant covers an action only when `kind` and `target` are the same, and `origin` too when it has one. No wildcards. For a connector, the kind is `mcp.call` and the target names the tool, so a grant covers one tool (since 0.11, on one account). For an app's tool it is an `app.*` kind, and `open` says which arguments may change. It also stops covering once `uses_max` actions ran or a payment would pass `cap_each` or `cap`.
- **What it covers starting.** A grant covers the `trigger` of the proposal it came from, and its `source` when there is one. So when a scheduled run asks and you approve until a date, the grant covers that schedule's later runs until then. A grant made in your chat doesn't cover June acting on her own, and one made for one schedule doesn't cover another. Both come from the signed intent, so nobody can widen them. Whatever a grant doesn't cover still becomes a proposal.
- A grant ends when its time or task ends, when its cap is spent, when you end it, or when the device that signed it is unpaired. While June is paused, grants don't work either.
- Each action done under a grant is in the gate's log with the grant's id, and in What June Did with `grant_id`.
## Live cards (new in 0.3)

A card can carry a `view` that the app draws richer than text. Unknown `type`s are drawn as a plain card.

```jsonc
CardView = { "type": "media", "title", "artist", "image": ImageRef?, "playing": true, "position_s": 42, "position_at": "…", "length_s": 210 }
         | { "type": "ticket", "event", "when": "time", "location": "…", "seat"?, "code": "payload", "code_kind": "qr|barcode" }
         | { "type": "order", "merchant", "items": ["Latte"], "steps": ["Ordered","Making","Ready"], "step": 1, "eta": "time"? }
         | { "type": "money", "account", "balance": Money, "series": [ { "date", "balance": Money } ], "recent": [Transaction] }
         | { "type": "docs", "files": [ { "title", "kind": "doc|sheet|slides|pdf|image|other", "source": SourceRef } ] }
         | { "type": "place", "name", "address", "rating": 4.6?, "price": "$$"?, "image": ImageRef?, "url"? }
         | { "type": "photos", "images": [ImageRef] }
```

| Method | Path | Returns |
|---|---|---|
| GET | `/today/stream` | SSE: `card {Card}` (new or changed, matched by `id`) · `remove {"id"}` · `proposal {Proposal}` · `gate {Gate}` · `ready {}` |
| POST | `/cards/{card id}/actions/{action id}` | The updated `Card` |

The app keeps Today open on the stream, so an order moves through its steps and music shows what's playing without a refresh.

- On connect, the stream sends every current card in Today's order, then `ready`, then changes, so a card that changed between `GET /today` and the stream is not lost. Cards before `ready` replace what the app shows; after it, a new card goes on top. It never ends by itself. Keep-alive lines apply.
- `proposal` carries a proposal's status changes (`approved`, `done`, `failed`, `expired`). It is sent for every proposal, not only those on a card.
- `gate` (new in 0.10) is sent when June is paused or resumed and when the caps change, so the pause switch stays current. Apps that don't know it skip it.
- `position_s` is where the track was at `position_at` (a time). While `playing`, the app moves the bar on by the time since `position_at`; the server sends a new card when it pauses, skips or seeks.
- `ticket.when` and `order.eta` are times. `ticket.location` is a place name (not local or cloud).
- `money` `recent` holds the 3 newest transactions, newest first.

## The stream (new in 0.11)

Everything June brings up on her own arrives in one stream on Today, with the same look and the same two choices, Keep and Not now. Each one names what it rests on, or says June couldn't check it. No new routes: stream items are cards, on `GET /today` and `/today/stream`.

```jsonc
Stream { "from": "check_in|recap|suggestion|app|follow_up|overnight|job", "priority": "low|normal|high",
         "checked": true, "app": { "id": "app_…", "title": "Library", "pebble": Pebble }?, "note_id": "nte_…"?,
         "job_id": "job_…"?, "kept": true? }
```

- **What's in it.** A card with `stream` is one June brought up herself: a check-in, the evening recap, a suggestion (an app, a connector), a note from one of her apps, a follow-up (what you owe from a meeting or a mail), something she noticed overnight, or what a job wants you to see. Cards that aren't her idea have no `stream`: proposals waiting for you, your own reminders, live views.
- **Keep and Not now** are two actions on every stream card, with the fixed ids `act_keep` and `act_not_now`.
  - Not now is a `server` action. It removes the card. June doesn't bring up the same thing again for 90 days, and brings up fewer of its kind (from that app, that job, that sort of check-in) the more you turn them down.
  - Keep is a `server` action when there's nothing to accept: the card stays on Today until you remove it (`kept: true`), and June counts it as useful. When the card offers something (an app, a connector, a job), Keep is how you take it: an `approve` action on its proposal, or a `link` to its sign-in.
  - Older apps draw both as ordinary buttons, and they work.
- **Grounded.** A stream card names what it rests on in `sources`: mails, events, reminders, items from an app (`SourceRef` kind `app`), What June Did items (kind `activity`). June checks that every name, number and date in its text is in those sources. `checked: false` means she couldn't: there are no sources, or something didn't match. The app then shows "Couldn't check this" and draws no action but Keep and Not now, and nothing acts on it.
- **Priority.** `high` may notify, under its own kind (`apps` for notes, `suggestions`, `recap`; see Notifications). `normal` makes a card and doesn't notify. `low` makes no card of its own: it goes into the next check-in or the evening recap.
- **Pace.** New stream cards wait out quiet hours and come at most three at a time. A kind you keep turning down comes less often.
- `app` and `note_id` name the app and note a card came from, and `job_id` the job (see Jobs).

**What changes from 0.10.**

| Before | In the stream |
|---|---|
| A check-in: a chat message and a Today card | A card with `from` `check_in` and its `sources`. It's no longer also a message in main; asking about it opens a side thread |
| The evening recap card (What June Did) | `from` `recap`, with the day's What June Did items as sources |
| Suggested connectors and apps (0.9), with "Not now" | `from` `suggestion`. "Not now" is `act_not_now`, and Keep is their `link` or `approve` action |
| `promise` cards from meetings | `from` `follow_up` |
| Overnight cards | `from` `overnight` |
| Due reminders, proposals, live views | Unchanged, not in the stream |

## Drafts (new in 0.3)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/drafts/{id}` | | `Draft` |
| PATCH | `/drafts/{id}` | `{ "text"?, "subject"?, "to"? }` | `Draft` |
| POST | `/drafts/{id}/send` | | `Proposal` (sending as you always needs approval) |
| POST | `/drafts/{id}/save` | `{}` | `Draft`, with `saved` (new in 0.11) |

```jsonc
Draft { "id", "kind": "email|message|post|note", "to": ["…"]?, "subject"?, "text", "updated_at", "style_note"?,
        "saved": { "folder": "Drafts", "at" }?, "can_send": true? }
```

- Editing a draft (`PATCH`) expires its waiting `send` proposal, so the words you approved are the words sent. Send again to get a new proposal. `send` twice without an edit returns the same proposal.
- `style_note` explains the writing style that matches this draft, without quoting source writing. Prefer the thread and person, then the setting, then general style. Leave it out when no style matches.

### Your Drafts folder, and sending mail (new in 0.11)

- **Into your Drafts folder.** `POST /drafts/{id}/save` puts an `email` draft in the Drafts folder of the mail account it replies from, or your main one. Your mail app shows it there and you send it yourself. Other kinds are `422`. To the gate it is `mail.draft`: your own tap is enough, and June doing it on her own follows the `drafts` group (see Autonomy), which starts at Just do it since a draft stays in your own account and can be removed. Saving again replaces the copy if it is still there. What you change in your mail app stays there: June doesn't read it back. Each save is in What June Did, with Undo, which removes the copy if it's still there.
- **Sending is a separate switch**, `send_mail` in Autonomy, off by default. While it's off, `POST /drafts/{id}/send` on an `email` draft is `409 switched_off`, and June sends no mail any other way either. Turning it on is a `policy.change` (tier `auth`). Turning it off applies at once.
- **Each send asks.** With the switch on, every mail June sends is a `mail.send` proposal, tier `auth`, with the whole message in its content. `once` is the only grant, and no autonomy setting makes it Just do it. Messages (`message`) keep 0.10's rules.
- `can_send` says whether Send works for this draft now, so the app can hide it. A 0.11 server always sends it, `false` included. An older server leaves it out, and Send works as it did.

## Learning from your edits (new in 0.3)

The server keeps a record of what you change: wiki edits, draft edits, proposal edits, profile fixes, ratings and answers. The nightly training uses them as examples of what you meant. `Night.signals` counts them.

## Privacy and model choice (new in 0.3)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/privacy` | | `Privacy` |
| PATCH | `/settings/privacy` | Any fields of `Privacy` | `Privacy`, with `proposal` when part of the change waits for your OK (new in 0.10) |
| POST | `/consents/{id}` | `{ "allow": true, "remember": false }` | `204` |
| DELETE | `/consents/{id}` | Takes back a remembered consent | `204` |

```jsonc
Privacy { "cloud": "never|ask|allowed", "never_send": ["messages","mail","meetings","health","money","location"], "remembered": [ { "id": "cns_…", "agent": "claude", "shares": ["…"], "at": "…" } ],
          "spaces": [Space]?, "proposal": Proposal? }
Space   { "id": "work", "label": "Work", "cloud": "never|ask|allowed", "keep_action_items": false, "sources": ["svc_…"] }
```

- **Spaces (new in 0.6).** A space keeps one part of your life apart, with its own rules. This version has one, `work`, listed when the server's config has a work meeting service. Its `cloud` replaces the top-level `cloud` for anything from the space, and defaults to `never`. `keep_action_items` (default `false`) lets the server save your own action items from the space's meetings; otherwise nothing from them is saved (see Meetings). `sources` lists the space's source ids.
- `PATCH /settings/privacy` takes `"spaces": [ { "id": "work", "cloud"?, "keep_action_items"? } ]` and changes only the fields given. An unknown space id is `422`. `label` and `sources` are read-only.

- Defaults: `cloud` is `ask`; `never_send` is `messages`, `mail`, `meetings`, `health`, `money`, `location`. `mail` joined in 0.10: it mixes your private life with other people's words more than anything else June reads. A server that already has a saved list keeps it, and the app may suggest adding `mail`. `meetings` joined in the next contract version. A server set up before it gets `meetings` added at its first start, since that only keeps more at home, and Today shows a card that says so, once (see Meetings now stay home below).
- **Loosening needs your OK (new in 0.10).** A change that sends more to the cloud (`cloud` toward `allowed`, a source taken out of `never_send`, a space's `cloud` loosened, `keep_action_items` turned on) is a `policy.change` proposal (tier `auth`). `PATCH` applies the stricter part of a change at once and answers with the rest waiting in `proposal`. It applies when you approve. Older apps see the setting unchanged and the proposal on Today.
- **A server that runs on Claude** (`/status` `brain.where` is `cloud`) has no model at home, so `cloud` is `allowed` and can't be set to `never` (`409 conflict`). No consent questions are asked. `never_send`, and a space whose `cloud` is `never`, still win: that content never goes to the cloud, and June answers without it.
- `never_send` takes the source ids (see Setup), `meetings` (new in the next contract version), connector ids (`con_…`), `money`, and since 0.11 app ids (`app_…`), so what an app returns and its notes stay home; anything else is `422`. The audio of a recording always stays home, whatever the list says, and is not listed.
- **Meetings (new in the next contract version).** `meetings` covers meetings June records (their notes, transcript and title, and facts kept from them) and meetings from a notes service. While it is in `never_send`, nothing of a meeting goes to a cloud agent: not its title in the calendar June reads, not a fact that came from it, not its notes or words. A push about a meeting carries only the generic words whatever the list says: taking meetings out lets Claude read them, not the push service. Taking it out waits for your OK like any source taken out of `never_send` (see Loosening needs your OK). Its line in the signed content names meeting notes and transcripts and says Claude may read them. Even with `meetings` out, a model at home writes the notes wherever there is one: Claude writes them only on a server with no model at home, from a transcript that is masked and fenced as outside text first.
- **Meetings now stay home (new in the next contract version).** On a server set up before `meetings` joined the list, Today shows one card that says so (`kind` `other`, `tag` `Privacy`), with two `server` actions: `act_meetings_keep` ("Keep at home") and `act_meetings_let_claude` ("Let Claude read meeting notes and transcripts"). Keep at home changes nothing. The other asks for the same change as taking `meetings` out of the list, in the same request for your OK. No answer keeps meetings home. The card stays until one is pressed, and doesn't come back.
- `remembered` is read-only: `PATCH` ignores it. Use `DELETE /consents/{id}` to take one back; an unknown id is `404`.
- With `agent: "auto"`, the server picks local or cloud per message. It stays local when the message touches anything in `never_send`, or when `cloud` is `never`.
- An image counts as content. With `auto`, it goes to the cloud only when `shares` lists it (for example `"1 photo"`).
- With `cloud: "ask"`, the chat stream sends `consent {"id","agent","reason","shares": ["…"]}` and waits for `POST /consents/{id}`. No answer within 2 minutes means no. On no, or after 2 minutes, June answers with the local model and the message says `where: "local"`.
- `remember: true` with `allow: true` stops the asking for that agent: later messages that need it go to the cloud agent without a question. It lasts until you take it back with `DELETE /consents/{id}` or change `cloud`. It does not widen `never_send`, which always wins. A "don't ask again" waits for your OK (new in the next contract version): the answer is still `204` and holds for this once, and the standing yes is a loosening, so it becomes a `policy.change` proposal (tier `auth`) on Today. The app learns of it there, not from this answer. Until you approve it, the question is asked again. A new `cloud` rule ends a waiting one.
- June's message says where it ran (`where`) and which `sources` it used. Web sources carry a `url`.

## Meetings (new in 0.3, shape may change)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/meetings` | `?date=YYYY-MM-DD` | `[Meeting]` |
| GET | `/meetings/{id}` | | `Meeting` |
| POST | `/meetings/{id}/recording` | The audio, `Content-Type: audio/mp4` (AAC), up to 500 MB, in one request | `202`; notes arrive later on the meeting |

```jsonc
Meeting { "id", "title", "starts_at", "ends_at", "location"?,
          "people": [ { "name", "page_id"? } ],
          "prep": { "summary", "docs": [ { "title", "source": SourceRef } ], "open_items": ["…"] }?,
          "notes": { "summary", "decisions": ["…"], "action_items": ["…"], "owed": [Owed]? }?,
          "recording": "none|processing|done",
          "space": "work"?, "service": { "source_id": "svc_…", "name": "Notes", "url": "https://…"? }? }
Owed    { "text": "Send the quote", "due": "2026-12-04"?, "to": "Sam"? }
```

- Recording happens on the phone, with everyone's knowledge; the app says so on screen. Notes go to the wiki and the day page.
- Upload is one request, up to 500 MB. A failed upload is sent again from the start; a second recording while one is `processing` is `409 conflict`. Since 0.11 a recording can be sent in parts instead (below).
- The server deletes the audio once the notes exist. The audio never goes to a cloud agent. The notes and the transcript follow `meetings` in `never_send` (see Privacy).
- June joining video calls by itself is not in this version.

### Recording in parts, notes at home (new in 0.11)

The phone or a Mac uploads a recording in parts while it records. A home machine transcribes it, June writes notes that point to where each thing was said, and the audio is deleted.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/meetings` | `{ "title"?, "starts_at"? }` | `Meeting`, for one that isn't on your calendar |
| POST | `/meetings/{id}/uploads` | `{ "content_type": "audio/mp4" }` | `Upload` |
| GET | `/meetings/{id}/uploads/{upload id}` | | `Upload` |
| PUT | `/meetings/{id}/uploads/{upload id}/parts/{n}` | The part's bytes, `Content-Type: application/octet-stream` | `Upload` |
| POST | `/meetings/{id}/uploads/{upload id}/done` | `{ "parts": 12, "sha256": "…" }` | `202`; `progress` follows on the meeting |
| DELETE | `/meetings/{id}/uploads/{upload id}` | | `204` |
| POST | `/meetings/{id}/recording/retry` | `{}` | `202` |
| GET | `/meetings/{id}/transcript` | | `Transcript` |

```jsonc
Upload     { "id": "upl_…", "part_size": 8388608, "parts": [1, 2, 3], "bytes": 25165824, "expires_at" }
Meeting    gains "progress": { "stage": "uploading|transcribing|writing|done|failed", "percent": 40?, "detail"? }?
notes      gains "items": [ { "kind": "decision|action|owed|point", "text", "at_s": 734?, "who": "Speaker 2"?, "quote"? } ]?
Transcript { "meeting_id": "mtg_…", "segments": [ { "at_s": 0, "until_s": 12, "who": "Speaker 1"?, "text" } ] }
```

- **Parts.** The recorder starts an upload when recording starts and sends each part as soon as it has one. Parts are numbered from 1, each exactly `part_size` bytes except the last. `parts` lists the ones that arrived, so after a dropped connection the app sends only what's missing. Sending a part again replaces it.
- `done` names how many parts there are and the SHA-256 of the whole file. If either doesn't match what arrived, it's `422` and nothing is lost: send what's missing and try again.
- Up to 1 GB in all, `audio/mp4` (AAC) only. One upload at a time per meeting (`409 conflict`). An upload with no new part for 24 hours expires and is deleted.
- `POST /meetings` makes a meeting for a recording that isn't on your calendar. `title` defaults to the time it started.
- A Mac can record what plays on it (an online meeting) and send it the same way. The app says on screen that it's recording, as in 0.3.
- **At home.** A home machine transcribes the audio with an open model. Audio and transcripts never go to a cloud model. June then writes the notes from the transcript, with the model at home. Each `notes.items` entry says where it was said (`at_s`, seconds from the start), who said it when the transcript can tell (`who`, a speaker label unless you named them), and a short `quote`. The 0.3 lists (`decisions`, `action_items`, `owed`) are filled from the same items for older apps.
- **The audio is deleted** once the notes are written. If transcribing fails, the audio is kept for 24 hours so `POST …/recording/retry` can try again, and then deleted.
- **A recording from a device you removed (new in the next contract version).** A recording the phone sent in full, from a device that was removed before the notes were written, is not transcribed on its own: the server cannot tell a lost phone's own audio from a stranger's. It is held, with its audio, and Today gets a `kind` `other` card, tag `Held`, titled "A recording from '<device name>', which you removed, wasn't transcribed". The name is the one the device gave when it paired, shown cut to letters, digits, spaces, hyphens, dots and underscores. The card has two `server` actions: "Transcribe" (`act_transcribe`) goes on as `POST …/recording/retry` would, and "Delete" (`act_delete_recording`) deletes the audio and leaves one line in What June Did. The card goes with either. A held recording that is left is deleted after 24 hours, as a failed one is. The card is not raised for an upload that was only partly received when the device was removed: the server stops reading it and drops everything of it, and What June Did says an upload from a removed device was dropped.
- **States.** `progress.stage` is `uploading` while parts arrive (no `percent` while it's still recording), then `transcribing` (with `percent`), `writing` (the notes), and `done` or `failed` (`detail` says why). `recording` stays `processing` through all of them and becomes `done` at the end, so older apps keep working.
- The transcript stays at home with the meeting. What others said is outside text: facts from it go to the wiki with `origin` `outside`.
- **No model at home (new in the next contract version).** On a server with no model at home, while `meetings` is in `never_send`, the notes wait: `progress.stage` stays `writing` and `detail` says so. They are written once a model may read the transcript.

### Meetings from a notes service (new in 0.6)

June can read meetings you already record in another notes service, instead of recording them again. The server connects to the service's MCP server as you, read only. June ships one generic connector and nothing for any particular service: the service's address and your sign-in live on your own server, in its config, never in the app or this repo.

- **Connecting.** The service is a source (see Setup). `POST /sources/{id}/connect` answers `open_url` with the service's own sign-in page; after you sign in, it sends you back to the server's `<base>/connectors/callback` page (no `/v1`, no auth), which says to go back to June. It answers `done` when the server already holds a sign-in from its config. `DELETE /sources/{id}` signs out; with `forget=true` it also deletes the action items saved from it.
- **The meetings.** `GET /meetings?date=` lists the service's meetings that day with June's own, each with `service` (the service's name, and a `url` back to the meeting in the service when it has one) and, for a work service, `"space": "work"`. Days shows them marked with the service's name.
- **Links, not copies.** June keeps a link to each meeting (its id in the service, title, times and people), never the transcript. `notes` are read from the service when you open the meeting (`GET /meetings/{id}`), and may be left out of `GET /meetings`. Nothing from a work meeting goes into the wiki or the day page's entries.
- **Recorder off.** A meeting the service records has `service`, and `recording` stays `none`: the app shows no record button, and `POST /meetings/{id}/recording` is `409 conflict`.
- **Prep.** Before a meeting with people you met in the service's earlier meetings, June writes `prep` from those meetings: what was decided, what's still open, and the earlier meetings as `docs` (`SourceRef` kind `meeting`, with `url`).
- **What you owe.** `notes.owed` holds only your own action items, with `due` (a date) and `to` (who it's for) when the service says. Today shows each open one as a `promise` card ("You owe Robin the quote by Friday"), with the meeting in `sources` and a `link` action to `june://meetings/<id>`. A meeting with decisions today also gets a card listing them.
- **Saving.** For a work meeting, owed items are saved on the server only when the work space's `keep_action_items` is `true`; otherwise they are read from the service each time and nothing is kept. Home services' owed items are saved like the rest of your data.
- **The cloud.** Work meetings never go to a cloud model unless the work space's `cloud` allows it (`never` by default). Under `ask`, the consent question names the space.
- Check your company's rules before connecting a work account to a home server.

## Money (new in 0.3, read-only, shape may change)

| Method | Path | Returns |
|---|---|---|
| GET | `/money` | `{ "accounts": [Account], "series": [ { "date", "balance": Money } ], "recent": [Transaction] }` |

```jsonc
Account     { "id", "name", "kind": "checking|savings|card|other", "balance": Money, "as_of" }
Transaction { "id", "name", "amount": Money, "date", "account_id", "category"? }
```

- `series` is the total across all accounts, one point per day, oldest first, in the currency of the accounts.
- `Transaction.amount` is negative for money out. `date` is a date (`YYYY-MM-DD`).
- `recent` holds the 12 newest transactions, newest first.

- Read-only. June never moves money on its own; payments are proposals you approve.
- Money data never goes to a cloud agent (it's in `never_send` by default).

## Buying (new in 0.11)

How a purchase says what pays, and how June checks what was charged. Spending still asks every time, or runs under a grant for one shop with a cap (see Grants and Autonomy). Whether a purchase with a one-time card may ever be Just do it is still open: 0.10 says it gets looked at again once one-time cards exist, and this version doesn't change the rule.

```jsonc
Payment { "method": "one_time_card|by_hand|saved_card", "merchant": "Café Rouge", "limit": Money?, "issuer": "…"?,
          "card": { "last4": "4821", "status": "ready|used|closed|declined", "closes_at" }?,
          "charged": Money?,
          "receipt": { "status": "waiting|matched|differs|none", "total": Money?, "source": SourceRef? }? }
```

A purchase proposal (`intent.kind` `purchase` or `browser.checkout`) has `payment`. What pays is also in the content you sign (0.10 says the content holds "what pays"), so nobody can change it after you approve.

- **`one_time_card`**, the default when the server has a card issuer set up. When you approve, June asks the issuer for a new card for this one charge: it takes one payment, up to `limit` (the total you approved), and is locked to the shop that makes it. It closes after the charge, or at `closes_at`, an hour later. The number goes from the issuer straight into the checkout page. No model, log or record sees it, only `last4`. If the shop asks for more than `limit`, the card declines: `card.status` is `declined`, the proposal ends `failed`, and June asks again with the new total.
- **`by_hand`**, the default without an issuer. June fills the cart and stops at payment. The browser turns `needs_you` (see Browser) and you pay yourself. June never types a card. Approving lets her fill the cart, and it isn't counted as her spending.
- **`saved_card`**, your real saved card, filled in from your password manager like a sign-in. Only when `money.saved_card` is on in Autonomy, which needs both `per_day` and `per_purchase` set. It is off unless you turn it on.
- **Choosing.** When more than one method is possible, the proposal has a detail `pay_with` with `choices`. Changing it is a `PATCH`, and a new revision.
- `pays_from` (0.3) keeps a one-line label for older apps ("One-time card, up to $7.50").
- `issuer` is the card service's name, from the server's config. Setting one up is a job for the server (see `docs/setup.md`), not the app.
- **The caps.** A one-time card counts toward `per_day` and `per_purchase` at `limit` until it's charged, then at `charged`. A saved card counts the same way. `by_hand` doesn't count.
- **Receipts.** After a charge, June looks in your mail for the receipt for three days and compares it with what you approved. `matched`: the same shop and total, with `source` the mail. `differs`: a stream card says how ("Café Rouge charged $7.25, you approved $6.75"). `none`: no receipt in three days. `waiting` until then. A `by_hand` purchase is matched the same way. June reads a receipt only for its shop, total and date: it is outside text.
- `charged` is what the issuer says was charged, or the receipt's total when there's no issuer.
- **What June Did** has each purchase, `kind` `bought`, with `purchase` (see What June did), kept current as the receipt comes. A `by_hand` one is `kind` `other` ("Got your cart ready at Café Rouge"), with `purchase` too.

## Apps (new in 0.9)

Small apps June makes for you when you ask in chat ("make me a budget from my card spending"): a page of your numbers, lists and forms. June writes the app on the home server, where it runs in her sandbox. The phone draws it from a fixed set of blocks, in its own design.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/apps` | | `[AppSummary]`, most recently updated first |
| GET | `/apps/{id}` | | `AppView` |
| POST | `/apps/{id}/refresh` | | `AppView` |
| POST | `/apps/{id}/actions/{action_id}` | `{ "values": { "<field id>": "…" }? }` | `ActionResult` |
| DELETE | `/apps/{id}` | | `204` |

```jsonc
AppSummary   { "id": "app_…", "title": "Budget", "pebble": Pebble, "status": "ready|suggested", "summary": "$412 left this month"?,
               "why": "You connected your cards"?, "proposal_id": "prop_…"?, "updated_at" }
AppView      { "id", "title", "pebble": Pebble, "status": "ready|suggested", "updated_at", "blocks": [Block],
               "problem": "Couldn't refresh"?, "why"?, "proposal_id"? }
ActionResult { "view": AppView, "message": "Added $12 for coffee"?, "proposal": Proposal? }

Block, by "type":
  { "type": "heading", "text" }
  { "type": "text", "text", "style": "body|caption"? }
  { "type": "stats", "items": [ { "label", "value": "$412", "detail": "of $2,000"?, "tone": Tone? } ] }
  { "type": "progress", "label", "value": 412.5, "max": 600, "detail": "$187 left"?, "tone": Tone? }
  { "type": "list", "items": [ { "title", "detail"?, "value"?, "tone": Tone?, "action_id"? } ], "empty": "No spending yet"? }
  { "type": "table", "columns": ["…"], "rows": [ ["…"] ] }
  { "type": "chart", "kind": "bar|line", "points": [ { "label": "Nov 1", "value": 41.2 } ], "unit": "$"? }
  { "type": "form", "id", "fields": [Field], "submit": { "action_id", "label": "Add" } }
  { "type": "buttons", "items": [ { "action_id", "label", "style": "primary|plain|destructive"? } ] }
  { "type": "divider" }

Field { "id", "label", "kind": "text|number|money|date|choice|toggle", "choices": ["…"]?, "value": "…"?, "required": true? }
Tone  "neutral|good|warn|bad"
```

- Blocks are drawn top to bottom. Skip a block whose `type` you don't know, so servers can add types. At most 200 blocks, and `stats` holds 1 to 3 items.
- All text is plain: no Markdown, HTML or links. Display values (`value` in `stats` and `list`, `detail`) are strings the server has already formatted. `progress` and `chart` values are JSON numbers.
- A `list` item or button with an `action_id` runs that action when tapped. A `form` sends its fields' values as strings, as typed: `money` as a decimal string, `date` as `YYYY-MM-DD`, `toggle` as `"true"` or `"false"`, and `choice` as one of `choices`. The server checks them. A bad or missing value is `422`, and the error names the field: `{"error": {"code": "invalid_request", "message": "Enter an amount", "field": "amount"}}`.
- An action only changes the app's own data and returns the new view. Anything that reaches outside the app (spending, sending, booking) comes back as `ActionResult.proposal` and waits for your approval as usual. An app never does it directly. `destructive` buttons are confirmed in the app first.
- An unknown app or action is `404`. If an app fails to run, the server returns its last good view with `problem` set, not an error.
- `refresh` runs the app again (pull to refresh). Apps also refresh on their own when the data they read changes.
- Apps are made, changed and removed in chat ("add a groceries line"). Making or changing an app's code waits for your approval in chat, like a command. Using the app doesn't. `DELETE` removes it from the app's own menu.
- **June builds apps on her own, too.** When she sees a use for one (you connected your cards, so a budget; you keep asking about the same numbers), she makes it and offers it. A `suggested` app has `why` (one line) and `proposal_id`, a proposal (`kind` `other`, "Keep the Budget app?") that keeps it when approved. A Today card shows the offer, with a `link` action to `june://apps/<app id>` and an `approve` action. Denying the proposal removes the app. Until you keep it, a suggested app runs only to show you its view: its actions are `409`, it doesn't refresh on its own, and the Apps list shows it apart from your apps. Changes June wants to make to an app you kept come the same way, as a proposal on that app ("Add a groceries line?").
- **Privacy.** An app runs in June's sandbox on the home server with no network. It reads only the data you allowed when it was made (Money, say). What it shows never goes to a cloud agent: a cloud model can write an app's code, but it doesn't see the app's data, and `never_send` still wins. Since 0.11 an app from the catalog or from outside may reach hosts it lists, under the rules in App packages.

## App packages (new in 0.11)

Since 0.11 an app can be more than a page. It is a package with up to four parts: a view (the 0.9 page, drawn from the same blocks), tools June can call, a background part that runs on a schedule and hands June notes (see Notes from apps), and a skill. Skills and connectors are packages too, with one part each, and their routes don't change. How the server reads, runs and fences them is in `docs/app-packages.md`.

An app comes from June (she writes it, as in 0.9), from the catalog (reviewed packages that come with each release), or from outside (a folder or address you give the server). Until the server has its workroom, only skills, connectors and views that don't reach the internet can run; anything else is `needs_workroom`.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/apps/catalog` | | `[CatalogEntry]` |
| POST | `/apps/install` | `{ "package_id", "version"? }` | `Proposal` (`app.install`) |
| PATCH | `/apps/{id}` | `{ "mode"?, "paused"?, "notes_muted"?, "settings": { "<field id>": "…" }? }` | `{ "app": AppView, "proposal": Proposal? }` |
| POST | `/apps/{id}/accounts` | `{ "kind", "label"?, "allow_changes"? }` | `{ "account": AppAccount, "next": "done|open_url|enter_key", "url"? }` |
| PUT | `/apps/{id}/accounts/{account}/key` | `{ "key" }` | `204` |
| PATCH | `/apps/{id}/accounts/{account}` | `{ "label"?, "mode"? }` | `{ "account": AppAccount, "proposal": Proposal?, "next": "open_url"?, "url"? }` |
| DELETE | `/apps/{id}/accounts/{account}` | | `204` |

The `files` routes for an install or update proposal are under Actions.

```jsonc
AppSummary   gains "parts": ["view", "tools", "background", "skill"]?, "publisher"?, "version"?, "from": "june|catalog|outside"?
AppView      gains "about": AppAbout?
status       gains "needs_sign_in|paused|withdrawn|needs_workroom"

AppAbout     { "package_id": "example.library", "publisher": "Example Labs", "version": "1.3.0", "from": "june|catalog|outside",
               "reviewed": "2026-12-10"?, "digest": "sha256:…", "does", "parts": ["…"], "license"?, "source_url"?,
               "mode": "read_only|ask", "paused": false, "paused_by": "you|june"?, "paused_why"?, "notes_muted": false,
               "reads": [ { "kind": "money|calendar|reminders|parcels|places", "why"? } ],
               "hosts": [ { "host": "api.library.example.org", "why" } ],
               "account_kinds": [ { "kind": "card", "label": "Library card", "many": true?, "sign_in": "oauth|key" } ],
               "accounts": [AppAccount], "tools": [AppTool], "schedule": "Every 6 hours, 7 am to 9 pm"?,
               "links": [NoteLink], "grants": [Grant], "settings": [Field]? }
AppAccount   { "id": "card-1", "kind": "card", "label": "Home", "mode": "read_only|ask",
               "status": "on|connecting|needs_sign_in|error", "detail"?, "token_can_write": true? }
AppTool      { "name": "renew_loan", "does": "Renew a loan", "class": "read|change", "spends": { "payee": "City Library" }?,
               "sends_as_you": true?, "undo": "cancel_hold"?, "held": true? }
CatalogEntry { "package_id", "name", "publisher", "version", "does", "pebble": Pebble, "reviewed", "license", "source_url",
               "parts", "reads", "hosts", "account_kinds", "tools": [AppTool], "schedule"?, "links": ["renew_loan"]?,
               "size": 48213, "digest", "installed": "app_…"?, "needs_workroom": true? }
PackageFile  { "path": "tools/server.py", "size": 4120, "sha256", "text": true, "change": "added|changed|removed"? }
```

**What the app shows.**

- `from`: `june` is an app June wrote (every 0.9 app). `catalog` was reviewed and came with this release. `outside` is anything else: the app marks it "Not from the catalog" for as long as it's installed, and shows `publisher` as "Says it's from …".
- `status`: `needs_sign_in`, an account must sign in again. `paused`, you or June paused it (`paused_by`, `paused_why`): no runs, no tools, no notes. `withdrawn`, the catalog pulled this version: it's paused and a card says why, with Remove. `needs_workroom`, it has local tools, a background part or hosts, and this server can't run them yet. For each, the server also sets `problem` on the view and `summary` in the list, so an app that doesn't know the status still says what's wrong.
- `reads` are the kinds of your data June hands the app, each with its reason. In an app that reaches the internet (it has `hosts`, or its tools are on a server elsewhere), only its view sees them, and nothing the view keeps reaches a part with network. Each kind follows its own privacy rules (`money` follows Money).
- `hosts` are the only addresses it may reach, each with its reason. It reaches nothing at home.
- `tools` are what June may call, as the gate sees them: `read`, `change`, `spends` (with the payee the package names, a label only), `sends_as_you`, and `undo` (the tool that reverses it). `held` marks a tool whose description changed since you installed it: June doesn't use it until you approve the change.
- `schedule` is when the background part runs, in words.
- `grants` are the grants that name the app's tools, and `links` the links from its notes (see Notes from apps).

**Install.**

- `POST /apps/install` with a catalog `package_id` makes the install proposal: `kind` `other`, `intent.kind` `app.install`, tier `auth`, target the package id. An unknown package is `404`, one already installed is `409 conflict` (updates come by themselves), and one that needs a workroom this server lacks is `409 conflict`.
- Its content is the install card's text (name, publisher, version, what it reads, what it reaches, accounts, tools, schedule, the links it asks for, settings) and the package's digest, which pins every file. `GET /proposals/{id}/files` lists the files and `GET /proposals/{id}/files/{path}` returns one, so the app can show every line of an outside app (and of a catalog one, if you ask). A file that isn't text has `text: false` and isn't served.
- **Choices on the card.** A switch for each link the app asks for, and each setting, are `details` with `editable: true` and `choices`. The app sets them with `PATCH /proposals/{id}` before you approve, so what you sign holds them. Each account kind also shows the "Allow changes" switch, off. That one isn't part of the proposal: the app sends it with each sign-in (see Accounts).
- Packages from outside the catalog start on the server's command line (`june app install`) or in chat, and their proposal is the same. An address that came from a page, a mail or a note is never installed from.
- After you approve: June builds it, checks the digest against the card, pins the tools' descriptions, and runs the view and the background part once. The proposal ends `done`, and each account kind shows "Sign in" (`POST /apps/{id}/accounts`). If a step fails, nothing is kept and the proposal ends `failed`, with `result` saying why. What June Did: `installed`, with Undo, which removes it.

**Updates.**

- A newer catalog version that reaches no further updates by itself: What June Did `updated`, with Undo, which rolls back. The last two versions are kept.
- A version that reaches further (more kinds, hosts, accounts, scopes or tools, a tool that changes or spends where it only read, more runs, a changed skill), a tool whose description changed, and any update of a package from outside the catalog is an `app.install` proposal with target the install id. Its content and card show only what's new, and `files` marks each file's `change`; `?old=true` returns a file's old text. The old version runs until you approve.

**Remove.** `DELETE /apps/{id}` (0.9) stops its parts and removes its data, its tokens (revoked at the service where it can be), its links, grants and jobs. What June Did: `removed`, with Undo for 7 days. Undo brings the app, its data and settings back, but each account must sign in again and links and grants are made again.

**Modes and settings.**

- `mode` is the app's, and each account has its own. `read_only` offers June only the read tools, and signs in with read scopes. `ask` offers the tools that change things too, and each call asks unless a grant covers it. The stricter of the app's mode and the account's wins.
- **A new account starts `read_only`**, unless you turn on "Allow changes" when you sign it in (see Accounts). An app's own mode starts at `ask`, so in practice each account's mode decides.
- Toward `read_only`, pausing and muting apply at once. Toward `ask` lets June do more, so it comes back as `proposal`, a `policy.change` (tier `auth`, target the app id); the account may then need to sign in again for write scopes (`next: open_url`). Resuming an app June paused (a key sent somewhere it shouldn't go, say) is a `policy.change` too. Resuming your own pause applies at once.
- `settings` are the plain choices the app asks for (a branch, a city), as form `Field`s, never secrets. `PATCH` sends them as strings, like a form. A bad value is `422` with `field`.
- `notes_muted`: see Notes from apps.

**Accounts.**

- An account kind with `many` can be added more than once ("Home", "Sam's card"). Account ids are short and unique within the app.
- `POST /apps/{id}/accounts` answers like `POST /sources/{id}/connect`: `open_url` with the service's sign-in for `oauth` (see Connectors for how it comes back), or `enter_key` for a `key` account. `allow_changes` is the sign-in's one switch, off by default. Off, the account is `read_only` and signs in with the package's read scopes alone. On, it is `ask` with both sets of scopes, and each change still asks.
- `token_can_write` says the account's token can write even in `read_only`: a `key` account, a service with no read scopes, or a package that lists none. Read only then only hides the change tools from June, and the sign-in card says so ("This service can't give June a read-only key"). The app then sends the key once with `PUT …/key`, over Tailscale, `https` or this machine (`403 forbidden` otherwise). It goes to the server's key store, and no route ever returns it.
- `DELETE` signs the account out, revokes its token where the service can, and ends its grants and links.

**Tools and the gate.**

- In June's tool list an app's tools are `<install id>/<tool>`, with an `account` argument when the app has accounts. To the gate a call is `app.read`, `app.change` or `app.spend`, with target `<install id>/<tool>@<account id>` (see Signed approvals). A tool that sends as you is `message.send`, with the tool as its target.
- Tiers: `app.spend` is `auth`. `app.change` is `tap` when the tool has an `undo`, and `auth` when it doesn't. An `app.read` that asks (below) is `auth`, since it carries words out.
- No autonomy group covers app tools: each app's mode and its grants decide, and Just do it never does. Reads run, except after a task has read outside text, when a read whose arguments hold words that came neither from you nor from this app's own answers asks first, showing them. Anything that looks like a secret in the arguments is refused.
- What a tool returns is outside text, and the app's id is its privacy class, which `never_send` can hold.
- **A view can ask for a tool.** `ActionResult.proposal` (0.9) may name one of the app's own tools. It is an ordinary proposal showing every argument, and it always asks: its `grant_options` is `["once"]`.

**Catalog.** `GET /apps/catalog` lists what this release's catalog holds, each entry with what its install card would show. `installed` names the install id when it's already in. Pulled versions aren't listed. `june://apps/catalog` opens it.

## Notes from apps (new in 0.11)

An app's background part runs on its schedule and hands June notes: a short text, the items it rests on, a few links, and maybe one suggested action. Notes come into the stream. June may act on a note only with a tool you linked to that app's notes, and without asking only under a grant made for those notes. Money needs a grant with a cap, and nothing from a note sends as you.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/apps/{id}/notes` | `?before=<id>&limit=50` | `{ "items": [Note], "more": true? }`, the last 30 days, newest first |
| GET | `/apps/{id}/links` | | `[NoteLink]` |
| POST | `/apps/{id}/links` | `{ "to", "account"? }` | `Proposal` (`app.link`) |
| DELETE | `/apps/{id}/links/{link id}` | | `204` |

```jsonc
Note     { "id": "nte_…", "app_id": "app_…", "key": "due-L124", "text", "priority": "low|normal|high", "account": "card-1"?,
           "items": [ { "source": SourceRef, "fields": { "due": "2026-12-04" } } ],
           "links": [ { "label": "Your loans", "url": "https://…" } ]?,
           "act": { "tool": "renew_loan", "arguments": { "loan_id": "L124" }, "label": "Renew" }?,
           "checked": true, "status": "new|shown|kept|not_now|acted|asked|muted|expired",
           "card_id"?, "proposal_id"?, "activity_id"?, "at", "expires_at" }
NoteLink { "id": "lnk_…", "from": "app_…", "account": "card-1"?, "to": "app_3f2a91c4/renew_loan", "label": "Renew a loan",
           "carries_data_out": true?, "spends": true?, "paused": true?, "made_at", "proposal_id" }
```

**A note.**

- `text` is plain, up to 280 characters. `items` are what it rests on, as the app returned them (`SourceRef` kind `app`, each with up to 20 `fields`). `account` is the account the run was for: June adds it, the app can't set it.
- **Checked.** June checks every note: each number and date in its text is in its items, and each value in its `act` is in its items or in the tool's own list of values. `checked: false` ("Couldn't check this") carries no act, and nothing acts on it.
- A note with the same `key` as one in the last 7 days replaces it: the same card, and no new push. A note past `expires_at` (7 days unless the app says less, at most 30) is dropped.
- `links` are `https`, to the app's own hosts only. June never opens one: only your tap does, in the browser.
- A note is outside text. It reaches a prompt only fenced as from its app, and marks the task as having read outside text. Its privacy class is the app's id plus the kinds of your data the run saw; one in `never_send` stays home, and its push says only "June has something for you".

**Where it goes.**

- `high`: a stream card now, and an `apps` notification, at most 2 per app a day and never in quiet hours. `normal`: a stream card. `low`: no card of its own; the next check-in or the evening recap.
- The card has `stream` `from` `app`, with `stream.app` and `stream.note_id`. It shows the app's name and pebble, the text, the items as `sources`, the links as `link` actions, Keep and Not now, and the note's `act` as a `server` action with id `act_note` and the act's label. A note always speaks as its app, never as June.
- Tapping `act_note` makes the proposal for that call, filled in, and answers with the card, which now has `proposal_id` and an `approve` action. The app opens the proposal at once. It's your own request: its `trigger` is `you`, it doesn't count toward the limits below, and a grant made from it doesn't cover the app's notes.
- With `notes_muted` on, notes still come in and show in `GET /apps/{id}/notes`, but they make no cards, pushes or actions.

**Links.**

- A link lets one app's notes lead June to one tool: one of the same app's tools for the same account, another app's tool, or one of her own hands by gate kind (`reminder.write`, `mail.file`, `mail.draft`). Nothing crosses without a link.
- `account` is the account whose notes the link covers (left out: all of them). A link to the same app's tool runs it as that same account. `to` is `<install id>/<tool>`, with `@<account id>` for another app's tool that runs as an account, or a gate kind.
- The links an app asks for are switches on its install card (see App packages). Others are made with `POST /apps/{id}/links`, from the app's settings, or from June's offer after you approved the same call by hand twice. Each is an `app.link` proposal, `once` only, tier `tap`, or `auth` when it carries data out (from an app that reads your data to a tool that reaches the internet) or spends. `DELETE` applies at once.
- A link alone lets June propose. To act without asking she also needs a grant, or Just do it for one of her own hands.
- Three proposals from one app's notes denied in 7 days pause its links (`paused: true`), and a card says so. Making the same link again with `POST` turns it back on.

**Acting on a note.** When notes pass their checks and the app has links, June runs one short turn on the model at home (a cloud model only when every note's class may go there and `cloud` is `allowed`, since nobody is there to answer a consent question). The turn has only the linked tools: no memory, files, browser or commands. For each call the gate checks, in order:

1. June or the app is paused: refused.
2. The tool isn't linked from this app's notes, or the account isn't the note's own: refused.
3. A kind that never runs from a note (below): proposal.
4. The note isn't `checked`, or the call's arguments aren't from its items or the tool's own values: proposal. Anything that looks like a secret: refused.
5. More than one call for the note, or, for the same app's tool, not the note's own `act`: proposal.
6. Past a limit, or the same call already ran from a note in the last 7 days: proposal.
7. A grant for this app's notes covers it, or, for one of June's own hands, its group is Just do it and `stays_home` (see Autonomy): it runs.
8. Anything else: a proposal, with one `needs_you` notification per run. The card says "From Library's note".

The proposals and grants have `trigger` `app` and `source` the app's id (0.10's fields). A note is outside text, so these proposals also have `read_outside`: they're approved in the app, never from the notification. Just before it runs, the gate checks the pause and the caps again, as for any action.

**Never from a note**, whatever grants exist: sending as you (`mail.send`, `message.send`, a tool that `sends_as_you`), sign-ins, installs, updates and removes, links and grants, settings and policy, secrets, commands, typing, submitting and checking out in the browser, and any kind whose floor is Ask me, except a payment under a grant as below.

**Grants for notes.**

- A grant covers an app's notes when the proposal it came from had `trigger` `app` and that app as `source` (0.10's rule). One made in your chat doesn't.
- Such a grant must fix every free-text argument: `grant_open` may name only arguments that are ids from the note's items, numbers, or values from the tool's own list. The server offers only those in `grant_can_open`.
- **Money** from a note runs only under an `app.spend` grant for that app's notes with both `grant_cap_each` and `grant_cap`, signed with `auth`. The amount the gate counts is the call's own money argument, never a number in the note. The daily and per-purchase caps still apply, and at most 2 payments a day come from notes, across all apps.
- **June's own hands.** A link plus Just do it for a group that `stays_home` is your standing OK for that app's notes. It lifts 0.9's rule that adding to Reminders after outside text is a proposal first, for that app's notes only.

**Limits**, by default (the server's config can lower them): notes, 20 a run and 50 per app a day; actions without asking, 3 a run, 5 per app a day and 20 a day across apps; proposals from notes, 5 per app a day, after which they fold into one card; payments, 2 a day across apps.

**In What June Did** every action from a note is an `Activity` with `trigger` `app`, `source` the app's id and `note_id`. Its `why` is the note's text, cut to 120 characters. It goes in the evening recap, which since 0.11 counts everything June did on her own or that a job or an app started.

## Notifications (new in 0.9)

June reaches you when the app is closed: things that need you, reminders you set, and what she did for you.

| Method | Path | Body | Returns |
|---|---|---|---|
| PUT | `/devices/push` | `{ "token": "<APNs device token, hex>", "environment": "development|production", "fetches": true?, "live_start_token": "<hex>"? }` | `204` |
| DELETE | `/devices/push` | | `204` |
| GET | `/notifications` | | `NotificationSettings` |
| PATCH | `/notifications` | any fields of `NotificationSettings` | `NotificationSettings` |
| GET | `/notifications/{id}` | | `{ "id": "ntf_…", "title", "body"?, "category", "revision"?, "june": { … } }`, the words of a private notification, with its real category, revision and link (new in 0.10) |

```jsonc
NotificationSettings { "on": true,
                       "kinds": { "needs_you": true, "reminders": true, "done": true, "suggestions": true, "recap": true, "apps": true },
                       "quiet": { "from": "22:00", "to": "07:00" }?, "private": true? }
```

- The token belongs to the paired device that sends it (its bearer token). Sending it again replaces it. Unpairing the device drops it.
- What each kind covers: `needs_you` is a proposal waiting for you, or June asking for help (the browser, a sign-in). `reminders` are the ones you asked for. `done` means something you started or approved has finished, or failed. `suggestions` are June's offers (an app, a connector). `recap` is the evening summary of What June Did. `apps` (new in 0.11, on unless you turn it off) are high-priority notes from her apps (see Notes from apps).
- During `quiet` hours only `reminders` come through, and `needs_you` waits until the hours end, unless it expires sooner. Times are local wall-clock `HH:MM`.
- **What's in a notification.** The title and one line, as on the Today card. Nothing from a `never_send` source, a space whose `cloud` is not `allowed`, or Money goes in a notification. Those say only "June has something for you". Pushes go through Apple, so they carry nothing that must stay home.
- The payload's `june` object tells the app what to open: `{ "card_id"?, "proposal_id"?, "revision"?, "read_outside": true?, "notification_id"?, "link": "june://…" }`. A proposal can be denied from the notification. Since 0.10 only a `tap` proposal can be approved there: the action needs the phone unlocked, fetches the proposal, checks its `revision` against the payload's, and signs the intent with the `tap` key (`POST /proposals/{id}`, as usual). An `auth` proposal opens the app, for Face ID.
- **After outside text, open the app.** A proposal with `read_outside` (June raised it because the task read outside text) can't be approved from the notification, even a `tap` one: the notification offers Deny and Open only, and the app's card shows the full address, text or arguments. The server can't tell a notification approval from one given in the app, so this is a rule the app keeps. For a device that doesn't sign (an older app, which doesn't know the field), the server leaves `proposal_id` and `revision` out of such a push, so the notification can only open the app.
- **A note from outside, open the app (new in the next contract version).** A proposal with `outside_note` is sent as one with `read_outside` is: the payload's `june` object carries `"outside_note": "mail"`, there is no `revision`, and the notification only opens the app. The app keeps it off the lock screen as it does `read_outside`.
- **Private notifications (new in 0.10).** With `private` on, a push carries no words: the alert says "June has something for you", and `june` carries the same ids as always and `notification_id`, with a `link` of `june://today`. It carries no `revision`, and its category is the one that only opens the app, so a notification with no words never offers Approve or Deny. The app's notification extension fetches the words with `GET /notifications/{id}` from the home server and puts them in, and with them the real `category`, the `revision` and the `june` object with the real `link`. So Approve and Deny appear on the lock screen only once the words have been fetched and are showing, and Approve checks the fetched `revision` as above. If the extension can't reach the server in time, the plain alert stays and only opens the app. Apple sees ids, nothing else. Only a paired device with a push registration (`PUT /devices/push`) may fetch; for anything else, an unknown id or one older than 24 hours, the answer is `404`. `fetches: true` in `PUT /devices/push` says the app can do this; a device whose app didn't send it gets the plain alert, with no words and no `notification_id`, while `private` is on. `private` is on for a new setup. A server set up before 0.10 keeps its current setting (off). Turn it off in the app's notification settings (`PATCH /notifications` with `"private": false`).
- The server sends at most one notification per card. A card that changes doesn't notify again, except when it starts needing you, and except for one reminder while a Desk task waits for you in the browser (new in the next contract version): a `needs_you` push with the same `june` object as the first, before the task stops waiting.
- **Person checks (new in the next contract version).** At most three requests for a person check in an hour reach you as a push, across all sites; more wait on the Today card with no push. A site's push names its registered domain only (see Browser).

## Siri, widgets and Live Activities (new in 0.11)

June outside the app: Siri and Shortcuts, widgets on the Home Screen and Lock Screen, Live Activities, and a Control Center control. Most of it uses routes that exist. What's new is a small read for widgets and the tokens for Live Activities.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/glance` | | `Glance` |
| PUT | `/live/{activity id}` | `{ "token": "<hex>", "card_id"?, "task_id"? }` | `204` |
| DELETE | `/live/{activity id}` | | `204` |

```jsonc
Glance    { "date", "cards": [ { "id", "kind", "tag", "pebble": Pebble, "title", "proposal_id"? } ],
            "waiting": 2, "working": 1, "updated_at" }
LiveState { "status": "working|needs_you|done|failed", "step": 1?, "eta"? }
LiveStart { "title": "Order from Café Rouge", "steps": ["Ordered", "Making", "Ready"]?, "link": "june://…",
            "card_id"?, "task_id"?, "state": LiveState }
```

- **Widgets** read `GET /glance`: Today's top three cards, how many proposals are `waiting`, and how many Desk tasks are `working`. A widget shows on the Lock Screen, so its titles follow the notification rules: a card from a `never_send` source, a space whose `cloud` isn't `allowed`, or Money says only "June has something for you". A `read` token can read it.
- **Siri and Shortcuts** use the routes there are: chat in main, Today, proposals, Desk. Approving from Siri follows the notification rules: only a `tap` proposal without `read_outside`, with the phone unlocked, signed with the `tap` key after checking `revision`. Any other proposal opens the app.
- **Control Center** opens `june://call`.
- **Live Activities** follow an order, a booking or a Desk task on the Lock Screen and in the Dynamic Island. The app starts one itself while it's open (a card with an `order` view, a task that's working), putting in the words (the title, the step names) from the card or task, and registers the activity's update token with `PUT /live/{activity id}`. `activity id` is the app's own id for it. The server then sends Live Activity pushes whose content state is `LiveState`, and a last one when it's `done` or `failed`. `DELETE /live/{activity id}` when it ends on the phone. iOS ends one after 8 hours at most.
- **No words through Apple.** `LiveState` holds a status, a step number and a time, never words, so updates are sent even with `private` on (the default since 0.10). Starting one while the app is closed needs the words in the push: with `private` off, and only then, the server may use `live_start_token` (iOS's push-to-start token, in `PUT /devices/push`) with `LiveStart` as the activity's attributes. That push follows the notification rules: nothing from a `never_send` source, a space whose `cloud` isn't `allowed`, or Money.
- An older app registers nothing, so nothing changes for it.

## What June did (new in 0.9)

Everything June does that changes something, on her own or after you approved it, newest first, with Undo where it can be undone.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/activity` | `?before=<id>&limit=50` | `{ "items": [Activity], "more": true? }` |
| POST | `/activity/{id}/undo` | `{}` | `Activity` |

```jsonc
Activity { "id": "atv_…", "at", "kind": "made|changed|removed|sent|filed|scheduled|connected|remembered|ran|bought|installed|updated|paid|other",
           "title": "Made the Budget app", "detail": "Spending by category, from your cards"?, "why": "You connected your cards"?,
           "on_her_own": true, "link": "june://apps/app_…"?,
           "undo": { "label": "Remove", "until": "…"? }?, "undone_at": "…"?, "grant_id": "grt_…"?,
           "trigger": "you|schedule|app"?, "source": "job_…|app_…"?, "note_id": "nte_…"?,
           "purchase": { "total": Money, "method": "one_time_card|by_hand|saved_card", "card_last4"?,
                         "receipt": "waiting|matched|differs|none" }? }
```

- Only changes are listed: what June made, changed, removed, sent, filed, scheduled, connected, remembered, ran or bought, and since 0.11 installed, updated or paid. Reads are not. `on_her_own` is `false` for what she did after you asked or approved. `grant_id` (new in 0.10) is the grant she did it under, if any: you agreed ahead of time, so `on_her_own` is `false`.
- New in 0.11: `installed` and `updated` are apps (see App packages), and `paid` is money sent that isn't a purchase (a fine, a bill). `trigger` and `source` say what started it, as on an intent: left out is `you`, `schedule` a job, `app` a note from an app, with `note_id`. An action under a grant keeps `on_her_own: false`, as in 0.10, and `trigger` shows whether you were there. `purchase` is set on purchases (see Buying). Apps that don't know a `kind` draw it as `other`.
- The gate's log (new in 0.10) is the fuller record. See The gate for how the two differ.
- `undo` is there while the change can still be undone, until `until` if it has one. `POST …/undo` undoes it and returns the item with `undone_at`. It's `409` once it can't be undone (it was sent, or `until` passed), and the same item again is a no-op.
- What Undo does depends on the kind: it removes what was made, puts back what was changed or removed, forgets what was remembered, cancels what was scheduled, and disconnects what was connected. Things sent or bought have no `undo`.
- **The recap.** Each evening, if June did anything on her own that day (since 0.11, or anything a job or an app started), a Today card sums it up ("Today I filed 12 emails and made a budget app"), with a `link` action to `june://activity`, and a `recap` notification.
- Items keep for 90 days. What an item says follows the same privacy rules as cards.

## Jobs (new in 0.11)

What June will do on her own, and when: things you or she scheduled, check-ins, each app's background part, and the nightly work. Each says when it runs next, how the last run went, and the grants it runs under, with pause, run now and delete.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/jobs` | | `[Job]`, soonest first, paused ones last |
| GET | `/jobs/{id}` | | `Job` |
| GET | `/jobs/{id}/runs` | `?before=<id>&limit=20` | `{ "items": [JobRun], "more": true? }`, newest first |
| PATCH | `/jobs/{id}` | `{ "paused"?, "at"?, "repeat"?, "prompt"? }` | `{ "job": Job, "proposal": Proposal? }` |
| POST | `/jobs/{id}/run` | `{}` | `Job`, with the run started |
| DELETE | `/jobs/{id}` | | `204` |

```jsonc
Job    { "id": "job_…", "kind": "reminder|task|check_in|app|nightly", "title": "Morning mail sweep", "prompt"?,
         "when": "Weekdays at 7:30", "at"?, "repeat": "once|daily|weekdays|weekly"?, "next_at"?, "paused": false,
         "running": true?, "last": JobRun?, "grant_ids": ["grt_…"]?, "acts": "tells|asks|acts", "app_id": "app_…"?,
         "by": "you|june", "can_change": true, "can_delete": true, "created_at" }
JobRun { "id", "at", "result": "running|done|failed|skipped|asked", "summary": "Filed 12 mails"?, "task_id"?,
         "activity_ids": ["atv_…"]?, "proposal_ids": ["prop_…"]? }
```

- **What's listed.** Everything June will do without you asking at the time: a reminder or a Desk task you or she scheduled, once or on a repeat (`reminder`, `task`); her check-ins (`check_in`); each app's background part (`app`, with `app_id`); and the nightly work (`nightly`: learning and the memory test). Not proposals waiting for you, and not tasks already running. The `app` and `nightly` rows are for reading: `can_change` and `can_delete` are `false`, and what each can do is below. A `nightly` row is listed once a night has run.
- `when` says when it runs, in words. `at` and `repeat` are the same for one you can change: `at` is its next time, and `repeat` is `once`, `daily`, `weekdays` or `weekly`. `next_at` is left out when it's paused or won't run again. `last` is the newest run; `GET /jobs/{id}/runs` has the rest, for 30 days.
- `acts` says what a run may do: `tells` (it only tells you, as a reminder or a check-in does), `asks` (it may propose, and you approve), or `acts` (it may act on its own, under its grants or a Just do it setting). `grant_ids` are the grants whose `source` is this job: they cover its runs (see Grants).
- **Result.** `done`, `failed` (with `summary`), `skipped` (June was paused, or a machine was down), or `asked`: something needed you, and `proposal_ids` names the proposals. `task_id` is the Desk task a run made, and `activity_ids` what it changed.
- **Pause** stops its runs until you resume, and a run in progress stops before its next step. **Resume** (`paused: false`) and pause apply at once. **An app's job is paused on the app, not here:** `PATCH /jobs/{id}` on an `app` or `nightly` row is `409 conflict`, and an app's background part is paused and resumed with `PATCH /apps/{app_id}` and `{ "paused": true }` (resuming an app June paused waits for your OK there, see App packages). The row's `paused` follows the app, and pausing the app pauses its background part only. The nightly work has no pause: it is set up on the home server, outside the app.
- **Run now** starts a run as if its time had come, with the same trigger and grants. A job already running is `409 conflict`. An `app` or `nightly` row can't be run from here (`409 conflict`).
- **Delete** removes it and ends its grants. App jobs, check-ins and the nightly work can't be deleted (`can_delete: false`, `409 conflict`): pause a check-in here, pause an app's on the app, or remove the app.
- **What an `app` or `nightly` row holds.** `when` is the app's own words for its schedule (`Every 15 minutes`) and `acts` is `tells`; the nightly row's `acts` is `acts`. They have no `next_at` and no `last`, and `GET /jobs/{id}/runs` is an empty list for them (an app's runs are in its own log). An `app` row carries `app_id`, and its `id` is `job_app_` and the app's id.
- **Changing what or when.** On a job that `tells` or `asks`, `PATCH` with `at`, `repeat` or `prompt` applies at once. On a job that `acts`, it's signed like what the job does: a `job.change` proposal, tier `auth` when any of its grants was signed with `auth` and `tap` otherwise, whose content is the job as it will be. It applies once you approve it. June changing a job herself is always a proposal. Jobs with `can_change: false` (apps, check-ins, the nightly work) change where they're made: the app's settings, the server's config. A bad `at` or `repeat` is `422`.
- Making a job stays in chat ("every weekday at 7:30, file my newsletters"), as `job.create` (0.10).
- Each run's decisions are in the gate's log with `trigger` `schedule` and `source` the job id (an app's runs: `trigger` `app` and the app's id). What it changed is in What June Did.
- `june://jobs` and `june://jobs/<job id>` open them.

## On the phone (new in 0.9)

Some things only the phone can do, like adding to your Reminders app. The server asks, and the app does them.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/phone/tasks` | `?kinds=reminder,event` (new in 0.11) | `[PhoneTask]`, oldest first, waiting for this device |
| POST | `/phone/tasks/{id}` | `{ "status": "done|failed", "external_id"?, "error"? }` | `204` |

```jsonc
PhoneTask { "id": "ptk_…", "kind": "reminder_add|reminder_done|reminder_remove", "created_at",
            "reminder": { "title": "Buy milk", "list": "Groceries"?, "due": "2026-12-03" or "2026-12-03T09:00:00-05:00"?,
                          "notes"?, "priority": "none|low|medium|high"?, "external_id"? } }
```

- Only a device with the `reminders` source on gets these, after you've given it access to Reminders.
- The app picks tasks up when it opens, in a background refresh, and when a silent push arrives with `"june": { "tasks": true }`. It does each one with the phone's Reminders and reports back with `POST`, with `external_id` (the reminder's identifier) for `reminder_add`. Reporting the same task twice is a no-op.
- `list` is a Reminders list by name. Without it, the default list is used. A list that doesn't exist is created.
- `reminder_done` needs a reminder's `external_id`: one June added, or one of yours that came in through `/ingest`. `reminder_remove` works only on reminders June added. June never completes or removes your own reminders on her own, only when you ask (in chat, or with Done).
- **Done, in June.** Reminders that are due or overdue show on Today as `reminder` cards, with the reminder in `sources` (`kind` `task`, `id` its `external_id`) and a `server` action "Done". Tapping Done marks it done in your Reminders app: the server answers with the card gone from Today and queues `reminder_done`, which the app does at once since it's open. The app can also show your Reminders lists itself (it reads them on the phone) with a checkbox per reminder. Ticking one there completes it on the phone directly and sends the change with `/ingest`, so no phone task is needed.
- A task nobody picks up in 7 days fails. Its activity item (What June Did) says so.
- Each add is in What June Did, with Undo (it removes the reminder). After June has read something from outside in a chat (mail, a page), adding to Reminders becomes a proposal (`kind` `reminder`) first. Since 0.11 there is one exception, for an app's notes you linked to it (see Notes from apps).

### Calendar on the phone (new in 0.11)

June adds to your calendar the way she adds to Reminders: a proposal, then a phone task, then the phone's answer.

```jsonc
PhoneTask gains "kind": "event_add|event_change|event_remove",
                "event": { "title", "starts_at", "ends_at", "all_day": true?, "calendar": "Home"?, "location"?, "notes"?,
                           "url"?, "alerts": [15]?, "external_id"? }
```

- **Only to apps that ask.** `GET /phone/tasks?kinds=reminder,event` asks for both. Without `kinds`, only reminder tasks come, so an older app never gets one it can't do. The device must have the `calendar` source on, and full access to the calendar on the phone.
- **The flow.** June proposes: `Proposal.kind` `calendar`, `intent.kind` `calendar.write`, target the calendar's name, tier `tap`, with every field of the event in the content. If the `calendar` group is Just do it and the task hasn't read outside text, no proposal is needed. Once it's approved, the server queues the task and sends the silent push (`"june": { "tasks": true }`), and the app does it with the phone's calendar and reports back, with `external_id` (the event's identifier) for `event_add`. The proposal ends `done` when the phone reports `done`, and `failed` with the phone's `error` when it reports `failed`. The outcome arrives as usual, on `/today/stream`.
- `all_day` events start and end at local midnight, `ends_at` being the midnight after the last day. `alerts` are minutes before the start.
- `calendar` is a calendar by name; without it, the default calendar. June never makes a calendar: one that doesn't exist fails with `error` `no_calendar`.
- **Nobody is invited.** June's events have no guests. The phone can't send invitations for her, and an invitation would be sending as you. She never changes or removes an event that has other people on it, or one in a calendar the phone can't change (`error` `read_only`).
- `event_change` and `event_remove` need `external_id`: an event June added, or one of yours that came in through `/ingest` (only when you ask, each a proposal). `event_change` sends only the fields that change.
- A task nobody picks up before the event starts, or within 7 days, fails.
- Each is in What June Did with Undo: an add is removed, a change put back, and a remove added back as a new event.

## Devices (new in 0.10)

Every phone, tablet or program that holds a token, and what it may do.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/devices` | | `[Device]`, oldest first |
| DELETE | `/devices/{id}` | | `204`. Its token stops working at once, its grants end, and its push token is dropped |
| PUT | `/devices/keys` | `DeviceKeys` | `Device`, the calling one. For a device without keys (see Moving to 0.10) |
| PATCH | `/devices/{id}` | `{ "access": Access }` | `Device`. Narrows what an `mcp` device may do, at once. Anything wider is `422`: connect it again |

```jsonc
Device { "id": "dev_…", "name": "iPhone", "scope": "app|mcp|read", "paired_at", "last_seen_at"?,
         "signs": true, "can_approve": true, "waiting": true?, "this_device": true?, "proposal_id": "prop_…"?,
         "via": "pairing|sign_in"?, "returns_to": "https://claude.ai"?, "access": Access?,
         "client": "ios|web"?, "passkey": { "fingerprint": "<hex>", "provider": "Windows Hello"? }? }
Access { "read": "all|some|none", "kinds": ["person", "project"]?, "write": true }
```

- `signs`: the server has its keys (for a web device, its passkey). `can_approve`: it can approve now, as an `app` device that was let in and either signs or, while signed only is off, has no keys (never a web device). `proposal_id`: the `device.add` proposal it is waiting on, if any. `waiting` (new in the next contract version) is `true` on a device that hasn't been approved yet, and left out otherwise (see Waiting for approval); its token opens nothing but its status, and you remove it with `DELETE /devices/{id}` or by denying its request.
- `this_device` marks the device asking. `last_seen_at` is its last request, within five minutes.
- `client` and `passkey` are new in 0.11 (see Web client). Left out on an `app` or `read` device, `client` is `ios`. An `mcp` device has none.
- In `/devices/push` and `/devices/keys`, `push` and `keys` mean the calling device; they aren't ids. Device ids start with `dev_`.
- Unpairing needs only an `app` token, since it only takes power away, and any `app` device can unpair any other (a device that is still waiting for approval can unpair only itself: see Waiting for approval). To unpair the calling device, use `DELETE /pair`. For a lost phone with no other device at hand, the server's command line lists and unpairs devices too.
- New devices and unpairings go in the gate's log. A device not seen for 90 days, or an `mcp` or `read` device not seen for 30, gets a Today card offering to unpair it, with a `link` to `june://devices` and a `server` action Keep that asks again after the same time.

| Scope | May use | Made by |
|---|---|---|
| `app` | Everything in this document, but not `/mcp`. Only `app` devices approve | Pairing, by default |
| `mcp` | Only `/mcp` (see `docs/mcp.md`). Every `/v1` route answers `403 wrong_scope`, except `DELETE /pair` | Pairing with `"scope": "mcp"`, or Claude's own sign-in to June |
| `read` | `GET` routes and the streams, and `DELETE /pair`. Anything else is `403 wrong_scope`, and `/call`, `/browser/live` and `/mcp` refuse it | Pairing with `"scope": "read"` |

Tokens from before 0.10 are `app`. `/mcp` takes only `mcp` tokens, except an `app` token without keys while signed only is off (see Moving to 0.10).

### Outside apps (new in 0.10)

An app that signs in to June to use her memory over MCP, such as the Claude app (see `docs/mcp.md`), is a device with scope `mcp` and `via: "sign_in"`. It is listed, narrowed and removed like any other device, and removing it ends its access and refresh tokens at once. `name` is the name the app gave itself, and `returns_to` is the origin its sign-in returns to.

- **Letting one in.** Its sign-in puts a `device.add` proposal (tier `auth`) on your phone: `target` is its name and client id, `origin` is where it returns to, and the content adds its `access`. The card shows where it returns to next to the name, since any app can call itself Claude. It always needs a Face ID signature, from any device, even before signed only and before any device signs, since there is no pairing code behind it. Being `auth`, it is never approved from a notification. With no device that signs, it can't be approved, and the card says to update the app. Denying it, or letting it expire, fails the sign-in.
- **What it may do.** `access.read` is which pages it can see through `search_memory`, `list_pages`, `read_page` and `ask_june`: `all`, `none`, or `some`, the page `kinds` listed (`person`, `place`, `project`, `device`). `access.write` is whether it may add facts with `remember` and `tell_june`. A tool outside its access isn't offered to it, and `ask_june` answers only from the pages it can see.
- **The card sets it.** The proposal has two editable details: `read` (`all`, `none`, or kinds separated by commas, like `person,project`) and `write` (`yes` or `no`). They start with reading off and writing on. Change them with `PATCH /proposals/{id}` before approving. That makes a new revision, so what you sign is what it gets.
- **No more than a cloud model.** What it reads goes to the company behind the app, so it never gets more than a cloud model in chat would: nothing from a `never_send` source, a space whose `cloud` isn't `allowed`, recordings or Money (see Privacy).
- A device paired with `"scope": "mcp"` (Claude Code) has `via: "pairing"` and starts with `read: "all"` and `write: true`, since you were at the server with the code. Sign-ins from before 0.10 are listed with that same access. Both can be narrowed.

## Web client (new in 0.11)

A browser on Windows, Linux, Android or a Mac can be a device of its own: the web client, which the home server serves at `<base>/web/`. It pairs like the phone and approves with a passkey. WebAuthn does in a browser what the Secure Enclave keys do on the phone.

Passkeys only work on `https` with a certificate the browser trusts: Tailscale's `https` address, or a certificate the browser already trusts. Not on plain `http`, and not with a pinned certificate. The server's own listener on home Wi-Fi doesn't serve the web client at all (see Home Wi-Fi, new in the next contract version).

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code", "device_name", "client": "web", "scope": "app|read"? }` | As for a phone, without `token`; sets the session cookie |
| POST | `/web/passkey/options` | `{}` | `PublicKeyCredentialCreationOptionsJSON` |
| POST | `/web/passkey` | `{ "credential": RegistrationResponseJSON }` | `Device` |
| POST | `/web/session/options` | `{}` (no auth) | `PublicKeyCredentialRequestOptionsJSON` |
| POST | `/web/session` | `{ "assertion": Assertion }` (no auth) | `Device`; sets the session cookie |
| DELETE | `/web/session` | | `204`; clears the cookie |

```jsonc
Assertion { "credential_id", "authenticator_data", "client_data_json", "signature" }   (all base64url)
```

The `…JSON` types are WebAuthn Level 3's JSON forms (what `PublicKeyCredential.parseCreationOptionsFromJSON` and `toJSON()` use), with binary values in base64url.

**Pairing.**

1. During a pairing window, the browser sends `POST /pair` with `client: web`. The answer has no `token`: it sets the session cookie. `can_approve` is `false` until the device has a passkey. A web device never approves unsigned, even while signed only is off, and never counts in the gate's `unsigned_approvers`.
2. `POST /web/passkey/options` returns options for `navigator.credentials.create()`: `rp.id` is the host of the base address and `rp.name` is `June`; `user.id` is 16 random bytes this server keeps for you; `challenge` is 32 random bytes, good once and for 5 minutes; `pubKeyCredParams` are ES256 (-7), Ed25519 (-8) and RS256 (-257); `authenticatorSelection` is `{ "residentKey": "required", "userVerification": "required" }`; `attestation` is `none`; and `excludeCredentials` lists the passkeys already registered.
3. `POST /web/passkey` sends the result. The server checks `type` `webauthn.create`, the challenge, the origin, the rp id hash, and that user present and user verified are set, and keeps the public key, the credential id, the sign count and the authenticator's AAGUID. One passkey per web device: a second is `409 conflict`. The passkey is the device's keys: `PUT /devices/keys` is `409 conflict` for a web device, and on a new server whose first `app` device is a web one, signed only turns on when it registers its passkey (as 0.10 does for a phone that pairs with keys).
4. While a phone that signs is paired, the browser waits (see Waiting for approval): its session is switched on by your approval, and until then it may call only `GET /pair` and the two passkey routes (steps 2 and 3). A `device.add` proposal (tier `auth`) goes to the devices that sign when it has made its passkey, and its check code is made from that passkey. Its content names the browser, its scope, the passkey's fingerprint (SHA-256 of its public key in COSE form) and, when the AAGUID says, the passkey's provider ("iCloud Keychain", "Windows Hello").

**The session.**

- The cookie is `__Host-june`, with `Secure`, `HttpOnly`, `SameSite=Strict` and `Path=/`. It lasts 30 days from sign-in and ends after 7 days unused, or at once when the device is unpaired. A web device has no bearer token.
- To sign in again: `POST /web/session/options` (a fresh challenge, `userVerification` `required`), `navigator.credentials.get()`, then `POST /web/session` with the assertion. It's checked as an approval is (below), against that challenge.
- Every request with the cookie that isn't a `GET` must carry `X-June: 1` and an `Origin` that is the web client's own (the base address's scheme, host and port), else `403 forbidden`. The server sends no CORS headers, so no other site can read its answers. `/browser/live` checks `Origin` too.
- `DELETE /web/session` signs this browser out. The device stays paired; `DELETE /pair` unpairs it.
- **A copied cookie can't approve.** It can read and chat as that device, but every approval needs a passkey assertion over the intent, which only the authenticator makes. Unpairing ends the cookie and the passkey at once.

**Approving.**

The web client signs the same bytes the phone does (see Signed approvals). The WebAuthn challenge is the SHA-256 of those bytes: 32 bytes, which the client works out from the intent, the decision and the grant fields, as the phone does. It calls `navigator.credentials.get()` with that challenge, `rpId`, its own credential in `allowCredentials`, and `userVerification` `required` for an `auth` proposal and `preferred` for a `tap` one. Then:

```jsonc
{ "decision": "approve", "revision": 2, "grant": "once", "signed_with": "auth",
  "assertion": { "credential_id": "…", "authenticator_data": "…", "client_data_json": "…", "signature": "…" } }
```

`signature` is sent as the authenticator returns it. In place of 0.10's check 4, the server checks, in order (anything wrong is `403 bad_signature`):

1. `credential_id` is this device's passkey.
2. `client_data_json` has `type` `webauthn.get`; its `challenge` is the base64url of SHA-256 of the bytes the server rebuilt from its own intent and the body's decision and grant fields; its `origin` is exactly the web client's origin; and `crossOrigin` is absent or `false`.
3. In `authenticator_data`, the rp id hash is SHA-256 of the rp id, user present is set, and for `auth` (`signed_with: auth`, which an `auth` proposal needs) user verified is set too.
4. The signature verifies with the stored public key over `authenticator_data ‖ SHA-256(client_data_json)`.
5. The sign count: if the stored count or the new one isn't 0, the new one must be higher. If it isn't, the passkey may have been copied: the server refuses, stops this device approving, and puts a card on Today. Synced passkeys always send 0, and that's allowed.

0.10's other checks stand, and the intent's nonce is kept as for a phone. **Test vector:** for the intent in Signed approvals, the challenge is `WBOPCuITbMYFakHhcCz73POpsbl5ihithGFOlOH33mM`.

**What else.**

- A web device is `app` (it approves once let in) or `read` (it only looks, like a screen on the wall). A `read` web device makes a passkey too, only to sign in again, and may use the `/web/…` routes for that; it never approves, but while a phone that signs is paired it waits for your approval like any other device (new in the next contract version). `mcp` doesn't pair from a browser.
- Where this document asks for Face ID, a web device's `auth` assertion (user verified set) counts the same. So an `app` web device can let in a new device or an outside app's sign-in (see Outside apps).
- It gets no pushes and no phone tasks in this version, and calls stay on the phone.
- A passkey saved in a password manager that syncs (iCloud Keychain, Google Password Manager, 1Password) can approve from any device that opens that manager. `passkey.provider` says which, so you can tell.
- The web client is static files from the server, with a strict content policy: no inline scripts, nothing from other sites.

## The gate (new in 0.10)

The one door every action of June's goes through, whatever started it: chat, a Desk task, a schedule, a check-in, Claude over MCP, a button in one of her apps. It checks your autonomy settings and grants, whether the task has read outside text, and the limits. It asks you when it must, and writes each decision in a log.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/gate` | | `Gate` |
| POST | `/gate/pause` | `{ "why": "…"? }` | `Gate` |
| POST | `/gate/resume` | `{}` | `{ "gate": Gate, "proposal": Proposal? }` |
| GET | `/gate/audit` | `?before=<seq>&limit=50` | `{ "items": [AuditEntry], "more": true? }`, newest first |

```jsonc
Gate       { "paused": false, "since": "…"?, "why": "…"?, "by": "iPhone"?,
             "spent_today": Money, "caps": { "per_day": Money?, "per_purchase": Money?, "just_do_it": Money? },
             "signed_only": false, "unsigned_approvers": 1?, "log": { "entries": 1042, "head": "<hash>" }, "problem": "…"? }
AuditEntry { "seq": 1042, "at", "event": "check|approval|result|admin", "kind": "mail.send", "target": "…"?,
             "verdict": "allow|ask|deny"?, "rule": "default|setting|floor|grant|taint|paused|limit|spending|link|switch"?,
             "result": "…"?, "proposal_id"?, "grant_id"?, "device_id"?, "signed_with": "tap|auth|none"?,
             "amount": Money?, "trigger": "you|schedule|app"?, "source": "job_…|app_…"?, "note_id": "nte_…"?, "by": "…"?, "hash" }
```

Since 0.11 `source` may be an app's id, with `note_id` the note that led to the action (see Notes from apps), and `rule` has two more values: `link` (an app's note led to a tool it has no link to) and `switch` (a switch you control is off, such as `send_mail`). The log page shows the trigger and the grant used on each line.

- **Pause** stops June acting at once: a running task stops before its next step. Reading, chat answers and the app keep working. Waiting proposals stay, but approving one is `409 paused`, except a `policy.change` or `device.add`. Pausing needs only an `app` token, since it only takes power away. The server's command line can pause too, and the gate pauses itself if it can't read its rules or write its log. Then `by` is `June`, `why` says what's wrong, and `problem` stays until it's fixed.
- **Resume** lets June act again, so it waits for your OK. The answer is the gate, still paused, and a `policy.change` proposal (tier `auth`, target `gate`) that the app signs right away. Once it's approved, a `gate` event arrives on `/today/stream`. While `problem` is set, resuming is `409 conflict`.
- `since` and `why` are there while paused. `by` is a device's name, `server` (the command line) or `June`.
- `spent_today` is what was spent, or approved to spend, since local midnight. The caps and `signed_only` are set in Autonomy.
- `unsigned_approvers` is how many `app` devices can approve without a signature (no keys, and signed only off), left out when none can. The app shows it on the gate screen and in Autonomy, and says to update June on those devices.
- **The log.** Each decision about something that changes or sends is a line. `check`: the gate decided, with its `verdict` and the `rule` that decided it. `approval`: you approved or denied, on which device, with which key. `result`: what happened when it ran. `admin`: a pause, a resume, a setting, a device or a grant. Reads aren't logged. Targets are shortened; secrets and message bodies never go in.
- Each line is chained to the one before by its `hash`, so a line can't be removed or changed without it showing. `log.head` is the newest line's hash. The app keeps the newest `seq` and `hash` it has seen. If a later page has another hash at that `seq`, or `log.entries` went down, it warns that the log was changed.
- **Beside What June Did.** What June Did is your view of what changed: plain words, Undo, the card privacy rules, 90 days. The log is every decision the gate made, including what it refused and what you denied, and which device and key approved each thing. It is kept until you clear it on the server. Something June did shows in both. Something she was stopped from doing shows only in the log.

## Autonomy (new in 0.10)

How much June does on her own, per group of actions: Ask me, Just do it, or Never. Letting her do more needs Face ID. Making her ask more doesn't.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/autonomy` | | `Autonomy` |
| PATCH | `/settings/autonomy` | `{ "groups": [ { "id", "choice" } ]?, "money": { "per_day"?, "per_purchase"?, "just_do_it"?, "saved_card"? }?, "signed_only"?, "send_mail"? }` | `{ "autonomy": Autonomy, "proposal": Proposal? }` |

```jsonc
Autonomy      { "groups": [AutonomyGroup], "money": { "per_day": Money?, "per_purchase": Money?, "just_do_it": Money?,
                                                     "saved_card": false, "issuer": "…"? },
                "signed_only": false, "send_mail": false }
AutonomyGroup { "id": "reminders", "label": "Reminders", "detail": "Add and complete reminders"?,
                "choice": "allow|ask|deny", "floor": "ask"?, "kinds": ["reminder.write"], "stays_home": true? }
```

- The app shows `allow` as Just do it, `ask` as Ask me and `deny` as Never. `floor` is the loosest choice allowed: with `ask`, Just do it isn't offered. A choice past the floor is `422`.
- **Changing.** What makes June do less (a stricter choice, a lower cap, signed only on) applies at once. What makes her do more comes back as `proposal`, a `policy.change` (tier `auth`) whose content is the new settings, and applies once you approve it. `autonomy` is the settings as they are now. A change that mixes both applies the stricter part and waits on the rest. A cap sent as `null` is cleared.
- **Whatever started it.** The choices apply the same way to what you started and to what June starts on her own, from a schedule or (in a later version) an app's background note. A run nobody is watching does what Just do it and its grants allow. Anything else becomes a proposal and a `needs_you` notification, and the run waits for it or moves on.
- **Just do it** still asks when the task has read outside text (a web page, a mail, a connector's answer) and the action could carry something out or leave something behind: typing, sending, a command, a connector call, an address June put together herself, or a write to her memory, skills or files. Everything June does on her own is in What June Did, with Undo where it can be undone.
- **Money.** `per_day` and `per_purchase` cap all spending, approved or not. Past them is `403 over_limit`. Spending is never Just do it as a group: each purchase asks, or runs under a grant with a cap. This is looked at again once one-time cards exist, since each card is capped and locked to one shop. `just_do_it` is the most grants may spend in a day without asking you. Without it, a grant for money is refused (`422`). Amounts are in the server's one currency.
- **Signed only.** When on, every approval must be signed, including from devices without keys. On a new server it turns on when the first `app` device pairs, if that device sends keys. If it sends none, or the server was set up before 0.10, signed only starts off and the gate's `unsigned_approvers` says so. Turning it on needs an `app` device that signs (`409 conflict` otherwise), so you can't lock yourself out. Turning it off is a `policy.change`.
- June can never change these settings herself, and there is no group for that.
- **Stays home (new in 0.11).** `stays_home` marks a group whose actions stay on your own devices and accounts and can be undone: reminders, filing mail and drafts. Only these can run under Just do it from an app's note, and only through a link you made (see Notes from apps).
- **Sending mail (new in 0.11)** has its own switch, `send_mail`, off by default. While it's off June sends no mail at all (`409 switched_off`); while it's on, each mail still asks (see Drafts). Turning it on is a `policy.change`; off applies at once.
- **The saved card (new in 0.11).** `money.saved_card` lets June pay with your real saved card (see Buying). It's off by default, turning it on is a `policy.change`, and it needs both `per_day` and `per_purchase` set (`422` otherwise). Clearing either cap turns it off. `issuer` is the one-time card service the server is set up with, read only.
- **Not in any group (new in 0.11).** App tools (`app.read`, `app.change`, `app.spend`) follow each app's mode and grants, never Just do it (see App packages). `app.run` runs while the app and its job aren't paused. `pinned.write` always asks.
- The server lists the groups and may add more later, so draw any group from its `label` and `detail`. The groups in this version, with how they start (the same as what June does in 0.9; the 0.11 additions start as the table says):

| `id` | Label | `kinds` | Starts at | Floor | Stays home |
|---|---|---|---|---|---|
| `memory` | Remember things | `memory.write`, `skill.write` | Just do it | | |
| `files` | Change her own files | `file.write` | Just do it | | |
| `browsing` | Browse and click | `net.fetch`, `browser.navigate`, `browser.click`, `research.run` (0.11) | Just do it | | |
| `reminders` | Reminders | `reminder.write` | Just do it | | Yes |
| `mail_filing` | File and label mail | `mail.file` | Ask me | | Yes |
| `drafts` (0.11) | Save drafts to your mail | `mail.draft` | Just do it | | Yes |
| `calendar` | Calendar | `calendar.write` | Ask me | | |
| `apps` | Make and change her apps | `app.write`, `app.remove` (0.11) | Ask me | | |
| `jobs` | Plan work for later | `job.create`, `job.change` (0.11) | Ask me | | |
| `connectors` | Use connected services | `mcp.call` | Ask me | | |
| `forms` | Type and submit on sites | `browser.type`, `browser.submit`, `browser.download` | Ask me | | |
| `commands` | Run commands | `command.run` | Ask me | Ask me | |
| `sending` | Send as you | `mail.send`, `message.send` | Ask me | Ask me | |
| `money` | Spend money | `purchase`, `payment`, `browser.checkout` | Ask me | Ask me | |
| `signins` | Sign in to sites | `browser.signin`, `secret.read` | Ask me | Ask me | |
| `trust` | New connectors, skills and apps | `mcp.connect`, `skill.install`, `app.install` (0.11), `app.link` (0.11) | Ask me | Ask me | |

A `job.change` on a job that acts always asks, whatever `jobs` says (see Jobs).

## Moving to 0.10

Nothing breaks the day a server moves to 0.10. Older apps keep working, and approvals get stricter when you say so.

- **An `app` device without keys** (today's app, whenever it paired) may approve without a signature, the 0.9 way, until signed only is on, once it was let in. One that pairs while a device that signs exists waits for a `device.add`, like any new `app` device. That covers Desk's old approval route too. It doesn't cover `device.add` or `policy.change` once any device signs, or an outside app's sign-in ever, so a token alone can't let a new device in or loosen the rules behind a phone that signs. Its `approved_by.signed_with` is `none`. Those approvals now need Tailscale, `https` or this machine as well: plain `http` on the home network stops working for them.
- **The 0.10 app on such a device** sends its keys once, with `PUT /devices/keys`. If no device signs yet, they're taken at once, and from then on that device must sign. (Until signed only is on, its token could approve anyway, so adding keys with it gives nothing away.) If a device that signs exists, the answer has `can_approve: false` and a `device.add` proposal for that device. If it was already waiting on one, that one expires, so you only let in keys you saw. Keys can't be replaced: a second `PUT` is `409 conflict`, and pairing again is the way. Once signed only is on, a device without keys can't approve until it sends them.
- **A device that pairs without keys** (today's app, on any server) is treated the same: it approves unsigned until signed only is on, and sends its keys with `PUT /devices/keys` once its app is updated.
- **The 0.10 app on an older server** sees no `contract` in `/status` and no `intent` on proposals. It approves the 0.9 way, with Face ID before any `cost`, and tells you that server can't check approvals.
- Once every `app` device signs, June shows a Today card suggesting signed only, with a `link` to `june://settings/autonomy`.
- A Claude Code token paired without `"scope": "mcp"` is an `app` token without keys. It keeps working on `/mcp` until signed only is on. Then Claude Code pairs again with `"scope": "mcp"`.

## Moving to 0.11

Nothing breaks the day a server moves to 0.11. Every new field is optional, every new route is new, and new values fall back to what older apps already draw.

**An older app on a 0.11 server.**

- Chat: it sends and reads without `thread`, so it sees main only. A message it sends while June works waits its turn: it skips the `queued` event and gets the reply. Steer notes in main show as your messages.
- Check-ins are now cards only, no longer messages in main. It still shows them on Today.
- Today: stream cards look like any card. Keep and Not now are `server` actions, so they work. A note's act (`act_note`) is a `server` action too; the card it returns has an `approve` action, which works the 0.10 way.
- Apps: new statuses come with `problem` and `summary`, so it says what's wrong. Install, accounts, links and the catalog aren't there for it: they're done from a newer app, the web client or the server's command line.
- Drafts: Send on an email is `409 switched_off` while `send_mail` is off (the default). It shows the error's `message`, and the draft can still be saved to your Drafts folder from a newer app, or by June.
- Phone tasks: it asks without `kinds`, so it gets reminder tasks only. Calendar writes wait for a phone with a newer app, and fail as Calendar on the phone says if none comes.
- Meetings: the one-request upload still works.
- Proposals: every intent is still `v` 1 with the same fields, so it can sign them, including the `app.*`, `calendar.write`, `mail.draft`, `pinned.write` and `job.change` kinds. It never sends the new grant fields. Without `grant_open` every argument is fixed, so its grants on app tools are narrow. A grant that needs a new field (money from a note needs `grant_cap_each`) is `422` from it, and Approve with `once` still works.
- New error code `switched_off`: apps that show `message` for unknown codes need no change.

**A 0.11 app on an older server** sees no `"contract": "0.11"` in `/status`. It hides threads, queue and steer (a message sent while June works goes as in 0.10), the profile and instructions, jobs, research, the stream's grounding note, app installs, the Drafts folder, calendar writes and the box's speed, and treats `404` on any new route as "not on this server". It shows Send on drafts, as before.

**On the server.**

- The sign-in a connector had before 0.11 becomes its account `main`. Grants on `<connector id>/<tool>` keep working, as grants on `<connector id>/<tool>@main`.
- A connector signed in before 0.11 keeps working as it did: its account `main` is `ask`. A new sign-in starts `read_only`, unless you allow changes.
- `send_mail` starts off, even on a server that sent mail before 0.11. A `mail.send` proposal approved while it's off ends `failed`, with a `result` that says sending is off, and a Today card links to `june://settings/autonomy`.
- `mail.send` grants made under 0.10 end, since each send now asks. The server puts a card on Today that says so.
- Old check-ins and suggestion cards still on Today get `stream` the next time they change.

## Call (phase 3, new in 0.4)

`GET /call` upgrades to a WebSocket. Send the same `Authorization` header with the handshake; without a known token the server refuses before the upgrade.

Speech stays on the phone: it turns what you say into text and speaks June's answers. Only text travels, as JSON text frames. There are no audio frames either way.

- Up:
  - `{"type":"say","id":"t1","text":"what's on today"}`: something you said, once the phone's speech recognition has finished it. `id` is the phone's, unique within the call. June answers it.
  - `{"type":"interrupt"}`: you started talking while June was answering. The server stops the answer it's writing.
  - `{"type":"image","id":"img_…"}`: after uploading a photo you take during the call. June answers about it, and may show it back in a `card`.
- Down:
  - `{"type":"state","state":"listening|thinking|speaking"}`: `thinking` when a `say` arrives, `speaking` with the first `words`, `listening` after `said`.
  - `{"type":"words","turn":"t1","text":"it's at "}`: June's answer in pieces, as the model writes it, so the phone can start speaking at the first sentence.
  - `{"type":"said","turn":"t1","text":"…","interrupted":false}`: the answer is complete, or stopped by an `interrupt` (`interrupted: true`). `text` is what June said; the phone shows it as the caption and stops speaking anything after it.
  - `{"type":"card","card":Card}` and `{"type":"error","code","message"}` (for example `unavailable` when there's no model).
- A new `say` while June is answering stops that answer first, as if `interrupt` had come.
- Calls use the fast local model. What's said in a call is kept in the chat history, your turns and June's, so June remembers it.

## Browser (new in 0.5)

June has its own web browser on the home server. You can watch it and take it over at any time.

| Method | Path | Returns |
|---|---|---|
| GET | `/browser` | `{ "state": "idle|working|needs_you|yours", "url"?, "title"?, "site"?, "host"?, "note"?, "help": BrowserHelp? }` |
| GET | `/browser/live` | WebSocket (below) |

- `working`: June is using it. `needs_you`: June stopped and needs you to do something (a captcha, a one-time code, a check it can't do); `note` says what, in a few words. `yours`: you have it, and June waits until you hand it back.
- `/browser/live` upgrades to a WebSocket. Send the same `Authorization` header with the handshake. If the device is forgotten while connected, the server closes the socket with code 1008.
  - Down: `{"type":"frame","image":"<base64 JPEG>","width":1280,"height":800}` whenever the page changes, at most about ten a second, and about twenty while your finger is down (`pointer`); `{"type":"page","url","title","site"?,"host"?}`; `{"type":"state","state","note"?,"help"?}` (`site`, `host` and `help` new in the next contract version).
  - Up: `{"type":"tap","x","y"}` and `{"type":"scroll","x","y","dx","dy"}` in frame pixels; `{"type":"text","text"}` types at the focus (while `help` is `person_check`, never into a password or card field: see `warning`); `{"type":"key","key":"Enter|Tab|Backspace|Escape|ArrowUp|ArrowDown|ArrowLeft|ArrowRight"}`; `{"type":"pointer","phase":"down|move|up","x","y"}` in frame pixels (new in the next contract version, below); `{"type":"go","url"}`; `{"type":"back"}`; `{"type":"hand_back"}`.
  - Any input from you makes the state `yours`: June stops using the browser until `hand_back`, or until two minutes pass with no input from you.
- When June needs you, the browser's state is `needs_you`, and a Today card (with a `link` action to `june://browser`) and a chat message say so.
- Sign-ins use your password manager. Each one is a proposal (`kind: other`, "Sign in to example.com", with the account name, never the password) and happens only when you approve it. The password goes from the password manager into the page; June's model never sees it.
- `site` and `host` (new in the next contract version) say where the page is: `host` is its full host, and `site` its registered domain (`shop.example` for `pay.shop.example`), from the server's own list of public suffixes. Both are there whenever `url` is. Show both, all the time you have the browser: a page that pretends to be a check must not hide where it is. Both are plain ASCII: a name in another script comes as punycode (`xn--…`), as the browser's address has it. Show it as it is, never turned back into letters, and inside fixed words, never as a title on its own: a registered name is the site owner's choice, and a sentence fits in one.

### What June asks you for (new in the next contract version)

```jsonc
BrowserHelp { "reason": "person_check|one_time_code|sign_in|payment|other", "site"?: "shop.example", "host"?: "pay.shop.example",
               "done"?: true, "warning"?: "password_field|card_field" }
```

```json
{"state": "needs_you", "url": "https://pay.shop.example/cart", "title": "Just a moment...", "site": "shop.example", "host": "pay.shop.example", "note": "shop.example is checking for a person", "help": {"reason": "person_check", "site": "shop.example", "host": "pay.shop.example"}}
{"state": "yours", "url": "https://pay.shop.example/cart", "title": "Your cart", "site": "shop.example", "host": "pay.shop.example", "help": {"reason": "person_check", "site": "shop.example", "host": "pay.shop.example", "done": true}}
{"state": "yours", "url": "https://login.shop.example/", "title": "Sign in", "site": "shop.example", "host": "login.shop.example", "help": {"reason": "person_check", "site": "shop.example", "host": "pay.shop.example", "warning": "password_field"}}
```

- `help` is on `GET /browser` and on the `state` message from the moment June asks until you hand the browser back: while `needs_you`, and while `yours`. It goes when you hand back, after two minutes without input, or when June stops waiting. `note` stays as it is.
- `reason` is what June needs: `person_check` (a captcha, a "verify you are human" page), `one_time_code`, `sign_in` (the end of a sign-in), `payment` (checking out by hand, see Buying) or `other`. Read an unknown value as `other`. `site` and `host` say where June asked (the top-level `site` and `host` say where the page is now), and are left out on a blank page. The Today card and the push name the `site` only, in words such as "shop.example is checking for a person", so a long made-up host can't carry a message into a notification.
- `done`, only with `person_check` so far: the check is gone from the page, so the app may offer to give the browser back at once. It can go away again if the check comes back. It never changes who has the browser: June doesn't take it back before two minutes without input.
- `warning`, only with `person_check`: a password field (`password_field`) or a card field (`card_field`) is on the page now, or has the focus (the one with the focus comes first). Show it plainly, for example "A person check never needs your password." It goes when the field does. Read an unknown value as a warning all the same. While `help` is `person_check`, nothing fills a password or a card into the page, from June or from your password manager. While `help` is `person_check`, the server drops `text` sent while a password or card field has the focus, and says so in `warning`. To sign in, hand back: June asks again with `sign_in`.
- **Person checks.** June never solves a person check and never tries to get past one. When her browser meets one, she stops and asks you, with `reason` `person_check`: once per registered domain in 30 minutes, and a site you handed back unsolved isn't opened again for 30 minutes. A site that turns automated browsers away she reports and leaves: her words say the site doesn't let her browser in and that taking over wouldn't help, so you can open it in your own browser.
- **Your finger.** `pointer` is for sliders, drag puzzles and press-and-hold; keep `tap` for taps. `down` makes the browser `yours`, like any input. Send moves at most about 30 a second (the server drops faster ones, never a `down` or an `up`), and always end with `up`, also when the gesture is cancelled. The server lets go by itself after 10 seconds without a `pointer` message, on `hand_back`, and when the socket closes.

```json
{"type": "pointer", "phase": "down", "x": 640, "y": 412}
{"type": "pointer", "phase": "move", "x": 702, "y": 414}
{"type": "pointer", "phase": "up", "x": 905, "y": 415}
```

## Research (new in 0.11)

Research is June looking something up on the open web, apart from everything else she knows about you. It runs as a Desk task with the agent `research`, so it uses Desk's routes and stream.

- **Start.** `POST /tasks` with `"agent_id": "research"` and the question as `prompt`. June may also start one from chat ("I'll look into it"), and her reply has a `run` action to it. `GET /agents` lists `research` with the model it uses.
- **Progress.** The task's events: a `step {"summary"}` for each search and each page it reads ("Read 'Heat pumps in cold climates', example.org"). A research task has no `approval` events, since it never acts. `POST /tasks/{id}/steer` and `POST /tasks/{id}/stop` work on it.
- **The report.** The task ends `done` with one `message {Message}`, with `report: true`: the report's text, and `sources` (`kind` `web`, each with its `url`) in the order the text cites them as [1], [2] and so on. It ends `failed` if it found nothing it could stand behind, with a `step` that says so.
- **No memory, no accounts.** A research task starts from the question alone. It has no wiki, no profile or instructions, no chat, no Learned, no files. It browses in a browser of its own with no cookies, signed in nowhere, which is thrown away when it ends. It can't reach the home network.
- **What it may do, in the gate's words.** `net.fetch`, `browser.navigate` and `browser.click`; `browser.type` and `browser.submit` only into search forms, with words from the question or from pages it read; and `browser.download` only into its own space, deleted with it. Nothing else: no `browser.signin`, `secret.read`, `browser.checkout`, `purchase` or `payment`; no `mail.send`, `mail.draft`, `mail.file` or `message.send`; no `mcp.call` and no `app.*`; no `memory.write`, `skill.write`, `file.write` or `pinned.write`; no `command.run`, `reminder.write`, `calendar.write`, `job.create` or `research.run`. The gate refuses those for a research task, whatever the autonomy settings say.
- **What leaves home.** Only the question, as search words and what it types into search forms. A question you wrote runs. One June wrote in chat is a `research.run` check: it runs when its words come from you; otherwise it asks, showing the question. Anything that looks like a secret is refused. The question follows `cloud` like a chat message: a research task uses a cloud model only when the question may go there.
- **The report is outside text.** June reads it fenced, and a chat turn that uses it is marked as having read outside text. Facts from it go to the wiki with `origin` `outside`.
- It stops after 30 minutes or 100 pages, unless the server's config says less, and when June is paused.

## Changes

### Next version (the number is set when this merges)

A "don't ask again" waits for your OK.

- **Changed: `remember: true` on `POST /consents/{id}`.** The answer is still `204` and holds for this once. The standing yes is a loosening (see Loosening needs your OK, 0.10), so it waits as a `policy.change` proposal (tier `auth`) on Today and is remembered only when you approve it.
- **For the app:** nothing to change. It already shows `policy.change` proposals on Today.

A new device waits for you.

- **Changed: a new device opens nothing until you approve it.** While a phone that signs is paired, every new device, of any kind, is *waiting*: its token answers `403 not_approved` on every route, stream and socket except `GET /pair` (and, for a browser, its two passkey routes). Approval switches the same token on. One hour with no answer, a denial or a restart of June removes it. The first device on a server where no phone signs pairs with the code alone, as before. See Waiting for approval.
- **New: `GET /pair`**, a device's own status (`PairStatus`: `state`, `ends_at`, `name`, `check_code?`), and nothing else; `waiting` on `POST /pair` and on `Device`; the error code `not_approved` (403); a check code, made from the device's key, on the waiting device and on the request.
- **Changed: the request** is made for every kind of device, says the name only inside fixed words, and says when the device paired, how it reached June, what kind it is and what it may do. `POST /pair` gives a waiting device no `proposal_id`.
- **Changed: at most three devices wait at once** (a fourth pairing is `409 conflict`), and the wait is one hour.
- **New: the terminal** lists waiting devices (`june devices`) and approves one (`june devices approve <id>`).
- **Nothing else changes** on a server with no phone that signs, or for a device that was already let in.

Meetings stay home.

- **New: `meetings` in `never_send`,** on by default. While it is there, nothing of a meeting goes to a cloud agent. Taking it out is a `policy.change` proposal that names notes and transcripts, and a model at home still writes the notes wherever there is one. A push about a meeting never carries its words, in the list or out of it.
- **New: a card on a server set up before,** once: meetings now stay home, Keep at home or Let Claude read meeting notes and transcripts.
- **Changed: no model at home.** With `meetings` in the list, a meeting's notes wait, and `progress.detail` says so.
- **For the app:** a row for `meetings` in the never-send settings. The card uses the card and `server` action shapes there are.

Person checks.

- **New: `site` and `host` on the browser and its `page` message.** The registered domain and the full host of the page, to show all the time you have it. See Browser.
- **New: `help` on the browser's state.** `BrowserHelp`, with `reason`, `site`, `host`, `done` and `warning`, on `GET /browser` and the live `state` message from June's ask until you hand back. See Browser.
- **New: no typing into a password or card field during a person check.** While `help` is `person_check`, the server drops `text` sent while a password or card field has the focus, and says so in `warning`. See Browser.
- **New: `pointer` up the live socket.** Press, move and let go, for sliders and drag puzzles. Frames are paced: about ten a second, about twenty while your finger is down.
- **New: `waiting_for` and `until` on `Task` and its `status` event**, while a Desk task waits for you in the browser, and one reminder push before it stops waiting.
- **Changed:** at most three pushes an hour for person checks; more wait on the Today card. See Notifications.
- **Nothing else changes.** An older app shows `note` as before and never sends `pointer`; an app on an older server sees no `help`, `site`, `host` or `waiting_for`.

App and nightly jobs are listed, for reading.

- **Changed: `GET /jobs`.** Each installed app with a background part has an `app` row (with `app_id`), and the nightly work has a `nightly` row once a night has run. Both have `can_change: false` and `can_delete: false`. They have no `next_at` and no `last`.
- **Changed: `PATCH /jobs/{id}`, `POST /jobs/{id}/run` and `DELETE /jobs/{id}`** on those rows answer `409 conflict` with words that say where to do it. An app's background part is paused with `PATCH /apps/{app_id}`.
- **For the app, in Jobs:** for a row of kind `app` or `nightly`, don't offer Pause, Resume, Run now or Delete on the Jobs screen. Point an `app` row to the app's own page. Pausing and running them here is not built; it may come in a later version.

Notes from outside that come up by themselves.

- **New: `outside_note` on proposals and in the push payload.** A card raised only because a note from outside came up says where it came from, and is approved in the app, never from a notification. A card for one of a closed list of kinds that stay at home and can be undone (keep a note, add or finish a reminder, file something, plan a job) keeps the tier it would have without the note; anything else is `auth`, and so is a reminder added to a list June names.
- **New: `from_note` on proposal details.** A value that came from such a note, and not from you, says so.
- **New: `data.shared` on reminder items.** Whether the reminder's list is yours alone.
- **Nothing else changes.** An older app shows such a card as before, and its notification only opens the app.

Home Wi-Fi without Tailscale: the server's own key, pinned at pairing.

- **New: Home Wi-Fi.** On a home network without Tailscale the server makes its own key and serves `https` only, under a neutral `.local` name. The app pins the key from the pairing link and checks it on every connection. See Home Wi-Fi.
- **Changed: `pin` is required** in a pairing link whose base is `https` on a `.local` name or a private address.
- **New: the string for a typed code.** The first 60 bits of `HMAC-SHA256(code, SubjectPublicKeyInfo)` in Crockford's base32, `XXXX-XXXX-XXXX`, compared before anything is sent.
- **Changed: that listener serves the app's API only.** No web pairing, no `/web/…` routes and no web client there.
- **Changed: a phone paired over plain `http` on the network pairs again.** The app refuses plain `http` to network addresses.
- **Nothing else in the API changes:** no new routes or fields. An older app keeps working over Tailscale or real `https`; on home Wi-Fi it pairs again with an app that pins.

### 0.12

Places on a map.

- **New: `GET /map/places`.** Places with `lat` and `lon` (rounded to three decimals), `count`, `last_seen` and the place's `page_id`. See Map.
- **New: `on_map` on board items.** `true` on an item whose page is also in `/map/places`, so an app that draws the map doesn't draw it twice. Left out otherwise.
- **Nothing else changes.** An older app on a 0.12 server shows the boards as it did. An app on an older server gets `404` for `/map/places` and shows the boards.

### 0.11

The version where June works alongside you and acts for you: side threads, apps as packages that can lead her to act, one grounded stream, jobs, and clients beyond the iPhone. Each feature has its own section, so it can be built from that section alone.

- **New: threads, queue and steer.** `thread` on messages, `/chat/threads`, `/chat/queue`, `/chat/steer`, `/tasks/{id}/steer` and `GET /chat/messages/{id}/reply`, with `queued` and `steer` stream events. Main stays the one conversation.
- **New: profile and instructions.** `GET` and `PATCH /settings/pinned`: two short texts of yours that June always has in view. Changes from anywhere but your own hand are `pinned.write` proposals.
- **New: app packages.** Apps with tools, a background part and a skill; the catalog (`GET /apps/catalog`), installs and updates as `app.install` proposals with their files (`/proposals/{id}/files`), `PATCH /apps/{id}`, app accounts (read only unless you turn on "Allow changes" at sign-in), modes, `AppView.about`, and four new app statuses.
- **New: notes from apps.** Notes in the stream, `GET /apps/{id}/notes`, links (`/apps/{id}/links`), acting on a note through the gate, and the `apps` notification kind. Intents, grants, the log and What June Did use `trigger` `app`.
- **New: narrower grants.** `grant_cap_each`, `grant_uses` and `grant_open` (and `grant_can_open` on proposals), signed with the rest.
- **New: the stream.** `Card.stream`, with Keep and Not now (`act_keep`, `act_not_now`) and `checked`. Check-ins, the recap, suggestions, notes and follow-ups are stream cards, each with the sources it rests on. Check-ins are no longer messages in main.
- **New: jobs.** `/jobs`: what June will do on her own and when, with pause, run now, delete, and `job.change` proposals for jobs that act.
- **New: calendar on the phone.** Phone tasks `event_add`, `event_change` and `event_remove`, for apps that ask with `?kinds=`.
- **New: buying.** `Proposal.payment`: a one-time card, checking out by hand, or the saved card (off unless you turn it on with both caps), with receipt matching and `Activity.purchase`.
- **New: research.** The Desk agent `research`: the open web with no memory and no accounts, ending in a report with sources. `POST /tasks/{id}/stop`.
- **New: Drafts folder and the send switch.** `POST /drafts/{id}/save`; `send_mail` in Autonomy, off by default; each mail send is `once` only.
- **New: web client.** A browser pairs as a `web` device, signs in with a passkey (`/web/…`), and approves with a passkey `assertion` over the same signed bytes.
- **New: meetings recorded in parts.** `POST /meetings`, resumable uploads, `progress`, `notes.items` that point to where each thing was said, and `GET /meetings/{id}/transcript`. The audio is always deleted once the notes are written.
- **New: connector depth.** Several accounts per connector, `read_only` mode (where a new account starts, unless you turn on "Allow changes" at sign-in), and sign-in with a client ID metadata document, with `POST /oauth/callback`.
- **New: the box.** `/status` says which machine is `asleep` and what to do, and each model's `role` and `speed`.
- **New: Siri, widgets and Live Activities.** `GET /glance`, `/live/{activity id}`, `live_start_token`, and `june://call`.
- **Changed:** pairing is closed unless you open a window, with per-address pauses and no new code shown (the text under Pairing and status was out of date). Gate kinds `app.*`, `calendar.write` content, `mail.draft`, `pinned.write`, `job.change` and `research.run`; `policy.change` targets an app or connector too. Autonomy groups `drafts`, `stays_home`, `send_mail` and `money.saved_card`. `never_send` takes app ids. `SourceRef` kinds `app` and `activity`. Activity kinds `installed`, `updated` and `paid`. New error code `switched_off`. More `june://` links.
- **Clarified:** `contract` in `/status` names the version a server follows, not a promise that every route in it is built. A route it doesn't serve yet answers `404`, and the app hides that feature.
- **Moving over:** see Moving to 0.11.

### 0.10

The security version. A token says which device is asking; approving now also takes a signature from the phone's own key.

- **New: device keys.** `POST /pair` takes `keys`, two P-256 public keys from the Secure Enclave (`tap` and `auth`), and `scope`. It returns `device_id`, `scope` and `can_approve`. A new device waits for one that already signs to let it approve.
- **New: signed approvals.** Proposals carry `intent` and `tier`. `POST /proposals/{id}` takes `signature`, `signed_with` and a grant, and `GET /proposals/{id}/content` returns what `intent.digest` covers. Signed approvals gives the exact bytes, the encodings and a test vector. Every proposal has `expires_at`. Desk approvals are proposals too (`proposal_id` on the `approval` event), and a new connector needs an `mcp.connect` approval.
- **New: grants.** An approval can cover this task or last until a time, on one kind and target, with a cap for money: `GET /grants`, `DELETE /grants/{id}`. Intents and grants say what started the action (`trigger`: you, a schedule, or later an app's background note, with its `source`), so a grant can cover what June starts on her own, and Just do it applies there too.
- **New: devices.** `GET /devices`, `DELETE /devices/{id}`, `PATCH /devices/{id}` and `PUT /devices/keys`, and token scopes `app`, `mcp` and `read`.
- **New: outside apps.** An app that signs in over MCP (the Claude app) is an `mcp` device with `via`, `returns_to` and `access`: what it may read and whether it may write. Letting one in is a `device.add` that always needs a Face ID signature, and its card sets `access`. What it reads follows `never_send` and spaces.
- **New: the gate.** `GET /gate`, `POST /gate/pause`, `POST /gate/resume`, `GET /gate/audit`, and a `gate` event on `/today/stream`.
- **New: autonomy.** `GET` and `PATCH /settings/autonomy`: Ask me, Just do it or Never per group, with floors, money caps and signed only. Settings that let June do more, privacy ones included, come back as a proposal to sign.
- **Changed:** approving and pairing need Tailscale, `https` or this machine (before, only approving a `cost` did). `mail` joins the default `never_send`. From a notification, only `tap` proposals can be approved. `/mcp` takes only `mcp` tokens, and signed only turns on when a new server's first `app` device pairs with keys. New error codes `wrong_scope`, `signature_required`, `bad_signature`, `over_limit` (caps were `forbidden`), `expired` (was `conflict`) and `paused`, with the same statuses as before where one existed. Apps that show `message` for unknown codes need no change.
- **New, optional:** `NotificationSettings.private` (on for a new setup), `fetches` on `PUT /devices/push` and `GET /notifications/{id}`, for pushes with no words; `read_outside` on proposals and pushes, which can't be approved from a notification; `pin` in the pairing link; `origin` on wiki facts; `grant_id` on activity; `approved_by` and `grant_options` on proposals; `contract` in `/status`; `june://devices`, `june://gate` and `june://settings/autonomy`.
- **Moving over:** `app` devices without keys approve unsigned, and their tokens work on `/mcp`, until signed only is on, whenever they paired. See Moving to 0.10.

### 0.9

- **New: Apps.** Small apps June makes in chat, or on her own and offers to you (`status` `suggested`, kept by approving its proposal), like a budget: `GET /apps`, `GET /apps/{id}`, `POST /apps/{id}/refresh`, `POST /apps/{id}/actions/{action_id}` and `DELETE /apps/{id}`. The phone draws each app from a fixed set of blocks. `june://apps` and `june://apps/<app id>` open them.
- **New: connectors and suggestions.** Apps and services June uses as you through their own MCP server and sign-in (`Source.kind` `connector`, ids `con_…`, `GET /setup/connectors`). June suggests the ones she sees a use for (`suggested`, `why`), in Setup and on Today, and `june://connect/<source id>` opens the sign-in.
- **New: notifications.** `PUT /devices/push` registers the phone for push, and `GET`/`PATCH /notifications` holds what June may notify about and quiet hours. Nothing that must stay home goes in a push.
- **New: What June Did.** `GET /activity` lists every change June made, on her own or after you approved, with `POST /activity/{id}/undo` where it can be undone, and an evening recap card. `june://activity` opens it.
- **New: on the phone.** `GET /phone/tasks` and `POST /phone/tasks/{id}`: the server asks the phone to add to your Reminders app (and to complete reminders, or remove what June added), and the app reports back. Due reminders show on Today with Done, and the app's Reminders list ticks them off.

### 0.8

- **New:** the writing style profile in Learned and the two-way style check in Setup; optional draft style notes and nightly draft-edit scores. Draft sending still requires approval.

### 0.7

- **New: June on Claude.** A server can run on Claude through the API instead of a model at home. `GET /status` says which with `brain` (`where`, `model`).
- **Changed:** chat without an `agent` uses the server's brain. On a server with a model at home nothing changes. On a Claude server, `cloud` is always `allowed` (`PATCH /privacy` to `never` is `409`), and `never_send` and spaces still apply.
- Apps that ignore `brain` keep working. They should show that a Claude server's messages run in the cloud: `where` already says so.

### 0.6

- **New: meetings from a notes service.** A notes service you already use is a source (`Source.kind` `meetings`, ids `svc_…`), connected by its own sign-in. Its meetings come in with `Meeting.service`, prep, and your own action items in `notes.owed`, shown on Today as `promise` cards that link to `june://meetings/<id>`. June's recorder stays off for them.
- **New: spaces.** `Privacy.spaces` with a `work` space (`Source.space`, `Meeting.space`): its own `cloud` (default `never`) and `keep_action_items` (default `false`), set with `PATCH /settings/privacy`. No new endpoints; every new field is optional, so apps that ignore them keep working.

### 0.5

- **New: Browser.** `GET /browser` and the `/browser/live` WebSocket: watch June's browser, and take it over with taps, scrolls, typing and keys, then hand it back. `june://browser` opens it in the app. Nothing else changes.

### 0.4

- **Changed: Call.** Speech moved to the phone. The call WebSocket carries text only: up `say`, `interrupt` and `image`; down `state`, `words`, `said`, `card` and `error`. The audio frames, `mute` and `caption` are gone. Call was marked "shape may change" and no server had built it, so no shipped app breaks.

### 0.3.3

- **New error code:** `unavailable` (503): a machine June needs doesn't answer. The chat stream sends it as `error {"code": "unavailable", "message"}` when the local model can't be reached, and the message isn't answered. Apps that show `message` for unknown codes need no change.

### 0.3.2

- **New:** the pairing link, a `june://pair` app link and a `<base>/pair` web page that hand the phone the server's address and the pairing code in one step. The API itself doesn't change.

### 0.3.1

- **New, optional:** `Night.voice`, how often June sounded like a bot that day and on the test set. Nothing changes for apps that ignore it.

### 0.3

- **New:** Setup (sources, phone ingest, questions, profile review), Actions (proposals you approve), Live cards (`view`, `/today/stream`, card actions), Drafts, Privacy and automatic model choice (`agent: auto`, consent), Meetings, and a read-only Money view.
- **Changed, compatible:** new action kinds `approve` and `server`; `Card.view` and `proposal_id`; `Message.where`, `sources`, `proposals`; `SourceRef` kinds `web` and `meeting` with `url`; `Night.signals`; chat `agent` takes `auto`. Leaving `agent` out still means `local`, so 0.2 apps keep working. Every new field is optional, and apps ignore unknown kinds.
- **Safety:** proposals are decided once, edits go through `PATCH /proposals/{id}` and the decision names the `revision` it saw, so the cost you confirmed is the cost charged. The server refuses to approve a `cost` unless the request came over Tailscale or `https` (`403 forbidden`), and a spending cap can be set in its config. `cloud` defaults to `ask`; `never_send` has fixed categories (the source ids and `money`).
- **Defined:** how the app learns an outcome (`proposal` event on `/today/stream`), what a consent "no" and `remember` do, remembered consents (`Privacy.remembered`, `DELETE /consents/{id}`), the `/today/stream` first state, the source ids and where each lives, `409` on connecting a source the config turned off, ingest `refused`, `deleted` and optional `at`, forgetting as a `phase`, draft edits expiring a pending send, recording upload limits and audio deletion, `ProfileItem.page_id`, id prefixes, time and date formats, and `Transaction.amount` sign.
- **Renamed (not yet shipped):** `where` for a place is now `location` (`Meeting`, `ticket` view). `where` stays for local or cloud and for where a source lives.
- **Shape may change:** Actions, Meetings and Money, like Call, until the server has built them.


### 0.2

- **New:** `DELETE /pair` revokes the calling device's token. "Forget this phone" uses it.
- **New: images throughout.** `POST /uploads` and `GET /uploads/{id}`, an `ImageRef` type, and image fields on cards, chat messages (sent and received), day pages, wiki pages and facts, map items, Desk tasks, and an `image` message during calls. Every new field is optional, so 0.1 responses stay valid.
- **Defined:** what an action's `target` means for each `kind`. `open` is a wiki page id; screens in the app are `link` actions with `june://` URLs.
- **Written down (no behavior change):** the conventions both sides already follow: optional fields left out, time format, status and error codes, keep-alive comments, `weekday`, `replaced_by`, `model` on your own messages, the chat `done` event, agent ids, `/map` items, task event replay, WebSocket auth, `status.version`, and the wrong-code limit for pairing.

### 0.1

- First version.
