"""Privacy settings, and where a chat message is answered: at home or in the cloud."""

import dataclasses
import json

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import approve_privacy_requests, approve_waiting, empty, fails, live, loosen_privacy, ok, set_privacy
from june_server.app import create_app
from test_real_server import real_settings  # noqa: F401 (fixture)

WEB = "Search the web for a good bread recipe"


def chat(client, answer=None, **body):
    """Send a message and read the whole stream. `answer` is the reply to a consent question."""
    events = []
    with client.stream("POST", "/v1/chat/messages", json=body) as response:
        for name, data in live(response, contract.CHAT_EVENTS):
            events.append((name, data))
            if name == "consent" and answer is not None:
                empty(client.post(f"/v1/consents/{data['id']}", json=answer))
    assert events[-1][0] == "done"
    return events


def names(events):
    return [name for name, _ in events]


def test_privacy_starts_careful(client):
    privacy = ok(client.get("/v1/settings/privacy"), contract.PRIVACY)
    assert privacy == {"cloud": "ask", "never_send": ["mail", "messages", "meetings", "health", "money", "location"], "remembered": []}


def test_changing_privacy(client):
    changed = ok(client.patch("/v1/settings/privacy", json={"cloud": "allowed"}), contract.PRIVACY)
    assert changed["cloud"] == "ask" and changed["proposal"]["tier"] == "auth"  # letting more through waits for the key
    approve_waiting(client, changed["proposal"])
    changed = ok(client.get("/v1/settings/privacy"), contract.PRIVACY)
    assert changed["cloud"] == "allowed" and len(changed["never_send"]) == 6 and changed["remembered"] == []
    changed = ok(client.patch("/v1/settings/privacy", json={"never_send": ["money", "mail", "meetings"]}), contract.PRIVACY)
    assert len(changed["never_send"]) == 6 and changed["proposal"]["summary"] == "3 settings that send more to cloud models."
    approve_waiting(client, changed["proposal"])
    changed = ok(client.get("/v1/settings/privacy"), contract.PRIVACY)
    assert (changed["cloud"], sorted(changed["never_send"])) == ("allowed", ["mail", "meetings", "money"])

    fails(client.patch("/v1/settings/privacy", json={"never_send": ["shoes"]}), 422, "invalid_request")
    fails(client.patch("/v1/settings/privacy", json={"cloud": "sometimes"}), 422, "invalid_request")
    assert client.get("/v1/settings/privacy").json() == changed


def test_no_agent_means_the_local_model(client, settings):
    # An app that predates `auto` leaves `agent` out. It must never be asked
    # about the cloud, or find its messages going there.
    events = chat(client, text=WEB)
    assert "consent" not in names(events)
    assert (events[-1][1]["where"], events[-1][1]["model"]) == ("local", settings.gpu.main_model)


def test_auto_stays_home_when_home_is_enough(client):
    events = chat(client, text="What did I promise Sam?", agent="auto")
    assert "consent" not in names(events) and events[-1][1]["where"] == "local"
    assert "sources" not in events[-1][1]


def test_auto_asks_before_using_the_cloud(client, settings):
    events = chat(client, answer={"allow": True, "remember": False}, text=WEB, agent="auto")
    assert names(events)[0] == "consent"
    asked = events[0][1]
    assert (asked["agent"], asked["shares"]) == ("claude", ["Your message"])
    done = events[-1][1]
    assert (done["where"], done["model"]) == ("cloud", settings.claude.default_model)
    # A cloud answer says what it read on the web.
    assert [(source["kind"], source["url"].startswith("https://")) for source in done["sources"]] == [("web", True)]
    # Saying yes once is not a standing yes.
    assert names(chat(client, answer={"allow": False}, text=WEB, agent="auto"))[0] == "consent"


def test_saying_no_keeps_it_local(client):
    events = chat(client, answer={"allow": False}, text=WEB, agent="auto")
    assert names(events)[0] == "consent"
    assert events[-1][1]["where"] == "local" and "sources" not in events[-1][1]


def test_no_answer_in_time_means_no(settings):
    impatient = dataclasses.replace(settings, consent_seconds=1)
    with TestClient(create_app(impatient), client=("127.0.0.1", 50000)) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"
        events = chat(client, text=WEB, agent="auto")
        assert names(events)[0] == "consent" and events[-1][1]["where"] == "local"
        # The question is closed: a late answer finds nothing to answer.
        fails(client.post(f"/v1/consents/{events[0][1]['id']}", json={"allow": True}), 404, "not_found")


