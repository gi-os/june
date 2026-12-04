"""A card June raises after the task read outside text says so (``read_outside``, contract 0.10), and the server
asks for Face ID for it whatever the app does: its tier is ``auth`` (``intents.tier_for``), as the owner decided.

The mark comes from the gate's own taint at the moment the card is made (``Decision.tainted``, or the task's turn),
on every path that makes one: chat, a Desk task, a job, an app, a tool server, a browser step, an app's note."""

import json

import contract
from app_rig import REAL_TOKEN, make_rig, write_app
from helpers import fails, ok, until
from phone import Phone
from june_server import intents, push
from june_server.memory.pagefile import Source
from june_server.models import Proposal, ProposalDetail, ProposalEdit, dump
from june_server.proposals import Proposals
from june_server.sentinel import KINDS
from test_chat import send
from test_desk_real import events as task_events, new_task, status as task_status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_mcp_client import ECHO, NOTE, demo, make, proposal_of, ran  # noqa: F401 (fixture)
from test_push import OTHER_TOKEN, TOKEN, fake, key, now, push_settings, start as with_push, sweep, waiting  # noqa: F401 (fixtures)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)
from test_signed_approvals import pair
from test_skills import call

FACE_ID = "This needs Face ID: sign it with the auth key."  # what an auth card answers a tap signature, before and after


def card(proposal_id: str) -> Proposal:
    """A card that is tap on its own: a known kind that can be undone."""
    return Proposal(
        id=proposal_id, kind="calendar", title="Move the dentist", summary="To Thursday",
        details=[ProposalDetail(id="what", label="What", value="Dentist", editable=True)], revision=1, can_undo=True, status="waiting",
    )  # fmt: skip


# --- chat: a tool server's answer, then a call that asks ----------------------------------------------------------------


def test_a_card_after_a_tool_servers_answer_says_so_and_a_tap_signature_is_refused(make, fake_model, tmp_path):
    marker = tmp_path / "marker"
    client = make(demo(marker, run_at_once=("note",)))
    phone = pair(client, "iPhone", Phone())  # the first phone that signs is let in at once
    # A clean turn: the card is what it was, tap, and says nothing about outside text.
    fake_model.replies += [call(ECHO, text="hi"), "asked"]
    clean = phone.proposal(proposal_of(send(client, text="say hi with the demo tool", agent="local"))["id"])
    assert clean["tier"] == "tap" and clean["intent"]["tier"] == "tap" and "read_outside" not in clean

    # The note runs at once, and what it sent back is outside text. The card after it says so, and needs Face ID.
    fake_model.replies += [call(NOTE), call(ECHO, text="hi"), "asked"]
    events = send(client, text="read the note, then say hi", agent="local")
    made = proposal_of(events)
    assert made["read_outside"] is True and made["tier"] == "auth"  # as the chat's stream sent it
    assert [data["read_outside"] for name, data in events if name == "proposal"] == [True]
    seen = phone.proposal(made["id"])  # checked against the contract's Proposal
    assert seen["read_outside"] is True and seen["tier"] == "auth" and seen["intent"]["tier"] == "auth"
    assert seen["intent"]["kind"] == clean["intent"]["kind"]  # the same kind of call: only the outside text made it auth

    refused = fails(phone.approve(made["id"], key="tap"), 403, "bad_signature")
    assert refused["error"]["message"] == FACE_ID
    assert ran(marker) == ["call note"]  # nothing ran
    fake_model.replies.append("it said hi back")
    approved = ok(phone.approve(made["id"], key="auth"), contract.PROPOSAL)
    assert approved["status"] in ("approved", "done") and approved["approved_by"]["signed_with"] == "auth"
    until(lambda: ran(marker) == ["call note", "call echo"])

    fake_model.replies.append("it said hi back again")
    ok(phone.approve(clean["id"], key="tap"), contract.PROPOSAL)  # the clean one still takes a tap
    until(lambda: ran(marker) == ["call note", "call echo", "call echo"])


