"""The privacy settings file, read back when the server starts: each setting by itself. An entry that can't be read never
changes another one, and falls to the stricter value. The files are made up."""

from __future__ import annotations

import json

import pytest
from june_server.privacy import DEFAULT_NEVER_SEND, PrivacyStore

KEPT = {"id": "cns_kept", "agent": "claude", "shares": ["1 photo"], "at": "2026-11-02T09:00:00+00:00"}
SAVED = {
    "cloud": "ask",
    "never_send": ["mail", "messages", "meetings", "health", "money", "location", "photos"],
    "remembered": [KEPT],
    "meetings_card": "answered",
    "added_by_update": ["meetings"],
}
# A "don't ask again" that can't be read: no id, a time that isn't one, a list of shares that isn't a list.
BAD_CONSENTS = [
    {"agent": "claude", "shares": ["1 photo"], "at": "2026-11-02T09:00:00+00:00"},
    {"id": "cns_bad", "agent": "claude", "shares": ["1 photo"], "at": "some Tuesday"},
    {"id": "cns_bad", "agent": "claude", "shares": "1 photo", "at": "2026-11-02T09:00:00+00:00"},
]


def load(tmp_path, *, on_claude: bool = False, spaces: dict | None = None, **changes) -> PrivacyStore:
    """A store started on a settings file that is ``SAVED`` with ``changes`` (a value of ``...`` leaves the key out)."""
    saved = {key: value for key, value in {**SAVED, **changes}.items() if value is not ...}
    (tmp_path / "privacy.json").write_text(json.dumps(saved))
    if spaces is not None:
        (tmp_path / "spaces.json").write_text(json.dumps(spaces))
    return PrivacyStore(30, on_claude=on_claude, path=tmp_path / "privacy.json", spaces_file=tmp_path / "spaces.json")


def as_saved(store: PrivacyStore, *but: str) -> None:
    """Every setting but the ones named reads as ``SAVED`` has it: one that can't be read changed nothing else."""
    if "cloud" not in but:
        assert store.settings.cloud == "ask"
    if "never_send" not in but:
        assert set(store.settings.never_send) == set(SAVED["never_send"])
    if "remembered" not in but:
        assert [entry.id for entry in store.settings.remembered] == ["cns_kept"]
    if "meetings_card" not in but:
        assert store.meetings_card == "answered"
    if "added_by_update" not in but:
        assert store.added_by_update == {"meetings"}


def test_a_file_that_reads_well_is_taken_as_saved(tmp_path):
    as_saved(load(tmp_path))


# --- the cloud rule ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_CONSENTS + [None], ids=["no-id", "bad-time", "bad-shares", "null"])
def test_cloud_never_stays_never_when_a_consent_cant_be_read(tmp_path, bad):
    store = load(tmp_path, cloud="never", remembered=[KEPT, bad] if bad else None)
    assert store.settings.cloud == "never"
    store.keep_home("calendar")  # the next save writes what is in effect
    assert json.loads((tmp_path / "privacy.json").read_text())["cloud"] == "never"


@pytest.mark.parametrize("cloud", ["sometimes", None, 3, ...], ids=["word", "null", "number", "missing"])
def test_a_cloud_rule_that_cant_be_read_is_never(tmp_path, cloud):
    store = load(tmp_path, cloud=cloud)
    assert store.settings.cloud == "never"
    as_saved(store, "cloud")


def test_on_a_claude_server_a_cloud_rule_that_cant_be_read_is_kept_as_never_for_home(tmp_path):
    store = load(tmp_path, on_claude=True, cloud="sometimes")
    assert store.settings.cloud == "allowed"  # Claude is the only model here
    store.keep_home("calendar")  # a change, so the file is written again
    assert json.loads((tmp_path / "privacy.json").read_text())["cloud"] == "never"  # the day it has a model at home again


