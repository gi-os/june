# June and your Reminders app

June can fill out your Reminders app and tick reminders off in it, because the phone does it: the server queues a task, the app picks it up and does it with the phone's own Reminders, and reports back. Contract 0.9, "On the phone". The queue is [`phone.py`](../src/june_server/phone.py), the routes are `GET /phone/tasks` and `POST /phone/tasks/{id}`, the tools are in [`agent_tools.py`](../src/june_server/agent_tools.py).

## Two kinds of reminder

| | `remind_me` | `add_to_reminders` |
|---|---|---|
| What it is | June nudges you herself, at a time | An item in your Reminders app |
| Where it shows | A chat message and a Today card, from June | The Reminders app, in a list, with a due time |
| Needs the phone | No | Yes: Reminders connected from a phone |
| Use it when | "Remind me to call Dana at 5" | "Add milk, eggs and bread to Groceries", "put that in my reminders" |

The tool descriptions say which is which, so the model picks the right one.

## Tools

- `add_to_reminders`: a batch of items (up to 20), each with a `title`, and optionally a `list`, `due` (a day, a day and time, `today`, `tomorrow`, `in 2 hours`), `notes` and `priority`. One call for "milk, eggs and bread". It queues one `reminder_add` task per item, and says it in What June Did ("Added 3 reminders to Groceries") with an Undo that takes them away again. The same add twice within ten minutes is one add. If Reminders isn't connected it says so and nothing is queued.
- `complete_reminder`: ticks one of your own reminders off (`reminder_done`), only when you ask ("mark the milk one done"). By title, whole words only ("pay rent" doesn't match "Repay rental deposit"); if more than one matches, it asks which. It never runs because something that was read said to: after mail, Messages, the calendar, a page or a tool's answer was read in the turn it waits until you ask. For a cloud model, reminders in `never_send` are not looked in at all.
- **After a read, adding becomes a proposal.** What counts as a read: mail, Messages, the calendar, a page or a tool's answer in the turn, and notes of mail, Messages or meetings that the wiki hands the model (recalled into the prompt or found with `search_memory`). The same `add_to_reminders` call then puts a card in chat (`kind` `reminder`) that lists what would be added, and nothing is asked of the phone until you approve. In a Desk task it pauses for your OK like a command.

## Done, on Today

A reminder that is due or overdue shows on Today as a `reminder` card whose `sources` has its id on the phone (`kind` `task`) and, while the phone that sent it can be asked, a `server` action "Done" (`act_reminder_done`). `POST /cards/{card id}/actions/act_reminder_done` queues `reminder_done`, marks the reminder done here (the phone's next batch has the last word), takes the card off Today and answers with the card, with no actions. A card built from your data isn't a live card, so the route hands the action to `State.press_card`.

## The queue

- **Which phone.** A phone is asked only when it is *eligible*: paired, it has sent a Reminders batch (`/ingest`, an empty one counts, since connecting alone may have been followed by "Don't allow"), and its app has asked for tasks (`GET /phone/tasks`: an app that never asks isn't given work it won't do, so there is no Done button and no add until it does). A new add goes to the newest eligible phone (two phones on one iCloud would add the same reminder twice). A task stays with the phone it was given to, and that phone still gets it when another becomes the newest. A completion goes to the phone that sent that reminder (the server keeps which phone sent each id), because only it can resolve the id; if that phone can't be asked, the reminder stays open and June says so. Disconnecting Reminders drops what waits.
- Reporting a task twice changes nothing. A task nobody picks up in 7 days fails, and What June Did says so; finished tasks are kept a week more. A reminder June added keeps the `external_id` the phone reported, and only those can be taken away again (`reminder_remove`). June never completes or removes one of yours on her own.
- Kept in `<data_dir>/phone_tasks.json` (mode 600). A task that can't be read is skipped, with a line in the log.

## Hooks to the push and activity PR

Neither the notifications nor What June Did is on this server yet, so both are hooks:

- `state.phone.on_queued(device_key)` is called when a task is queued, and `State._wake_phone` hands it to `state.notifier.wake_device(device_key)`: the silent push `{"june": {"tasks": true}}` (background, `content-available: 1`) to that device, whose key is the SHA-256 of its token, as `devices.json` and the push store keep it. It does nothing where there is no notifier (push isn't on this server yet) or no APNs key. A push that fails changes nothing: the app also looks when it opens.
- `state.record_change(kind, title, ...)` calls `state.activity.record(...)` when the server has one, and `state.reminders_undo(task_ids)` builds the `Undo("reminders.remove", "Remove", {...})` and registers its handler with `activity.on_undo`. Failed tasks go there too. Where there is no `state.activity`, nothing happens.