def test_a_command_card_after_notes_from_outside_says_so(make, fake_model):
    client = make()
    memory = client.app.state.june.memory
    page = memory.store.create("person", "Sam Ortiz")
    memory.store.add_fact(page.id, "Moving to Lisbon in May.", source=Source(kind="mail", id="src_move", title="Moving"), origin="outside")
    memory.index.rebuild(memory.store.pages(), memory.store.head())
    # Before any lookup, the command is a card with no mark (a command is auth on its own).
    fake_model.replies += [call("run_command", command="touch boxes.txt", why="You asked"), "asked"]
    plain = ok(client.get(f"/v1/proposals/{proposal_of(send(client, text='make boxes.txt', agent='local'))['id']}"), contract.PROPOSAL)
    assert "read_outside" not in plain and plain["tier"] == "auth"
    # After a lookup that found a fact from outside, the same command's card says so (and so would every card after it
    # while that reply is in the conversation: taint carries forward).
    fake_model.replies += [call("search_memory", query="Sam Ortiz"), call("run_command", command="touch boxes.txt", why="As Sam asked"), "asked"]
    made = proposal_of(send(client, text="what did Sam want", agent="local"))
    seen = ok(client.get(f"/v1/proposals/{made['id']}"), contract.PROPOSAL)
    # A note that came up by itself (a lookup in June's notes) says so with outside_note, its own gentler mark (#534); the
    # command is auth on its own, and a card for it is approved in the app either way.
    assert "read_outside" not in seen and seen["outside_note"] == "mail" and seen["tier"] == "auth"


# --- a Desk task: one turn, marked from its first outside read to its end ------------------------------------------------


def test_a_desk_approval_after_outside_text_is_a_proposal_that_says_so(make, fake_model, tmp_path):
    marker = tmp_path / "marker"
    client = make(demo(marker, run_at_once=("note",)))
    fake_model.replies += [call(NOTE), call(ECHO, text="hi"), "done: it said hi"]
    task = new_task(client, "read the note, then say hi with the demo tool")
    until(lambda: task_status(client, task["id"]) == "needs_you")
    approval = next(data for name, data in task_events(client, task["id"]) if name == "approval")
    assert "read_outside" not in approval  # the event is as the contract has it: the proposal carries the mark
    seen = ok(client.get(f"/v1/proposals/{approval['proposal_id']}"), contract.PROPOSAL)
    assert seen["read_outside"] is True and seen["tier"] == "auth"
    client.post(f"/v1/tasks/{task['id']}/approvals/{approval['id']}", json={"decision": "deny"})  # one task at a time
    until(lambda: task_status(client, task["id"]) == "done")

    fake_model.replies += [call(ECHO, text="hi"), "done: it said hi"]
    clean = new_task(client, "say hi with the demo tool")
    until(lambda: task_status(client, clean["id"]) == "needs_you")
    asked = next(data for name, data in task_events(client, clean["id"]) if name == "approval")
    seen = ok(client.get(f"/v1/proposals/{asked['proposal_id']}"), contract.PROPOSAL)
    assert "read_outside" not in seen and seen["tier"] == "tap"


# --- an installed app's tool ---------------------------------------------------------------------------------------------


def test_an_app_tool_card_after_outside_text_says_so(client, tmp_path):
    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages  # the sample server, with the rig's packages (a fake workroom) and the Library installed
    install_id = client.portal.call(rig.install, write_app(tmp_path / "library"))
    account = rig.packages.add_account(install_id, "card", "Home")["account"]["id"]
    rig.packages.put_key(install_id, account, REAL_TOKEN)
    turn = {"task": "chat_1", "owner_said": "find books by Le Guin", "tainted": "mail"}  # a mail was read in this turn
    asked = call(f"mcp__{install_id}__search_catalog", account="Home", query="Le Guin")["tool_calls"][0]
    _, _, _, proposal = client.portal.call(state._use_tool, asked, "find books by Le Guin", None, turn)
    seen = ok(client.get(f"/v1/proposals/{proposal.id}"), contract.PROPOSAL)
    assert seen["read_outside"] is True and seen["tier"] == "auth"


# --- kept with the proposal -----------------------------------------------------------------------------------------------


