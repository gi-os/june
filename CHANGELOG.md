# Changelog

What changed in June, newest first. A release is a signed tag `vX.Y.Z` (see [docs/releases.md](docs/releases.md)). The server version and the API contract version are listed for each release; the iPhone app has its own version.

## Unreleased

- **A new device that nobody lets in is removed after a day.** A device that waits for one of your phones to let it in is removed when its request runs out, as when you say no to it: it is told "This device wasn't approved. Pair again.", what it had open ends, and What June Did says "Removed <name>: it wasn't approved within a day". The card for the request says who was paired and when, and that Deny removes it.
- **Today, a day and the Map are lighter on the server when a lot is imported.** Each imported file is read once for all that a screen shows, the Map's places are worked out once until something changes, and Today's stream no longer holds up other requests while it works out its first batch.
- **A phone can't pair over plain http any more.** June takes a pairing only over https, over Tailscale or from this computer, as approving already did and as the API contract has said since 0.10. So the setup choice "Home network only" pairs no phone: `june setup`, `june pair` and `june doctor` say so, and the choice screen and the setup guide say that anyone on the same Wi-Fi can read what the phone and June send each other. A phone that paired before keeps working for reading. To use a phone, pick Tailscale or https.
- **Setup and doctor say what home Wi-Fi can't do.** The setup default no longer reads as if it just works, and `june doctor` warns when your setup is plain http only.
- **SOUL.md comes from the release.** The installer copies it from the checkout it installed, and `june setup` downloads nothing.

### Added

- **Person checks.** When a page in June's browser checks for a person (a captcha, "verify you are human"), June stops and asks you, naming the site and the kind of help. You finish it on your phone, with press, move and let go for sliders. She never solves one or tries to get past one, and a site that turns automated browsers away gets a plain answer. A Desk task waits for you up to 12 hours (`[browser] wait_for_you_hours`) with one reminder. June remembers which sites usually ask (`june browser sites`, `forget` and `clear`).

### Security

- **A wrong value in the config stops the server instead of changing what it does.** Every on/off switch (`[privacy] mail`, `messages`, `work_accounts`, `[checkins] enabled`, `[worker] enabled`, `[server] docs` and the rest) takes only `true` or `false`, without quotes: a quoted `"false"` used to count as on. Numbers must be whole numbers in range, text must be text. The server says which section and key and what it accepts, in one line and with no traceback; `june doctor` and `june-server check` say the same without starting it. A file with a byte-order mark is refused with a line that says so. A misspelled key or section, which was ignored in silence, now stops the server where a typo would leave something on (`[privacy]`, `[zones]`, `[actions]`, `[outlook]`, `[push]`, `[checkins]`, `[worker]`, `[server]`, and any section name that is nearly a real one), and is a warning that names it and the closest real name everywhere else.
- **Nothing secret goes into a page during a person check.** While June waits on you for a check, nothing fills a password or a card, and what you type into a password or card field doesn't go in. A page can't ring your phone with fake checks more than once per site in 30 minutes, or more than three times an hour. A Desk task that waited for you comes back with no grants.

### Changed

- **Going back to 0.6.0 after 0.7.0 has started.** The rollback steps are written down (`server/docs/deploy.md`, `docs/releases.md`, `docs/autonomy.md`): put `sentinel.json.before-autonomy` back as `sentinel.json` before the old version starts, or it runs without the profile, caps and verdicts. What you changed under Autonomy since is not carried back. `june doctor` shows a "Rollback" line on a server that has the kept file.

### Contract

