# Research

When June looks something up, the page she reads is hostile text. If she reads it in the same conversation that holds your wiki, your profile and your mail, a sentence on that page can try to get some of it out. A research run does the reading somewhere that holds nothing worth stealing.

It is contract 0.11's Research: a Desk task with the agent `research`. The code is `server/src/june_server/research.py`.

## What a run has

- **The question, and nothing else.** No wiki, no profile or instructions, no chat, no Learned, no files, no secrets, no connectors. Its model gets a short note on how to work and the question.
- **Two tools.** `search` and `open_page`. Nothing that sends, saves, signs in, pays or runs anything.
- **A room of its own.** Each run reads in its own workroom room (`research-<task number>`), started for it and thrown away when it ends. No cookies, signed in nowhere. Its requests go out through the egress proxy and the gate like any room's, which refuse this machine and the home network.

Without a workroom on this machine, research isn't offered: `GET /agents` lists it as not ready.

## What leaves home

Only the question, as search words.

1. **The question is checked first.** Anything that looks like a secret (a password, a one-time code, a card number, a key) refuses the run. A sentence about one of your never-send things (health, money, Messages, location by default) that is about you yourself ("my heart rate was 45") is left out, and the task's first steps say what was searched and what was left out. If nothing is left, the run is refused and says why. Asking about the topic is fine ("a normal resting heart rate").
2. **Starting a run is a gate check**, `research.run`, in the group Browse and click. A question you wrote runs. One June wrote (a job's, or later one from chat) asks you first unless every word of it is yours.
3. **A search uses only words from the question or from pages the run read.** Anything else could be something a page told it to carry out. Such a search is refused and logged.
   A steer note (the owner's words, read before the next model call) is not one of those sources, so its words can't be searched. Any change that makes steer words searchable must pass the same check the question does first (secrets, and the owner's never-send things).
4. **It opens only addresses it was shown**: in the question, in search results or in a page it read. An address it put together itself is refused and logged: that is how a page would get it to send something. A link that carries a secret (a sign-in or reset link, a token) is never shown to the model, and a link's words are redacted like the page's text.
5. **The gate refuses everything else for a research task** (`gate.RESEARCH_MAY`), whatever your autonomy settings say: no sign-ins, secrets, money, mail, messages, connectors, apps, memory, files, commands, reminders, calendar, jobs, and no research of its own.

With a model at home, that model does the research. Without one, Claude does it when the server runs on Claude or your privacy settings allow the cloud, and then only for a question about nothing that stays home (a never-send thing or a space kept home), on a server that runs on Claude too, since the question also goes out to the open web as search words. A run on Claude stops if your privacy settings get stricter while it runs, as a Desk task does.

## Budgets

| Limit | Most | Config (`[research]`) |
|---|---|---|
| Pages read, searches included | 100 | `pages` |
| Different sites | 30 | `sites` |
| Time | 30 minutes | `minutes` |
| Model tokens, sent and received (estimated at four characters each) | 400,000 | `tokens` |

The config can only make a limit smaller. A run that reaches one stops reading and writes up what it has, and a step says which limit stopped it. The last part of the time (two minutes, or a quarter of a shorter limit) is kept for the write-up, and each model call may write only what is left of the tokens. When there's no room left for a write-up, the report is the list of pages it read. A run that read no page ends `failed`, whatever its write-up says. A redirect to another site counts as that site. A pause stops a run at its next step. With at least one page read, the run ends `done` with those pages as its report (the list of pages, and a step that says June was paused), and makes no model call to write it up, since June is paused. A read the pause cut short is not reported as a page that couldn't be read. With no page read yet, the run just stops and ends `failed`. `POST /tasks/{id}/stop` ends a run `failed` with a last step that says you stopped it, and a steer note is read before the next model call, as the owner's own words.

`search_url` in `[research]` says where searches go: an `https` address with `{query}` in it. The default is DuckDuckGo's plain HTML results page.

## What comes back

The task ends `done` with one message with `report: true`: the report's text and its `sources` (`kind` `web`, each with its `url`), numbered [1], [2] in the order the text cites them. A link in the report that isn't one of the pages it read is taken out. It ends `failed`, with a step that says so, when it found nothing it could stand behind.

The report is outside text. When June reads it (`Research.read_report`), it is fenced as data from outside, and her turn is marked as having read outside text. So a fact from it is kept with `origin` `outside` and waits for your review, and anything she would do after reading it asks you first, as after any web page.

## Not built yet

- **A real browser of its own.** A run reads pages with a plain fetch in its room: no scripts, no clicking, no typing into a site's own search form, no downloads. Contract 0.11 allows those inside the same rules; they come with a research browser.
- **June starting research from chat.** That is sub-chats' `start_task` (`docs/sub-chats.md`). It calls `Research.start` with the question June wrote and an `ask` that shows you the question, and reads the report back with `Research.read_report`.
- The sample server (no config file) doesn't list `research`.