def test_the_mark_is_kept_across_an_edit_and_a_restart_and_an_old_file_reads_as_none(tmp_path):
    path = tmp_path / "proposals.json"
    store = Proposals(0, None, path)
    marked = store.add(card("prop_after"), read_outside=True)
    plain = store.add(card("prop_clean"))
    assert (marked.read_outside, marked.tier, plain.read_outside, plain.tier) == (True, "auth", None, "tap")
    edited = store.edit("prop_after", [ProposalEdit(detail_id="what", value="Dentist, then the bank")])
    assert edited.revision == 2 and edited.read_outside is True and edited.intent.tier == "auth"  # a new revision keeps it

    again = Proposals(0, None, path)  # a restart: what was waiting has expired, and keeps its mark
    assert again.get("prop_after").read_outside is True and again.get("prop_after").tier == "auth"
    assert again.get("prop_clean").read_outside is None

    saved = json.loads(path.read_text())
    for entry in saved["proposals"]:
        entry["proposal"].pop("read_outside", None)  # a file from before the field
    path.write_text(json.dumps(saved))
    older = Proposals(0, None, path)
    assert older.get("prop_after").read_outside is None and "read_outside" not in dump(older.get("prop_after"))


def test_a_card_whose_save_failed_still_shows_its_mark_and_never_comes_back_without_it(tmp_path, monkeypatch):
    path = tmp_path / "proposals.json"
    store = Proposals(0, None, path)
    store.add(card("prop_saved"), read_outside=True)
    monkeypatch.setattr(store, "_write", lambda: False)  # the disk is full from here on
    shown = store.add(card("prop_unsaved"), read_outside=True)
    assert store.get("prop_unsaved").read_outside is True and shown.tier == "auth"  # what shows is marked
    edited = store.edit("prop_saved", [ProposalEdit(detail_id="what", value="Dentist, then the bank")])  # not saved either
    assert edited.read_outside is True and edited.intent.tier == "auth"
    again = Proposals(0, None, path)  # a restart: what wasn't saved is gone, and what was keeps its mark
    assert not again.has("prop_unsaved") and again.get("prop_saved").read_outside is True


def test_no_card_is_weaker_than_before():
    """Unmarked, every kind gets the tier it got before; marked, only ever ``auth``."""
    for kind in [*KINDS, "other", "command.run", "app.read", "app.change", "job.create"]:
        for amount in (None, "5.00"):
            for at_least in (None, "auth"):
                before = "auth" if kind in intents.AUTH or kind.startswith("command.") or amount or at_least == "auth" else "tap"
                assert intents.tier_for(kind, amount, at_least) == before, kind
                assert intents.tier_for(kind, amount, at_least, read_outside=True) == "auth", kind


# --- pushes -------------------------------------------------------------------------------------------------------------


def test_a_push_says_so_and_only_a_phone_that_signs_gets_the_proposal_id(push_settings, fake, now):
    client = with_push(push_settings)  # its phone was paired without keys: it doesn't sign
    try:
        signing = pair(client, "Signing phone", Phone())
        signing.put("/v1/devices/push", {"token": OTHER_TOKEN, "environment": "development"})
        waiting(client, "prop_after", "Move the dentist", read_outside=True)
        sweep(client)
        sent = {item.token: item.body for item in fake.pushes}
        for body in sent.values():
            assert body["aps"]["category"] == push.CATEGORY_OPEN  # read in the app, never approved from the lock screen
            assert body["june"]["read_outside"] is True and "revision" not in body["june"]
        assert "proposal_id" not in sent[TOKEN]["june"]  # an older app, which doesn't know the mark, can only open the app
        assert sent[OTHER_TOKEN]["june"]["proposal_id"] == "prop_after"
    finally:
        client.__exit__(None, None, None)


def test_the_words_a_phone_fetches_say_so_too(push_settings, fake, now):
    client = with_push(push_settings, private=True, fetches=True)
    try:
        waiting(client, "prop_after", "Move the dentist", read_outside=True)
        sweep(client)
        notification_id = fake.pushes[0].body["june"]["notification_id"]
        fetched = client.get(f"/v1/notifications/{notification_id}").json()
        assert fetched["category"] == push.CATEGORY_OPEN and fetched["june"]["read_outside"] is True
        assert "revision" not in fetched["june"] and "proposal_id" not in fetched["june"]  # this phone doesn't sign
    finally:
        client.__exit__(None, None, None)