- The next API contract version, with the changes under "Next version" at the end of [docs/api.md](docs/api.md): person checks (`help` on the browser's state, `site` and `host` on every page), press, move and let go in the live view (`pointer`), and a Desk task that waits for you (`waiting_for` and `until`). An older app on this server shows the browser as before.

## 0.7.0 (2026-12-03)

Server 0.7.0, API contract 0.12.

### Added

- **June knows who she is talking to.** She talks to you as "you" and no longer calls you "the owner" or speaks of you in the third person, in chat, on cards and on calls. What she calls you is `[you] name` in the server's config. A check on her replies catches the slip before you see it.
- **Places on a map.** `GET /map/places` lists your places with coordinates rounded to about 100 m, for a real map in the app's Map tab. Places are one page each, with a count, and `june places plan`, `apply` and `undo` tidy the pages you already have: `plan` only shows what would change, and `apply` is yours to run. The coordinates stay home and never go to a cloud model.
- **Autonomy settings and budgets.** Ask me, Just do it or Never for each kind of action, with money caps; letting June do more comes back as a proposal you sign.
- **Mail drafts and sending.** A draft can go into your mail's own Drafts folder. By default June does that without asking (she asks after outside text); change it under Autonomy if you want to be asked. Sending mail is its own switch, off unless you turn it on.
- **Connectors.** More than one account per connector, read only until you allow changes, and sign-in with a metadata document ([docs/connectors.md](docs/connectors.md)).
- **Outlook, sign-in only.** A work Microsoft 365 account can be signed in to, read only, on Microsoft's own page. It is off until the server's config has a client id, and this release reads nothing from it yet.
- **The stream fills itself.** The evening recap, overnight notes, app offers, jobs and notes from apps arrive as stream cards ([server/docs/stream.md](server/docs/stream.md)). A running task can be stopped with its job, and a run lists what it did.
- **Apps.** App packages are handed the earlier apps' data, the earlier apps routes serve installed packages, and an approved app read gives June its whole answer ([server/docs/app-packages.md](server/docs/app-packages.md)).
- **App.** The map in the Map tab, notifications and What June Did, calendar changes done on the phone, a guided first run at home, connectors in Setup, a message that waits for June shows it plainly, and June on a Mac through Mac Catalyst. These reach a phone with a new build of the app, not with this release.

### Security

- **Your own words, as you wrote them.** After outside text, a tool call runs without a card only when what it sends is a run of what you wrote, exactly as you wrote it. So a card now appears when June rearranges or rewords you. Research searches keep a word check of their own, because research is given nothing of yours but the question.
- **A mail's sender is read the same on every Python.** The From header is read as it was sent: one mailbox, or no sender. A header built to look like someone you know gives the real address or none. This closes the known limit in 0.6.0.
- **Approve and Deny from a notification check first.** The app reads the proposal and acts only if it is still waiting, has the title the notification showed, and has not changed.
- **Mail is in the never-send list of a new setup.** A server that was already set up keeps the list it has: see "When you update".
- **Facts are checked before June states them.** A lookup is skipped only for a sum the message sets itself.
- **Outlook's sign-in** asks for six read-only permissions and no more, refuses any other tenant or account once one is pinned, keeps its tokens with June's other secrets, and puts the account on the never-send list before you are asked to approve it.
- An Undo that arrives while the phone is adding a reminder still takes it away.

### When you update

What this release does to a server that is already set up, and what it leaves for you:

- **Mail and never-send.** Your never-send list is not changed. If mail is not in it and you want it kept home from cloud models, add Mail under Privacy in the app.
- **Autonomy.** If the server has a `sentinel.json`, the first start moves its group settings, profile and caps into a new `autonomy.json` and keeps a copy as `sentinel.json.before-autonomy`. A strict profile sets whole groups to "Ask me" there, web lookups and research included. Going back to 0.6.0 after that start does not bring the old settings back by itself: restore the copy first.
- **Going back.** The updater goes back by itself only when the tests fail before the restart. After the restart there is no automatic way back, so copy the data folder before you update if you want one.
- **Photo days.** When photos are sent again, the memory worker removes old model readings of photo days that have nothing on the calendar from the wiki. The wiki is a git folder, so the commit can be reverted by hand.
- **Apps from the catalog** update themselves at start; What June Did has Roll back for each.
- **Connectors** now ask for the catalog's scopes when a sign-in is refreshed. A service that refuses needs a new sign-in.
- **Places** change only when you run `june places apply`.
- A wrong `[actions] currency` in the config stops the server at start; `june doctor` says so.

### Known limits

- Push sends nothing until the server has a push key. The app can't fetch a private notification's words yet, so a private push shows only "June has something for you".
- A home server tests a release with its own Python before it installs it. CI tests on Python 3.12; this release also passes on 3.14.2, which is what a Mac with Homebrew may have today. A newer Python can behave differently, so pin one if you want the two to match.
- macOS gives the updater and the server 256 open files unless told otherwise. The test suite raises its own limit; the updater and the server's launchd file do not yet.
- After outside text, every read through an app package asks first. A shorter path for follow-up reads is not in this release.
- Each request to the server adds a long "Logging error" traceback to the server's log, about 8 KB. It has done so since 0.6.0. The server works as before, but the log grows faster and a real error is harder to find in it.
- The gate's log has no line yet for an approval (which device and key approved) or for a new device, though the contract says it has. An approval is kept with its proposal.
- With Run commands set to Never, June can still run the read-only basics (`ls`, `df`, a local `git status`): they count as reading. The setting doesn't say so yet.

### Contract

- API contract 0.12, with the changes in the list at the end of [docs/api.md](docs/api.md). 0.12: places on a map (`GET /map/places`, and `on_map` on board items). An older app on this server shows the boards as before. Some routes of 0.10 and 0.11 are still not served (the gate's pause, resume and log routes, and Siri, widgets and Live Activities among them): they answer `404`, and the app hides the feature.

## 0.6.0 (2026-12-03)

Server 0.6.0, API contract 0.11. The first release made the way [docs/releases.md](docs/releases.md) describes.

### Added

- **Talk to June.** Chat with the local model with wiki memory, calls with speech on the phone and the first words in about a third of a second, and check-ins when something is worth saying. After you answer a card from chat, June picks the turn up again and says what happened. Call turns are faster.
- **June works the problem.** She says what she tried, what she can reach and the next step, not "I can't", and hands a hard one to Claude when that is set up. A factual answer needs a lookup or a source behind it; without one she looks it up first.
- **Memory.** A wiki of markdown pages, a first import from the phone, place names for photos and visits, and the Today feed, Days and Map.
- **Desk.** June runs tasks and commands on the home server and asks first, builds on itself through pull requests, and keeps the local model busy when nobody is using it.
- **Threads, the stream and jobs.** Side threads with a queue each and notes to steer them; one stream for what June raises herself, every item with its source, with Keep and Not now ([server/docs/stream.md](server/docs/stream.md)); one list of what she does on her own ([server/docs/jobs.md](server/docs/jobs.md)).
- **Research.** A question researched in a clean room with no memory, ending in a report with its sources ([server/docs/research.md](server/docs/research.md)).
- **Apps and connectors.** June writes and runs small apps ([server/docs/apps.md](server/docs/apps.md)); app packages run in the workroom, with a catalog, `june app` and notes from apps ([server/docs/app-packages.md](server/docs/app-packages.md)); connectors for the apps and services June signs in to as you ([docs/connectors.md](docs/connectors.md)).
- **Reminders, notifications and What June Did.** June fills out the Reminders app and ticks things off ([server/docs/reminders-app.md](server/docs/reminders-app.md)); push notifications, off until the server has a push key ([server/docs/notifications.md](server/docs/notifications.md)); and an account of what she did.
- **Claude as an option.** June can run on Claude through the API, act as an MCP client, and serve its memory to Claude as an MCP server.
- **Mail, Messages and meetings.** Read mail and Messages, tools for calendar, drafts and things for later, how you write, meetings from a notes service, and meetings recorded in parts and transcribed at home, with notes that name their sources.
- **Browser.** June's own browser with Bitwarden sign-ins, which you can watch and take over, and buying with a card saved in Bitwarden or a one-time card for each purchase ([server/docs/one-time-cards.md](server/docs/one-time-cards.md)).
- **Profile and web client.** A pinned profile and your own instructions; a web client with passkey approvals ([server/docs/web-client.md](server/docs/web-client.md)).
- **Setup and the box.** `june setup`, `june doctor` and a one-line install; setup asks which model runtime serves June; `june models`, a one-machine setup and a status that says what is really running ([server/docs/models.md](server/docs/models.md)); pairing by link, closed unless you open it with `june pair`, and paired devices you can list and remove; the home server installs only releases you sign.
- **June keeps herself working.** She watches the model box, says when it is gone and answers what she missed once it is back; `june selftest` checks that she can do her job; `june trace` follows her loop ([docs/self-repair.md](docs/self-repair.md)).
- **Proposals that last.** Proposals are saved, run out on time, and record who approved them.
- **A calmer voice.** `SOUL.md` has a fixed core and a plain day-one voice ([docs/personality.md](docs/personality.md)).
- **Measuring.** A memory test runner, a model bake-off, nightly evals ([server/docs/evals.md](server/docs/evals.md)) and a weight-training experiment ([server/docs/train-experiment.md](server/docs/train-experiment.md)).
- **Other networks.** Reaching June with Headscale or plain WireGuard, and running it on a rented machine ([server/docs/network.md](server/docs/network.md), [server/docs/own-cloud.md](server/docs/own-cloud.md)).
- **Open source.** Apache-2.0 for the code and CC BY 4.0 for the docs, with `SECURITY.md`, `CONTRIBUTING.md` and a weekly dependency audit.
- **App.** Every screen, Learned, Desk, Settings, accessibility audits in the tests, and the App Store build settings with `ios/release.sh`. Chat shows what June says by herself after a card; the phone signs approvals; Apps, Reminders, threads, the stream and a jobs view; devices with Unpair; and a layered app icon in five colors. Screens for what the server does not serve yet (see Contract) stay hidden.

### Security

- Signed updates: the home server moves only to a `v*` tag signed by a key kept off that machine ([server/docs/deploy.md](server/docs/deploy.md), "Signed updates").
- One gate for every action June takes, with grants you give and a taint that follows outside text through a task ([docs/security.md](docs/security.md)).
- Approvals are signed by the phone. A phone that does not sign yet keeps approving as before until one that signs is paired.
- Approved commands run in a sandbox, and `june doctor` checks the machine.
- The workroom, a small Linux VM and proxy: June's commands, browser and tool programs run in it when the machine has one, and as before when it does not ([server/docs/workroom.md](server/docs/workroom.md)).
- June's secrets and the Messages reader can move out of the server's account; off until you set it up ([server/docs/zones.md](server/docs/zones.md)).
- Memory: every fact knows where it came from and recall is fenced as data; facts from first-time mail senders are held for review; the never-send categories (health, money, location) apply to memory too.
- Notifications are private for a new setup: a push says only "June has something for you", and Approve and Deny never sit under a notification that says nothing.
- After outside text, every read through an app package asks first and shows what it would send.
- Connecting a Claude app: registration is closed unless you open it, sign-ins refresh sooner, and connections can be listed and revoked.
- Injection tests: hostile text in pages, mail, tools and apps can't make June leak or act ([server/tests/injection](server/tests/injection/README.md)).
- Sentinel, an audit log, redaction and a threat model ([docs/security.md](docs/security.md)), and one table of what June claims about her safety with a test that keeps it honest ([docs/security-claims.md](docs/security-claims.md)).
- Approved browser sign-ins stay private and on the approved page.
- Stricter read-only command list (no link stops, `git --output` or `ps` environment reads).
- A check on every commit for personal data ([tools/README.md](tools/README.md)).

### Known limits

- Push sends nothing until the server has a push key. The app does not register for push or fetch a private notification's words yet, so wait for that before making a key.
- A home server tests a release with its own Python before it installs it. CI tests on Python 3.12; this release also passes on 3.14.2, which is what a Mac with Homebrew may have today. A newer Python can behave differently, so pin one if you want the two to match.
- A mail's sender is taken from its From header as Python's mail library reads it, and Python versions read an unusual header differently. The hold on first-time senders decides by that sender, so treat it as a help, not a guarantee; a stricter reading is being worked on.
- macOS gives the updater and the server 256 open files unless told otherwise. The test suite raises its own limit; the updater and the server's launchd file do not yet.

### Contract

- API contract 0.11, with the changes in the list at the end of [docs/api.md](docs/api.md). 0.8: the unavailable error, the pairing link, voice on nights, calls, Live cards and proposals, meetings and work space, June on Claude, and learned writing style. 0.9: Apps, connectors, notifications, What June Did and Reminders. 0.10: device keys and signed approvals, grants, devices, outside apps, the gate, autonomy and private notifications. 0.11: threads, your profile and instructions, app packages and their notes, the stream, jobs, research, one-time cards, the web client, meetings recorded in parts and more. The number says which version the server follows, not that every route in it is built: one it does not serve yet answers `404`, and the app hides that feature. Not served in this release: the gate's pause, resume and log routes, autonomy settings, the Drafts folder and the mail send switch, stopping a Desk task, more than one account per connector, and Siri, widgets and Live Activities.

## 0.1.0 (2026-12-02)

A first signed tag on the same commit 0.6.0 starts from, made to try signed updates. The code in it already reported 0.6.0. Use 0.6.0.