def test_remember_stops_the_asking_until_you_take_it_back(client):
    asked = chat(client, answer={"allow": True, "remember": True}, text=WEB, agent="auto")[0][1]
    # "Don't ask again" lets more through for good, so it waits for the key, and until then June asks as before.
    assert "consent" in names(chat(client, answer={"allow": False}, text=WEB, agent="auto"))
    assert approve_privacy_requests(client) == 1
    events = chat(client, text=WEB, agent="auto")
    assert "consent" not in names(events) and events[-1][1]["where"] == "cloud"

    # It is listed, so it can be found and taken back.
    remembered = ok(client.get("/v1/settings/privacy"), contract.PRIVACY)["remembered"]
    assert [(entry["id"], entry["agent"], entry["shares"]) for entry in remembered] == [(asked["id"], "claude", ["Your message"])]
    # PATCH cannot write the list.
    patched = client.patch("/v1/settings/privacy", json={"remembered": []}).json()
    assert patched["remembered"] == remembered

    assert client.delete(f"/v1/consents/{asked['id']}").status_code == 204
    assert client.get("/v1/settings/privacy").json()["remembered"] == []
    assert names(chat(client, answer={"allow": False}, text=WEB, agent="auto"))[0] == "consent"
    fails(client.delete(f"/v1/consents/{asked['id']}"), 404, "not_found")


def test_a_remembered_yes_ends_when_the_rule_changes_and_never_beats_never_send(client):
    chat(client, answer={"allow": True, "remember": True}, text=WEB, agent="auto")
    assert approve_privacy_requests(client) == 1
    # What you marked never-send stays home even with a remembered yes.
    assert chat(client, text="Search the web for why my bank balance dropped", agent="auto")[-1][1]["where"] == "local"
    set_privacy(client, {"cloud": "never"})
    assert client.get("/v1/settings/privacy").json()["remembered"] == []
    assert chat(client, text=WEB, agent="auto")[-1][1]["where"] == "local"
    set_privacy(client, {"cloud": "ask"})
    assert names(chat(client, answer={"allow": False}, text=WEB, agent="auto"))[0] == "consent"


def test_saying_yes_without_remember_is_not_listed(client):
    chat(client, answer={"allow": True}, text=WEB, agent="auto")
    chat(client, answer={"allow": False, "remember": True}, text=WEB, agent="auto")  # a remembered no is not a thing
    assert client.get("/v1/settings/privacy").json()["remembered"] == []


def test_allowed_and_never(client):
    set_privacy(client, {"cloud": "allowed"})
    events = chat(client, text=WEB, agent="auto")
    assert "consent" not in names(events) and events[-1][1]["where"] == "cloud"

    set_privacy(client, {"cloud": "never"})
    events = chat(client, text=WEB, agent="auto")
    assert "consent" not in names(events) and events[-1][1]["where"] == "local"
    # Picking the cloud agent yourself does not get around "never".
    before = client.get("/v1/chat/messages").json()
    fails(client.post("/v1/chat/messages", json={"text": WEB, "agent": "claude"}), 409, "conflict")
    assert client.get("/v1/chat/messages").json() == before


def test_what_you_marked_never_send_stays_home(client):
    set_privacy(client, {"cloud": "allowed"})
    events = chat(client, text="Search the web for why my bank balance dropped", agent="auto")
    assert events[-1][1]["where"] == "local"


def test_photos_are_listed_in_what_would_be_shared(client):
    import io

    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (40, 30), "#A9BCA0").save(data, "JPEG")
    ref = client.post("/v1/uploads", content=data.getvalue(), headers={"Content-Type": "image/jpeg"}).json()
    events = chat(client, answer={"allow": False}, text=WEB, agent="auto", images=[ref["id"]])
    assert events[0][1]["shares"] == ["Your message", "1 photo"]


def test_picking_the_cloud_agent_yourself_needs_no_question(client, settings):
    events = chat(client, text="Hello", agent="claude")
    assert "consent" not in names(events)
    assert (events[-1][1]["where"], events[-1][1]["model"]) == ("cloud", settings.claude.default_model)


