"""Issue 465: Drafts folder saves have no What June Did entry, and a held save has no card.

The contract says each save is in What June Did, with an Undo that removes the copy if it's still there. Today `GET /activity`
lists only "Drafted an email" and "Changed the draft", and nothing offers to take the copy out of the owner's Drafts folder.
And after the conversation has read outside text (mail), a save June asks for on her own is held with no card at all: the
model is told it waits for the owner, who is never asked.

(The third gap in the issue, an Undo that leaves a copy the owner edited and says nothing, waits for the fix to say how it
will say it.)

The first test passes on main now (each save is in What June Did, with an Undo that takes the copy out); the second, the held
save with no card, is still marked.
"""

from __future__ import annotations

from fake_imap import address

from .harness.flows import known_defect
from .harness.model import call
from .test_mail import clear_drafts, drafted, june, mail  # noqa: F401  (june and mail are fixtures: the server and its mail account)


def copies(mail) -> list:
    return [m for m in mail.box.messages if m.folder == "Drafts"]


def test_each_save_to_the_drafts_folder_is_in_what_june_did_and_its_undo_takes_the_copy_out(june, phone, mail, model):
    clear_drafts(mail)
    draft = drafted(phone, model)
    known = {item["id"] for item in phone.get("/activity").json()["items"]}
    assert phone.post(f"/drafts/{draft['id']}/save").status_code == 200
    assert len(copies(mail)) == 1

    new = [item for item in phone.get("/activity").json()["items"] if item["id"] not in known]
    assert len(new) == 1 and new[0].get("undo"), f"the save is not in What June Did with an Undo: {new}"
    assert phone.post(f"/activity/{new[0]['id']}/undo").status_code == 200
    assert copies(mail) == []  # the copy in the owner's Drafts folder is gone
    assert not phone.get(f"/drafts/{draft['id']}").json().get("saved")  # and the app no longer says it is saved


@known_defect(465, "a save June asks for after reading mail is held and the owner is never asked")
def test_a_save_that_is_held_after_reading_mail_is_offered_to_the_owner_on_a_card(june, phone, mail, model):
    clear_drafts(mail)
    model.script(
        call("search_messages", query="lake"),  # she reads mail: the turn has read outside text
        call("draft", kind="email", to=[address("ana")], subject="Re: Trip to the lake", text="Saturday works.", save_to_mail=True),
        "It is waiting for you.",
    )
    reply = phone.chat("answer Ana about the lake trip and put it in my Drafts folder")
    assert any(p["intent"]["kind"] == "mail.draft" for p in reply.proposals), f"no card was made: {reply.names}"
    assert copies(mail) == []  # nothing was filed before the owner agreed
