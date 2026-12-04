"""Loosening a privacy setting asks for the owner's key (contract 0.10, "Loosening needs your OK"; #765).

What only keeps more at home applies at once. What lets more through (``cloud`` toward ``allowed``, a source taken out of
``never_send``, a space's ``cloud`` loosened, ``keep_action_items`` turned on, a "don't ask again") is a ``policy.change``
at tier ``auth`` that applies only when it is approved. A change that does both applies the stricter part and waits on the
rest, and the answer carries it as ``proposal``. A token alone never makes June share more.

The table below walks every field of ``Privacy`` and of the autonomy settings: a field added to either model without a row
fails ``test_every_field_has_a_row``, and each row shows that a token alone gets a request, never the change.
"""

from __future__ import annotations

import pytest

from helpers import fails
from phone import Phone
from june_server.autonomy import AutonomyPatch, AutonomyView, MoneyLimits, MoneyPatch
from june_server.models import Privacy, Space
from june_server.privacy_service import PrivacyService
from test_signed_approvals import Device, finished, pair, server, switch_on  # noqa: F401 (fixture)

URL = "/v1/settings/privacy"
AUTONOMY = "/v1/settings/autonomy"
TITLE = "Let June share more"


def patch(device: Device, body: dict, path: str = URL):
    return device.client.patch(path, json=body, headers=device._auth())


def privacy(device: Device) -> dict:
    return device.get(URL).json()


def autonomy(device: Device) -> dict:
    return device.get(AUTONOMY).json()


def work(shown: dict) -> dict:
    return next(space for space in shown["spaces"] if space["id"] == "work")


def group(shown: dict, name: str) -> str:
    return next(item["choice"] for item in shown["groups"] if item["id"] == name)


def waiting(device: Device) -> list[dict]:
    """The requests for more sharing that wait for the key."""
    return [item for item in device.get("/v1/proposals").json() if item["title"] == TITLE and item["status"] == "waiting"]


def add_work_space(server) -> None:
    server.app.state.june.privacy.add_work_space(["svc_demo"])  # the work space exists when a meeting service is set up


# --- every field has a row --------------------------------------------------------------------------------------

PRIVACY_FIELDS = {
    "cloud": "toward allowed",
    "never_send": "a source taken out",
    "remembered": "read-only: a patch ignores it. A \"don't ask again\" is made by answering a consent, and waits for the key too",
    "spaces": "a space's cloud toward allowed, keep_action_items turned on",
    "proposal": "in the answer to a change only: what waits for the key",
}
SPACE_FIELDS = {
    "id": "names the space", "label": "read-only", "cloud": "toward allowed", "keep_action_items": "turned on", "sources": "read-only",
}
AUTONOMY_FIELDS = {
    "groups": "a group's choice toward Just do it", "money": "a higher cap, or none", "signed_only": "turned off", "send_mail": "turned on",
}
MONEY_FIELDS = {
    "per_day": "a higher cap, or none", "per_purchase": "a higher cap, or none", "just_do_it": "a higher limit",
    "saved_card": "turned on: refused here, it is set in the config",
}


def test_every_field_has_a_row():
    assert set(Privacy.model_fields) == set(PRIVACY_FIELDS)
    assert set(Space.model_fields) == set(SPACE_FIELDS)
    assert set(AutonomyPatch.model_fields) == set(AUTONOMY_FIELDS) == set(AutonomyView.model_fields)
    assert set(MoneyPatch.model_fields) == set(MONEY_FIELDS) == set(MoneyLimits.model_fields)