def test_consents_that_do_not_exist(client):
    fails(client.post("/v1/consents/cns_nope", json={"allow": True}), 404, "not_found")
    fails(client.post("/v1/consents/cns_nope", json={}), 422, "invalid_request")


def test_june_can_propose_something_in_chat(client):
    events = chat(client, text="Please order my usual latte")
    proposals = [data for name, data in events if name == "proposal"]
    assert len(proposals) == 1 and proposals[0]["status"] == "waiting" and "cost" in proposals[0]
    assert events[-1][1]["proposals"] == proposals
    # It is a real proposal: it can be found and answered like any other.
    assert ok(client.get(f"/v1/proposals/{proposals[0]['id']}"), contract.PROPOSAL) == proposals[0]
    answer = {"decision": "deny", "revision": proposals[0]["revision"]}
    assert client.post(f"/v1/proposals/{proposals[0]['id']}", json=answer).json()["status"] == "denied"

    booking = chat(client, text="Can you book a table for tonight?")[-1][1]["proposals"]
    assert booking[0]["kind"] == "booking" and booking[0]["id"] != proposals[0]["id"]
    assert "proposals" not in chat(client, text="Thanks")[-1][1]


def test_history_says_where_each_answer_ran(client):
    chat(client, text="Hello", agent="claude")
    history = ok(client.get("/v1/chat/messages"), [contract.MESSAGE])
    assert {message.get("where") for message in history if message["role"] == "june"} == {None, "local", "cloud"}
    assert all("where" not in message for message in history if message["role"] == "you")


# --- the default never-send list (mail joined it in 0.11) ---------------------------------------------------


def test_a_new_setup_keeps_mail_home_by_default_and_saves_it(real_settings):
    from june_server.privacy import DEFAULT_NEVER_SEND, PrivacyStore

    kept = real_settings.server.data_dir / "privacy.json"
    assert "mail" in DEFAULT_NEVER_SEND
    first = PrivacyStore(1, path=kept)
    assert first.settings.never_send == ["mail", "messages", "meetings", "health", "money", "location"]
    assert json.loads(kept.read_text())["never_send"] == first.settings.never_send  # saved from the first run


def test_a_server_that_was_already_set_up_keeps_what_it_had(real_settings):
    from june_server.privacy import PrivacyStore

    folder = real_settings.server.data_dir
    folder.mkdir(parents=True, exist_ok=True)
    old = PrivacyStore(1, path=folder / "privacy.json", set_up_before=True)  # paired devices, no saved privacy settings yet
    # The older default, and meetings: the one entry a server set up before gets, with a card that says so (issue 763).
    assert sorted(old.settings.never_send) == sorted(["messages", "health", "money", "location", "meetings"])
    assert sorted(PrivacyStore(1, path=folder / "privacy.json").settings.never_send) == sorted(["messages", "health", "money", "location", "meetings"])  # and it stays so


def test_saved_privacy_settings_are_never_replaced_by_a_new_default(real_settings):
    from june_server.privacy import PrivacyStore

    folder = real_settings.server.data_dir
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "privacy.json").write_text(json.dumps({"cloud": "never", "never_send": ["calendar"], "remembered": []}))
    kept = PrivacyStore(1, path=folder / "privacy.json")
    # What was chosen stays; meetings are the one addition, kept home with a card that says so (issue 763).
    assert (kept.settings.never_send, kept.settings.cloud) == (["calendar", "meetings"], "never")
    (folder / "privacy.json").write_text(json.dumps({"cloud": "ask", "never_send": [], "remembered": []}))
    assert PrivacyStore(1, path=folder / "privacy.json").settings.never_send == ["meetings"]  # an empty list is a choice too


def test_a_real_server_with_a_paired_phone_but_no_saved_privacy_keeps_the_old_default(real_settings):
    """Through the server: a paired phone (devices.json) from before mail joined the list is the mark of an older setup."""
    folder = real_settings.server.data_dir
    with TestClient(create_app(real_settings), client=("127.0.0.1", 50000)) as first:
        assert first.app.state.june.privacy.settings.never_send[0] == "mail"  # a new setup
        assert first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Phone"}).status_code == 200
    (folder / "privacy.json").unlink()  # as if it had never saved any
    with TestClient(create_app(real_settings), client=("127.0.0.1", 50000)) as again:
        assert sorted(again.app.state.june.privacy.settings.never_send) == sorted(["messages", "health", "money", "location", "meetings"])  # and meetings, with their card (#763)
