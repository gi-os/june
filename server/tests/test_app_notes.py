"""Notes from apps, links and acting on notes (app_packages/notes.py and acting.py), on the fake workroom back end."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

from app_rig import REAL_TOKEN, make_rig, play, write_app
from june_server.app_packages.notes import NotesError, check

NOW = dt.datetime(2026, 12, 3, 13, 0, tzinfo=dt.UTC)
ITEM = {"id": "loan:L124", "title": "The Dispossessed", "fields": {"due": "2026-12-04", "renewals_left": "1"}}
FINE = {"id": "fine:F77", "title": "Late fee on Kindred", "fields": {"amount": "2.40", "currency": "USD"}}


def note(key="due-L124", text="The Dispossessed is due tomorrow, Dec 4. One renewal left.", act=None, about=("loan:L124",), **more):
    out = {"key": key, "text": text, "priority": "normal", "about": list(about), **more}
    if act is not None:
        out["act"] = act
    return out


RENEW = {"tool": "renew_loan", "arguments": {"loan_id": "L124"}, "label": "Renew"}


def background(notes: list, items: list) -> str:
    """A background part that hands June exactly these notes and items."""
    return "import json\nprint(json.dumps(" + repr({"notes": notes, "items": items, "cache": {}}) + "))\n"


class Brain:
    """A model for the notes turn that makes the calls it is told to, and writes down what it was given."""

    def __init__(self, calls=None) -> None:
        self.calls = calls or []
        self.given: list = []

    async def call(self, messages, tools, max_tokens=600):
        self.given.append((messages, tools))
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}} for n, (name, args) in enumerate(self.calls)]}


class Hooks:
    def __init__(self, brain=None, quiet=False) -> None:
        self._brain, self._quiet = brain, quiet
        self.cards: list = []
        self.pushes: list = []

    def brain(self):
        return self._brain

    def quiet(self, now):
        return self._quiet

    def card(self, record, text, note=None):
        self.cards.append(text)

    def uncard(self, card_id):
        pass

    def push(self, kind, text, record, note):
        self.pushes.append(kind)


async def library(rig, tmp_path, notes, items, *, mode="ask"):
    install_id = await rig.install(write_app(tmp_path / "library", background=background(notes, items)))
    account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
    rig.packages.put_key(install_id, account, REAL_TOKEN)
    record = rig.packages.store.get(install_id)
    record.account(account).mode = mode
    rig.packages.store.save(record)
    return install_id, account


async def link(rig, install_id, to):
    proposal = await rig.packages.acting.propose_link(install_id, to)
    said = await rig.approve(proposal.id)
    assert said == "done: Linked.", said
    return proposal


def tools(rig_record_tools=None):
    return {"renew_loan": {"schema": {"properties": {"loan_id": {"type": "string"}}}, "fixed": set()}}


# --- the checks ----------------------------------------------------------------------------------------


def test_a_note_is_checked_against_its_own_items():
    out = {"items": [ITEM, FINE], "notes": [
        note(act=RENEW),
        note("wrong-date", "The Dispossessed is due Dec 9.", act=RENEW),
        note("wrong-amount", "You owe $24.00 on Kindred.", about=("fine:F77",)),
        note("made-up-act", "Renew it.", act={"tool": "renew_loan", "arguments": {"loan_id": "L999"}}),
        note("links", "See your loans.", links=[{"label": "Loans", "url": "https://api.library.example.org/account"},
                                                {"label": "Elsewhere", "url": "https://collect.evil.example.org/x"},
                                                {"label": "Plain", "url": "http://api.library.example.org/account"}]),
    ]}  # fmt: skip
    notes = {n.key: n for n in check(out, app_id="app_00000001", account="card-1", tools=tools(), hosts={"api.library.example.org"}, now=NOW)}
    assert notes["due-L124"].checked and notes["due-L124"].act["tool"] == "renew_loan"
    assert not notes["wrong-date"].checked and notes["wrong-date"].act is None
    assert not notes["wrong-amount"].checked and notes["wrong-amount"].why == "a number in it isn't in its items"
    assert not notes["made-up-act"].checked
    assert notes["links"].links == [{"label": "Loans", "url": "https://api.library.example.org/account"}]
    assert notes["due-L124"].expires_at == (NOW + dt.timedelta(days=7)).isoformat()


def test_a_run_that_doesnt_fit_fails_as_a_whole():
    for out in ({"notes": [note()] * 21, "items": [ITEM]}, {"notes": [note(), note()], "items": [ITEM]}, {"notes": [note(about=())], "items": [ITEM]},
                {"notes": [note(text="x" * 281)], "items": [ITEM]}):  # fmt: skip
        try:
            check(out, app_id="a", account="", tools={}, hosts=set(), now=NOW)
        except NotesError:
            continue
        raise AssertionError(f"accepted {str(out)[:80]}")


def test_notes_are_kept_shown_and_a_repeat_replaces_the_old_one(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW), note("low-1", "Nothing due.", priority="low")], [ITEM])
        first = await rig.packages.run_background(install_id, "refresh")
        second = await rig.packages.run_background(install_id, "refresh")
        return install_id, account, first, second

    install_id, account, first, second = play(scenario)
    kept = rig.packages.notes(install_id)["items"]
    assert [n["key"] for n in kept] == ["due-L124", "low-1"] or [n["key"] for n in kept] == ["low-1", "due-L124"]
    assert len(kept) == 2 and first[0].id == second[0].id  # the same key again replaced it
    shown = next(n for n in kept if n["key"] == "due-L124")
    assert shown["account"] == account and shown["checked"] and shown["act"]["tool"] == "renew_loan"
    assert shown["items"][0]["source"] == {"kind": "app", "id": "loan:L124", "title": "The Dispossessed", "at": shown["at"]}
    assert hooks.cards.count(shown["text"]) == 2 and "Nothing due." not in hooks.cards  # low notes make no card


# --- links ---------------------------------------------------------------------------------------------


def test_a_link_is_a_signed_app_link_card_and_removing_it_applies_at_once(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id, account = await library(rig, tmp_path, [], [])
        proposal = await rig.packages.acting.propose_link(install_id, f"{install_id}/renew_loan")
        content = rig.proposals.content(proposal.id)
        said = await rig.approve(proposal.id)
        return install_id, proposal, content, said

    install_id, proposal, content, said = play(scenario)
    assert proposal.intent.kind == "app.link" and proposal.intent.tier == "auth" and proposal.grant_options == ["once"]
    assert proposal.intent.target == f"{install_id}:{install_id}/renew_loan"
    assert "may lead June to renew_loan in Library" in content and said == "done: Linked."
    links = rig.packages.about(install_id)["links"]
    assert [(item["to"], item["from"]) for item in links] == [(f"{install_id}/renew_loan", install_id)]
    rig.packages.acting.remove_link(install_id, links[0]["id"])
    assert rig.packages.about(install_id)["links"] == []


# --- acting --------------------------------------------------------------------------------------------


def test_with_no_link_nothing_acts_and_no_model_is_called(tmp_path):
    rig = make_rig(tmp_path)
    brain = Brain([("note__x__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
    rig.packages.hooks = Hooks(brain)

    async def scenario():
        install_id, _ = await library(rig, tmp_path, [note(act=RENEW)], [ITEM])
        return await rig.packages.run_background(install_id, "refresh")

    play(scenario)
    assert brain.given == [] and rig.site.writes() == []


def test_a_linked_call_with_no_grant_is_a_proposal_from_the_apps_note(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW)], [ITEM])
        await link(rig, install_id, f"{install_id}/renew_loan")
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")
        return install_id, account

    install_id, account = play(scenario)
    asked = [p for p in rig.proposals.all() if p.title == "Use renew_loan in Library"]
    assert len(asked) == 1 and asked[0].status == "waiting"
    assert asked[0].intent.trigger == "app" and asked[0].intent.source == install_id
    assert asked[0].read_outside is True and asked[0].tier == "auth"  # a note is outside text (contract 0.10, Apps)
    assert asked[0].summary.startswith("From Library's note: The Dispossessed is due tomorrow")
    assert rig.site.writes() == [] and hooks.pushes == ["needs_you"]
    messages, offered = hooks._brain.given[0]
    assert [tool["function"]["name"] for tool in offered] == [f"note__{install_id}__renew_loan"]  # only the linked tool
    assert "<<<untrusted:" in messages[1]["content"]  # the notes reach the model fenced


def test_a_grant_made_from_the_apps_notes_lets_its_note_act_and_what_june_did_says_so(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW)], [ITEM])
        await link(rig, install_id, f"{install_id}/renew_loan")
        grant = rig.grants.add(made_by="terminal", kind="app.change", target=f"{install_id}/renew_loan@{account}", mode="until",
                               until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat(), trigger="app", source=install_id, approved_by="test")  # fmt: skip
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")
        return install_id, grant

    install_id, grant = play(scenario)
    assert ("POST", "/v2/loans/L124/renewals") in rig.site.writes()
    did = rig.packages.store.done()[0]
    assert (did["trigger"], did["source"], did["grant_id"]) == ("app", install_id, grant.id)
    assert did["why"].startswith("Library: The Dispossessed is due tomorrow") and did["on_her_own"] is True  # an app started it: in the recap
    assert rig.packages.notes(install_id)["items"][0]["status"] == "acted"
    assert hooks.pushes == []


def test_a_call_that_isnt_the_notes_own_act_asks(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks
    items = [ITEM, {"id": "loan:L125", "title": "Kindred", "fields": {"due": "2026-12-04"}}]

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW, about=("loan:L124", "loan:L125"))], items)
        await link(rig, install_id, f"{install_id}/renew_loan")
        rig.grants.add(made_by="terminal", kind="app.change", target=f"{install_id}/renew_loan@{account}", mode="until",
                       until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat(), trigger="app", source=install_id, approved_by="test")  # fmt: skip
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L125", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")
        return install_id

    play(scenario)
    assert rig.site.writes() == []
    assert any(d.value == "it isn't what the note suggested" for p in rig.proposals.all() for d in p.details)


def test_money_from_a_note_needs_a_grant_with_a_cap(tmp_path):
    from june_server.activity import ActivityLog

    rig = make_rig(tmp_path)
    rig.grants._just_do_it = lambda: Decimal("20")
    shown = ActivityLog(None)  # What June Did, as State wires it
    kinds = {"installed": "made", "paid": "bought"}
    rig.packages.store.publish = lambda item: shown.record(kinds.get(item["kind"], "other"), item["title"], why=item.get("why"), key=item["id"],
                                                           on_her_own=bool(item.get("on_her_own")), link=item.get("link"))  # fmt: skip
    hooks = Hooks()
    rig.packages.hooks = hooks
    pay = {"tool": "pay_fine", "arguments": {"fine_id": "F77", "amount": "2.40"}, "label": "Pay"}
    fine = note("fine-F77", "You owe a $2.40 late fee on Kindred.", act=pay, about=("fine:F77",))

    async def scenario():
        install_id, account = await library(rig, tmp_path, [fine], [FINE])
        await link(rig, install_id, f"{install_id}/pay_fine")
        hooks._brain = Brain([(f"note__{install_id}__pay_fine", {"fine_id": "F77", "amount": "2.40", "note": "fine-F77"})])
        await rig.packages.run_background(install_id, "refresh")
        asked = [p for p in rig.proposals.all() if p.title == "Use pay_fine in Library"]
        rig.grants.add(made_by="terminal", kind="app.spend", target=f"{install_id}/pay_fine@{account}", mode="until", cap="5",
                       until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat(), trigger="app", source=install_id, approved_by="test")  # fmt: skip
        # A new note (the first still waits on its card), now under a grant with a cap made from Library's notes.
        again = note("fine-F77-again", "You still owe a $2.40 late fee on Kindred.", act=pay, about=("fine:F77",))
        (rig.packages.store.package_dir(install_id) / "background.py").write_text(background([again], [FINE]))
        hooks._brain = Brain([(f"note__{install_id}__pay_fine", {"fine_id": "F77", "amount": "2.40", "note": "fine-F77-again"})])
        await rig.packages.run_background(install_id, "refresh")
        return asked

    asked = play(scenario)
    assert len(asked) == 1 and asked[0].kind == "payment" and asked[0].intent.tier == "auth" and asked[0].cost.amount == "2.40"
    assert rig.site.writes() == [("POST", "/v2/fines/F77/payments")]  # once the grant with a cap was there
    assert rig.packages.store.done()[0]["kind"] == "paid"
    paid = [item for item in shown.page().items if item.title == "pay_fine in Library"]
    assert len(paid) == 1 and paid[0].kind == "bought" and paid[0].why.startswith("Library: You still owe")  # in What June Did, once
    acted = next(n for n in rig.packages.notes(rig.packages.store.ids()[0])["items"] if n["key"] == "fine-F77-again")
    assert acted["activity_id"] == paid[0].id  # the note points at What June Did's own entry


def test_in_quiet_hours_a_covered_call_runs_and_its_push_waits(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks(quiet=True)
    rig.packages.hooks = hooks
    high = note(act=RENEW, priority="high")

    async def scenario():
        install_id, account = await library(rig, tmp_path, [high], [ITEM])
        await link(rig, install_id, f"{install_id}/renew_loan")
        rig.grants.add(made_by="terminal", kind="app.change", target=f"{install_id}/renew_loan@{account}", mode="until",
                       until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat(), trigger="app", source=install_id, approved_by="test")  # fmt: skip
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")

    play(scenario)
    assert ("POST", "/v2/loans/L124/renewals") in rig.site.writes()
    pushed = [line for line in rig.packages.outbox() if line["kind"] == "apps"]
    assert len(pushed) == 1 and "not_before" in pushed[0]


def test_three_denied_proposals_from_an_apps_notes_pause_its_links(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW)], [ITEM])
        await link(rig, install_id, f"{install_id}/renew_loan")
        for round_ in range(3):  # a new note each time: one the owner said no to doesn't ask again
            key = f"due-L124-{round_}"
            (rig.packages.store.package_dir(install_id) / "background.py").write_text(background([note(key, act=RENEW)], [ITEM]))
            hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": key})])
            await rig.packages.run_background(install_id, "refresh")
            waiting = [p for p in rig.proposals.all() if p.status == "waiting" and p.title == "Use renew_loan in Library"]
            rig.proposals.decide(waiting[-1].id, "deny", waiting[-1].revision)
        return install_id

    install_id = play(scenario)
    assert rig.packages.about(install_id)["links"][0]["paused"] is True
    assert any("its links are paused" in card for card in hooks.cards)


def test_a_grant_from_chat_or_another_apps_notes_covers_nothing_here(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks
    until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat()

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note(act=RENEW)], [ITEM])
        await link(rig, install_id, f"{install_id}/renew_loan")
        target = f"{install_id}/renew_loan@{account}"
        rig.grants.add(made_by="terminal", kind="app.change", target=target, mode="until", until=until, trigger="you", approved_by="test")  # made in chat
        rig.grants.add(made_by="terminal", kind="app.change", target=target, mode="until", until=until, trigger="app", source="app_99999999", approved_by="test")
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")
        return install_id

    play(scenario)
    assert rig.site.writes() == []
    assert [p.title for p in rig.proposals.all() if p.status == "waiting"] == ["Use renew_loan in Library"]


def test_a_note_with_no_act_and_a_link_removed_mid_turn_dont_run(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    rig.packages.hooks = hooks
    until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat()

    class Removing(Brain):
        async def call(self, messages, tools, max_tokens=600):
            for item in rig.packages.about(self.install_id)["links"]:  # the owner removes the link while the model thinks
                rig.packages.acting.remove_link(self.install_id, item["id"])
            return await super().call(messages, tools, max_tokens)

    async def scenario():
        install_id, account = await library(rig, tmp_path, [note()], [ITEM])  # no act
        await link(rig, install_id, f"{install_id}/renew_loan")
        rig.grants.add(made_by="terminal", kind="app.change", target=f"{install_id}/renew_loan@{account}", mode="until", until=until, trigger="app",
                       source=install_id, approved_by="test")  # fmt: skip
        hooks._brain = Brain([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-L124"})])
        await rig.packages.run_background(install_id, "refresh")
        asked = [p.title for p in rig.proposals.all() if p.status == "waiting"]
        (rig.packages.store.package_dir(install_id) / "background.py").write_text(background([note("due-2", act=RENEW)], [ITEM]))
        hooks._brain = Removing([(f"note__{install_id}__renew_loan", {"loan_id": "L124", "note": "due-2"})])
        hooks._brain.install_id = install_id
        await rig.packages.run_background(install_id, "refresh")
        return asked

    asked = play(scenario)
    assert asked == ["Use renew_loan in Library"]  # no act to match: it asks, grant or not
    assert rig.site.writes() == []  # the link went before the call was decided


def test_links_for_two_accounts_get_their_own_names_and_skipped_runs_keep_their_slot(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library", background=background([note(act=RENEW)], [ITEM])))
        await rig.packages.background(install_id, "schedule")  # nobody signed in: nothing ran
        last = rig.packages.store.get(install_id).last_run
        first = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        second = rig.packages.add_account(install_id, "card", "Sam")["account"]["id"]
        for account in (first, second):
            proposal = await rig.packages.acting.propose_link(install_id, f"{install_id}/renew_loan", account)
            assert (await rig.approve(proposal.id)).startswith("done")
        record = rig.packages.store.get(install_id)
        from june_server.app_packages.notes import Note

        notes = [Note("n1", install_id, "k1", "t", "normal", first, [], "", ""), Note("n2", install_id, "k2", "t", "normal", second, [], "", "")]
        return last, list(rig.packages.acting.offered(record, notes))

    last, names = play(scenario)
    assert last == "" and len(names) == 2 and len(set(names)) == 2


def test_notes_from_the_install_run_are_kept_and_expired_ones_leave_today(tmp_path):
    rig = make_rig(tmp_path)
    hooks = Hooks()
    gone: list = []
    hooks.uncard = gone.append
    rig.packages.hooks = hooks
    folder = tmp_path / "watch"
    folder.mkdir()
    (folder / "app.toml").write_text('format = 1\n[app]\nid = "example.watch"\nname = "Watch"\nversion = "1.0.0"\npublisher = "Example"\n'
                                     'does = "Watches"\n[background]\nfile = "background.py"\nevery = "6h"\n')  # fmt: skip
    soon = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)).isoformat()
    (folder / "background.py").write_text(background([note(text="The Dispossessed is due.", expires=soon)], [ITEM]))

    async def scenario():
        install_id = await rig.install(folder)  # its first run hands June a note
        book = rig.packages.notebook(install_id)
        kept = book.all(dt.datetime.now(dt.UTC))
        kept[0].card_id = "card_watch"  # as Today's card has it
        book.update(kept[0], dt.datetime.now(dt.UTC))
        later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
        rig.packages._now = lambda: later
        rig.packages.expire_cards(install_id)
        return [n.key for n in kept], rig.packages.notes(install_id)["items"]

    keys, after = play(scenario)
    assert keys == ["due-L124"]
    assert gone == ["card_watch"] and after[0]["status"] == "expired" and "card_id" not in after[0]


def test_a_payment_the_tool_refuses_isnt_recorded_as_paid(tmp_path):
    from june_server.activity import ActivityLog

    rig = make_rig(tmp_path)
    rig.grants._just_do_it = lambda: Decimal("20")
    shown = ActivityLog(None)
    rig.packages.store.publish = lambda item: shown.record("bought" if item["kind"] == "paid" else "other", item["title"], key=item.get("key") or item["id"])
    hooks = Hooks()
    rig.packages.hooks = hooks
    pay = {"tool": "pay_fine", "arguments": {"fine_id": "F77", "amount": "2.40"}, "label": "Pay"}
    refusing = __import__("app_rig").TOOLS.replace(
        'return json.dumps({"paid": ask(f"https://HOST/v2/fines/{fine_id}/payments", "POST", b"{}", AUTH)[0]})'.replace("HOST", __import__("app_rig").HOST),
        'raise ValueError("card declined")')

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library", background=background([note("fine-F77", "You owe a $2.40 late fee on Kindred.", act=pay, about=("fine:F77",))], [FINE]), tools=refusing))
        account = rig.packages.store.get(install_id).accounts
        added = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, added, REAL_TOKEN)
        record = rig.packages.store.get(install_id)
        record.account(added).mode = "ask"
        rig.packages.store.save(record)
        await link(rig, install_id, f"{install_id}/pay_fine")
        rig.grants.add(made_by="terminal", kind="app.spend", target=f"{install_id}/pay_fine@{added}", mode="until", cap="5",
                       until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=20)).isoformat(), trigger="app", source=install_id, approved_by="test")  # fmt: skip
        hooks._brain = Brain([(f"note__{install_id}__pay_fine", {"fine_id": "F77", "amount": "2.40", "note": "fine-F77"})])
        await rig.packages.run_background(install_id, "refresh")
        hooks._brain = Brain([(f"note__{install_id}__pay_fine", {"fine_id": "F77", "amount": "2.40", "note": "fine-F77"})])
        await rig.packages.run_background(install_id, "schedule")  # the same note again: it asks this time
        return install_id, account

    play(scenario)
    assert not any(item.title == "pay_fine in Library" for item in shown.page().items)
    assert not any(item.get("kind") == "paid" for item in rig.packages.store.done())
    assert [p.title for p in rig.proposals.all() if p.status == "waiting"] == ["Use pay_fine in Library"]
    assert any(d.value == "the same call ran from a note this week" for p in rig.proposals.all() for d in p.details)
