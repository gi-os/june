# How much June does on her own

You set it per group of actions: **Ask me**, **Just do it** or **Never** (contract 0.10, "Autonomy"). The app shows the groups from `GET /settings/autonomy` and changes them with `PATCH`. The groups, where each one starts, and the floor some of them have (the loosest choice allowed) are in the contract; the code is `server/src/june_server/autonomy.py`.

## Stricter at once, looser by approval

- A change that makes June do less applies at once: a stricter choice, a lower cap, a lower or cleared Just do it limit, signed only on.
- A change that makes her do more comes back as a `policy.change` proposal (tier `auth`, so it is signed with Face ID) and applies when you approve it. One proposal waits at a time. Asking for something else replaces it, and it keeps what it still held that the new change doesn't touch.
- A change that mixes both applies the stricter part and waits on the rest.
- June can't change any of this. She has no tool for it, and `policy.change` and `device.add` are kinds the gate always refuses her. Only an `app` device can `PATCH`; a `read` or `mcp` token is refused.

## How a group decides

For a kind in a group, the gate's answer is the group's choice, under the group's floor. Floors: commands, sending as you, money, sign-ins and new connectors or skills can't be Just do it. After that, **Just do it still asks when the conversation has read outside text** and the action could carry something out or leave something behind: typing, submitting or downloading on a site, a command, a connector call, an address June composed herself, a calendar or app write, or a write to her memory, skills or files.

## Settings and the policy file

`<data_dir>/autonomy.json` holds the choices and your own money limits. `<data_dir>/sentinel.json`, the Sentinel's policy file, still exists and still holds the pause, rate limits, rules and the kinds that belong to no group. The settings win:

- For a kind in a group, a verdict, profile or rule in the file counts only when it is **stricter** than the group's choice. A looser one is ignored.
- A cap in the file can only lower the one in the settings.
- A server that already has a policy file keeps what it had. The first time the settings open, each group takes the strictest of what its kinds were set to (and a `strict` profile), the caps and the Just do it limit move over, those entries come out of the file, and the file as it was stays next to it as `sentinel.json.before-autonomy`. Rules and limits stay in the file. A group takes the strictest of its kinds, so a kind can only get stricter this way.
- Changing a group in the app also takes that group's entries out of the file, so what the app shows is what holds.
- `june doctor` lists anything in the file that the settings override or that makes them stricter.
- Going back to 0.6.0 or earlier: 0.6.0 doesn't read `autonomy.json`, so the profile, caps and verdicts come back only if `sentinel.json.before-autonomy` is put back as `sentinel.json` first, and what you changed under Autonomy since is not carried back. `june doctor` shows a "Rollback" line on a server that has the kept file. The steps are in `server/docs/deploy.md`.

## Money

`per_day` and `per_purchase` cap all spending, approved or not (`403 over_limit`). They start from `[actions] daily_spending_cap` and `per_purchase_cap`; a limit you set in the app is kept in `autonomy.json` and wins over the config. Clearing it goes back to the config's cap, which is looser, so it needs Face ID. `just_do_it` is the most grants may spend in a day without asking you: without it a grant for money is refused (`422`). Spending is never Just do it as a group. Amounts are in `[actions] currency` (`USD` unless set).

## Signed only

Turning it on needs an `app` device that signs (`409` otherwise), and applies at once. Turning it off is a `policy.change`.

## Daily budgets on a cloud brain

When June runs on Claude, chat, Desk tasks and calls each have a daily token budget: `[budgets] chat_daily_tokens`, `tasks_daily_tokens`, `calls_daily_tokens` (defaults 400,000, 1,000,000 and 150,000; 0 turns one off). Background work has its own (`[worker] cloud_daily_tokens`). A budget that is used up refuses the next call and says when it resets (local midnight). `june doctor` shows what was used today. On a model at home nothing is counted.

## Drafts in your mail, and sending

- **Save drafts to your mail** (`drafts`, starts at Just do it, stays home): `POST /drafts/{id}/save` puts an email draft in the Drafts folder of the first mail account (June doesn't track which account a reply came from yet). Your own tap is the approval. June on her own (`draft` with `save_to_mail`) follows the group, and after outside text she asks, so nothing is filed. A pause or Never stops your tap too. Saving again replaces June's earlier copy; `DELETE /drafts/{id}/save` takes it out (it is not behind What June Did yet, which this server doesn't have). June never reads the folder back.
- **Sending mail** is its own switch, `send_mail`, off until you turn it on. Off, `POST /drafts/{id}/send` on an email is `409 switched_off` and the gate refuses `mail.send`. Turning it on is a `policy.change`; off applies at once. On, each mail is still a signed `mail.send` proposal with the whole message, approved once. No setting makes it Just do it. Delivery itself (SMTP) isn't built: an approved send on a real server still says "Not sent" until it is.

## Kinds from the phone and the notes

The phone's own Reminders app (`reminders.add`, `reminders.done`) is in the Reminders group, and `research.run` in Browse and click, as the contract names. `pinned.write` always asks and belongs to no group. `push.send` (a notification to the owner's own phone) is in no group: it leaves nothing the owner's devices don't already have, and a group would make every one ask. A test lists every kind that acts and fails when a new one is neither in a group nor named as left out.

## Not built yet (contract 0.11)

`app.remove`, `job.change`, `app.install` and `app.link` in their groups; app tools "not in any group"; the Drafts folder of the account a reply came from; and `money.saved_card` with `issuer` (shown from the config's `pay_with_saved_card`, read only, `422` to change). Delivery of mail (SMTP) and Undo for a saved draft in What June Did are not built either.
