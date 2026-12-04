# Changelog

What changed in June, newest first. A release is a signed tag `vX.Y.Z` (see [docs/releases.md](docs/releases.md)). The server version and the API contract version are listed for each release; the iPhone app has its own version.

## 0.8.0 (2026-12-04)

Server 0.8.0, API contract 0.13.

### Added

- **Person checks.** When a page in June's browser checks for a person (a captcha, "verify you are human"), June stops and asks you, naming the site and the kind of help. You finish it on your phone. The server takes press, move and let go, for sliders; the app sends them from a later build (see "Known limits"). She never solves one or tries to get past one, and a site that turns automated browsers away gets a plain answer. A Desk task waits for you up to 12 hours (`[browser] wait_for_you_hours`) with one reminder. June remembers which sites usually ask (`june browser sites`, `forget` and `clear`).
- **The browser view on the phone.** While you have June's browser, a banner says what she asks (for example "shop.example is checking for a person"), shows the site and its full host the whole time, says when the check looks done, and warns when a person check has a password or card field on it. You can pinch to zoom and move a zoomed page, a tap lands where your finger is at any zoom, the keyboard doesn't cover the field you type in, and one button gives the browser back. The Desk row of a task that waits there says "Needs you in the browser", and the task says when it stops waiting, with a button that opens the browser. This comes with a new build of the app.
- **June reads your work mail.** Once you connect your work account and approve it, June reads the last 90 days of mail and new mail as it comes, read only. You can ask her about it in chat. She doesn't learn from it: nothing goes into her memory, Today or suggestions. It stays home whenever your privacy settings keep Outlook or mail home. Disconnecting removes what she read. A sign-in you don't finish ends after ten minutes and says so.
- **The gate, from the app.** `GET /gate` says whether June is paused and by whom, what she spent today and her limits, and `GET /gate/audit` pages the log of what she did and what she was stopped from doing. `POST /gate/pause` and `POST /gate/resume` pause and resume her: pausing needs only the phone, resuming needs your key and never lifts a pause you did not see. A pause or a resume made at the command line shows on the phone within 15 seconds.
- **Stop a Desk task, and steer research.** `POST /tasks/{id}/stop` stops a running task, and a note you send to a research task is read before its next step. A research run that is paused keeps the pages it had read, as its report.
- **The Drafts folder is in What June Did.** Every draft June saves in your Drafts folder, and every one she takes out, is listed, with an Undo that keeps the folder and the app in step. A save that needs your OK is a card with the whole draft. A reply draft goes to the person's address from the mail being answered and is filed as a reply, so your mail app shows it in the thread; a name with no address stops the save and says so. The mail sign-in page says what June may do to your mailbox: save a draft in your Drafts folder and delete her own drafts, and nothing else. Send is offered for a draft only where it can work.
- **Jobs lists more.** Each app's background part and the nightly work are in the Jobs list, for reading. To pause an app's, use the app's own page. In the app these rows have no Pause, Run now or Delete, and say where they are set up.
- **An app's files, before you approve it.** An install or update card serves the package's files (`GET /proposals/{id}/files`; an update marks what changed), so every line of an outside app can be read first. `june app install` says what the server made of the package, and `june app check` says plainly when it did not run the sample.
- **What stays personal.** June tries not to keep anything sexual or deeply personal in her memory, from any source, and tells you in one line when you ask her to remember something like that. `june memory personal plan`, `apply` and `undo` review and take out what she kept before: `plan` only shows what would change, and `apply` is yours to run.
- **One person, two names.** When June knows one person by two names and the facts can't settle it, she asks once whether they are the same person, and merges the pages if you say yes.
- **You are told when a mail tries to give June orders.** She ignores it as before. Today gets a card with no action, and the evening recap a line, saying who sent it.
- **June says what happened.** After a restart in the middle of a command or a Desk task she says so in the chat, in What June Did and on Today. When she stops herself because her policy file can't be read or her log can't be written, she says why in its own words, and Today shows one card until it is fixed. In the browser and in research, a page that never answered, a download, a private address, a bad certificate and an unreachable site each get their own sentence. A command the workroom can't run says why in plain words. A full disk is said in words by the phone import and by `june pair`. `june doctor` has a Research line.
- **A more careful updater.** A release is installed and tested in a folder of its own, and its config check is run against the config June really starts with, before anything moves: a release that refuses your config is not installed, and the log says why in one line. After the restart the updater waits for June to answer; if she doesn't, it goes back to the previous version, unless the new version has already started. A copy with changes that aren't committed is never updated. This update is still run by the old updater: see "When you update".
- **The server looks after its own log and files.** The log is moved aside at 5 MB (`june-server.log.1` to `.3` are kept), so it takes at most about 20 MB, and `june logs` goes on across the move. The server raises its own limit of open files to 4096 at start, and says so if the limit stays low.
- **`june places retire`**, a way out of a place record that is stuck.
- **App.** One style for the app's words: errors say what to do, empty screens say what will appear, and plurals, dates, numbers and money follow the phone. Today, Chat and Learned fit the largest text size. Learned, Days and Chat say when they could not load, with Try again, and Chat says when the model can't answer or an answer stops in the middle. On the iPad, pages and Desk's New task button no longer sit under the tab bar. A Desk task shows each line once, and Desk has its painting. The Map's Show everything shows every place, or says they are too far apart. A link that arrives while Setup is open opens once Setup is closed. The app says what is true about where June's data goes. Chat, Learned and Reminders pass the accessibility audit on the iPhone and the iPad, and a screen reader offers "Ask about this" on a message's own text and photos. These reach a phone with a new build of the app, not with this release.