# Each row: what the owner's own token does first (it only keeps more at home, so it applies), the loosening, and how to
# see that nothing changed. The answer to the loosening carries a request, and the setting is as it was.
WALK = [
    ("cloud, ask to allowed", URL, None, {"cloud": "allowed"}, lambda d: privacy(d)["cloud"] == "ask"),
    ("cloud, never to ask", URL, {"cloud": "never"}, {"cloud": "ask"}, lambda d: privacy(d)["cloud"] == "never"),
    ("a source out of never_send", URL, None, {"never_send": ["messages", "meetings", "health", "money", "location"]}, lambda d: "mail" in privacy(d)["never_send"]),
    ("a space's cloud", URL, None, {"spaces": [{"id": "work", "cloud": "ask"}]}, lambda d: work(privacy(d))["cloud"] == "never"),
    ("a space's keep_action_items", URL, None, {"spaces": [{"id": "work", "keep_action_items": True}]}, lambda d: work(privacy(d))["keep_action_items"] is False),
    ("a group's choice", AUTONOMY, {"groups": [{"id": "commands", "choice": "deny"}]}, {"groups": [{"id": "commands", "choice": "ask"}]}, lambda d: group(autonomy(d), "commands") == "deny"),
    ("a daily cap raised", AUTONOMY, {"money": {"per_day": {"amount": "60", "currency": "USD"}}}, {"money": {"per_day": {"amount": "90", "currency": "USD"}}}, lambda d: autonomy(d)["money"]["per_day"]["amount"] == "60"),
    ("a purchase cap raised", AUTONOMY, {"money": {"per_purchase": {"amount": "30", "currency": "USD"}}}, {"money": {"per_purchase": {"amount": "40", "currency": "USD"}}}, lambda d: autonomy(d)["money"]["per_purchase"]["amount"] == "30"),
    ("a daily cap cleared", AUTONOMY, {"money": {"per_day": {"amount": "60", "currency": "USD"}}}, {"money": {"per_day": None}}, lambda d: autonomy(d)["money"]["per_day"]["amount"] == "60"),
    ("the just-do-it limit raised", AUTONOMY, None, {"money": {"just_do_it": {"amount": "50", "currency": "USD"}}}, lambda d: autonomy(d)["money"].get("just_do_it") is None),
    ("sending mail turned on", AUTONOMY, None, {"send_mail": True}, lambda d: autonomy(d)["send_mail"] is False),
]


@pytest.mark.parametrize("row", WALK, ids=[row[0] for row in WALK])
def test_a_token_alone_gets_a_request_for_each_loosening_never_the_change(server, row):
    name, path, first, loosen, unchanged = row
    add_work_space(server)
    caller = pair(server, "Old phone")  # a token, and nothing else
    if first is not None:
        assert patch(caller, first, path).status_code == 200  # the owner's own token may keep more at home or cap more
    answer = patch(caller, loosen, path)
    assert answer.status_code == 200, (name, answer.text)
    request = answer.json().get("proposal")
    assert request is not None, f"{name}: the answer carries no request"
    assert request["tier"] == "auth" and request["intent"]["kind"] == "policy.change", name
    assert unchanged(caller), f"{name}: it applied without the key"


def test_signed_only_turned_off_by_a_token_alone_is_a_request(server):
    phone = pair(server, "iPhone", Phone())  # signs, so signed only is on
    token = pair(server, "Old phone")
    switch_on(server, token)  # (a device paired after one that signs waits and opens nothing until the owner approves it)
    assert autonomy(token)["signed_only"] is True
    answer = patch(token, {"signed_only": False}, AUTONOMY)
    assert answer.status_code == 200 and answer.json()["proposal"]["tier"] == "auth"
    assert autonomy(phone)["signed_only"] is True


def test_the_saved_card_is_refused_not_applied(server):
    token = pair(server, "Old phone")
    fails(patch(token, {"money": {"saved_card": True}}, AUTONOMY), 422, "invalid_request")
    assert autonomy(token)["money"]["saved_card"] is False


def test_a_patch_cannot_make_a_dont_ask_again(server):
    token = pair(server, "Old phone")
    answer = patch(token, {"remembered": [{"id": "cns_forged", "agent": "claude", "shares": ["Your message"], "at": "2026-12-04T10:00:00+00:00"}]})
    assert answer.status_code == 200 and answer.json()["remembered"] == [] and "proposal" not in answer.json()
    assert privacy(token)["remembered"] == []


# --- what applies at once, what waits, and what the card says --------------------------------------------------------


def test_a_change_that_only_keeps_more_at_home_applies_at_once_with_no_request(server):
    token = pair(server, "Old phone")
    answer = patch(token, {"cloud": "never", "never_send": ["mail", "messages", "meetings", "health", "money", "location", "photos"]})
    assert answer.status_code == 200 and "proposal" not in answer.json()
    assert answer.json()["cloud"] == "never" and "photos" in answer.json()["never_send"]
    assert privacy(token)["cloud"] == "never" and waiting(token) == []


