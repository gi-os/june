"""Meetings stay home (issue 763): their own entry in never_send, on for a new setup. A server set up before gets it
too, in effect at once, with a one-time card on Today that says so and offers the way out, which asks for the owner's
key: the request any change that lets more through makes (privacy_service.py), in words that name transcripts.
Every read of a meeting for a model follows the list, and a model at home writes the notes wherever there is one.
The meetings and their words are made up."""

from __future__ import annotations

import datetime as dt
import json

import contract
import pytest
from helpers import ok, until
from june_server import clock
from june_server.life import MEETINGS_KEEP, MEETINGS_LET_CLAUDE
from june_server.meetings import NOTES_WAIT
from june_server.memory.pagefile import Source
from june_server.models import Card, PrivacyPatch, SourceRef
from june_server.privacy import LEGACY_NEVER_SEND, PrivacyStore
from june_server.saving import NotSaved
from test_meetings_record import NotesBrain, audio, home  # noqa: F401 (fixture)


class Claude(NotesBrain):
    """Claude, as far as the notes go: a cloud model that remembers what it was shown."""

    where = "cloud"


def saved_before_meetings(tmp_path):
    """A settings file from a server set up before meetings joined the list."""
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"cloud": "ask", "never_send": ["messages", "health", "money", "location"], "remembered": []}))
    return path


# What the key signs to let meetings out: one line, and it names transcripts.
SIGNED = [{"setting": "never_send:meetings", "label": "Meeting notes and transcripts", "change": "may be sent to Claude"}]


def meetings_out(state) -> None:
    """Meetings taken out of never_send, as an approved request leaves them (the store applies it and asks nobody)."""
    state.privacy.patch(PrivacyPatch(never_send=[category for category in state.privacy.settings.never_send if category != "meetings"]))


def requests(state) -> list:
    """The requests to let June share more that wait for the key."""
    return [proposal for proposal in state.proposals.all("waiting") if proposal.title == "Let June share more"]


def meetings_cards(client) -> list[dict]:
    today = ok(client.get("/v1/today"), contract.TODAY)
    return [card for card in today["cards"] if any(action["id"] == MEETINGS_KEEP for action in card["actions"])]


def approve(client, proposal_id: str) -> dict:
    answer = client.post(f"/v1/proposals/{proposal_id}", json={"decision": "approve", "revision": 1})
    assert answer.status_code == 200, answer.text
    return until(lambda: (now := client.get(f"/v1/proposals/{proposal_id}").json())["status"] in ("done", "failed") and now)


def today_at_noon() -> str:
    return dt.datetime.combine(clock.today(), dt.time(12, 0)).astimezone().isoformat()


# --- the list, and a server set up before -------------------------------------------------------------------


def test_a_new_setup_keeps_meetings_home_and_has_no_card(tmp_path):
    store = PrivacyStore(30, path=tmp_path / "privacy.json")
    assert "meetings" in store.settings.never_send and not store.meetings_card_open()
    assert json.loads((tmp_path / "privacy.json").read_text())["meetings_card"] == "none"


def test_a_server_set_up_before_keeps_meetings_home_at_once_with_one_card(tmp_path):
    path = saved_before_meetings(tmp_path)
    store = PrivacyStore(30, path=path)
    assert "meetings" in store.settings.never_send and store.meetings_card == "due"  # in effect before anyone answers
    saved = json.loads(path.read_text())
    assert "meetings" in saved["never_send"] and saved["meetings_card"] == "due" and saved["added_by_update"] == ["meetings"]
    again = PrivacyStore(30, path=path)  # a restart: the same card, not a second one
    assert again.meetings_card == "due" and again.settings.never_send == store.settings.never_send

    older = PrivacyStore(30, path=tmp_path / "older.json", set_up_before=True)  # in use before, with no settings file yet
    assert set(older.settings.never_send) == {*LEGACY_NEVER_SEND, "meetings"} and older.meetings_card == "due"


@pytest.mark.parametrize("on_claude", [False, True], ids=["home", "claude"])
@pytest.mark.parametrize(
    "remembered",
    [
        [{"agent": "claude", "shares": ["1 photo"], "at": "2026-11-02T09:00:00+00:00"}],  # a consent that no longer validates
        None,
        [{"id": "cns_a1", "agent": "claude", "shares": ["1 photo"], "at": "some Tuesday"}],  # a time that can't be read
    ],
    ids=["invalid", "null", "bad-time"],
)
def test_an_old_file_with_an_entry_that_cant_be_read_still_keeps_meetings_home(tmp_path, remembered, on_claude):
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"cloud": "ask", "never_send": ["messages", "health", "money", "location"], "remembered": remembered}))
    store = PrivacyStore(30, path=path, on_claude=on_claude)
    assert "meetings" in store.settings.never_send and store.meetings_card == "due"
    saved = json.loads(path.read_text())
    assert "meetings" in saved["never_send"] and saved["meetings_card"] == "due" and saved["added_by_update"] == ["meetings"]