@pytest.mark.parametrize("text", ['{"cloud": "allowed", "never_send": [', '["mail", "photos"]', ""], ids=["broken", "list", "empty"])
@pytest.mark.parametrize("on_claude", [False, True], ids=["home", "claude"])
def test_a_file_that_cant_be_read_as_a_whole_is_the_careful_defaults_with_cloud_never(tmp_path, text, on_claude):
    (tmp_path / "privacy.json").write_text(text)
    store = PrivacyStore(30, on_claude=on_claude, path=tmp_path / "privacy.json")
    assert store.settings.cloud == ("allowed" if on_claude else "never") and store.settings.never_send == list(DEFAULT_NEVER_SEND)
    store.keep_home("calendar")  # a change, so the file is written again
    assert json.loads((tmp_path / "privacy.json").read_text())["cloud"] == "never"


def test_with_no_file_yet_a_new_setup_asks(tmp_path):
    assert PrivacyStore(30, path=tmp_path / "privacy.json").settings.cloud == "ask"


# --- "don't ask again" ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_CONSENTS, ids=["no-id", "bad-time", "bad-shares"])
def test_a_consent_that_cant_be_read_is_dropped_and_the_others_stay(tmp_path, bad):
    store = load(tmp_path, remembered=[bad, KEPT])
    as_saved(store)  # cns_kept is there, and nothing else moved


@pytest.mark.parametrize("remembered", [None, "cns_kept", {"id": "cns_kept"}], ids=["null", "word", "object"])
def test_consents_that_arent_a_list_are_none(tmp_path, remembered):
    store = load(tmp_path, remembered=remembered)
    assert store.settings.remembered == []
    as_saved(store, "remembered")


# --- the never-send list -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("entry", ["shoes", None, 3, ["photos"]], ids=["word", "null", "number", "list"])
def test_a_never_send_entry_that_cant_be_read_keeps_the_rest_and_the_careful_defaults(tmp_path, entry):
    store = load(tmp_path, never_send=["photos", "con_acme", entry])
    assert set(store.settings.never_send) == {*DEFAULT_NEVER_SEND, "photos", "con_acme"}
    as_saved(store, "never_send", "added_by_update")
    assert store.added_by_update == {"meetings"}  # meetings is in the careful list


@pytest.mark.parametrize("never_send", [None, "mail", {"mail": True}, ...], ids=["null", "word", "object", "missing"])
def test_a_never_send_list_that_cant_be_read_is_the_careful_defaults(tmp_path, never_send):
    store = load(tmp_path, never_send=never_send)
    assert store.settings.never_send == list(DEFAULT_NEVER_SEND)
    as_saved(store, "never_send")


# --- the card about meetings, and what an update added ---------------------------------------------------------------


@pytest.mark.parametrize("card", ["maybe", None, 3], ids=["word", "null", "number"])
def test_a_meetings_card_that_cant_be_read_keeps_meetings_home_with_the_card(tmp_path, card):
    store = load(tmp_path, never_send=["mail", "photos"], meetings_card=card, added_by_update=[])
    assert "meetings" in store.settings.never_send and store.meetings_card == "due"
    assert store.settings.cloud == "ask" and [entry.id for entry in store.settings.remembered] == ["cns_kept"]


@pytest.mark.parametrize("added", ["meetings", None, {"meetings": True}], ids=["word", "null", "object"])
def test_added_by_update_that_cant_be_read_is_nothing(tmp_path, added):
    store = load(tmp_path, added_by_update=added)
    assert store.added_by_update == frozenset()  # all of the list counts as the owner's own: the stricter reading
    as_saved(store, "added_by_update")


def test_added_by_update_keeps_only_names_in_the_list(tmp_path):
    store = load(tmp_path, added_by_update=["meetings", 3, "calendar"])
    as_saved(store)


# --- the work space's rules (their own file) -----------------------------------------------------------------------


def test_a_work_rule_that_cant_be_read_is_the_default_and_the_other_stays(tmp_path):
    store = load(tmp_path, spaces={"work": {"cloud": "ask", "keep_action_items": "yes"}})
    store.add_work_space(["notes_work"])
    assert (store.work().cloud, store.work().keep_action_items) == ("ask", False)
    store = load(tmp_path, spaces={"work": {"cloud": "sometimes", "keep_action_items": True}})
    store.add_work_space(["notes_work"])
    assert (store.work().cloud, store.work().keep_action_items) == ("never", True)
    store = load(tmp_path, spaces={"work": ["cloud", "ask"]})
    store.add_work_space(["notes_work"])
    assert (store.work().cloud, store.work().keep_action_items) == ("never", False)