### Changed and fixed

- **Chat.** Cards in a chat show how they stand now: one you approved or turned down on another device no longer shows as waiting. When June has to look something up first, you see only the checked answer, not two. She notices more of the things you ask in one message, like a list with commas or numbers, and works through each. One big paste no longer locks out the next messages, and a model failure says what happened. June follows a skill only when your own message asks for it.
- **Today.** The card for mail that waits on a reply counts people, not threads. A job you stop puts no card on Today for the task it ended, and the card for a skipped one-time job has no Open that leads nowhere. Today, a day and the Map are lighter on the server when a lot is imported.
- **Desk.** A task that gave up waiting for you ends as failed, and June says so. When a Desk task needs you in the browser, or needs your OK, and you do not answer in time, it ends as failed (it used to end as done) and June tells you once in the chat.
- **Quicker.** A reminder or a job starts within a second of its minute, not up to 30 seconds after. Importing from the phone takes about a millisecond an item, and no more as the count grows. The first command you approve after a start no longer waits about a minute: the workroom starts with the server. `june --help` and the other quick commands start fast.
- **Memory.** June's notes call you "you" everywhere you read them. A fact you tell her and approve on the card with your phone is kept as yours. `june memory review` shows who sent the mail a held fact came from. The part that reads mail and texts counts "Friday" or "tomorrow" from the day the message was written, and keeps dates, not weekday words. A photo clean-up has a line in What June Did, with an Undo.
- **Mail.** Mail whose sender can't be read is counted in Setup ("Could not read N messages") and logged, not dropped in silence, and a sender whose name has an unquoted comma is read. `/v1/setup` no longer answers 500 now and then right after mail connects. The phone import refuses what June can't use, and a date at the edge no longer takes Today and Days down.
- **Browser.** June's browser stays signed in across restarts. She can sign in on a page whose form names no method. A missing Chromium is reported at once, not after a minute. When June asks for you in the browser from a chat and nobody comes within a day, she stops waiting and says so, and the browser is free again.
- **Apps.** An app made with `june app new --tools` starts. A note from an app with a two-word name arrives checked. Removing an app takes its cards off Today. An install that is cut off leaves nothing behind: after a restart the app is installed or not there at all.
- **Cards and buying.** A one-time card is closed even when the card service answers late, and June tells you when she can't confirm that it was closed. A purchase that stopped before its order step gives its cost back to the day's spending cap.
- **Connectors.** A connector uses its refresh token, so a sign-in lasts. Sign-in with the shared client document waits until the file is served as JSON.
- **Meetings.** The sweep that deletes the parts of an unfinished upload goes on after a full disk or a permission error, and a meeting waiting for notes while June is paused no longer writes a log line every minute.
- **Setup and config.** The example config shows every setting the server reads, with the code's defaults, and copying it as it is no longer counts a placeholder as a machine. Setup and `june doctor` say what home Wi-Fi can't do. SOUL.md comes from the release: the installer copies it from the checkout it installed, and `june setup` downloads nothing. The start line says "sample data" only when it is.
- **Going back to 0.6.0 after 0.7.0 has started.** The rollback steps are written down (`server/docs/deploy.md`, `docs/releases.md`, `docs/autonomy.md`): put `sentinel.json.before-autonomy` back as `sentinel.json` before the old version starts, or it runs without the profile, caps and verdicts. What you changed under Autonomy since is not carried back. `june doctor` shows a "Rollback" line on a server that has the kept file.

