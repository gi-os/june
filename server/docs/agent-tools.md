# June's tools for what the server already holds

June's chat model, and her Desk tasks, can reach mail and Messages, the calendar, drafts and things for later. The tools are in [`brain.py`](../src/june_server/brain.py) (`AGENT_TOOLS`), the code is in [`agent_tools.py`](../src/june_server/agent_tools.py) and [`schedule.py`](../src/june_server/schedule.py), and the one dispatch line is in `State._use_tool`. No contract change.

| Tool | What it does |
|---|---|
| `search_messages` | Searches mail and Messages by words (all of them must be there), a person (a name or an address), a source and dates. Gives short results: source, when, subject or name, who, how many messages, and an id. |
| `read_message` | One email thread or Messages chat by that id, trimmed to about 4,000 characters (the newest messages first, each cut to 1,200). |
| `calendar` | Events (from your phone's calendar) and meetings (from a notes service) from one day to another. Today and the next 7 days by default, at most 31 days. |
| `draft` | Makes a draft email or message, or changes one by its id. It **never sends**: the draft shows on Today ("See the draft"), and you edit it and send it from the app, where sending is a proposal that waits for your OK. Changing a draft cancels a send that was waiting on the old words. |
| `remind_me` | A reminder at a time, once or `daily`, `weekdays`, `weekly`. It comes as a chat message and a card on Today. |
| `schedule_task` | A Desk task at a time, once or on a repeat. It starts as any Desk task does, with the same approvals. |
| `scheduled` | Lists what is scheduled with ids, or cancels one. |

## What the server found, and added

- **Search keeps no new copy.** It looks in what `inbox/` already keeps: subjects, names, the start of messages June hasn't read yet, and the notes June made of a conversation. Once June has read a thread, the store empties its messages' own words (that is on purpose, see [mail-and-messages.md](../../docs/mail-and-messages.md)), so `read_message` reads the thread again from where it came from: the mail server (read-only, `BODY.PEEK`, nothing marked or changed) or the Messages database. It takes out codes and sign-in links again. If the source can't be reached it says so and gives what June noted of the thread.
- **There was no scheduler.** Check-ins are June looking at your day by herself, and a Desk task starts when it is made, so `schedule.py` adds the one missing piece: a list of what is due, kept in `<data_dir>/schedule.json` (mode 600), and a loop that looks at it every 30 seconds. A reminder always arrives; it does not ask a model. A task starts through `State.start_task`. A repeat is never more often than daily. After a restart a reminder up to a day late still fires and a task up to two hours late still starts; anything later is said ("i missed this while i was off") and not run. A task that can't start (no model) is tried again after 5 minutes, three times, then said. At most 30 things at once, at most a year ahead.
- **Drafts weren't made by anyone.** `Drafts.create` is new, and on a real server drafts are kept in `<data_dir>/drafts.json` (mode 600, the newest 50) so a restart doesn't lose one.

## The rules

- **Other people's words are data.** Mail, Messages and the titles and names on calendar invites come back after a line saying so, and a turn that read any of them counts like one that read a web page (`turn["read"]`): `save_skill`, `write_file`, `remember` and `schedule_task` wait until they ask; the browser asks before leaving the site; a tool from an MCP server that is set to run at once asks too. A message can't make June do anything by itself: nothing here sends, and every outward step still waits for your OK. `draft` and `remind_me` stay open after a read, because "reply to Sam" and "remind me Friday" are what you ask next, and neither does anything but show you words.
- **A cloud model gets nothing that stays home.** For Claude, `search_messages` and `read_message` leave out a source in `never_send` (Messages by default), `calendar` leaves out everything when `calendar` is in it and work meetings when `work` is kept home, and a meeting's notes never come back (they come from recordings, which stay home from every cloud model). What was left out is said in a few words and never guessed at; a refusal reads the same whether or not the thread exists. `scheduled` shows Claude only what Claude scheduled: a reminder made at home may hold what stays there.
- **Tools run the same in a Desk task** as in chat: the turn's `withheld` and `read` come from the task.

## Tested

[`tests/test_agent_tools.py`](../tests/test_agent_tools.py): every tool, the read-only mail server check, the framing, the blocked tools after a read, and for a real Claude server (the fake Anthropic server) that nothing from Messages, a work meeting, a meeting's notes or a calendar kept home is in a request to Claude.