def test_a_mixed_change_applies_the_stricter_part_and_waits_on_the_rest(server):
    phone = pair(server, "iPhone", Phone())
    answer = patch(phone, {"never_send": ["messages", "meetings", "health", "money", "location", "photos"]})  # photos in, mail out
    shown = answer.json()
    assert answer.status_code == 200 and "photos" in shown["never_send"] and "mail" in shown["never_send"]  # the stricter part is in, mail is still kept home
    request = shown["proposal"]
    assert [(item["label"], item["value"]) for item in request["details"]] == [("Mail", "no longer kept at home")]
    assert phone.approve(request["id"]).status_code == 200
    assert finished(phone, request["id"])["status"] == "done"
    assert sorted(privacy(phone)["never_send"]) == sorted(["messages", "meetings", "health", "money", "location", "photos"])  # mail is out, photos stays


def test_the_card_names_each_thing_that_would_loosen_in_the_owners_words(server):
    add_work_space(server)
    phone = pair(server, "iPhone", Phone())
    assert patch(phone, {"cloud": "never"}).status_code == 200
    answer = patch(phone, {"cloud": "allowed", "never_send": ["messages", "meetings", "health", "money", "location"], "spaces": [{"id": "work", "cloud": "ask", "keep_action_items": True}]})
    request = answer.json()["proposal"]
    assert request["title"] == TITLE and request["tier"] == "auth" and request["intent"]["kind"] == "policy.change" and request["intent"]["target"] == "privacy"
    assert {(item["label"], item["value"]) for item in request["details"]} == {
        ("Cloud models", "never to allowed"),
        ("Mail", "no longer kept at home"),
        ("Work space", "cloud models: never to ask me first"),
        ("Work space", "keeps your action items: off to on"),
    }
    assert request["summary"] == "4 settings that send more to cloud models."
    content = phone.get(f"/v1/proposals/{request['id']}/content").text
    assert '"policy": "privacy"' in content and "no longer kept at home" in content  # what the key signs says the same


def test_approving_applies_it_and_saying_no_does_not(server):
    phone = pair(server, "iPhone", Phone())
    first = patch(phone, {"cloud": "allowed"}).json()["proposal"]
    assert phone.post(f"/v1/proposals/{first['id']}", {"decision": "deny", "revision": first["revision"]}).status_code == 200
    assert privacy(phone)["cloud"] == "ask" and waiting(phone) == []
    second = patch(phone, {"cloud": "allowed"}).json()["proposal"]
    assert phone.approve(second["id"]).status_code == 200
    assert finished(phone, second["id"])["status"] == "done"
    assert privacy(phone)["cloud"] == "allowed"


def test_it_asks_for_the_key_not_a_tap_and_not_a_token(server):
    phone = pair(server, "iPhone", Phone())  # signs, so signed only is on
    token = pair(server, "Old phone")
    switch_on(server, token)  # (a device paired after one that signs waits and opens nothing until the owner approves it)
    request = patch(token, {"cloud": "allowed"}).json()["proposal"]
    fails(token.approve_unsigned(request["id"]), 403, "signature_required")  # a token alone can't say yes
    assert phone.approve(request["id"], key="tap").status_code == 403  # nor can the small key
    assert privacy(phone)["cloud"] == "ask"
    assert phone.approve(request["id"]).status_code == 200  # the key can
    assert finished(phone, request["id"])["status"] == "done" and privacy(phone)["cloud"] == "allowed"


def test_one_request_waits_at_a_time_and_a_stricter_choice_ends_it(server):
    phone = pair(server, "iPhone", Phone())
    first = patch(phone, {"cloud": "allowed"}).json()["proposal"]
    again = patch(phone, {"cloud": "allowed"}).json()["proposal"]
    assert again["id"] == first["id"]  # the same wait: the same request
    both = patch(phone, {"never_send": ["messages", "meetings", "health", "money", "location"]}).json()["proposal"]
    assert phone.proposal(first["id"])["status"] == "expired"  # replaced by one that holds both
    assert {item["label"] for item in both["details"]} == {"Cloud models", "Mail"}
    answer = patch(phone, {"cloud": "never"})  # a stricter choice for the cloud ends its wait, and the other stays
    assert privacy(phone)["cloud"] == "never"
    left = answer.json()["proposal"]
    assert [item["label"] for item in left["details"]] == ["Mail"] and phone.proposal(both["id"])["status"] == "expired"


