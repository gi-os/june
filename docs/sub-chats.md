# Sub-chats

Design, 2026-12-02. Nothing here is built yet. No contract change is made here: what the app would need is listed in [section 8](#8-on-the-phone) for a later `contract` pull request.

June is the one you talk to. When something is real work (many steps, a long wait, a harder brain), she hands it to another chat, watches it, and tells you how it went. She stays free to talk while it runs. This page says what that other chat is, how she starts it, how it reports back, and how it shares the one GPU.

## The short version

- **A sub-chat is a Desk task with a parent.** Same loop, event log and agents as today, plus four fields: `parent`, `brief`, `grant` and `budget`. No new store, no new kind of chat.
- **June starts one with a tool**, `start_task`, writing a brief that stands on its own. The sub-chat never sees the chat, only the brief. She tells you in one line that she started it.
- **One durable wake queue.** An approval answered, a sub-chat finished or asking something, a timer: each is a wake that starts a new turn in the right chat, kept on disk so a restart doesn't lose it. Today's `_carry_on` moves onto it.
- **Local by default.** Claude for work the model at home does badly, if your privacy settings allow it. Only the brief crosses, it is checked like a message, and if the turn read anything that stays home, you see the brief before it goes.
- **One GPU, four lanes.** Calls, then chat, then sub-chats, then the background worker. Chat can cut a sub-chat's model call; the round is done again later.
- **Approvals are proposals** shown in the sub-chat and as a card in the chat it came from. The answer wakes the sub-chat, not June.
- **Limits.** Depth 1, three running at once, 30 rounds, 30 minutes of work, token caps for Claude. A sub-chat that goes in circles or goes quiet is stopped and June says so.
- **On the phone** a sub-chat is a Desk task with a link under June's message. Steer and stop are 0.11's routes.

## What is there today

| Piece | State | Where |
|---|---|---|
| Desk task loop: its own brain, 30 rounds, pauses for approvals | Built | `state.py` `_work_on`, `MOST_TASK_ROUNDS` |
| Task event log, one file per task, replayed to the app | Built | `tasks.py` |
| A task after a server restart | Built, but it ends `failed` ("this stopped when june restarted"). The model's working messages are not saved, so it can't go on | `tasks.py` `_load` |
| Approvals in a task | In memory: an `asyncio` future in `TaskRun.ask`, lost on restart. As signed proposals: contract 0.10 ([PR 124](https://github.com/gi-os/june/pull/124)), server [PR 145](https://github.com/gi-os/june/pull/145), both open | `tasks.py`, `state.py` |
| A task that failed because the model was down | Built: started again once, if it changed nothing | `worker.py` `_tasks`, `safe_to_repeat` |
| June going on after an OK in chat | `_carry_on`: an in-memory `asyncio` task, wired by hand for MCP and the browser. Chat commands were missing (another session is fixing that and adding `june trace`) | `state.py` `_carry_on` |
| Proposals across a restart | Built. Each keeps a `resume` dict that is saved and not used yet | `proposals.py` |
| Timers | Built: `schedule.json` and a 30-second loop. June's `schedule_task` tool starts a Desk task later | `schedule.py`, `agent_tools.py` |
| What a cloud brain may see | Built: `withheld_for`, `shield`, `history_for`, `_tightened` before every step. The "needs the cloud" test in `route()` is a word-list stand-in | `state.py`, `privacy.py` |
| Counting cloud tokens | The worker estimates and caps its own. `claude.py` reads no usage from the API | `worker.py`, `claude.py` |
| Sharing the GPU | The worker steps aside for chat, calls and tasks. Chat, calls and tasks hit the model at the same time. Any working task stops the worker, even one on Claude | `worker.py` `busy`, `_interactive` |
| Threads, queue, steer, `POST /tasks/{id}/stop`, jobs, the stream, research | On paper: contract 0.11 draft, [PR 139](https://github.com/gi-os/june/pull/139) | `docs/api.md` on `docs/contract-0.11` |
| The gate (`gate.act`) | Open, [PR 140](https://github.com/gi-os/june/pull/140) | `server/gate` |
| A task's parent, brief, tool grant or budget. June starting a task now | Nothing | |

## 1. What a sub-chat is

**Decision: a sub-chat is a Desk task that June started from a chat.** It reuses the task loop, the event log, the agents and the app's Desk views. Reason: a Desk task already has its own history, its own brain and approvals; what it lacks is a way back to where it came from.

| | Who drives it | Shape | Ends |
|---|---|---|---|
| 0.11 side thread | You: one reply per message you send | A conversation | Never; you archive it |
| 0.11 job | A clock | A schedule; a run may make a task (`JobRun.task_id`) | Paused or deleted |
| Desk task | The agent, in a tool loop | Many rounds, no turns of yours | `done` or `failed` |
| **Sub-chat** | The agent, after June hands it off | A Desk task with a parent | `done` or `failed`, reported to the parent |

Not a thread: a thread waits for your next message, and a sub-chat works without you. Not a job: a job says when. A job's run that makes a task gets the job as its parent, and reports the same way.

What a task gains, kept in its file next to its events:

| Field | What | Why |
|---|---|---|
| `parent` | `{ "thread": "main" or "thr_…", "message_id" }`, or `{ "job": "job_…" }` | Where it reports |
| `by` | `you` or `june` | June may stop and steer only her own |
| `brief` | The text June wrote, at most 4,000 characters | The only thing from the chat it sees |
| `grant` | `read`, `work` or `research` (below) | What its tools may do |
| `budget` | Rounds, minutes and, on Claude, tokens, with what was used | So it can't run away |
| `kept` | What was kept home from its brain when it started | `_tightened` after a restart |

**Grants.** A named set of gate kinds, enforced twice: the tools outside it are not offered to the model, and the gate refuses those kinds for the task.

- `read`: memory, reading files, mail, Messages and calendar where privacy allows, the browser without typing or signing in.
- `work`: `read`, plus writing files in June's workspace, commands, and the browser with its approvals.
- `research`: exactly 0.11's research agent: the open web, no memory, no accounts.

None of them holds `start_task`, `schedule_task`, `save_skill` or `remember`. A sub-chat never gets more than June has in chat.

## 2. How June starts one

**The tool.**

```jsonc
start_task {
  "title": "Compare the three heat pump quotes",        // at most 100 characters
  "brief": "…",                                         // 80 to 4,000 characters
  "done_when": "A table of price, warranty and noise, and which one I'd pick and why",
  "agent": "local|claude|claude_hard|research",         // left out: local (on a Claude server, claude)
  "grant": "read|work|research"                         // left out: read
}
```

**The brief** stands on its own, because the sub-chat sees nothing else from the chat:

- the goal, with what you asked quoted in your words;
- what June already knows that it needs: facts, file paths, page titles;
- what done looks like (`done_when`);
- what it must not do;
- what to hand back, and how long.

The server refuses a brief that points at the chat ("as above", "earlier", "this chat") and tells June why. Reason: a brief that leans on the chat produces a sub-chat that guesses.

After a web page, mail or Messages in the same turn, `start_task` doesn't start anything. It makes a card that shows the brief, and the task starts when you approve. Reason: what was read could be steering the brief, the same rule `schedule_task` keeps today.

**What June tells you.** The tool's answer tells her to say, in one line, what the task does and that she'll tell you when it's done, and not to start the work in chat: "on it in the background: comparing the three quotes. i'll tell you when it's done." Her message links to the task.

**When to hand off.** This goes in June's system prompt (`brain.py`, owned now by the session working on her prompt).

Answer here when you're waiting for the answer and it takes a few steps, when it needs back and forth with you, and when it's about the conversation itself.

Hand off when any of these is true:

- it takes more than a few steps: reading many pages or files, comparing, writing a document, a browser job with several pages;
- it will wait on something: a slow site, an approval, a reply;
- it needs a stronger brain than the one answering (section 4);
- you said "look into it", "when you can" or "in the background";
- it's a question for the open web: agent `research`.

**Backstop.** Chat has 6 tool rounds (`MOST_TOOL_ROUNDS`). When a turn reaches its fifth round still calling tools, the tool result adds: "This is getting long. Hand the rest to a task with start_task, with what you found so far in the brief." Reason: running out of rounds is the plainest sign that this was work for another chat.

Never handed off: sending as you, paying, anything where you need to see each step. Those are proposals in chat already.

**June's other tools.** `check_tasks` (her sub-chats: status, last steps, budget used; read only), `steer_task(id, text)` and `stop_task(id)`, for tasks with `by: june` only. With these she can answer "how's it going?" and pass on your answer to a sub-chat's question.

**One brain per reply.** June doesn't switch brains in the middle of a chat reply. A bigger brain comes in through a sub-chat. Reason: a reply keeps one `where`, which `history_for` relies on.

## 3. Reporting back: one wake queue

The approval stall and sub-chat reports are the same missing piece: something happens while June isn't in a turn, and the right chat should get a turn. Today that's `_carry_on`, which is in memory, wired per tool, and gone after a restart.

**Decision: one durable queue of wakes**, `wakes.py`, kept in `<data_dir>/wakes.json` and written whole each time (`_write_atomically`), like `schedule.json` and the proposals. Reason: there are a handful of wakes at a time, and the server already keeps its other lists this way.

```jsonc
Wake { "id": "wak_…",
       "to": "main|thr_…|task_…",
       "kind": "approval|handback|task_end|task_question|timer|restart",
       "ref": "prop_…|task_…|sch_…",          // with kind, unique: the same event wakes once
       "note": "…",                           // what June reads, as a note, never as your words
       "asked": "…"?, "fetched": "…"?,        // as _carry_on takes them today (fetched at most 4,000 characters)
       "brain": "local|claude|…", "kept": ["messages", …],
       "at", "state": "waiting|running|done|dropped", "tries": 0 }
```

**How it runs.**

- One loop takes the oldest waiting wake whose chat is free. A chat has one turn at a time: the wake runner and chat turns share a lock per chat, which 0.11's queue then builds on.
- Your messages go first. If one of yours is next in that chat, the wake's note goes into that turn instead of a turn of its own. One reply, one GPU turn.
- The turn is `State.think(note, brain, outside=…, fetched=…)`, as `_carry_on` does now. The reply is kept as a standalone message (`msg_say_…`), which answers nothing, so `history_for` stays right. If your privacy settings got stricter since (`_tightened(brain, kept)`), the wake is dropped and the trace says so.
- A wake is `running` while its turn runs and `done` once the reply is kept. At start-up, `running` goes back to `waiting` with one more try. After three tries it's `dropped`, and main gets one plain line without a model ("I lost track of …").
- Running a wake twice is safe: the turn can only talk and read. Anything that acts needs a new OK, and the turn counts as one that read outside text, so it saves no skills and writes no files.
- A wake older than a day doesn't get a model turn. It becomes a short note in the chat.
- `to: task_…` wakes a sub-chat: it goes on with its loop (section 6).

**Who adds wakes.**

| Event | Today | With the queue |
|---|---|---|
| An OK in chat (MCP, browser) | `_carry_on` starts `think` in memory | The proposal adds an `approval` wake when its action ends |
| A chat command approved | Missing (being fixed now) | The same path, with nothing per tool |
| You hand the browser back | `_carry_on(sign_in_handback=…)` waits in memory | The browser adds a `handback` wake |
| A sub-chat ends | Nothing | `task_end` to its parent |
| A sub-chat asks something | Nothing | `task_question` to its parent |
| A sub-chat's approval answered | In-memory future | `approval` to the task |
| A time comes | `schedule.py` fires reminders and tasks | A `schedule.py` item of kind `wake` adds a `timer` wake |
| The server restarted under a sub-chat | The task fails, silently | `restart` to its parent |

**How `_carry_on` moves.** Its body becomes the runner's `approval` and `handback` cases, unchanged. Its callers add a wake instead. Proposals carry where they came from in the `resume` dict they already save: `{ "chat", "asked", "brain", "kept" }`. When a proposal's action ends, or it's denied or expires, the proposal store adds the wake itself. So every tool that asks for an OK wakes June, with nothing to wire per tool. That is the fix for the stall, and it survives a restart.

The session fixing the stall now changes `_carry_on` and adds `june trace`. Step 1 of the build plan lands after it and keeps its trace lines.

## 4. Which brain

| Agent | When | Who decides |
|---|---|---|
| `local` | The default | June |
| `claude` | The model at home does it badly: long documents, code past a short script, careful reasoning over many parts, or a local sub-chat that failed at it | June, within privacy |
| `claude_hard` | The hardest work: a large code change, a long analysis | You approve each one, with its token cap shown (see open questions) |
| `research` | The open web | June, under 0.11's `research.run` rule |

On a server that runs on Claude there is no model at home: the default is `claude`.

**Going up a brain.** A local sub-chat that fails for its own reasons (not the model being down, not privacy, not you stopping it), or uses all its rounds, isn't moved to Claude by itself. June offers to run it again on `claude`, and it starts when you say yes. Reason: going to the cloud is your call, and a failed local try is the clearest sign it's needed.

**What a cloud sub-chat may be handed.** `privacy.py` and `withheld_for` already decide what Claude sees in chat. For a sub-chat:

1. Only the brief crosses from the chat. Tasks get no chat history at all.
2. `cloud: never`: no cloud agent (`agents()` already says not ready). `cloud: ask`: starting it is a consent card that shows the brief word for word. `cloud: allowed`: it starts, unless rule 4 applies.
3. The brief is checked like a message: `privacy.touches(brief)` and `touches_spaces(brief)`. A hit refuses the cloud agent, and June is told to start it at home or leave that out.
4. A word list can't catch a paraphrase. So the turn notes which kept-home categories entered its prompt (`turn["held"]`: the categories of pages recalled, mail, Messages and calendar the tools read, photos). If any of them is kept home from Claude, the brief goes on a consent card even with `cloud: allowed`. Reason: June may have put what she read into her own words, and only you can tell.
5. Inside, the sub-chat follows today's rules: pages and skills shielded by `withheld_for`, tools refusing kept-home sources, `_tightened` before each step. `kept` is saved with the task, so this holds after a restart.
6. Coming back: a report from a cloud sub-chat may go to any parent. A report from a local sub-chat goes to a cloud parent (a Claude server, a Claude reply) only if its `held` has nothing that brain keeps home. Otherwise June says it's done and that the report stays home: open the task.

## 5. One GPU

Today chat, calls and Desk tasks hit the model at home at the same time, and only the worker steps aside.

**Decision: one gate in front of the GPU box**, `gpu.py`: `async with gpu.turn(lane)` around every `LocalModel` call. One call at a time by default (`[gpu] slots = 1`; a model server with parallel slots can set more). Lanes, first first:

1. **Calls.** Talking can't wait.
2. **Chat.** Your messages and wake turns.
3. **Sub-chats and Desk tasks.** One round at a time, taking turns between tasks, so one long task doesn't hold the others.
4. **The worker.** It already steps aside; it now waits on the gate too.

**Cutting in.** A call or chat turn that arrives cuts a sub-chat's model call under way, as the worker's are cut today (close the stream), and the round runs again later. Only the model call is cut, never a tool. A round cut three times runs uncut the next time. Reason: you waiting is worse than a redone round, and a task must still finish while you chat a lot.

**Cloud sub-chats** skip the gate, and no longer count as busy for the worker: `_interactive()` counts only tasks on the model at home.

## 6. Approvals inside a sub-chat

**Decision: each approval is a proposal** (0.10's shape: the `approval` event carries `proposal_id`), with `task_id`. One proposal, in three places:

- the sub-chat's events, as today;
- a card in its parent chat, under the link to the task, so you see it where you talk to June;
- a `needs_you` notification.

Answering anywhere answers it, since a proposal is decided once.

**How the answer gets back.** The decision adds an `approval` wake to the task. While the server is up, that resolves the waiting future, as today. After a restart, the task goes on from its saved messages (step 5 of the plan) instead of failing. June in the parent chat is not woken for it: no model turn only to say "it's waiting".

**A question, not an OK.** When a sub-chat needs facts or a choice, it calls `ask(question)`. The task goes `needs_you` with a `question` event, and its parent gets a `task_question` wake. June asks you in her own words. Your answer reaches the task as a steer: from the app (`POST /tasks/{id}/steer`), or from June's `steer_task` when you answer in chat. A sub-chat never talks to you directly. Reason: June is the one you talk to.

A 0.10 grant with `scope: task` made for a sub-chat's approval lasts until that sub-chat ends.

## 7. Limits

| Limit | Default | When it's hit |
|---|---|---|
| Depth | 1: a sub-chat has no `start_task` | |
| Running at once | 3 (`[subchats] most_running`); 1 on the model at home until the GPU gate lands | More wait with a step "Waiting for a turn"; past 5 waiting, `start_task` says no and June tells you |
| Started by June in a day | 20 | She asks you before the next one |
| Rounds | 30 (`MOST_TASK_ROUNDS`, as now) | Stops |
| Working time | 30 minutes, not counting waits for you or the GPU | Stops |
| Tokens, one cloud sub-chat | 200,000 on `claude`, 400,000 on `claude_hard` | Stops before the next round |
| Cloud tokens a day, all sub-chats | 1,000,000 | New cloud ones are refused; local ones still start |
| Waiting for you | 24 hours | Fails, parent woken |
| One model call | 240 seconds at home (the worker's `CALL_LIMIT`); the SDK's timeout on Claude | The round runs again once, then the task fails |

Claude tokens are counted from the API's usage (`claude.py` doesn't read it yet). At home, rounds and time are what count, since local tokens cost nothing.

**Runaway.** The same tool with the same arguments three times in a row, or five rounds with no new step, stops the task: "going in circles". Any stop happens before the next step. The task ends `failed`, its last step says why, and its parent gets `task_end`. June tells you what got done and offers to go on: a new sub-chat, with what the old one did in its brief. She never goes on by herself.

**Quiet.** Every 30 seconds the wake loop looks at working sub-chats. One with no event for 10 minutes, and not waiting for you or the GPU, has its call cut and the round run again once. Then it fails, and its parent is woken.

## 8. On the phone

| You want to | How | Contract |
|---|---|---|
| See that June started one | A link under her message, live while she writes | New (1, 3) |
| Open it | The Desk task view, events replayed | There (`GET /tasks/{id}/events`) |
| See them all | Desk, grouped by where they came from | New (1) |
| Steer it | `POST /tasks/{id}/steer` | 0.11, on paper |
| Stop it | `POST /tasks/{id}/stop` | 0.11, on paper |
| Approve a step | The card in chat, or in the task | 0.10's `proposal_id`; new (5) |
| Answer its question | Steer, or tell June in chat | New (4) |
| Talk about the result | A side thread from June's report message | 0.11 threads |
| See its budget | A line in the task view | New (2) |

**Proposed for a later `contract` pull request:**

1. `Task.parent` (`{ "thread", "message_id" }` or `{ "job" }`) and `Task.by` (`you|june`). `GET /tasks?parent=main|thr_…`.
2. `Task.brief`, and `Task.budget` `{ "rounds", "minutes", "tokens"?, "used": { "rounds", "minutes", "tokens"? } }`.
3. `Message.tasks`: `[ { "id", "title", "status" } ]`, like `Message.threads`, and a chat stream event `task {Task}` when June starts one in a reply.
4. Task event `question {"id", "text"}`. The task stays `needs_you`, and a steer answers it.
5. `Proposal.task_id`, so a sub-chat's approval card in chat names its task.
6. Notifications: `done` and `needs_you` cover a sub-chat that ends or asks. No new kind.
7. `june://tasks/<task id>` opens a task (0.11 has no link to Desk).

Apps that don't know these fields see sub-chats as ordinary Desk tasks, which they are.

## 9. The trace

`june trace` (being added by the session fixing the stall) gets lines for wakes and sub-chats:

```text
14:02:11 main       you       msg_0412
14:02:15 main       tool      start_task -> task_0031 (local, grant work, 30 rounds, 30 min)
14:02:16 task_0031  round 1   gpu wait 0.0s, 6.2s, ~1.9k tokens
14:02:22 task_0031  tool      read_file: read quotes/a.pdf
14:03:40 task_0031  round 4   cut by chat (1 of 3), runs again
14:05:02 task_0031  approval  prop_7c1e asked
14:09:30 task_0031  approval  prop_7c1e approved after 4m28s
14:12:44 task_0031  end       done, 14 rounds, 9 of 30 min, 0 cloud tokens
14:12:44 wake       wak_19a2  task_end task_0031 -> main, waiting
14:12:50 wake       wak_19a2  ran -> msg_say_0415 (local, 5.1s)
```

- `june trace task_0031` shows one sub-chat. `june trace --tree` shows each chat with its sub-chats, their status and budget used.
- Each sub-chat line has: who started it and from which message, its brain and model, the names of the categories kept home from it, each round (GPU wait, time, tokens), tools by their step line, approvals and how long they waited, steers read, budget used against its limits, how it ended and why, and the wake that reported it.
- No message text, briefs, tool arguments or tool output, unless you ask with `--text` on the server. Reason: traces get pasted into issues, and this repo is public.

On the phone, the task's event stream is the live view. The trace is the server side.

## 10. Build plan

Each step is one pull request on `server/`, with tests in `server/tests/`.

1. **`server/wake-queue`**: the durable wake queue. `_carry_on` and the browser hand-back move onto it, and every proposal wakes the chat it came from. Files: `wakes.py` (new), `state.py` (`_carry_on`, start and stop), `proposals.py` (origin in `resume`, a wake when it ends), `browser.py` (hand-back), `tests/test_wakes.py`. Done when an approved command, MCP call or browser step gets June's follow-up, also across a restart between the OK and the follow-up. Lands after the stall fix.
2. **`server/sub-chats`**: `start_task`, `check_tasks`, `steer_task` and `stop_task`; `parent`, `by`, `brief`, `grant` and `budget` (rounds, minutes) kept with the task; `task_end`, `task_question` and `restart` wakes; depth 1; one local sub-chat at a time; the hand-off rule and backstop in the prompt. Local only. Files: `brain.py` (tool definitions, the rule), `state.py` (`_use_tool`, `start_task`, `_work_on`), `tasks.py` (fields, stop, steer notes read before each round), `models.py` (fields kept out of API responses until the contract has them), `tests/test_sub_chats.py`.
3. **`server/gpu-lanes`**: the GPU gate, lanes and cutting in; the worker counts only local tasks as busy; three sub-chats at once. Files: `gpu.py` (new), `brain.py` (`LocalModel`), `state.py`, `worker.py` (`_interactive`, the gate), `tests/test_gpu.py`.
4. **`server/sub-chat-brains`**: cloud sub-chats: agent rules, brief checks, `turn["held"]`, the consent card, report shielding, Claude token usage, per-task and daily caps, runaway and quiet checks. Files: `privacy.py`, `claude.py` (usage), `state.py`, `agent_tools.py` (mark what was read), `config.py` (`[subchats]`), tests.
5. **`server/tasks-resume`**: a sub-chat's approvals as proposals with `task_id`, shown in the parent chat; each task's model messages saved; a wake to a task goes on after a restart instead of failing it. Files: `tasks.py` (saved messages), `state.py` (`_work_on` going on, approver to proposal), `proposals.py` (`task_id`), tests. After [PR 145](https://github.com/gi-os/june/pull/145).

Then a `contract` pull request with section 8's list, and the app's part in `ios/`.

## Open questions

1. **Cloud sub-chats when `cloud` is `ask`.** Recommended: a consent card with the brief word for word, each time. Or: ask once per agent and remember it, as chat does.
2. **`claude_hard`.** Recommended: you approve each one, with its token cap on the card. Or: June picks it within the daily cap.
3. **Depth.** Recommended: 1. Or: 2 for cloud sub-chats only, which don't use the GPU.
4. **Budgets.** Recommended: the defaults in section 7, all in `[subchats]` config. The daily 1,000,000 cloud tokens is the number to check against what you want to spend.
5. **Approval cards in chat.** Recommended: yes, under the link to the task. Or: only in Desk and as a notification.
6. **Out of rounds in chat.** Recommended: June hands the rest off by herself and says so in one line. Or: she asks first.
7. **The word in the app.** Recommended: keep "tasks" and Desk. Or: a new name for the ones June starts.
