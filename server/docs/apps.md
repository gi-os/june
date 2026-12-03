# Apps

Small apps June makes when you ask in chat ("make me a budget from my card spending"). June writes the app on the home server, it runs in her sandbox, and the phone draws it from a fixed set of blocks (contract 0.9, "Apps" in [docs/api.md](../../docs/api.md)).

Code: [`apps.py`](../src/june_server/apps.py) (the store, the runner, the service), [`app_models.py`](../src/june_server/app_models.py) (the blocks and the form checks), [`app_tools.py`](../src/june_server/app_tools.py) (June's tools), [`routes/apps.py`](../src/june_server/routes/apps.py).

## One app

A folder in `<data_dir>/apps/app_xxxxxxxx/`, mode 700, files mode 600:

| File | What |
|---|---|
| `app.py` | The code a model wrote. The only file the app can read. |
| `app.json` | Title, pebble, the kinds of data it may read, times, the last summary, and the fingerprint of the data its view was made from. |
| `state.json` | The app's own data (limits you set, a list you keep). It goes in on every run and comes back out; the server keeps it, the app never writes a file. |
| `view.json` | The last good view. A run that fails keeps showing it, with `problem` set. |

## A run

The server starts `app.py` in the Seatbelt sandbox ([`sandbox.app_profile`](../src/june_server/sandbox.py)): no network, no write anywhere, no read outside its own folder and the Python install, no other program, no fork, about 10 seconds, and at most 500 KB of output. Nothing of the server's environment is passed on. On a machine where the sandbox can't run, nothing runs at all.

```
in:  {"state": {...}, "data": {"money": {...}}, "today": "2026-12-02", "action": "set_limit"?, "values": {...}?}
out: {"blocks": [...], "state": {...}?, "summary": "$412 left this month"?, "message": "Saved"?}
```

Everything it prints is checked before anything is kept: each block against the contract (a bad one is dropped, at most 200, and a run where none fit fails), `state` an object under 256 KB. A run that fails keeps the last good view and the last state, and so does one whose result can't be saved: the state, the view and the metadata are replaced together or not at all. Each new file is written whole first (a full disk fails there, with the old ones untouched), then each takes its place by a rename, after a link keeps the old one; if a rename fails the old ones come back by renames, which need no free space. An answer with a `proposal` is refused for now (`ActionResult.proposal` is there for later): an app never reaches outside itself.

`data` holds only the kinds the app was made to read. Today that is `money` (`accounts` and `transactions`, the shapes of `GET /money`); a server with nothing connected yet gives it empty lists. Add a kind in `DATA_KINDS` and `State.app_data`, and nowhere else.

An app runs again by itself when the data it reads changes or the day does (a fingerprint is compared on `GET /apps/{id}`), and always on `refresh`. A run that failed isn't tried again on every look, only on `refresh` or when the data changes.

## Forms and actions

A tap or form sends `POST /apps/{id}/actions/{action_id}`. The action must be one the last good view offers (a button, a list item or a form's submit): an unknown one is a 404. One action id takes one kind of input: a tap and a form can't share it, nor two forms with different fields (or a field required in one and not the other), so a button never gets a 422 about values it can't send. The block that comes second is dropped. A form's values are checked against its fields before the app sees them, and a bad one is a `422` with `field`. The app gets only values that passed.

## Making, changing, removing

June's tools are `make_app`, `change_app`, `list_apps` and `remove_app` ([`brain.py`](../src/june_server/brain.py)). Making, changing and removing wait for your OK, the same way `run_command` does: a card in chat (a proposal that does it when approved), or an approval that pauses a Desk task. The card says what the app reads, a line about what it does, and how long the code is. It doesn't show the code: the code can only see what the card says it reads. What was approved is what is done, and an app that doesn't run once, or a change that doesn't (or that goes wrong on the way), isn't kept: the old code, view and state stay. A change is written for one version of the source: if the app was edited after it was asked, it isn't applied ("Ask again"), so an older approval can't undo a newer edit.

Each one passes the gate ([`gate.py`](../src/june_server/gate.py)) as a kind: `app.write` (making or changing one of her own apps; the contract's "Make and change her apps") and `app.remove` always ask (the owner can't loosen them), `app.read` (the list, and the code of one) only reads. After a web page, mail or an outside tool in the same turn they ask just the same, and no grant covers them (the program is June's own text). What is done is logged in the audit log like any other action.

The bundled skill [`make-an-app`](../src/june_server/bundled_skills/make-an-app/SKILL.md) tells June the protocol and the blocks, and holds the budget to start from ([`bundled_apps/budget.py`](../src/june_server/bundled_apps/budget.py): spending by category this month against limits you set with a form). A test keeps the skill's copy and the file the same.

## June builds apps on her own, too

[`app_suggestions.py`](../src/june_server/app_suggestions.py). When June sees a use for an app she makes it and offers it, and nothing is kept until you say so:

- The app is made with `status` `suggested` and one line of `why`, and runs once so it has a view to show. Its `proposal_id` points at a proposal "Keep the Budget app?" (`kind` `other`), and Today gets one card with a `link` to `june://apps/<id>` and an `approve` action (not also the generic "Waiting on you"). Approving keeps it (`ready`); denying removes it; deleting it from the phone counts as a no.
- Until it's kept it only shows its view: `POST /apps/{id}/actions/...` is `409`, and `GET` doesn't run it again when the data changes (an explicit `refresh` just shows it again).
- A change June wants to make to an app you kept is a proposal on that app (`propose_change`, "Add a groceries line?"): the app's `proposal_id` and `why` say so, nothing changes until you approve, and a change that doesn't run leaves the app as it was. Nothing proposes one by itself yet.
- **Rare.** She makes it through the gate as `app.suggest` (not while June is paused, at most 5 a day), and at most one offer is open at a time (a suggested app, or a change waiting), and an app of one kind is offered once, ever, so a denial, a deletion or a keep all mean she never asks again (`apps/suggestions.json`). The worker looks every 10 minutes at most, only when it's allowed to run (not while you are using the model, not in quiet hours), and not again the same day if the first run failed or the sandbox can't run here.
- **Local, and the data stays home.** The worker's `apps` job is the last one ([`worker.md`](worker.md)). The first trigger (Money is here and there is no app called Budget) reads the data an app would and offers the program that ships with the server: no model is asked anything, so nothing is spent on Claude, even on a server that runs on Claude. A trigger that needs a model must ask through `Worker._ask` with the categories it draws on, which a cloud brain never gets when they're on the never-send list. What runs before you approve is only a shipped program; code a model wrote waits for your OK (`make_app`).
- After a restart proposals and cards are gone, so `resume()` gives an offer that is still open its proposal and card again.

## Privacy

What an app reads and shows stays on this machine. A model gets back "made", "changed", "removed", or that a run didn't run. A cloud model hears only that: the kind of error, the line and the exit code are things the program picks, and told to a cloud model they would carry your numbers out a few bits at a time. (The model at home still hears `KeyError on line 12`: the kind of built-in error and its line, never the message.) `list_apps` gives ids, titles and what each reads (the code only for one id), never the summary.

Code written at home may hold what you told the model there, so a cloud model sees only the apps whose code a cloud model wrote, and the programs that ship with the server (`Meta.origin`: `home`, `cloud` or `shipped`). It doesn't see the others, their code or their titles (a title only an app at home has is not a collision for it, and no error holds an id), and can't change or remove them. When a change runs, who wrote the code is saved before the code is replaced, and read again after the code is read, so the new code is never shown under the old author. The origin follows the code: when the model at home rewrites a cloud app it becomes `home`. So a cloud model can write an app's code, but never sees what the app shows, and `never_send` still wins. On a Claude server the same tools run; the tests check that nothing an app showed is in anything sent to Claude.

## The sample server

`GET /apps` on the sample server has one Budget with invented numbers, `app_5a3c0b01`. It is the bundled budget run in the server's own process (the code is in this repository and the numbers are made up); the sample runner refuses any other code.

## Not covered

- An app can load only what is inside the Python install it runs on. A standard module that needs a library outside it (a Homebrew one, say `_decimal` with Homebrew's Python) falls back to the pure Python version, or fails to import.
- Memory is not capped on macOS (`RLIMIT_AS` isn't enforced there): an app that eats memory is stopped only by the 10 second limit.
- The base Apple profile also opens read access to system files everyone can read (`/usr/lib`, `/usr/share`, `/System`); the account list is denied on top of it.
- A program can still tell a cloud model one bit a try, by whether it ran. Each try needs your OK.
- Proposals from apps (spending, sending, booking) come later.