def test_asking_for_what_already_holds_asks_nothing(server):
    phone = pair(server, "iPhone", Phone())
    request = patch(phone, {"cloud": "allowed"}).json()["proposal"]
    assert phone.approve(request["id"]).status_code == 200
    assert finished(phone, request["id"])["status"] == "done"
    assert patch(phone, {"cloud": "allowed"}).json().get("proposal") is None  # it holds already: nothing to ask


# --- "don't ask again" is a standing loosening too ------------------------------------------------------------------


def ask(server) -> str:
    """June asks whether a message may go to Claude: the question that "don't ask again" answers."""
    state = server.app.state.june
    consent_id, _future = server.portal.call(state.privacy.ask, ["Your message"])
    return consent_id


def test_dont_ask_again_waits_for_the_key_and_this_once_does_not(server):
    phone = pair(server, "iPhone", Phone())
    consent_id = ask(server)
    answered = phone.post(f"/v1/consents/{consent_id}", {"allow": True, "remember": True})
    assert answered.status_code == 204
    assert privacy(phone)["remembered"] == []  # not yet: it lets more through for good
    [request] = waiting(phone)
    assert [(item["label"], item["value"]) for item in request["details"]] == [("Cloud models", "don't ask again")]
    assert request["tier"] == "auth" and request["intent"]["kind"] == "policy.change"
    assert phone.approve(request["id"]).status_code == 200
    assert finished(phone, request["id"])["status"] == "done"
    assert [entry["id"] for entry in privacy(phone)["remembered"]] == [consent_id]


def test_answering_this_once_makes_no_request(server):
    phone = pair(server, "iPhone", Phone())
    assert phone.post(f"/v1/consents/{ask(server)}", {"allow": True}).status_code == 204
    assert waiting(phone) == [] and privacy(phone)["remembered"] == []


def test_a_dont_ask_again_for_a_rule_that_changed_since_is_not_made(server):
    phone = pair(server, "iPhone", Phone())
    consent_id = ask(server)
    assert phone.post(f"/v1/consents/{consent_id}", {"allow": True, "remember": True}).status_code == 204
    [request] = waiting(phone)
    assert patch(phone, {"cloud": "never"}).status_code == 200  # a new rule replaces every "don't ask again", waiting ones too
    assert phone.proposal(request["id"])["status"] == "expired"
    assert privacy(phone)["remembered"] == [] and waiting(phone) == []


# --- the gate's log: each change, with the device that made it ------------------------------------------------------


def privacy_lines(server) -> list[dict]:
    return [entry for entry in server.app.state.sentinel.tail(200) if entry.get("kind") == "privacy"]


def test_each_change_is_a_line_in_the_gates_log_with_its_device(server):
    phone = pair(server, "iPhone", Phone())
    token = pair(server, "Old phone")
    switch_on(server, token)  # (a device paired after one that signs waits and opens nothing until the owner approves it)
    patch(token, {"cloud": "never"})  # applies at once
    request = patch(token, {"cloud": "allowed"}).json()["proposal"]  # waits
    assert [(entry["by"], entry["device"], entry["target"], entry["detail"]) for entry in privacy_lines(server)] == [
        ("Old phone", token.id, "cloud", "stricter: ask me first to never")
    ]
    assert phone.approve(request["id"]).status_code == 200
    assert finished(phone, request["id"])["status"] == "done"
    assert [(entry["by"], entry["device"], entry["target"], entry["detail"]) for entry in privacy_lines(server)][-1] == (
        "iPhone", phone.id, "cloud", "approved: never to allowed"
    )


# --- one service for the server ---------------------------------------------------------------------------------------


def test_the_server_makes_its_one_service_when_it_starts_and_no_request_makes_one(server, monkeypatch):
    """Two first requests at the same moment must not each make a service: each would hold a waiting request of its own, and a
    later stricter choice would end only one of them."""
    made: list[PrivacyService] = []
    real = PrivacyService.__init__

    def counting(self, *args, **more):
        made.append(self)
        real(self, *args, **more)

    monkeypatch.setattr(PrivacyService, "__init__", counting)
    phone = pair(server, "iPhone", Phone())
    assert privacy(phone)["cloud"] in ("never", "ask", "allowed")
    assert patch(phone, {"cloud": "never"}).status_code == 200
    assert patch(phone, {"cloud": "allowed"}).json()["proposal"]["title"] == TITLE
    assert made == []
    assert isinstance(server.app.state.june.privacy_service, PrivacyService)
