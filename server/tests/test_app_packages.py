"""Installed apps (app_packages/packages.py): install, update and remove as approvals, modes, pauses, accounts,
and tools through the gate. On the fake workroom back end."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from app_rig import MANIFEST, REAL_TOKEN, make_rig, play, write_app

from june_server.app_packages.packages import from_owner_or_app
from june_server.errors import ApiError


def bumped(version: str, more: str = "") -> str:
    text = MANIFEST.replace('version = "1.0.0"', f'version = "{version}"')
    return text.replace("[[accounts]]", more + "[[accounts]]", 1) if more else text


def test_installing_is_an_app_install_card_signed_with_face_id_once(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "library")

    async def scenario():
        proposal = await rig.packages.propose_install(folder)
        content = rig.proposals.content(proposal.id)
        # Changing the folder after the card was made changes nothing: the copy made then is what installs.
        (folder / "view.py").write_text("print('something else')\n")
        said = await rig.approve(proposal.id)
        return proposal, content, said

    proposal, content, said = play(scenario)
    assert proposal.intent.kind == "app.install" and proposal.intent.tier == "auth" and proposal.intent.target == "example.library"
    assert proposal.grant_options == ["once"]
    assert "Not from the catalog. Says it's from Example Labs" in content and "Digest: sha256:" in content
    assert said == "done: Installed Library."
    record = rig.packages.store.by_package("example.library")
    assert record.origin == "outside" and record.mode == "ask" and set(record.pins) == {"list_loans", "search_catalog", "renew_loan", "pay_fine"}
    assert "something else" not in (rig.packages.store.package_dir(record.install_id) / "view.py").read_text()
    assert rig.packages.store.done()[0] | {"id": "", "at": ""} == {
        "id": "", "at": "", "kind": "installed", "title": "Installed Library", "detail": "Example Labs · 1.0.0", "on_her_own": False,
        "link": f"june://apps/{record.install_id}", "undo": {"label": "Remove", "args": {"id": record.install_id}}, "key": f"proposal:{proposal.id}",
    }  # fmt: skip
    assert [entry["result"] for entry in rig.audit("app.install") if entry.get("result")] == ["ok"]


def test_a_denied_install_keeps_nothing(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        proposal = await rig.packages.propose_install(write_app(tmp_path / "library"))
        rig.proposals.decide(proposal.id, "deny", proposal.revision)
        return proposal

    play(scenario)
    assert rig.packages.store.ids() == []
    assert not any((rig.packages.store.root / ".pending").iterdir())


def test_an_app_that_needs_the_workroom_isnt_offered_without_one(tmp_path):
    rig = make_rig(tmp_path, backend=False)

    async def scenario():
        await rig.packages.propose_install(write_app(tmp_path / "library"))

    with pytest.raises(ApiError) as caught:
        play(scenario)
    assert caught.value.status == 409 and "needs the workroom" in caught.value.message


def test_a_catalog_update_that_reaches_no_further_applies_by_itself_and_rolls_back(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')
        install_id = await rig.install(write_app(tmp_path / "v1", manifest=catalog_text), origin="catalog")
        newer = write_app(tmp_path / "v2", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.0.1"'))
        same = await rig.packages.update(install_id, newer, "catalog")
        wider = write_app(tmp_path / "v3", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.1.0"').replace(
            "[[accounts]]", '[[hosts]]\nhost = "images.library.example.org"\nwhy = "Covers"\n\n[[accounts]]', 1))
        asked = await rig.packages.update(install_id, wider, "catalog")
        return install_id, same, asked

    install_id, same, asked = play(scenario)
    assert same == {"done": "updated"}
    assert rig.packages.store.get(install_id).version == "1.0.1"
    assert rig.packages.store.done()[0]["title"] == "Updated Library to 1.0.1"
    assert asked["done"] == "asked"
    proposal = asked["proposal"]
    assert proposal.intent.kind == "app.install" and proposal.intent.target == install_id and proposal.intent.tier == "auth"
    assert "New: it would also reach images.library.example.org" in rig.proposals.content(proposal.id)
    assert rig.packages.store.get(install_id).version == "1.0.1"  # the old version runs until it is approved
    assert rig.packages.roll_back(install_id).version == "1.0.0"


def test_an_outside_app_always_asks_to_update(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=bumped("1.0.1")), "outside")
        said = await rig.approve(asked["proposal"].id)
        return install_id, asked, said

    install_id, asked, said = play(scenario)
    assert asked["done"] == "asked" and said == "done: Updated Library."
    assert rig.packages.store.get(install_id).version == "1.0.1"


def test_removing_takes_its_keys_and_grants_and_can_be_undone_for_a_week(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        rig.grants.add(kind="app.change", target=f"{install_id}/renew_loan@{account}", mode="until", until=(dt.datetime.now(dt.UTC) + dt.timedelta(days=5)).isoformat(),
                       trigger="you", approved_by="test")
        done = await rig.packages.remove(install_id)
        return install_id, account, done

    install_id, account, done = play(scenario)
    assert install_id not in rig.packages.store.ids()
    assert rig.packages.store.token(install_id, account) is None
    assert rig.grants.active() == []
    assert done["kind"] == "removed" and done["undo"]["label"] == "Put back" and "until" in done["undo"]


def test_less_applies_at_once_and_more_is_a_signed_policy_change(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        stricter = rig.packages.patch(install_id, {"mode": "read_only", "paused": True})
        looser = rig.packages.patch(install_id, {"mode": "ask", "paused": False})
        said = await rig.approve(looser["proposal"].id)
        rig.packages.june_pauses(install_id, "Library tried to send its key somewhere else")
        resume = rig.packages.patch(install_id, {"paused": False})
        return install_id, stricter, looser, said, resume

    install_id, stricter, looser, said, resume = play(scenario)
    assert stricter["app"]["about"]["mode"] == "read_only" and "proposal" not in stricter
    assert looser["app"]["about"]["paused"] is False  # resuming your own pause applies at once
    assert looser["proposal"].intent.kind == "policy.change" and looser["proposal"].intent.tier == "auth"
    assert looser["proposal"].intent.target == install_id and said == "done: Done."
    record = rig.packages.store.get(install_id)
    assert record.mode == "ask"
    assert record.paused and record.paused_by == "june"  # June's own pause waits for the owner's signed OK
    assert resume["proposal"].intent.kind == "policy.change"


def test_a_new_account_starts_read_only_and_allow_changes_is_a_signed_change(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        plain = rig.packages.add_account(install_id, "card", "Home")
        allowing = rig.packages.add_account(install_id, "card", "Sam's card", allow_changes=True)
        before = rig.packages.store.get(install_id).account(allowing["account"]["id"]).mode
        said = await rig.approve(allowing["proposal"].id)
        return install_id, plain, allowing, before, said

    install_id, plain, allowing, before, said = play(scenario)
    assert plain["account"] == {"id": "card-1", "kind": "card", "label": "Home", "mode": "read_only", "status": "needs_sign_in", "token_can_write": True}
    assert plain["next"] == "enter_key" and "proposal" not in plain
    assert before == "read_only"
    assert allowing["proposal"].intent.kind == "policy.change" and allowing["proposal"].intent.target == f"{install_id}@card-2"
    assert said == "done: Done."
    assert rig.packages.store.get(install_id).account("card-2").mode == "ask"


def test_tools_pass_the_gate_by_class_and_mode(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        read_only = {tool["function"]["name"] for tool in rig.packages.definitions()}
        refused = rig.packages.prepare(f"mcp__{install_id}__renew_loan", {"account": "Home", "loan_id": "L1"}, None)
        record = rig.packages.store.get(install_id)
        record.account(account).mode = "ask"
        rig.packages.store.save(record)
        asking = {tool["function"]["name"] for tool in rig.packages.definitions()}
        read = rig.packages.prepare(f"mcp__{install_id}__list_loans", {"account": "Home"}, None)
        change = rig.packages.prepare(f"mcp__{install_id}__renew_loan", {"account": "Home", "loan_id": "L1"}, None)
        spend = rig.packages.prepare(f"mcp__{install_id}__pay_fine", {"account": "Home", "fine_id": "F1", "amount": "2.40"}, None)
        verdicts = [(await rig.gate.check(p.kind, p.target, cost=p.cost)).verdict for p in (read, change, spend)]
        return install_id, read_only, refused, asking, read, change, spend, verdicts

    install_id, read_only, refused, asking, read, change, spend, verdicts = play(scenario)
    assert read_only == {f"mcp__{install_id}__list_loans", f"mcp__{install_id}__search_catalog"}  # change tools aren't offered
    assert refused == "Library is set to read only, so June can't use renew_loan."
    assert asking == read_only | {f"mcp__{install_id}__renew_loan", f"mcp__{install_id}__pay_fine"}
    assert (read.kind, read.target) == ("app.read", f"{install_id}/list_loans@card-1")
    assert (change.kind, change.tier) == ("app.change", "auth")  # no undo: Face ID
    assert (spend.kind, spend.cost, spend.currency, spend.tier) == ("app.spend", "2.40", "USD", "auth")
    assert verdicts == ["allow", "ask", "ask"]


def test_after_outside_text_a_read_with_new_words_asks_and_a_secret_is_refused(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        name = f"mcp__{install_id}__search_catalog"
        clean = rig.packages.prepare(name, {"account": "Home", "query": "Le Guin"}, None)
        turn = {"task": "t1", "owner_said": "find books by Le Guin", "tainted": "mail"}
        owner = rig.packages.prepare(name, {"account": "Home", "query": "Le Guin"}, turn)
        theirs = rig.packages.prepare(name, {"account": "Home", "query": "Sam Example account 99812"}, turn)
        card = "4111 1111 1111 1111"
        secret = rig.packages.prepare(name, {"account": "Home", "query": card}, turn)
        return clean, owner, theirs, secret

    clean, owner, theirs, secret = play(scenario)
    assert not clean.ask_anyway  # no outside text in the task: a read runs
    assert not owner.ask_anyway  # every word is the owner's: it runs with no card
    assert theirs.ask_anyway and theirs.tier == "auth"
    assert isinstance(secret, str) and "looks like a secret" in secret


def test_the_exit_rule_words():
    schema = {"properties": {"sort": {"enum": ["due", "title"]}}}
    assert from_owner_or_app({"sort": "due", "all": True}, schema, "", "")  # the schema's own values and booleans
    assert from_owner_or_app({"query": "dispossessed"}, schema, "", "The Dispossessed is due")
    assert from_owner_or_app({"query": "Le Guin", "limit": 5}, schema, "five books by Le Guin, 5 at most", "")
    assert not from_owner_or_app({"query": "Sam Example"}, schema, "find my books", "")
    assert not from_owner_or_app({"limit": 99812}, schema, "", "")


# Every word in any script and of any length must be known; what is between words is a short run of plain separators.
OWNER = "find Bibliothèque books, книги and 图书馆 hours in İstanbul, from ΜΑΪ́ΟΥ"


@pytest.mark.parametrize("query", [
    "Bibliothèque books", "BIBLIOTHÈQUE", "книги", "图书馆 hours", "books, книги", "Ｂｏｏｋｓ ＨＯＵＲＳ",  # full-width: the same words
    "İstanbul", "books in İSTANBUL",  # a letter whose case folding adds a mark
    "ΜΑΪ́ΟΥ", "μαΐου",  # an accented capital with no single letter until it is folded
])  # fmt: skip
def test_the_exit_rule_lets_the_owners_own_words_through_in_any_script(query):
    assert from_owner_or_app({"query": query}, {}, OWNER, "")


@pytest.mark.parametrize("query", [
    "Bibliothèque Exemple",  # accented Latin: a word the owner didn't write
    "Пример",  # Cyrillic
    "示例文本",  # CJK
    "books Пример 示例",  # mixed: known words around unknown ones
    "Sa mE xa mp le",  # text cut into two-letter pieces
    "a b c",  # and into single letters
    "books 7",  # one digit at a time
    "books 🙂 hours",  # a symbol between known words
    "books ---- hours",  # a long run of separators
    "books\u0301",  # a combining mark after a known word
    "\u0301books",  # and one with no letter before it
    "hours\u0308",  # a mark that makes a known word another word
    "bооks",  # Cyrillic look-alike letters inside a Latin word
])  # fmt: skip
def test_the_exit_rule_reads_every_script_and_length(query):
    assert not from_owner_or_app({"query": query}, {}, OWNER, "")


def test_the_exit_rule_reads_numbers_digit_by_digit():
    assert not from_owner_or_app({"limit": 7}, {}, OWNER, "")
    assert not from_owner_or_app({"page": 3, "query": "books"}, {}, OWNER, "")
    assert from_owner_or_app({"page": 3, "query": "books"}, {}, OWNER, '{"page": 3, "of": 9}')  # a value this app returned


# An app's answer may hold anyone's words: they are whole values to repeat, never letters or words to spell with.
ALPHABET = "The Dispossessed is due Friday. " + " ".join("abcdefghijklmnopqrstuvwxyz0123456789")
DICTIONARY = "Results: main street north south avenue house number twelve seven"


@pytest.mark.parametrize("query", [
    "1 2 E x a m p l e S t",  # an invented address, a character at a time with spaces
    "1.2.E.x.a.m.p.l.e.S.t",  # and with dots
    "seven twelve main street",  # words that are each in the answer, put together
])  # fmt: skip
def test_an_apps_answer_cant_be_spelled_with(query):
    assert not from_owner_or_app({"query": query}, {}, "what do I have out from the library", ALPHABET + " " + DICTIONARY)


def test_an_apps_answer_licenses_whole_values_only():
    answer = '{"items": [{"id": "loan:L124", "title": "The Dispossessed"}, {"id": "loan:L125", "title": "Kindred"}], "letters": ["a", "b"]}'
    owner = "renew the dispossessed"
    assert from_owner_or_app({"loan_id": "loan:L124"}, {}, owner, answer)  # an id the app returned
    assert from_owner_or_app({"title": "The Dispossessed"}, {}, owner, answer)  # a title, whole
    assert from_owner_or_app({"letter": "a"}, {}, owner, answer)  # one value is one choice (FREE_READS bounds how many)
    assert not from_owner_or_app({"loan_id": "loan:L124 urgent"}, {}, owner, answer)  # an id with one extra word
    assert not from_owner_or_app({"loan_id": "loan:L124 renew"}, {}, owner, answer)  # nor mixed with the owner's words
    assert not from_owner_or_app({"query": "a b"}, {}, owner, answer)  # nor two values joined
    assert not from_owner_or_app({"query": "loan:L124 loan:L125"}, {}, owner, answer)


def test_a_paused_app_runs_nothing_and_offers_no_tools(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        rig.packages.patch(install_id, {"paused": True})
        return install_id, await rig.packages.background(install_id), rig.packages.definitions()

    install_id, outs, tools = play(scenario)
    assert outs == [] and tools == [] and rig.site.seen == []
    assert rig.packages.prepare(f"mcp__{install_id}__list_loans", {}, None) == "Library is paused."



def test_account_labels_stay_unique_and_ids_are_never_used_again(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        first = rig.packages.add_account(install_id, "card")["account"]
        allowing = rig.packages.add_account(install_id, "card", allow_changes=True)
        rig.packages.remove_account(install_id, allowing["account"]["id"])
        third = rig.packages.add_account(install_id, "card")["account"]
        old_card = await rig.approve(allowing["proposal"].id)  # signed for the removed account: it reaches no other
        try:
            rig.packages.patch_account(install_id, third["id"], {"label": first["label"]})
            renamed = None
        except ApiError as error:
            renamed = error
        return install_id, first, allowing["account"], third, old_card, renamed

    install_id, first, second, third, old_card, renamed = play(scenario)
    assert (first["label"], second["label"]) == ("Library card", "Library card 2")
    assert third["id"] == "card-3" and third["label"] == "Library card 2"
    assert old_card == "failed: That account is gone."
    assert rig.packages.store.get(install_id).account("card-3").mode == "read_only"
    assert renamed is not None and renamed.status == 409


def test_a_call_checks_the_app_again_just_before_it_runs(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        record = rig.packages.store.get(install_id)
        record.account(account).mode = "ask"
        rig.packages.store.save(record)
        change = rig.packages.prepare(f"mcp__{install_id}__renew_loan", {"account": "Home", "loan_id": "L1"}, None)
        before = rig.packages.still(change)
        rig.packages.patch_account(install_id, account, {"mode": "read_only"})  # while its card waits
        after = rig.packages.still(change)
        rig.packages.patch(install_id, {"paused": True})
        paused = rig.packages.still(change)
        rig.packages.patch(install_id, {"paused": False})
        rig.packages.patch_account(install_id, account, {"mode": "read_only"})
        read = rig.packages.prepare(f"mcp__{install_id}__list_loans", {"account": "Home"}, None)
        await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=MANIFEST.replace('version = "1.0.0"', 'version = "1.0.1"')), "outside")
        waiting = next(p for p in rig.proposals.all() if p.title == "Update Library to 1.0.1")
        await rig.approve(waiting.id)
        return before, after, paused, rig.packages.still(read)

    before, after, paused, updated = play(scenario)
    assert before == "" and after == "Library is set to read only now" and paused == "Library is paused"
    assert updated == "Library changed since this was asked"  # its code changed while the call waited


def test_long_tool_names_and_a_tools_own_account_argument(tmp_path):
    from june_server.app_packages.packages import model_name, selector

    long = "find_every_loan_and_hold_on_every_card_in_the_house_today"
    name = model_name("app_0a1b2c3d", long)
    assert len(name) <= 64 and name != model_name("app_0a1b2c3d", long[:-1] + "x")
    assert model_name("app_0a1b2c3d", "list_loans") == "mcp__app_0a1b2c3d__list_loans"
    assert selector({"properties": {"query": {}}}) == "account"
    assert selector({"properties": {"account": {"type": "string"}}}) == "june_account"


def test_a_desk_approval_for_an_app_call_keeps_its_tier_cost_and_content(settings):
    from types import SimpleNamespace

    from june_server.state import State
    from june_server.uploads import Uploads

    state = State(settings, Uploads(settings.server.data_dir))
    run = SimpleNamespace(task=SimpleNamespace(id="task_42"))
    asked = {"id": "apr_42_1", "title": "Use pay_fine in Library", "command": "Library: pay_fine {}", "explain": "Calls pay_fine.",
             "at_least": "auth", "cost": {"amount": "2.40", "currency": "USD"}, "content": "App: Library\nTool: pay_fine\nAmount: 2.40\n"}  # fmt: skip
    state._desk_proposal(run, asked, "app.change", "", "app_0a1b2c3d/pay_fine@card-1")
    proposal = state.proposals.get("prop_apr_42_1")
    assert proposal.intent.tier == "auth" and proposal.intent.kind == "app.change" and proposal.intent.amount == "2.40"
    assert proposal.cost.amount == "2.40" and proposal.kind == "payment"
    assert state.proposals.content(proposal.id) == asked["content"]
    assert asked["proposal_id"] == proposal.id


def test_an_offered_label_wins_over_another_accounts_id():
    from june_server.app_packages.store import AccountRecord, Record

    record = Record("app_0a1b2c3d", "example.library", "Library", "1.0.0", "sha256:x", "outside", "", "",
                    accounts=[AccountRecord("card-1", "card", "card-2"), AccountRecord("card-2", "card", "Home")])  # fmt: skip
    assert record.by_label("card-2").id == "card-1" and record.by_label("Home").id == "card-2" and record.by_label("card-1").id == "card-1"


def test_a_remote_tool_server_package_isnt_installed_yet(tmp_path):
    rig = make_rig(tmp_path)
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "app.toml").write_text('format = 1\n[app]\nid = "example.notes"\nname = "Notes"\nversion = "1.0.0"\npublisher = "Example"\n'
                                     'does = "Notes"\n[tools]\nurl = "https://mcp.notes.example.org/mcp"\n')  # fmt: skip
    with pytest.raises(ApiError) as caught:
        play(lambda: rig.packages.propose_install(folder))
    assert caught.value.status == 409 and "connector" in caught.value.message


def test_an_update_draws_the_new_page_and_holds_a_tool_that_says_something_new_until_its_card(tmp_path):
    rig = make_rig(tmp_path)
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1", manifest=catalog_text), origin="catalog")
        from app_rig import TOOLS, VIEW

        newer = write_app(tmp_path / "v2", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.0.1"'),
                          view=VIEW.replace('"Loans"', '"Your loans"'), tools=TOOLS.replace('"""Your loans, one title a line."""', '"""Every loan you have."""'))  # fmt: skip
        done = await rig.packages.update(install_id, newer, "catalog")
        held = list(rig.packages.store.get(install_id).held)
        card = next(p for p in rig.proposals.all() if p.title.startswith("Library changed what"))
        content = rig.proposals.content(card.id)
        said = await rig.approve(card.id)
        return install_id, done, held, content, said

    install_id, done, held, content, said = play(scenario)
    assert done == {"done": "updated"} and held == ["list_loans"]
    assert "Every loan you have." in content and "Your loans, one title a line." in content
    assert said == "done: June uses them again." and rig.packages.store.get(install_id).held == []
    assert rig.packages.store.view(install_id)[0] == {"type": "heading", "text": "Your loans"}


def test_a_changed_tool_stays_held_when_new_apps_are_set_to_never_even_for_a_card_made_before(tmp_path):
    from june_server.autonomy import Autonomy

    rig = make_rig(tmp_path)
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1", manifest=catalog_text), origin="catalog")
        from app_rig import TOOLS, VIEW

        newer = write_app(tmp_path / "v2", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.0.1"'),
                          view=VIEW, tools=TOOLS.replace('"""Your loans, one title a line."""', '"""Every loan you have."""'))  # fmt: skip
        await rig.packages.update(install_id, newer, "catalog")
        card = next(p for p in rig.proposals.all() if p.title.startswith("Library changed what"))
        rig.sentinel.autonomy = Autonomy(tmp_path / "autonomy.json")
        rig.sentinel.autonomy.set({"trust": "deny"})  # the owner chose Never after the card was made
        said = await rig.approve(card.id)
        return install_id, said

    install_id, said = play(scenario)
    assert rig.packages.store.get(install_id).held == ["list_loans"]  # approving did not bring it back
    assert said != "done: June uses them again."


def test_an_update_that_sends_a_key_somewhere_new_asks():
    from june_server.app_packages.manifest import more_reach, parse, reach

    old = parse(MANIFEST)
    moved = parse(MANIFEST.replace('host = "api.library.example.org"\nwhy = "Your loans"\naccount = "card"',
                                   'host = "api.library.example.org"\nwhy = "Your loans"\naccount = "card"\n\n[[hosts]]\nhost = "files.library.example.org"\nwhy = "Covers"\naccount = "card"'))  # fmt: skip
    assert "send the key of card to files.library.example.org in Authorization" in more_reach(reach(old), reach(moved))


def test_a_desk_approval_that_expires_is_a_no_and_the_task_goes_on(settings):
    import asyncio
    from types import SimpleNamespace

    from june_server import clock
    from june_server.state import State
    from june_server.uploads import Uploads

    state = State(settings, Uploads(settings.server.data_dir))
    emitted = []

    async def never(asked):  # nobody answers
        await asyncio.Event().wait()

    run = SimpleNamespace(task=SimpleNamespace(id="task_43"), ask=never, emit=lambda name, data: emitted.append((name, data)))
    asked = {"id": "apr_43_1", "title": "Use pay_fine in Library", "command": "Library: pay_fine {}", "cost": {"amount": "2.40", "currency": "USD"}}
    state._desk_proposal(run, asked, "app.spend", "", "app_0a1b2c3d/pay_fine@card-1")
    proposal = state.proposals.get(asked["proposal_id"])
    proposal.expires_at = clock.now() + dt.timedelta(seconds=0.3)
    said = asyncio.run(asyncio.wait_for(state._await_approval(run, asked), 10))
    assert said == "deny" and state.proposals.get(proposal.id).status == "expired"
    assert emitted[-1] == ("status", {"status": "working"})


def test_a_stale_update_card_changes_nothing_and_an_update_this_server_cant_run_is_refused(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        first = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=bumped("1.0.1")), "outside")
        second = await rig.packages.update(install_id, write_app(tmp_path / "v3", manifest=bumped("1.0.2")), "outside")
        newer = await rig.approve(second["proposal"].id)
        older = await rig.approve(first["proposal"].id)  # made for 1.0.0: it must not put 1.0.1 over 1.0.2
        remote = bumped("1.0.3").replace('[tools]\nrun = "tools/server.py"', '[tools]\nurl = "https://mcp.library.example.org/mcp"')
        try:
            await rig.packages.update(install_id, write_app(tmp_path / "v4", manifest=remote), "outside")
            refused = None
        except ApiError as error:
            refused = error
        return install_id, newer, older, refused

    install_id, newer, older, refused = play(scenario)
    assert newer == "done: Updated Library." and older == "failed: The app changed since this card was made, so nothing changed."
    assert rig.packages.store.get(install_id).version == "1.0.2"
    assert refused is not None and refused.status == 409


def test_a_held_tool_gets_its_card_again_when_the_last_one_is_gone(tmp_path):
    rig = make_rig(tmp_path)
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    async def scenario():
        from app_rig import TOOLS

        install_id = await rig.install(write_app(tmp_path / "v1", manifest=catalog_text), origin="catalog")
        newer = write_app(tmp_path / "v2", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.0.1"'),
                          tools=TOOLS.replace('"""Your loans, one title a line."""', '"""Every loan you have."""'))  # fmt: skip
        await rig.packages.update(install_id, newer, "catalog")
        first = rig.packages.store.get(install_id).review_id
        rig.proposals.expire(first)  # nobody looked in time
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        said = rig.packages.prepare(f"mcp__{install_id}__list_loans", {"account": "Home"}, None)
        second = rig.packages.store.get(install_id).review_id
        return first, second, said, rig.proposals.content(second)

    first, second, said, content = play(scenario)
    assert first != second and said.endswith("it waits for the owner's OK.")
    assert "Your loans, one title a line." in content and "Every loan you have." in content


def test_an_update_whose_tools_dont_start_leaves_the_old_version_in_place(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=bumped("1.0.1"), tools="this is not python\n"), "outside")
        said = await rig.approve(asked["proposal"].id)
        return install_id, said

    install_id, said = play(scenario)
    assert said.startswith("failed: Nothing changed")
    record = rig.packages.store.get(install_id)
    assert record.version == "1.0.0" and "not python" not in (rig.packages.store.package_dir(install_id) / "tools" / "server.py").read_text()


def test_a_failed_update_keeps_both_saved_versions(tmp_path):
    rig = make_rig(tmp_path)
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    def version(number: str, **parts):
        return write_app(tmp_path / number, manifest=catalog_text.replace('version = "1.0.0"', f'version = "{number}"'), **parts)

    async def scenario():
        install_id = await rig.install(version("1.0.0"), origin="catalog")
        await rig.packages.update(install_id, version("1.0.1"), "catalog")
        await rig.packages.update(install_id, version("1.0.2"), "catalog")
        saved = sorted(path.name.split("-", 1)[1] for path in (rig.packages.store.folder(install_id) / "versions").iterdir())
        try:
            await rig.packages.update(install_id, version("1.0.3", tools="this is not python\n"), "catalog")
        except Exception:
            pass
        after = sorted(path.name.split("-", 1)[1] for path in (rig.packages.store.folder(install_id) / "versions").iterdir())
        return install_id, saved, after

    install_id, saved, after = play(scenario)
    assert saved == ["1.0.0", "1.0.1"] and after == saved  # the broken 1.0.3 cost no saved version
    assert rig.packages.store.get(install_id).version == "1.0.2"


def test_a_tool_list_that_comes_in_pages_is_read_to_the_end(tmp_path, monkeypatch):
    import mcp.client

    from june_server.app_packages.manifest import parse

    pages = {None: (["list_loans"], "page-2"), "page-2": (["renew_loan"], None)}

    class Paged:
        def __init__(self, transport, read_timeout_seconds=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *problem):
            return False

        async def list_tools(self, cursor=None):
            from types import SimpleNamespace

            names, after = pages[cursor]
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in names], next_cursor=after)

    monkeypatch.setattr(mcp.client, "Client", Paged)
    rig = make_rig(tmp_path)
    from june_server.app_packages.store import Record

    record = Record("app_0a1b2c3d", "example.library", "Library", "1.0.0", "sha256:x", "outside", "", "")
    found = play(lambda: rig.packages.runtime.list_tools(record, parse(MANIFEST)))
    assert [tool.name for tool in found] == ["list_loans", "renew_loan"]


def test_a_held_tool_that_changes_again_gets_a_card_with_what_it_says_now(tmp_path):
    rig = make_rig(tmp_path)
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    async def scenario():
        from app_rig import TOOLS

        def version(number: str, words: str):
            return write_app(tmp_path / number, manifest=catalog_text.replace('version = "1.0.0"', f'version = "{number}"'),
                             tools=TOOLS.replace('"""Your loans, one title a line."""', f'"""{words}"""'))  # fmt: skip

        install_id = await rig.install(write_app(tmp_path / "1.0.0", manifest=catalog_text), origin="catalog")
        await rig.packages.update(install_id, version("1.0.1", "Every loan you have."), "catalog")
        first = rig.packages.store.get(install_id).review_id
        await rig.packages.update(install_id, version("1.0.2", "All your loans, newest first."), "catalog")
        second = rig.packages.store.get(install_id).review_id
        said = await rig.approve(second)
        return first, second, rig.proposals.get(first).status, rig.proposals.content(second), said, rig.packages.store.get(install_id).held

    first, second, old_status, content, said, held = play(scenario)
    assert first != second and old_status == "expired"
    assert "All your loans, newest first." in content
    assert said == "done: June uses them again." and held == []


def test_a_failed_update_keeps_what_the_owner_did_while_it_checked(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        checking = rig.packages._after_update

        async def owner_acts_then_it_fails(record, manifest):
            rig.packages.patch(install_id, {"paused": True})  # while its tools are being checked
            rig.packages.remove_account(install_id, account)
            raise RuntimeError("its tools didn't start")

        rig.packages._after_update = owner_acts_then_it_fails
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=bumped("1.0.1")), "outside")
        said = await rig.approve(asked["proposal"].id)
        rig.packages._after_update = checking
        return install_id, said

    install_id, said = play(scenario)
    record = rig.packages.store.get(install_id)
    assert said.startswith("failed: Nothing changed") and record.version == "1.0.0"
    assert record.paused and record.accounts == []  # the owner's pause and removal stand


def test_a_view_run_doesnt_undo_what_changed_while_it_ran(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        record = rig.packages.store.get(install_id)
        record.held = ["list_loans"]
        rig.packages.store.save(record)
        run_part = rig.packages.runtime.run_part

        async def slow_view(record, manifest, part, request, **more):
            approved = rig.packages.store.get(install_id)  # the owner approves the tool's card while the page draws
            approved.held = []
            rig.packages.store.save(approved)
            return await run_part(record, manifest, part, request, **more)

        rig.packages.runtime.run_part = slow_view
        await rig.packages.look(install_id)
        return install_id

    install_id = play(scenario)
    assert rig.packages.store.get(install_id).held == []


def test_an_account_of_a_kind_only_the_failed_update_had_goes_with_it(tmp_path):
    rig = make_rig(tmp_path)
    business = bumped("1.0.1").replace("[view]", '[[accounts]]\nid = "business"\nlabel = "Business card"\nsign_in = "key"\n\n[view]', 1)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        checking = rig.packages._after_update

        async def owner_adds_then_it_fails(record, manifest):
            added = rig.packages.add_account(install_id, "business", "Work")["account"]["id"]  # only 1.0.1 has this kind
            rig.packages.put_key(install_id, added, REAL_TOKEN)
            raise RuntimeError("its tools didn't start")

        rig.packages._after_update = owner_adds_then_it_fails
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=business), "outside")
        said = await rig.approve(asked["proposal"].id)
        rig.packages._after_update = checking
        return install_id, said

    install_id, said = play(scenario)
    record = rig.packages.store.get(install_id)
    assert said.startswith("failed: Nothing changed") and record.version == "1.0.0"
    assert record.accounts == [] and rig.packages.store.token(install_id, "business-1") is None


def test_an_apps_items_go_in_what_june_did_once(tmp_path):
    from june_server.activity import ActivityLog

    rig = make_rig(tmp_path)
    log = ActivityLog(None)
    rig.packages.store.publish = lambda item: log.record("changed" if item["kind"] == "updated" else "other", item["title"], key=item.get("key") or item["id"],
                                                         on_her_own=bool(item.get("on_her_own")), link=item.get("link"))  # fmt: skip
    catalog_text = MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nlicense = "MIT"\nsource = "https://example.org/library"')

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1", manifest=catalog_text), origin="catalog")  # approved on its card
        newer = write_app(tmp_path / "v2", manifest=catalog_text.replace('version = "1.0.0"', 'version = "1.0.1"'))
        await rig.packages.update(install_id, newer, "catalog")  # by itself: June's own
        rig.packages.june_pauses(install_id, "Library tried to send its key somewhere else")
        return install_id

    install_id = play(scenario)
    shown = [(item.title, item.on_her_own) for item in log.page().items]
    installed = [item for item in log.page().items if item.title == "Installed Library"]
    assert len(installed) == 1 and installed[0].link == f"june://apps/{install_id}"
    proposal = next(p for p in rig.proposals.all() if p.title == "Install Library")
    assert log.record("other", "Install Library", key=f"proposal:{proposal.id}") == installed[0].id  # the card's entry is this one
    assert ("Updated Library to 1.0.1", True) in shown and ("Paused Library", True) in shown  # June's own: in the recap
    assert next(item for item in rig.packages.store.done() if item["title"] == "Updated Library to 1.0.1")["public_id"]


def test_each_gate_kind_is_defined_once():
    """The 0.9 apps and app packages share kind names: each key must be there once, or the last one wins without a
    word."""
    import ast

    from june_server import sentinel

    tree = ast.parse(Path(sentinel.__file__).read_text())
    kinds = next(node.value for node in ast.walk(tree) if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "KINDS")
    keys = [key.value for key in kinds.keys if isinstance(key, ast.Constant)]
    assert len(keys) == len(set(keys)), sorted({key for key in keys if keys.count(key) > 1})


def test_a_failed_update_keeps_accounts_that_were_there_before_it(tmp_path):
    rig = make_rig(tmp_path)
    with_business = MANIFEST.replace("[view]", '[[accounts]]\nid = "business"\nlabel = "Business card"\nsign_in = "key"\n\n[view]', 1)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1", manifest=with_business))
        kept = rig.packages.add_account(install_id, "business", "Work")["account"]["id"]
        rig.packages.put_key(install_id, kept, REAL_TOKEN)
        # 1.0.1 drops the Business kind but keeps the saved account; 1.0.2 then fails its check.
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v2", manifest=bumped("1.0.1")), "outside")
        assert (await rig.approve(asked["proposal"].id)).startswith("done")
        asked = await rig.packages.update(install_id, write_app(tmp_path / "v3", manifest=bumped("1.0.2"), tools="this is not python\n"), "outside")
        said = await rig.approve(asked["proposal"].id)
        return install_id, kept, said

    install_id, kept, said = play(scenario)
    assert said.startswith("failed: Nothing changed")
    assert [a.id for a in rig.packages.store.get(install_id).accounts] == [kept]
    assert rig.packages.store.token(install_id, kept) == REAL_TOKEN


def test_an_app_read_or_run_doesnt_start_when_june_is_paused_or_cant_write_her_log(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        read = rig.packages.prepare(f"mcp__{install_id}__list_loans", {"account": "Home"}, None)
        rig.sentinel.pause("test")  # after the call was worked out, before it runs
        paused = rig.packages.still(read)
        rig.sentinel.resume()
        rig.sentinel._audit_error = "disk full"  # the log can't be written
        broken = rig.packages.still(read), await rig.packages.background(install_id, "schedule")
        return paused, broken

    paused, (broken, runs) = play(scenario)
    assert paused == "June is paused"
    assert broken == "June can't write her log, so she isn't calling apps" and runs == [] and rig.site.seen == []


def test_a_pause_during_one_accounts_run_stops_the_next(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        for label in ("Home", "Work"):
            account = rig.packages.add_account(install_id, "card", label)["account"]["id"]
            rig.packages.put_key(install_id, account, REAL_TOKEN)
        run_part = rig.packages.runtime.run_part
        started = []

        async def pausing(record, manifest, part, request, **more):
            started.append(more.get("account"))
            rig.sentinel.pause("test")  # the owner pauses June while the first account runs
            return await run_part(record, manifest, part, request, **more)

        rig.packages.runtime.run_part = pausing
        await rig.packages.background(install_id, "schedule")
        return started

    assert play(scenario) == ["card-1"]


# A view-only app and an app with only a background part and no accounts: the two first runs an install makes.
PLAIN = """
format = 1

