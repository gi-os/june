"""What June Did for the Drafts folder (contract 0.11, "Your Drafts folder"): every save and every removal is said, Undo and
Remove keep the folder and the app in step, a copy the owner changed is left and the owner is told, and a save that needs
their OK is offered on a card. The mailbox is a stand-in (``fake_mailbox.py``)."""

from __future__ import annotations

import pytest

import contract
from fake_mailbox import FakeMailbox, address
from helpers import fails, ok, until
from test_agent_tools import home, line_of  # noqa: F401 (fixture)
from test_browser import call
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)

FIRST = "Hi Dana, signed and attached."
SECOND = "Hi Dana, signed, attached, and a new line."
SAVED = "Saved the draft email to Dana Reyes in your Drafts folder"


def june(client):
    return client.app.state.june


def log(client) -> list[dict]:
    return client.get("/v1/activity").json()["items"]


def entry(client, start: str) -> dict:
    """The newest entry in What June Did whose title starts with ``start``."""
    return next(item for item in log(client) if item["title"].startswith(start))


def saves(client) -> list[dict]:
    return [item for item in log(client) if item["title"].startswith("Saved the draft email")]


def agree(client, box: FakeMailbox) -> None:
    """The folder and What June Did say the same: every copy in the folder has an entry that offers to take it out, and
    no entry offers to take out a copy that is not there."""
    offered = [item for item in saves(client) if item.get("undo")]
    assert len(offered) == len(box.inside), (offered, box.inside)


def draft_and_save(client, turn=None, **more):
    return line_of(client, june(client), "draft", turn, kind="email", to=["Dana Reyes"], subject="Lease", text=FIRST, save_to_mail=True, **more)


def undo(client, item: dict):
    return client.post(f"/v1/activity/{item['id']}/undo", json={})


@pytest.fixture
def box(home):
    june(home).mail_drafts = mailbox = FakeMailbox()
    return mailbox


def the_draft(client) -> str:
    return june(client).drafts.all()[-1].id


# --- every save and every removal is said, and Undo keeps the folder and the app in step -----------------------------


def test_save_change_undo_remove_and_after_each_the_folder_and_what_june_did_agree(home, box):
    june_ = june(home)
    draft_and_save(home)  # she drafts it and saves it, on her own
    draft_id = the_draft(home)
    assert [m["text"] for m in box.inside.values()] == [FIRST]
    first = entry(home, "Saved the draft email")
    assert (first["title"], first["kind"], first["on_her_own"], first["undo"]) == (SAVED + "", "filed", True, {"label": "Remove"})
    agree(home, box)

    line_of(home, june_, "draft", None, id=draft_id, text=SECOND, save_to_mail=True)  # she changes the words, and saves again
    assert [m["text"] for m in box.inside.values()] == [SECOND]  # one copy, never two
    agree(home, box)
    assert [item.get("undo") for item in saves(home)] == [{"label": "Remove"}, None]  # the old copy is gone: its entry offers nothing

    ok(undo(home, entry(home, "Changed the draft email")), contract.ACTIVITY)  # Undo the change: the draft and its copy have the first words
    assert june_.drafts.get(draft_id).text == FIRST
    assert [m["text"] for m in box.inside.values()] == [FIRST]
    agree(home, box)

    ok(undo(home, entry(home, "Drafted an email")), contract.ACTIVITY)  # Remove the draft: its copy goes out of the folder with it
    assert june_.drafts.all() == [] and box.inside == {}
    agree(home, box)
    assert entry(home, "Took the draft email")["title"] == "Took the draft email to Dana Reyes out of your Drafts folder"
    assert not [item for item in log(home) if item.get("undo") and item["title"].startswith("Saved the draft email")]