### Security

- **A new device does nothing until you approve it on your phone.** Once a phone that signs is paired, every device you pair after it waits: it can't read, chat or change anything until you approve it, with Face ID, on that phone. The approval card shows a six-digit check code that the new device shows too, so you approve the right one. If you say no, or don't answer in an hour, it is removed, what it had open ends, it is told to pair again, and What June Did says so. At most three devices wait at a time. `june devices` shows which ones wait, and `june devices approve <id>` approves one at the server's terminal. If you lose your only such phone, remove it from the terminal and pair the next device as the first.
- **A phone can't pair over plain http any more.** June takes a pairing only over https, over Tailscale or from this computer, as approving already did and as the API contract has said since 0.10. So the setup choice "Home network only" pairs no phone: `june setup`, `june pair` and `june doctor` say so, and the choice screen and the setup guide say that anyone on the same Wi-Fi can read what the phone and June send each other.
- **Removing a device ends what it holds.** Removing a device, from a terminal, from another device or from the phone itself, also ends its open streams and calls and the standing OKs it gave. What June Did says how many ended, and the next such action asks again. If the phone was sending a photo or a recording, June stops taking it. A recording that had already arrived is not transcribed on its own: one card asks you to Transcribe or Delete it, also when the phone was removed just as it arrived, while June was reading it, or while the server was off.
- **Loosening a privacy setting needs your key.** A change that lets more leave home now waits for your approval with your key, as the contract has said since 0.10; before, the server applied it at once. A "don't ask again" on a cloud question waits the same way before it is remembered. A change that only keeps more at home still applies at once.
- **Meetings stay home by default.** Meetings have their own never-send entry, on by default: nothing of a meeting goes to a cloud model while it is there, and a notification about a meeting never carries its words. Taking it out asks for your OK with Face ID.
- **Each privacy setting is read by itself.** One that June can't read in the saved file falls to the stricter value and leaves the others as saved.
- **What stays personal stays home.** Anything sexual or deeply personal in June's memory, even what you wrote yourself, is kept from cloud models and from Claude. A card, a side thread's title or a notification about a mail or a message with something like that in it shows who wrote and when, not what.
- **One set of masking rules.** Mail, Messages, chat reads, memory recall and meeting notes mask passwords, backup and recovery codes and one-time codes in more wordings, languages and layouts, with one set of rules, and no text can stall the server while it is checked. A text that can't be checked in time is withheld whole. Research questions that hold a code or a password are refused. What a Today card hands on (the evening recap's sources, a thread opened from a card) is masked the same way. These rules also mask some ordinary text: see "Known limits".
- **A card June raises after reading outside text says so, and needs Face ID.** The server takes only a Face ID approval for it, and its notification opens the app instead of offering Approve. Your own photos, visits and reminders in your own lists no longer count as outside text when June recalls them.
- **On a call, the link rule holds.** June's words on a call go through the same link check as chat, so an address from outside text can't be spoken or kept as if it were yours.
- **Nothing secret goes into a page during a person check.** While June waits on you for a check, nothing fills a password or a card, and what you type into a password or card field doesn't go in. A page can't ring your phone with fake checks more than once per site in 30 minutes, or more than three times an hour. A Desk task that waited for you comes back with no grants.
- **A click that could spend money gets your approval, with the page's total.** When a page could charge a card, June asks with the total the page shows, or hands the page to you.
- **"Run commands: Never" means never.** June runs no command at all, not even a read-only one like listing a folder. This closes a known limit of 0.7.0.
- **Commands end when they should.** Stopping a task ends the command it is running in the workroom, and a command ends with the server even when the server is killed.
- **A wrong value in the config stops the server instead of changing what it does.** Every on/off switch (`[privacy] mail`, `messages`, `work_accounts`, `[checkins] enabled`, `[worker] enabled`, `[server] docs` and the rest) takes only `true` or `false`, without quotes: a quoted `"false"` used to count as on. Numbers must be whole numbers in range, text must be text. The server says which section and key and what it accepts, in one line and with no traceback; `june doctor` and `june-server check` say the same without starting it. A file with a byte-order mark is refused with a line that says so. A misspelled key or section, which was ignored in silence, now stops the server where a typo would leave something on (`[privacy]`, `[zones]`, `[actions]`, `[outlook]`, `[push]`, `[checkins]`, `[worker]`, `[server]`, and any section name that is nearly a real one), and is a warning that names it and the closest real name everywhere else.
- **A change that couldn't be saved never looks done.** Pauses, privacy and notification settings, autonomy choices, signed only, grants, pairing and removals are written the safe way round. A change that makes June safer stays on, says it isn't saved yet, and is tried again (with a small reserve file for a full disk). A change that lets more through is written first and not made if it can't be. `june doctor`, the gate and Today say the same sentence.
- **The gate's log shows more, and looks after itself.** It has a line for each approval and denial (which device, which key), for each phone paired, let in or removed, and for each request from June's browser or commands to a private address that was turned away. A line is written whole or not at all, also on a full disk. When June starts and finds the log missing, cut short or changed, the log's next line says so, and so does What June Did. A log file that is deleted while June runs stops her, and she says so. This closes a known limit of 0.7.0.
- **The server's log has one plain line per request.** The long "Logging error" traceback that 0.6.0 and 0.7.0 wrote for every request is gone, and with it a connector's sign-in code that the traceback put in the log: see "When you update".
- **Apps and connectors.** An app update that changes the app's name asks first, with the old and the new name. If a service hands June a key that can do more than you allowed, she doesn't keep it and asks you to sign in again. An Outlook disconnect made while June's keys don't answer is finished when they do, so no token is left behind.
- **A request with no valid token is refused before its body is read.**
- **June's browser.** The file of kept sign-ins is readable only by you. A sign-in form that names no method is sent as a post, so a password never goes in the address.