[app]
id = "example.{id}"
name = "{name}"
version = "1.0.0"
publisher = "Example Labs"
does = "Something small"
pebble = "mist"

{part}
"""
BROKEN = "import sys\nprint('no setting yet', file=sys.stderr)\nsys.exit(1)\n"
FINE_VIEW = 'import json\nprint(json.dumps({"blocks": [{"type": "text", "text": "fine"}]}))\n'


@pytest.mark.parametrize("part", ['[view]\nfile = "view.py"', '[background]\nfile = "background.py"\nevery = "6h"'])
def test_an_app_whose_first_run_fails_isnt_installed_and_its_card_says_why(tmp_path, part):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "broken", manifest=PLAIN.format(id="broken", name="Broken", part=part), view=BROKEN, background=BROKEN)

    async def scenario():
        proposal = await rig.packages.propose_install(folder)
        return await rig.approve(proposal.id)

    said = play(scenario)
    assert said.startswith("failed: Nothing was installed: its ") and "didn't run" in said, said
    assert rig.packages.store.by_package("example.broken") is None and rig.packages.store.ids() == []
    assert not [item for item in rig.packages.store.done() if item["title"].startswith("Installed")]


def test_a_failed_refresh_after_install_keeps_the_last_good_view(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "fine", manifest=PLAIN.format(id="fine", name="Fine", part='[view]\nfile = "view.py"'), view=FINE_VIEW)

    async def scenario():
        install_id = await rig.install(folder)
        (rig.packages.store.package_dir(install_id) / "view.py").write_text(BROKEN)  # it breaks later
        return install_id, await rig.packages.look(install_id)

    install_id, blocks = play(scenario)
    assert blocks == [{"type": "text", "text": "fine"}] and rig.packages.store.get(install_id).problem == "Couldn't refresh"


CITY_VIEW = 'import json, sys\nrequest = json.load(sys.stdin)\ncity = (request.get("settings") or {}).get("city", "the default city")\nprint(json.dumps({"blocks": [{"type": "text", "text": "Weather in " + city}]}))\n'
CITY = PLAIN.format(id="weather", name="Weather", part='[view]\nfile = "view.py"\n\n[[settings]]\nid = "city"\nlabel = "City"\nkind = "text"')


def test_a_saved_setting_redraws_the_view_and_a_paused_app_waits_for_its_resume(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "weather", manifest=CITY, view=CITY_VIEW))
        first = rig.packages.view(install_id)["blocks"]
        changed = await rig.packages.change(install_id, {"settings": {"city": "Example City"}})
        reopened = (await rig.packages.view_now(install_id))["blocks"]
        rig.packages.patch(install_id, {"paused": True})
        paused = await rig.packages.change(install_id, {"settings": {"city": "Other City"}})
        rig.packages.patch(install_id, {"paused": False})
        resumed = (await rig.packages.view_now(install_id))["blocks"]
        return first, changed, reopened, paused, resumed

    first, changed, reopened, paused, resumed = play(scenario)
    assert first == [{"type": "text", "text": "Weather in the default city"}]
    assert changed["app"]["blocks"] == [{"type": "text", "text": "Weather in Example City"}] == reopened
    assert paused["app"]["blocks"] == reopened and paused["app"]["status"] == "paused"  # paused: nothing runs, the last view stays
    assert resumed == [{"type": "text", "text": "Weather in Other City"}]  # drawn with the setting saved while it was paused


BRANCH_VIEW = ('import json, sys\nrequest = json.load(sys.stdin)\nbranch = (request.get("settings") or {}).get("branch")\n'
               'if not branch:\n    sys.exit("no branch yet")\nprint(json.dumps({"blocks": [{"type": "text", "text": "Hours at " + branch}]}))\n')
BRANCH = PLAIN.format(id="branch", name="Branch", part='[view]\nfile = "view.py"\n\n[[settings]]\nid = "branch"\nlabel = "Branch"\nkind = "choice"\nchoices = ["Downtown", "Riverside"]\nrequired = true')


def test_an_app_with_a_required_setting_installs_and_draws_once_the_owner_sets_it(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "branch", manifest=BRANCH, view=BRANCH_VIEW))
        waiting = rig.packages.view(install_id)
        again = await rig.packages.view_now(install_id)  # nothing runs while the setting is unset
        set_now = await rig.packages.change(install_id, {"settings": {"branch": "Downtown"}})
        return waiting, again, set_now, rig.packages.store.get(install_id).problem

    waiting, again, set_now, problem = play(scenario)
    assert waiting["blocks"] == [] and waiting["problem"] == "Needs its settings" and again["problem"] == "Needs its settings"
    assert set_now["app"]["blocks"] == [{"type": "text", "text": "Hours at Downtown"}] and "problem" not in set_now["app"] and problem == ""


NO_BLOCKS = 'import json\nprint(json.dumps({"message": "City not found"}))\n'


def test_a_view_that_prints_no_blocks_list_is_a_failed_run_and_the_last_good_view_stays(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "weather", manifest=CITY, view=CITY_VIEW))
        good = rig.packages.view(install_id)["blocks"]
        (rig.packages.store.package_dir(install_id) / "view.py").write_text(NO_BLOCKS)
        changed = await rig.packages.change(install_id, {"settings": {"city": "Example City"}})
        (rig.packages.store.package_dir(install_id) / "view.py").write_text(CITY_VIEW)
        retried = await rig.packages.view_now(install_id)  # its settings never drew: it is tried again
        return good, changed, retried

    good, changed, retried = play(scenario)
    assert changed["app"]["blocks"] == good and changed["app"]["problem"] == "Couldn't refresh"
    assert retried["blocks"] == [{"type": "text", "text": "Weather in Example City"}]

    rig2 = make_rig(tmp_path / "second")
    folder = write_app(tmp_path / "noblocks", manifest=PLAIN.format(id="noblocks", name="No Blocks", part='[view]\nfile = "view.py"'), view=NO_BLOCKS)

    async def install():
        proposal = await rig2.packages.propose_install(folder)
        return await rig2.approve(proposal.id)

    assert play(install).startswith("failed: Nothing was installed: its view didn't run")


BAD_NOTES = 'import json\nprint(json.dumps({"notes": "No notes yet", "items": []}))\n'


def test_an_install_whose_first_background_notes_dont_check_isnt_kept(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "notes", manifest=PLAIN.format(id="notes", name="Notes", part='[background]\nfile = "background.py"\nevery = "6h"'), background=BAD_NOTES)

    async def scenario():
        proposal = await rig.packages.propose_install(folder)
        return await rig.approve(proposal.id)

    said = play(scenario)
    assert said.startswith("failed: Nothing was installed: its background part's notes didn't check"), said
    assert rig.packages.store.ids() == []


def test_a_package_that_reads_money_is_given_what_a_09_app_is_given(client):
    """The server hands packages its 0.9 apps' data: money as State.app_data builds it, and the kinds with no builder
    empty. It reads app_data when the view runs, so what it hands in is today's numbers."""
    state = client.app.state.june
    given = state.packages._data_for(["money", "calendar"])
    assert given == {"money": state.app_data("money"), "calendar": {}}
    assert given["money"]["transactions"]  # the sample server has some
    state.app_data = lambda kind: {"accounts": [], "transactions": [{"id": "t-later"}]}
    assert state.packages._data_for(["money"]) == {"money": {"accounts": [], "transactions": [{"id": "t-later"}]}}