def test_every_save_is_an_entry_the_owners_own_included_and_hers_say_she_did_it_on_her_own(home, box):
    june_ = june(home)
    owned = june_.drafts.create("email", ["Dana Reyes"], "Lease", FIRST).id
    ok(home.post(f"/v1/drafts/{owned}/save"), contract.DRAFT)  # the owner's own tap
    mine = entry(home, "Saved the draft email")
    assert (mine["kind"], mine["on_her_own"], mine["undo"]) == ("filed", False, {"label": "Remove"})
    draft_and_save(home)  # hers
    hers = entry(home, "Saved the draft email")
    assert hers["id"] != mine["id"] and hers["on_her_own"] is True
    assert len(box.filed) == 2 and len(saves(home)) == 2
    agree(home, box)


def test_saving_again_is_an_entry_that_says_it_took_the_place_of_the_copy_from_before(home, box):
    draft_and_save(home)
    line_of(home, june(home), "draft", None, id=the_draft(home), text=SECOND, save_to_mail=True)
    newest, oldest = saves(home)
    assert newest.get("detail") == "It takes the place of the copy from before, if that one was still there." and oldest.get("detail") is None


def test_undo_on_a_save_takes_the_copy_out_says_so_and_goes_quiet(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    ok(undo(home, entry(home, "Saved the draft email")), contract.ACTIVITY)
    assert box.inside == {} and june(home).drafts.get(draft_id).saved is None
    assert entry(home, "Took the draft email")["kind"] == "removed"
    assert entry(home, "Saved the draft email").get("undo") is None
    agree(home, box)
    assert len(box.removed) == 1
    undo(home, entry(home, "Saved the draft email"))  # again: nothing more to take out
    assert len(box.removed) == 1


def test_the_owners_own_removal_is_an_entry_too_and_a_copy_already_gone_needs_none(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    ok(home.delete(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)
    assert entry(home, "Took the draft email")["on_her_own"] is False and box.inside == {}
    draft_and_save(home)  # a second draft, and the owner deletes its copy in their mail app
    second = the_draft(home)
    box.inside.clear()
    before = len([item for item in log(home) if item["title"].startswith("Took the draft email")])
    ok(home.delete(f"/v1/drafts/{second}/save"), contract.DRAFT)  # nothing was taken out by June, so nothing is said she did
    assert len([item for item in log(home) if item["title"].startswith("Took the draft email")]) == before
    assert june(home).drafts.get(second).saved is None


def test_removing_a_draft_June_made_takes_its_copy_out_of_the_folder_first(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    made = entry(home, "Drafted an email")
    ok(undo(home, made), contract.ACTIVITY)
    assert june(home).drafts.all() == [] and box.inside == {} and len(box.removed) == 1
    assert f"card_draft_{draft_id}" not in june(home).today.cards


def test_a_draft_that_is_yours_now_is_left_with_its_copy_and_nothing_is_taken_out(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    ok(home.patch(f"/v1/drafts/{draft_id}", json={"text": FIRST + " Thanks."}), contract.DRAFT)  # the owner edited it
    fails(undo(home, entry(home, "Drafted an email")), 409, "conflict")
    assert len(box.inside) == 1 and june(home).drafts.get(draft_id).saved is not None
    agree(home, box)


# --- a copy the owner changed is left alone, and the owner is told ---------------------------------------------------


def test_undo_on_a_save_whose_copy_the_owner_changed_leaves_it_and_says_so_to_the_owner(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    box.edited.update(box.inside)
    said = fails(undo(home, entry(home, "Saved the draft email")), 409, "conflict")
    assert said["error"]["message"] == "You changed it in your mail app, so June left it there. It's yours now."
    assert len(box.inside) == 1 and box.removed == []  # their copy is where it was
    assert june(home).drafts.get(draft_id).saved is None  # and the draft lets go of it
    assert entry(home, "Saved the draft email").get("undo") is None  # so nothing offers to take it out again
    assert not [item for item in log(home) if item["title"].startswith("Took the draft email")]


def test_the_owners_remove_copy_says_the_same_when_the_copy_was_changed(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    box.edited.update(box.inside)
    said = fails(home.delete(f"/v1/drafts/{draft_id}/save"), 409, "conflict")
    assert "You changed it in your mail app, so June left it there" in said["error"]["message"]
    assert "saved" not in home.get(f"/v1/drafts/{draft_id}").json() and len(box.inside) == 1


def test_removing_the_draft_with_a_changed_copy_says_so_first_and_goes_through_the_second_time(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    box.edited.update(box.inside)
    made = entry(home, "Drafted an email")
    said = fails(undo(home, made), 409, "conflict")
    assert "You changed it in your mail app" in said["error"]["message"] and june(home).drafts.get(draft_id) is not None
    ok(undo(home, made), contract.ACTIVITY)  # the copy is theirs now: Remove takes the draft, and leaves their copy
    assert june(home).drafts.all() == [] and len(box.inside) == 1


# --- Undo of a change, when the mailbox will not take the older words ------------------------------------------------


def test_undoing_a_change_while_the_mailbox_refuses_leaves_the_newer_words_in_the_folder_and_the_app(home, box):
    draft_and_save(home)
    draft_id = the_draft(home)
    line_of(home, june(home), "draft", None, id=draft_id, text=SECOND, save_to_mail=True)
    box.down = "Could not reach Fastmail."
    stopped = fails(undo(home, entry(home, "Changed the draft email")), 503, "unavailable")
    assert stopped["error"]["message"] == "Could not reach Fastmail."
    assert june(home).drafts.get(draft_id).text == SECOND  # the app and the folder still say the same thing
    assert [m["text"] for m in box.inside.values()] == [SECOND]
    assert entry(home, "Changed the draft email").get("undo") == {"label": "Undo"}  # and it can be tried again
    box.down = ""
    ok(undo(home, entry(home, "Changed the draft email")), contract.ACTIVITY)
    assert june(home).drafts.get(draft_id).text == FIRST and [m["text"] for m in box.inside.values()] == [FIRST]
    agree(home, box)


def test_undoing_a_change_to_a_draft_with_no_copy_touches_no_mailbox(home, box):
    june_ = june(home)
    line_of(home, june_, "draft", None, kind="email", to=["Dana Reyes"], subject="Lease", text=FIRST)  # not saved to the folder
    draft_id = the_draft(home)
    line_of(home, june_, "draft", None, id=draft_id, text=SECOND)
    ok(undo(home, entry(home, "Changed the draft email")), contract.ACTIVITY)
    assert june_.drafts.get(draft_id).text == FIRST and box.filed == [] and box.inside == {}


# --- a save that needs their OK is a card ----------------------------------------------------------------------------

OUTSIDE = {"tainted": "mail", "read": True, "sources": {"mail"}}


def decide(client, card, decision: str):
    return client.post(f"/v1/proposals/{card.id}", json={"decision": decision, "revision": card.revision})


def test_after_outside_text_her_save_is_offered_on_a_card_and_nothing_is_filed_until_they_say_yes(home, box):
    said, _, _, card = draft_and_save(home, dict(OUTSIDE))
    assert "needs their OK first" in said and "You read mail in this turn" in said
    assert card is not None and card.status == "waiting" and card.title == "Save a draft in your Drafts folder"
    assert {d.label: d.value for d in card.details} == {"To": "Dana Reyes", "Subject": "Lease", "Draft": FIRST}  # the whole draft is on it
    assert box.filed == [] and june(home).drafts.all()[-1].saved is None
    assert home.get(f"/v1/proposals/{card.id}").json()["status"] == "waiting"
    assert not saves(home)

    ok(decide(home, card, "approve"), contract.PROPOSAL)
    done = until(lambda: (p := home.get(f"/v1/proposals/{card.id}").json())["status"] in ("done", "failed") and p)
    assert (done["status"], done["result"]) == ("done", "Saved in your Drafts folder. Not sent.")
    assert [m["text"] for m in box.inside.values()] == [FIRST] and june(home).drafts.all()[-1].saved is not None
    (saved,) = saves(home)  # one entry for it: the card's own is this one, not a second
    assert (saved["on_her_own"], saved["undo"]) == (False, {"label": "Remove"})
    agree(home, box)
    assert not [item for item in log(home) if item["title"] == "Save a draft in your Drafts folder"]


def test_a_card_that_is_turned_down_files_nothing(home, box):
    _, _, _, card = draft_and_save(home, dict(OUTSIDE))
    ok(decide(home, card, "deny"), contract.PROPOSAL)
    assert box.filed == [] and june(home).drafts.all()[-1].saved is None and not saves(home)


def test_asking_again_withdraws_the_card_before_it_so_one_card_waits(home, box):
    _, _, _, first = draft_and_save(home, dict(OUTSIDE))
    _, _, _, second = line_of(home, june(home), "draft", dict(OUTSIDE), id=the_draft(home), text=SECOND, save_to_mail=True)
    waiting = [p for p in june(home).proposals.all("waiting") if p.title == "Save a draft in your Drafts folder"]
    assert [p.id for p in waiting] == [second.id]
    assert home.get(f"/v1/proposals/{first.id}").json()["status"] == "expired"  # the words it showed are not the draft's now
    assert {d.label: d.value for d in second.details}["Draft"] == SECOND


def test_a_draft_changed_while_the_card_waits_is_not_saved_with_other_words_than_the_card_showed(home, box):
    _, _, _, card = draft_and_save(home, dict(OUTSIDE))
    ok(home.patch(f"/v1/drafts/{the_draft(home)}", json={"text": SECOND}), contract.DRAFT)
    assert home.get(f"/v1/proposals/{card.id}").json()["status"] == "expired"  # the card is withdrawn: the words it showed are gone
    fails(decide(home, card, "approve"), 409, "expired")
    assert box.filed == [] and not saves(home)


def test_a_save_by_hand_while_the_card_waits_withdraws_the_card_so_nothing_is_filed_twice(home, box):
    _, _, _, card = draft_and_save(home, dict(OUTSIDE))
    ok(home.post(f"/v1/drafts/{the_draft(home)}/save"), contract.DRAFT)
    assert home.get(f"/v1/proposals/{card.id}").json()["status"] == "expired"
    fails(decide(home, card, "approve"), 409, "expired")
    assert len(box.filed) == 1 and len(saves(home)) == 1


def test_taking_the_draft_away_withdraws_the_card_and_a_draft_with_a_card_is_not_put_away_to_make_room(home, box):
    _, _, _, card = draft_and_save(home, dict(OUTSIDE))
    draft_id = the_draft(home)
    for number in range(80):
        june(home).drafts.create("email", ["Dana Reyes"], f"Later {number}", "x")
    assert june(home).drafts.get(draft_id) is not None  # a card is waiting for it
    ok(undo(home, entry(home, "Drafted an email")), contract.ACTIVITY)  # Remove, on the entry that made it
    assert home.get(f"/v1/proposals/{card.id}").json()["status"] == "expired" and box.filed == []


def test_a_group_set_to_ask_offers_the_same_card_without_outside_text(home, box):
    june(home).gate.sentinel.autonomy.set({"drafts": "ask"})
    said, _, _, card = draft_and_save(home)
    assert "needs their OK first" in said and card is not None and box.filed == []
    decide(home, card, "approve")
    until(lambda: box.filed)
    assert len(box.inside) == 1


def test_in_a_desk_task_after_outside_text_the_save_waits_for_the_approval(home, box):
    asked = []

    async def approver(command, why, folder="", explain=None, kind="command.run", target=""):
        asked.append((kind, target))
        return "approve" if len(asked) == 2 else "deny"

    def save(**more):
        args = dict(kind="email", to=["Dana Reyes"], subject="Lease", text=FIRST, save_to_mail=True, **more)
        return home.portal.call(june(home)._use_tool, call("draft", **args), "asked", approver, dict(OUTSIDE))

    said, _, _, card = save()
    assert asked == [("mail.draft", "Dana Reyes")] and card is None  # asked in the task, no card in a chat
    assert box.filed == [] and june(home).drafts.all()[-1].saved is None
    save()
    assert len(asked) == 2 and len(box.filed) == 1 and len(saves(home)) == 1