### When you update

What this release does to a server that is already set up, and what it leaves for you:

- **Privacy.** Check your privacy settings once, in the app. Before this release the server applied a looser setting at once, without your key; from now on it waits for your approval.
- **Meetings.** At its first start the server adds Meetings to your never-send list. One card on Today says so, with Keep at home and Let Claude read meeting notes and transcripts. No answer keeps them home. Cloud jobs and approvals from before go on.
- **Work account.** If you signed in a work account on 0.7.0, June asks once before she reads its mail.
- **Devices.** A device you paired after your first phone that signs, and never let in, is removed soon after the first start: its hour is long over. Pair it again and approve it on your phone. A device that was let in, and read and tool tokens, are not touched.
- **Pairing.** With "Home network only" (plain http) no new phone can pair. A phone that paired before keeps working for reading. To use a phone, pick Tailscale or https.
- **Config.** This update is still run by the 0.7.0 updater, which does not check your config against the new release first. A quoted `"true"` or `"false"`, or a misspelled key where a typo would leave something on, now stops the server. If June does not come back after the update, run `june doctor`: it names the section and the key in one line.
- **Going back.** For the same reason there is no automatic way back after the restart this time, so copy the data folder before you update if you want one. From the next update on, the updater goes back by itself when June doesn't answer.
- **Facts waiting for your review.** A waiting fact that the new rules mask is kept, with the code or the password masked in it, and What June Did says how many, once. A fact with nothing safe left to keep is removed.
- **The app catalog is signed from this release.** The server reads it only if the release key's line in its allowed-signers file allows it: `namespaces="git,june-catalog"` ("Signed updates" in [server/docs/deploy.md](server/docs/deploy.md)). A line that says `namespaces="git"` still takes updates, and the catalog counts as empty until you change it.
- **The server's old log.** A log written by 0.6.0 or 0.7.0 may hold sign-in codes from connector sign-ins. They worked once and are long expired. Delete the old log if you don't want them there.
- **The workroom.** On a Mac the workroom's VM now starts with the server, even if no command is ever run, unless the workroom is off.
- **June's browser stays signed in between uses.** A site that signs in with a cookie that has no expiry no longer signs June out when her browser stops. She stays signed in until the site ends the session.
- **What stays personal.** The update takes nothing out of June's memory. `june memory personal plan` shows what would go, and `apply` is yours to run.
- **The updater's files.** June writes `server-started.json` in its data folder at start. The updater works in `~/.june/update-work/release` (`JUNE_UPDATE_WORK` moves it) and reads June's launchd file at `~/Library/LaunchAgents/io.github.gi-os.june-server.plist` (`JUNE_SERVER_PLIST` if yours is elsewhere).

