# Jobs

What June will do on her own, and when, as one list you can read and change. One scheduler, [`schedule.py`](../src/june_server/schedule.py); [`jobs.py`](../src/june_server/jobs.py) is the layer on top of it (contract 0.11, "Jobs"). A job has an owner (`by`: you or June), a trigger (`at` and `repeat`), a prompt (a task's instructions), grants, and a budget. Every way of making or changing one goes through the gate.

## What's a job

- A reminder or a Desk task in the schedule, once or on a repeat. Its id is `job_<hex>` for the item `sch_<hex>`; grants and the gate's log use the item id (`sch_…`) as the job's `source`.
- June's check-ins (`job_checkins`): listed, can be paused, can't be changed or deleted (`can_change`/`can_delete` are `false`).
- An app's background part (`job_app_<app id>`, kind `app`, with `app_id`): listed for each installed app that has one, for reading only. Its pause is the app's (`PATCH /apps/{id}`, which has its own approval for resuming an app June paused), so a change, run or delete here is a 409 that says so. It has no `next_at` and no `last`, and its runs are in the app's own log.
- The nightly work (`job_nightly`, kind `nightly`): listed once a night has run, for reading only. It runs from the home computer's own scheduler, not from the server, so it has no time, run or pause here.
- Not built: pausing and running those two through Jobs. It touches the signed proposal path of apps and needs the security reviewer first.

## The routes

All hidden from the schema until contract 0.11 is on `main` (`routes/jobs.py`).

| Route | What |
|---|---|
| `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/runs` | The list (soonest first, paused last), one job, its runs (30 days, newest first, `before` and `limit`) |
| `PATCH /jobs/{id}` | `paused`, `at`, `repeat`, `prompt`, and `budget` (ahead of the contract). Answers `{ "job", "proposal"? }` |
| `POST /jobs/{id}/run` | Run now, as if its time had come. `409` while it runs, over budget, or while June is paused |
| `DELETE /jobs/{id}` | Takes it off the schedule and ends its grants |
| `POST /jobs` | Make one (ahead of the contract, which makes jobs in chat). `201` with the job, or `202` with a proposal. Described only here for now: `docs/api.md` (Jobs) does not list it |
| `POST /jobs/{id}/stop` | Pauses it, ends its grants, and ends a Desk task of it that is waiting or working (below). Described only here for now: `docs/api.md` (Jobs) does not list it |

Stopping or removing a job ends a Desk task it started that is waiting or working, before its next step: an OK it waits for is let go, and the task ends as failed, "Stopped with its job". A command it is running ends with it (the command and what it started, #433). A step that is not a command and is already under way may still finish.

## The gate

| Action | Gate kind | What happens |
|---|---|---|
| Make | `job.create` | You, watching: goes ahead. **A chat that has read outside text, or a change June asks for: a proposal**, nothing scheduled until you approve it. A run nobody watches follows Just do it (`job.create` is allowed today) and shows in What June Did as June's own |
| Pause, resume, stop | `job.change` | At once: they only make June do less |
| New time, repeat, prompt, budget | `job.change` | At once on a job that `tells` or `asks` when you ask. On a job that `acts` (it has grants), or when June asks: a proposal, always. Its content is the job as it will be. Tier `auth` when any of its grants was signed with `auth`, `tap` otherwise. Never a grant (`once` only). It applies only if the job is as it was when the proposal was made |
| Remove | `job.cancel` | At once, with your tap |

While June is paused the gate refuses all of these. If the owner's policy says `ask` for one of them, your own tap in the app is the OK; for a run nobody is watching, or a conversation that read outside text, pause, stop and remove answer `409` ("This needs your OK first") and change nothing, rather than reporting success.

The `remind_me` and `schedule_task` tools June uses in chat are as they were: they refuse after outside text was read in the same turn, and after outside text that was only in the prompt (a recalled fact) they set the job and mark it to carry the taint (`taint.py`; `test_activity.py` pins this). They don't go through `Jobs.create`. Changing that is the owner's call.

A task made with no `agent` runs on the first model that is ready (so a Claude-only server gets Claude); a named model that the server doesn't have is `422`. Moving a weekday job to a weekend puts it on the next weekday, and what is approved is that moved time. A change proposal doesn't apply if the job's grants changed after it was made. Run now is refused while a run waits for an OK, and after privacy settings got stricter for a task Claude wrote. A one-time job that has fired is off the list, but its runs are still at `GET /jobs/{id}/runs`.

## Budget

Per job, `per_day` (24 for a reminder, 6 for a task) and `total` (none unless set). A run over `per_day` is skipped, says so in its run (`skipped`, "Over its budget for today"), and the repeat moves on. The run that reaches `total` pauses the job. Run now is held to the same budget.

## Runs and What June Did

Runs are in `jobs.json`, 100 per job at most, 30 days. A run of a Desk task shows as the task is now (`running`, `done`, `failed`, `asked`). Making, changing, pausing, stopping and removing a job are written to What June Did (`state.activity`, the way `changes.py` writes the rest), with `on_her_own` when June did it and a link `june://jobs/<id>`. Undo is the schedule's own: a job made is cancelled, a job removed is put back.

## Not built

- A run's `activity_ids` (what a Desk task changed).