def test_the_card_stays_on_today_until_it_is_answered_and_never_comes_twice(home):
    state, client = home.state, home.client
    state.privacy._keep_meetings_home()  # what a server set up before gets at its first start
    (card,) = meetings_cards(client)
    assert card["title"] == "Meetings now stay home"
    assert [action["label"] for action in card["actions"]] == ["Keep at home", "Let Claude read meeting notes and transcripts"]
    assert state.privacy.meetings_card == "shown"  # set once it was really on Today
    assert [again["id"] for again in meetings_cards(client)] == [card["id"]]  # the one card, until it is answered

    ok(client.post(f"/v1/cards/{card['id']}/actions/{MEETINGS_KEEP}"), contract.CARD)
    assert meetings_cards(client) == [] and "meetings" in state.privacy.settings.never_send
    assert json.loads((state.settings.server.data_dir / "privacy.json").read_text())["meetings_card"] == "answered"


def test_letting_claude_read_meetings_asks_for_the_key_and_names_transcripts(home):
    state, client = home.state, home.client
    state.privacy._keep_meetings_home()
    (card,) = meetings_cards(client)
    ok(client.post(f"/v1/cards/{card['id']}/actions/{MEETINGS_LET_CLAUDE}"), contract.CARD)
    (asked,) = requests(state)
    assert asked.tier == "auth" and asked.summary == "Meeting notes and transcripts: may be sent to Claude"
    assert json.loads(state.proposals.content(asked.id))["loosen"] == SIGNED  # what the phone signs says so
    assert "meetings" in state.privacy.settings.never_send and meetings_cards(client) == []  # no answer yet: still home

    assert approve(client, asked.id)["status"] == "done"
    assert "meetings" not in state.privacy.settings.never_send


def test_a_request_that_cant_be_kept_leaves_the_card_on_today(home, monkeypatch):
    state, client = home.state, home.client
    state.privacy._keep_meetings_home()
    (card,) = meetings_cards(client)

    def cannot(category):
        raise NotSaved("This couldn't be saved, so nothing changed.", kept=False, why="the disk is full")

    monkeypatch.setattr(state.privacy_service, "ask_to_send", cannot)
    assert client.post(f"/v1/cards/{card['id']}/actions/{MEETINGS_LET_CLAUDE}").status_code == 503
    assert [again["id"] for again in meetings_cards(client)] == [card["id"]] and state.privacy.meetings_card == "shown"


def test_the_card_asks_in_the_one_request_and_leaves_what_else_waits(home):
    state, client = home.state, home.client
    cloud = ok(client.patch("/v1/settings/privacy", json={"cloud": "allowed"}), contract.PRIVACY)["proposal"]  # waits for the key
    state.privacy._keep_meetings_home()
    (card,) = meetings_cards(client)
    ok(client.post(f"/v1/cards/{card['id']}/actions/{MEETINGS_LET_CLAUDE}"), contract.CARD)
    (asked,) = requests(state)  # one request waits at a time: the cloud rule is still in it
    assert asked.id != cloud["id"] and sorted(line["setting"] for line in json.loads(state.proposals.content(asked.id))["loosen"]) == [
        "cloud", "never_send:meetings",
    ]
    assert state.privacy_service.ask_to_send("meetings").id == asked.id  # asked again: the same request
    assert approve(client, asked.id)["status"] == "done"
    assert state.privacy.settings.cloud == "allowed" and "meetings" not in state.privacy.settings.never_send
    assert state.privacy_service.ask_to_send("meetings") is None and requests(state) == []  # nothing left to ask


def test_a_privacy_change_that_takes_meetings_out_waits_for_that_request(home):
    state, client = home.state, home.client
    now = ok(client.get("/v1/settings/privacy"), contract.PRIVACY)
    assert "meetings" in now["never_send"] and "proposal" not in now
    wanted = [category for category in now["never_send"] if category != "meetings"]
    changed = ok(client.patch("/v1/settings/privacy", json={"never_send": wanted}), contract.PRIVACY)
    assert "meetings" in changed["never_send"] and changed["proposal"]["summary"] == "Meeting notes and transcripts: may be sent to Claude"
    assert json.loads(state.proposals.content(changed["proposal"]["id"]))["loosen"] == SIGNED
    again = ok(client.patch("/v1/settings/privacy", json={"never_send": wanted}), contract.PRIVACY)
    assert again["proposal"]["id"] == changed["proposal"]["id"]  # one request, not two