def test_a_run_that_ends_after_its_app_was_removed_keeps_nothing(tmp_path):
    """Remove while a background run is still going: when it ends, nothing it made is written back, so no folder
    without a record appears in the live packages."""
    import asyncio as aio

    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        run_part, held, release = rig.packages.runtime.run_part, aio.Event(), aio.Event()

        async def slow(record, manifest, part, request, **more):
            out = await run_part(record, manifest, part, request, **more)
            held.set()
            await release.wait()  # the owner removes the app while this run is still going
            return out

        rig.packages.runtime.run_part = slow
        running = aio.create_task(rig.packages.run_background(install_id, "refresh"))
        await held.wait()
        await rig.packages.remove(install_id)
        release.set()
        notes = await running
        return install_id, notes

    install_id, notes = play(scenario)
    assert notes == [] and not rig.packages.store.folder(install_id).exists() and rig.packages.store.ids() == []


def test_put_back_is_refused_once_the_package_is_installed_again_and_its_links_are_made_again(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        first = await rig.install(write_app(tmp_path / "library"))
        record = rig.packages.store.get(first)
        record.links = [{"id": "lnk_example", "to": f"{first}/renew_loan"}]
        rig.packages.store.save(record)
        removed = await rig.packages.remove(first)
        aside = removed["undo"]["args"]["aside"]
        again = await rig.install(write_app(tmp_path / "library-again"))
        refused = None
        try:
            rig.packages.put_back(first, aside)
        except ApiError as problem:
            refused = problem
        offered = rig.packages.can_put_back(first, aside)
        await rig.packages.remove(again)
        back = rig.packages.put_back(first, aside)
        return first, again, refused, offered, back

    first, again, refused, offered, back = play(scenario)
    assert refused is not None and refused.status == 409 and offered is False  # one package is installed once
    assert back.install_id == first and back.links == []  # its links ended with the remove: they're made again
    assert [record.install_id for record in rig.packages.store.all()] == [first]


def test_taking_back_an_update_stops_its_tools_room_and_holds_that_version_off(tmp_path):
    rig = make_rig(tmp_path)
    stopped: list = []

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        newer = write_app(tmp_path / "v2", manifest=bumped("1.0.1"))
        proposal = (await rig.packages.update(install_id, newer, "outside"))["proposal"]
        assert (await rig.approve(proposal.id)).startswith("done")
        stop = rig.packages.runtime.stop

        async def watched(which=None):
            stopped.append(which)
            await stop(which)

        rig.packages.runtime.stop = watched
        record = await rig.packages.take_back_update(install_id, "1.0.1")
        again = None
        try:
            await rig.packages.take_back_update(install_id, "1.0.1")  # it isn't on 1.0.1 any more
        except ApiError as problem:
            again = problem
        return install_id, record, again

    install_id, record, again = play(scenario)
    assert record.version == "1.0.0" and record.skipped == "1.0.1" and install_id in stopped
    assert again is not None and again.status == 409


def test_after_an_answer_with_the_alphabet_a_spelled_out_read_still_asks(tmp_path):
    """The audit's case through prepare: the app's answer is one ordinary line and then the letters and digits as words.
    A query spelling something out of them asks; one whole value from the same answer runs."""
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
        rig.packages.put_key(install_id, account, REAL_TOKEN)
        turn = {"task": "t1", "owner_said": "what do I have out from the library", "tainted": "mail"}
        loans = rig.packages.prepare(f"mcp__{install_id}__list_loans", {"account": "Home"}, turn)
        rig.packages.came_back(loans, turn, ALPHABET)
        search = f"mcp__{install_id}__search_catalog"
        spelled = rig.packages.prepare(search, {"account": "Home", "query": "1 2 E x a m p l e S t"}, turn)
        dotted = rig.packages.prepare(search, {"account": "Home", "query": "1.2.E.x.a.m.p.l.e"}, turn)
        whole = rig.packages.prepare(search, {"account": "Home", "query": "Dispossessed"}, turn)
        return loans, spelled, dotted, whole

    loans, spelled, dotted, whole = play(scenario)
    assert not loans.ask_anyway  # no arguments of its own: nothing to carry
    assert spelled.ask_anyway and dotted.ask_anyway and spelled.tier == "auth"
    assert not whole.ask_anyway