### Known limits

- **Some ordinary text is masked.** The new masking rules are strict: a sentence that talks about a password or a code without holding one can lose a word to a mask. The mail or the message itself is not changed. A fix that masks less of this, without masking less of the real thing, follows this release (issue 847).
- **Masking works by rules, and rules miss wordings.** Don't count on it for a password you keep in a note or a mail.
- **What was written before this release is not masked again.** Old entries in What June Did, and June's earlier replies in a thread, keep the words they had.
- **Sliders and drag puzzles on a person check need a later build of the app.** The server takes a finger that stays down while it moves. This build of the app sends taps, scrolling and typing.
- Once mail is connected, some ordinary requests still ask for Face ID or an extra tap because of what June recalled (issue 534). Your own photos, visits and reminders no longer cause it.
- "Home network only" pairs no phone until a way with the server's own pinned key is in (issue 475).
- A phone that drops in the middle of an upload leaves an error trace in the server's log (issue 719).
- Push sends nothing until the server has a push key. The app can't fetch a private notification's words yet, so a private push shows only "June has something for you".
- A home server tests a release with its own Python before it installs it. CI tests on Python 3.12; this release also passes on 3.14. A newer Python can behave differently, so pin one if you want the two to match.
- After outside text, every read through an app package asks first. A shorter path for follow-up reads is not in this release.

### Contract

- API contract 0.13, with the changes in the list at the end of [docs/api.md](docs/api.md). 0.13: a "don't ask again" waits for your OK; a new device waits for you (`GET /pair`, `not_approved`, a check code); meetings stay home (`meetings` in `never_send`); person checks (`help`, `site` and `host` on the browser, `pointer` in the live view, `waiting_for` and `until` on a Desk task); app and nightly rows in `GET /jobs`, for reading; and cards raised by a note from outside (`outside_note`, `from_note`, `data.shared`). An older app on this server works as before. The gate's routes of 0.10 are served now. Some routes of 0.10 and 0.11 are still not served (Siri, widgets and Live Activities among them): they answer `404`, and the app hides the feature.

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