def test_meetings_kept_home_by_the_update_do_not_stop_what_was_set_up_before(home):
    state, cloud = home.state, Claude()
    meetings_out(state)  # as on a server from before: meetings weren't in the list
    was = state.withheld_for(cloud)  # what a cloud job set up then keeps home
    state.privacy._keep_meetings_home()
    assert "meetings" in state.withheld_for(cloud) and not state._tightened(cloud, was)
    meetings_out(state)
    state.privacy.keep_home("meetings")  # now it's the owner keeping more at home
    assert state._tightened(cloud, was)


# --- every read of a meeting for a model --------------------------------------------------------------------


def test_the_calendar_tool_leaves_meetings_out_while_they_stay_home(home):
    state, cloud = home.state, Claude()
    home.new(title="Open day planning", starts_at=today_at_noon())
    day = {"from": clock.today().isoformat(), "to": clock.today().isoformat()}
    text, _ = state.agent_tools.calendar(day, state.withheld_for(cloud), {})
    assert "Open day planning" not in text
    meetings_out(state)
    text, _ = state.agent_tools.calendar(day, state.withheld_for(cloud), {})
    assert "Open day planning" in text


def test_a_fact_kept_from_a_meeting_follows_the_list(home):
    state, cloud = home.state, Claude()
    store = state.mine.store
    page = store.create("project", "Open day")
    store.add_fact(page.id, "The open day is on the first Saturday of March", source=Source(kind="meeting", id="src_mtg_1", title="Open day planning"))

    def seen() -> list[str]:
        return [fact.text for shown in state.shield([store.get(page.id)], state.withheld_for(cloud)) for fact in shown.facts]

    assert "The open day is on the first Saturday of March" not in seen()
    meetings_out(state)
    assert "The open day is on the first Saturday of March" in seen()


def test_a_cloud_model_reads_nothing_of_a_meeting_while_meetings_stay_home(home):
    state = home.state
    meeting = home.new(title="Open day")["id"]
    home.send(meeting, audio())
    home.finished(meeting)
    assert state.meetings.read_for_model(meeting, where="cloud", withheld=state.withheld_for(Claude())) is None
    assert state.meetings.read_for_model(meeting, where="cloud") is None  # a caller that didn't say gets nothing
    meetings_out(state)
    text = state.meetings.read_for_model(meeting, where="cloud", withheld=state.withheld_for(Claude()))
    assert "first Saturday of March" in text and "<<<untrusted" in text and "4242 4242 4242 4242" not in text  # fenced, masked


def test_a_push_about_a_meeting_has_none_of_its_words_whatever_the_list_says(home):
    notifier = home.state.notifier
    card = Card(
        id="card_owed", kind="promise", tag="You owe", pebble="ochre", title="Send the invitations", body="From Open day planning",
        actions=[], sources=[SourceRef(kind="meeting", id="src_mtg_1", title="Open day planning", at=clock.now())], created_at=clock.now(),
    )
    assert notifier.card_private(card) and notifier.is_private(text="Send me the transcript of the open day call")
    assert not notifier.is_private(text="Team meeting at 3")  # an event on your calendar follows the calendar
    meetings_out(home.state)  # Claude may read them now: the push service still gets only the generic words
    assert notifier.card_private(card) and notifier.is_private(text="Send me the transcript of the open day call")
    assert not notifier.is_private(text="Team meeting at 3")


# --- the notes -------------------------------------------------------------------------------------------------


def test_a_model_at_home_writes_the_notes_even_when_meetings_may_leave(home):
    claude = Claude()
    home.state.cloud_brain = lambda hard=False: claude
    meetings_out(home.state)
    meeting = home.new(title="Open day")["id"]
    home.send(meeting, audio())
    home.finished(meeting)
    assert home.brain.prompts and not claude.prompts


def test_with_no_model_at_home_the_notes_wait_while_meetings_stay_home(home):
    state, claude = home.state, Claude()
    state._local = None  # a server with no model at home
    state.cloud_brain = lambda hard=False: claude
    meeting = home.new(title="Open day")["id"]
    home.send(meeting, audio())
    until(lambda: home.get(meeting).get("progress", {}).get("detail") == NOTES_WAIT)
    assert not claude.prompts

    meetings_out(state)  # the owner took them out, with Face ID
    assert home.finished(meeting)["notes"]["summary"]
    shown = json.dumps(claude.prompts)
    assert "first Saturday of March" in shown and "<<<untrusted" in shown and "4242 4242 4242 4242" not in shown  # masked first
