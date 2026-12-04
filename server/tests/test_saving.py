"""A change that couldn't be saved never looks done (#549): a full disk, or a folder that can't be written.

One rule for what takes power away (a pause, a stricter setting, a "never send", a grant ended): in effect first, a 503 in
plain words if it can't be saved, tried again until it is. One for what gives power (a phone paired, a looser setting, a new
grant): written first, and not done if it can't be. A reserve of room makes the first try work. Each test ends with a restart:
what was tightened is still tight, or the owner was told it is not."""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import json
import os
import time
from pathlib import Path

import pytest

from conftest import PAIR_CODE
from helpers import until

from june_server import clock, home, saving
from june_server.autonomy import Autonomy
from june_server.config import Settings
from june_server.devices import Devices, open_window
from june_server.doctor import Doctor
from june_server.grants import Grants
from june_server.models import PrivacyPatch
from june_server.errors import ApiError
from june_server.privacy import PrivacyStore
from june_server.privacy_service import PrivacyService
from june_server.push import NotificationPatch, PushStore
from june_server.saving import RESERVE, NotSaved, Saver
from june_server import sentinel as sentinel_module
from june_server.sentinel import Sentinel
from june_server.signing import Moving
from test_real_server import real_settings, start  # noqa: F401 (fixture)


def disk_words(folder, free=None) -> str:
    """The sentence the gate's problem and the card on Today say about the room to save in, or "" when there is room."""
    found = saving.disk_problem(folder, free)
    return f"{found[0]} {saving.FIX}" if found else ""


class Disk:
    """A volume that can be full. ``fill`` leaves no room at all, and the reserve is gone (it has been used already), unless
    a test keeps it (``keep_reserve``): then deleting it gives its room back, as it does on a real disk. ``broken`` is an
    error number every write fails with instead (a folder that can't be written)."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.left, self.held, self.broken = folder, None, 0, None
        self.real = saving.put

    def fill(self, keep_reserve: bool = False) -> None:
        reserve = self.folder / RESERVE
        if not keep_reserve:
            reserve.unlink(missing_ok=True)
        self.left, self.held = 0, (reserve.stat().st_size if keep_reserve and reserve.exists() else 0)

    def empty(self) -> None:
        self.left = None

    def room(self) -> int:
        if self.left is None:
            return 100 << 20
        return self.left + (0 if (self.folder / RESERVE).exists() else max(self.held, 0))

    def put(self, path, text, mode=0o600):
        if self.broken:
            raise OSError(self.broken, os.strerror(self.broken))
        need = len(text.encode())
        if self.left is not None:
            if self.room() < need:
                raise OSError(errno.ENOSPC, "No space left on device")
            if not (self.folder / RESERVE).exists():
                self.held -= need
        self.real(path, text, mode)

    def free(self, folder):
        return self.room()


@pytest.fixture
def disk(tmp_path, monkeypatch):
    found = Disk(tmp_path)
    monkeypatch.setattr(saving, "put", found.put)
    monkeypatch.setattr(saving, "free_space", found.free)
    return found


# --- the helper --------------------------------------------------------------------------------------------------


def test_a_change_that_takes_power_away_is_kept_and_says_it_is_not_saved(tmp_path, disk):
    saver, told = Saver(tmp_path), []
    saver.on_news = lambda kind, words: told.append(kind)
    path = tmp_path / "settings.json"
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        saver.write(path, "{}", takes=True)
    assert (refused.value.status, refused.value.code, refused.value.kept) == (503, "unavailable", True)
    assert refused.value.message == (
        "June couldn't save that because the disk is full. It is on now, but a restart would undo it. "
        "Free some space on the server's disk and June saves it."
    )
    assert not path.exists() and list(saver.pending) == [path] and "not saved yet" in saver.problem and told == ["waiting"]
    disk.empty()
    assert saver.retry() == 0  # it keeps trying, and is saved as soon as there is room
    assert path.read_text() == "{}" and saver.problem == "" and told == ["waiting", "saved"]


def test_a_change_that_gives_power_is_written_first_and_nothing_is_kept_if_it_cannot_be(tmp_path, disk):
    saver, path = Saver(tmp_path), tmp_path / "settings.json"
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        saver.write(path, "{}", takes=False)
    assert refused.value.status == 503 and not refused.value.kept
    assert refused.value.message == "June couldn't save that because the disk is full, so nothing changed. Free some space on the server's disk and try again."
    assert saver.pending == {} and not path.exists()
    disk.empty()
    saver.retry()
    assert not path.exists()  # nothing was kept to try again: it was never done


def test_the_reserve_makes_the_first_try_work_and_comes_back_with_room(tmp_path, disk):
    saver, told, path = Saver(tmp_path), [], tmp_path / "settings.json"
    saver.on_news = lambda kind, words: told.append(kind)
    saver.start()
    assert (tmp_path / RESERVE).stat().st_size == saving.RESERVE_BYTES and saver.problem == ""
    disk.fill(keep_reserve=True)
    saver.write(path, "stricter", takes=True)  # no error: the megabyte held for this was given back to the disk
    assert path.read_text() == "stricter" and not (tmp_path / RESERVE).exists() and saver.pending == {}
    assert "is full" in saver.problem and told == ["full"]  # and the disk problem is raised
    disk.empty()
    saver.retry()
    assert (tmp_path / RESERVE).exists() and saver.problem == "" and told == ["full", "room"]  # nothing waited, so it is not "saved"


def test_a_later_write_of_the_same_file_replaces_one_that_was_waiting(tmp_path, disk):
    saver, path = Saver(tmp_path), tmp_path / "settings.json"
    disk.fill()
    with pytest.raises(NotSaved):
        saver.write(path, "old", takes=True)
    disk.empty()
    saver.write(path, "new", takes=True)
    assert path.read_text() == "new" and saver.pending == {}
    saver.retry()
    assert path.read_text() == "new"  # what waited is not written over what came after


def test_a_write_that_works_gets_the_waiting_ones_written_too(tmp_path, disk):
    saver, first, second = Saver(tmp_path), tmp_path / "a.json", tmp_path / "b.json"
    disk.fill()
    with pytest.raises(NotSaved):
        saver.write(first, "a", takes=True)
    disk.empty()
    saver.write(second, "b", takes=False)
    assert first.read_text() == "a" and second.read_text() == "b" and saver.pending == {}


def test_a_write_that_fails_for_another_reason_says_why_and_leaves_the_reserve_alone(tmp_path, disk):
    saver, one, two = Saver(tmp_path), tmp_path / "a.json", tmp_path / "b.json"
    saver.start()
    disk.broken = errno.EACCES
    with pytest.raises(NotSaved) as taking:
        saver.write(one, "a", takes=True)
    assert taking.value.message == "June couldn't save that (Permission denied). It is on now, but a restart would undo it. June keeps trying."
    assert (tmp_path / RESERVE).exists() and list(saver.pending) == [one]
    with pytest.raises(NotSaved) as giving:
        saver.write(two, "b", takes=False)
    assert giving.value.message == "June couldn't save that (Permission denied), so nothing changed. Check the server's data folder and try again."
    disk.broken = None
    saver.retry()
    assert one.read_text() == "a" and not two.exists()


def test_a_failed_save_is_a_503_for_a_route_and_a_value_error_for_the_command_line():
    refused = NotSaved("words", kept=True)
    assert isinstance(refused, ValueError) and refused.status == 503 and str(refused) == "words"


def test_the_words_are_the_same_for_the_gate_the_card_and_the_doctor(tmp_path, disk):
    assert disk_words(tmp_path) == ""
    disk.fill()
    assert disk_words(tmp_path).startswith("The server's disk is full")
    saver = Saver(tmp_path)
    disk.empty()
    saver.start()
    assert disk_words(tmp_path) == "" and saver.problem == ""
    (tmp_path / RESERVE).unlink()  # a reserve that is gone matters only when there is little room
    assert disk_words(tmp_path) == "" and disk_words(tmp_path, lambda folder: 3 << 20).startswith("The server's disk is nearly full")
    config = tmp_path / "doctor.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path}"\n')
    doctor = Doctor(home.load_view(config), None, Settings())
    assert (doctor.disk().state, doctor.disk().text) == ("ok", "there is room to save changes")
    disk.fill()
    line = doctor.disk()
    assert line.state == "fail" and f"{line.text} {saving.FIX}" == disk_words(tmp_path) and line.fix.endswith("Then restart June.")
    assert saver.problem == disk_words(tmp_path)  # the gate's problem and the card say the same sentence
    disk.left = 3 << 20  # room for a change, but not for a change and the reserve: a warning, not a failure
    near = doctor.disk()
    assert near.state == "warn" and f"{near.text} {saving.FIX}" == disk_words(tmp_path) and near.fix == saving.FIX


# --- the stores, by kind. Each ends with a restart -----------------------------------------------------------


def privacy(tmp_path) -> PrivacyStore:
    return PrivacyStore(60, path=tmp_path / "privacy.json")


class Requests:
    """Stands in for the proposals: keeps what waits for the owner's key, and approves it by running its action, as the key would."""

    def __init__(self) -> None:
        self.waiting: dict[str, tuple] = {}

    def add(self, proposal, *, action, intent):
        self.waiting[proposal.id] = (proposal, action)
        return proposal

    def get(self, proposal_id):
        if proposal_id not in self.waiting:
            raise ApiError(404, "not_found", "No such proposal")
        return self.waiting[proposal_id][0]

    def expire(self, proposal_id) -> None:
        self.waiting.pop(proposal_id, None)

    def approve(self, proposal_id) -> tuple[bool, str]:
        _, action = self.waiting.pop(proposal_id)
        return asyncio.run(action())


def asked(tmp_path) -> tuple[PrivacyStore, Requests, PrivacyService]:
    store, requests = privacy(tmp_path), Requests()
    return store, requests, PrivacyService(store, requests, None)


def test_cloud_never_that_could_not_be_saved_is_in_effect_and_says_so(tmp_path, disk):
    store = privacy(tmp_path)
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        store.patch(PrivacyPatch(cloud="never"))
    assert refused.value.status == 503 and refused.value.kept and "restart would undo it" in refused.value.message
    assert store.settings.cloud == "never"  # in effect now
    assert privacy(tmp_path).settings.cloud == "ask"  # a restart now: not saved, and the owner was told
    disk.empty()
    store.saver.retry()
    assert privacy(tmp_path).settings.cloud == "never"  # saved as soon as there was room: the restart keeps it


def test_with_the_reserve_a_privacy_change_that_takes_power_away_just_works(tmp_path, disk):
    store = privacy(tmp_path)
    store.saver.start()
    disk.fill(keep_reserve=True)
    store.patch(PrivacyPatch(cloud="never", never_send=["mail", "messages", "meetings", "health", "money", "location", "photos"]))  # no error
    reopened = privacy(tmp_path).settings
    assert reopened.cloud == "never" and "photos" in reopened.never_send  # the restart: still tight
    assert "is full" in store.saver.problem  # and the disk problem is raised, for the gate, the card and the doctor


def test_a_privacy_change_that_lets_more_through_waits_for_the_key_and_is_written_first_and_not_made_if_it_cannot_be(tmp_path, disk):
    store, requests, service = asked(tmp_path)
    service.patch(PrivacyPatch(cloud="never", never_send=["mail", "messages", "meetings", "health", "money", "location", "photos"]))  # stricter: at once
    disk.fill()
    for loosening in (PrivacyPatch(cloud="allowed"), PrivacyPatch(never_send=["mail", "messages", "meetings", "health", "money", "location"])):
        answer = service.patch(loosening)
        assert answer.proposal is not None and store.settings.cloud == "never" and "photos" in store.settings.never_send  # it waits: nothing changed
        said_yes, words = requests.approve(answer.proposal.id)  # the key says yes, and the disk is full
        assert not said_yes and "nothing changed" in words
        assert store.settings.cloud == "never" and "photos" in store.settings.never_send  # nothing changed, not for a moment
    reopened = privacy(tmp_path).settings
    assert reopened.cloud == "never" and "photos" in reopened.never_send  # the restart: still tight
    disk.empty()
    again = service.patch(PrivacyPatch(cloud="allowed"))
    assert requests.approve(again.proposal.id)[0] and privacy(tmp_path).settings.cloud == "allowed"  # with room, the same request applies


def test_an_answer_with_dont_ask_again_waits_for_the_key_and_is_this_once_only_if_it_cannot_be_saved(tmp_path, disk):
    store, requests, service = asked(tmp_path)

    async def scenario():
        consent_id, answer = store.ask(["Your message"])
        service.answer(consent_id, allow=True, remember=True)  # this once is what they said; "don't ask again" waits for the key
        return answer.result()

    allowed = asyncio.run(scenario())
    assert allowed is True and store.settings.remembered == [] and len(requests.waiting) == 1
    [request_id] = list(requests.waiting)
    disk.fill()
    said_yes, words = requests.approve(request_id)  # the key says yes, and the disk is full
    assert not said_yes and "nothing changed" in words
    assert store.settings.remembered == [] and privacy(tmp_path).settings.remembered == []  # and nothing is remembered


def test_keeping_a_category_home_and_forgetting_a_dont_ask_again_stay_in_effect_when_they_cannot_be_saved(tmp_path, disk):
    store = privacy(tmp_path)
    category = next(name for name in ("mail", "messages", "health", "money", "location", "photos") if name not in store.settings.never_send)

    requests = Requests()
    service = PrivacyService(store, requests, None)

    async def remembered() -> str:
        consent_id, _ = store.ask(["Your message"])
        service.answer(consent_id, allow=True, remember=True)
        return consent_id

    consent = asyncio.run(remembered())
    [request_id] = list(requests.waiting)
    assert requests.approve(request_id)[0]  # the key said yes, and there is room: it is remembered
    disk.fill()
    with pytest.raises(NotSaved) as forgot:
        store.forget_remembered(consent)
    with pytest.raises(NotSaved) as kept:
        store.keep_home(category)
    assert forgot.value.kept and kept.value.kept
    assert store.settings.remembered == [] and category in store.settings.never_send  # both are in effect now
    reopened = privacy(tmp_path).settings  # a restart now: neither was saved, and the owner was told
    assert [entry.id for entry in reopened.remembered] == [consent] and category not in reopened.never_send
    disk.empty()
    store.saver.retry()
    reopened = privacy(tmp_path).settings  # saved as soon as there was room
    assert reopened.remembered == [] and category in reopened.never_send


def test_a_stricter_notification_setting_that_could_not_be_saved_stays_and_a_looser_one_does_not(tmp_path, disk):
    store = PushStore(tmp_path)
    store.patch(NotificationPatch(private=False))  # saved: there is room
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        store.patch(NotificationPatch(private=True))
    assert refused.value.kept and store.settings.private is True  # words stay home from now on
    assert PushStore(tmp_path).settings.private is False  # a restart now: not saved, and the owner was told
    disk.empty()
    store.saver.retry()
    assert PushStore(tmp_path).settings.private is True  # saved as soon as there was room
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        store.patch(NotificationPatch(private=False))
    assert not refused.value.kept and store.settings.private is True  # words in a push: written first, and not made
    assert PushStore(tmp_path).settings.private is True


def test_a_device_registered_after_a_notification_setting_that_was_waiting_is_not_lost_when_it_is_saved(tmp_path, disk):
    store = PushStore(tmp_path)
    store.patch(NotificationPatch(private=False))
    disk.fill()
    with pytest.raises(NotSaved):
        store.patch(NotificationPatch(private=True))  # waiting, with no phone in it
    disk.empty()
    store.register("a-bearer-token", "ab" * 32, "production")  # written now, with the setting in it
    store.saver.retry()  # the waiting copy is older than the file, so it is dropped, not written over it
    again = PushStore(tmp_path)
    assert again.settings.private is True and [device.environment for device in again.devices()] == ["production"]


def test_a_stricter_autonomy_choice_that_could_not_be_saved_stays_and_a_looser_one_does_not(tmp_path, disk):
    path = tmp_path / "autonomy.json"
    store = Autonomy(path)
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        store.set({"commands": "deny"}, takes=True)
    assert refused.value.kept and store.choice("commands") == "deny"
    assert Autonomy(path).choice("commands") == "ask"  # a restart now: not saved, and the owner was told
    disk.empty()
    store.saver.retry()
    assert Autonomy(path).choice("commands") == "deny"  # saved when there was room
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        store.set({"commands": "ask"}, takes=False)
    assert not refused.value.kept and store.choice("commands") == "deny"
    assert Autonomy(path).choice("commands") == "deny"  # the restart: still tight


def test_signed_only_on_that_could_not_be_saved_stays_on_and_off_does_not(tmp_path, disk):
    moving = Moving(tmp_path)
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        moving.set_signed_only(True)
    assert refused.value.kept and moving.signed_only and not Moving(tmp_path).signed_only  # in effect; a restart now: told
    disk.empty()
    moving.saver.retry()
    assert Moving(tmp_path).signed_only  # saved
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        moving.set_signed_only(False)
    assert not refused.value.kept and moving.signed_only and Moving(tmp_path).signed_only  # off was not done, and the restart agrees


def test_a_pause_that_could_not_be_saved_holds_and_says_so(tmp_path, disk):
    sentinel = Sentinel(tmp_path)
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        sentinel.pause("away for the weekend", by="terminal")
    assert refused.value.kept and sentinel.paused and sentinel.summary()["paused_reason"] == "away for the weekend"
    assert sentinel.check_now("file.write", "a.txt").denied  # she is not acting
    assert "not saved yet" in sentinel.saver.problem and sentinel.summary()["save_problem"] == sentinel.saver.problem  # the gate says so
    assert not Sentinel(tmp_path).paused  # a restart now: not saved, and the owner was told
    disk.empty()
    sentinel.saver.retry()
    assert Sentinel(tmp_path).paused  # saved when there was room: the restart keeps it
    sentinel.resume()
    assert not sentinel.paused and not Sentinel(tmp_path).paused


def test_lifting_a_pause_that_was_waiting_to_be_saved_forgets_it(tmp_path, disk):
    sentinel = Sentinel(tmp_path)
    disk.fill()
    with pytest.raises(NotSaved):
        sentinel.pause("away", by="terminal")
    sentinel.resume()  # nothing on the disk to remove, and nothing left to write
    disk.empty()
    sentinel.saver.retry()
    assert not sentinel.paused and not Sentinel(tmp_path).paused


def test_a_pause_from_the_command_line_says_it_is_not_paused_when_it_could_not_be_saved(tmp_path, disk, capsys):
    disk.fill()
    assert sentinel_module.main(["--data", str(tmp_path), "pause", "away"]) == 2
    said = capsys.readouterr().err
    assert said.startswith("June is NOT paused. The pause could not be saved (the disk is full).") and "restart would undo" not in said
    assert not Sentinel(tmp_path).paused  # and it isn't
    disk.empty()
    assert sentinel_module.main(["--data", str(tmp_path), "pause", "away"]) == 0 and Sentinel(tmp_path).paused


def test_a_pause_from_the_command_line_with_the_reserve_just_works(tmp_path, disk):
    Sentinel(tmp_path).saver.start()  # a server made it
    disk.fill(keep_reserve=True)
    Sentinel(tmp_path).pause("away", by="terminal")  # another process: the reserve is a file in the folder
    assert Sentinel(tmp_path).paused and not (tmp_path / RESERVE).exists()


SOON = clock.now() + dt.timedelta(days=1)


def test_a_grant_that_ended_but_could_not_be_saved_stays_ended_and_a_new_one_is_not_made(tmp_path, disk):
    path = tmp_path / "grants.json"
    grants = Grants(path)
    made = grants.add(kind="browser.type", target="https://shop.example/basket", mode="until", until=SOON)
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        grants.revoke(made.id)
    assert refused.value.kept and not grants.get(made.id).active  # ended all the same
    assert Grants(path).get(made.id).active  # a restart now: not saved, and the owner was told
    with pytest.raises(NotSaved) as new:
        grants.add(kind="browser.click", target="https://shop.example/basket", mode="until", until=SOON)
    assert not new.value.kept and [grant.kind for grant in grants.active()] == []  # nothing new is in force
    assert [grant.kind for grant in Grants(path).active()] == ["browser.type"]
    disk.empty()
    grants.saver.retry()
    assert Grants(path).active() == []  # the end was saved when there was room


def test_a_grant_ended_by_the_gate_itself_never_breaks_a_check_when_it_cannot_be_saved(tmp_path, disk):
    grants = Grants(tmp_path / "grants.json")
    grants.add(kind="browser.type", target="https://shop.example/basket", mode="task", task_id="task_1")
    disk.fill()
    grants.end_task("task_1")  # no error: the gate's own paths stay quiet, and it is written as soon as it can be
    assert grants.active() == [] and "not saved yet" in grants.saver.problem


def test_a_phone_that_could_not_be_written_down_is_not_paired(tmp_path, disk):
    devices = Devices(tmp_path)
    code = open_window(tmp_path).code
    disk.fill()
    with pytest.raises(NotSaved) as refused:
        devices.pair(code, "iPhone", "owner-address")
    assert refused.value.status == 503 and not refused.value.kept and "nothing changed" in refused.value.message
    assert devices.listing() == [] and Devices(tmp_path).listing() == []  # the restart: nobody was let in
    disk.empty()
    devices.pair(code, "iPhone", "owner-address")
    assert [item["device_name"] for item in Devices(tmp_path).listing()] == ["iPhone"]


# --- through the routes, on a real server --------------------------------------------------------------------


def test_a_privacy_change_on_a_full_disk_is_a_503_in_words_and_never_a_200_or_a_500(real_settings, disk):
    disk.folder = real_settings.server.data_dir
    client = start(real_settings)
    try:
        disk.fill()
        refused = client.patch("/v1/settings/privacy", json={"cloud": "never"})
        assert refused.status_code == 503 and refused.json()["error"]["code"] == "unavailable"
        assert "restart would undo it" in refused.json()["error"]["message"]
        assert client.get("/v1/settings/privacy").json()["cloud"] == "never"  # it is in effect
        assert "card_disk_full" in [card["id"] for card in client.get("/v1/today").json()["cards"]]  # and Today says so, once
        said = [m["text"] for m in client.get("/v1/chat/messages", params={"limit": 50}).json() if m["role"] == "june" and "couldn't save a change" in m["text"]]
        assert len(said) == 1
        looser = client.patch("/v1/settings/privacy", json={"cloud": "allowed"})
        request = looser.json()["proposal"]  # letting more through waits for the key: nothing changed
        assert looser.status_code == 200 and client.get("/v1/settings/privacy").json()["cloud"] == "never"
        client.post(f"/v1/proposals/{request['id']}", json={"decision": "approve", "revision": request["revision"]})  # yes, on a full disk
        assert until(lambda: client.get(f"/v1/proposals/{request['id']}").json()["status"] in ("done", "failed"))
        assert client.get(f"/v1/proposals/{request['id']}").json()["status"] == "failed"  # not saved, so not done
        assert client.get("/v1/settings/privacy").json()["cloud"] == "never"
        paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Another phone"})  # a phone that couldn't be written down
        assert paired.status_code == 503 and "nothing changed" in paired.json()["error"]["message"]
        assert [item["name"] for item in client.get("/v1/devices").json()] == ["Test phone"]
        disk.empty()  # room is back just before the owner restarts: the server's last try at stopping saves what waited
    finally:
        client.__exit__(None, None, None)
    client = start(real_settings)
    try:
        assert client.get("/v1/settings/privacy").json()["cloud"] == "never"
    finally:
        client.__exit__(None, None, None)


def test_with_room_back_the_server_saves_what_waited_and_says_so_once(real_settings, disk, monkeypatch):
    monkeypatch.setattr("june_server.state.SAVE_LOOK_SECONDS", 3600.0)  # only the try below: this test is about what is said
    monkeypatch.setattr("june_server.state.SAVE_RESERVE_SECONDS", 3600.0)
    disk.folder = real_settings.server.data_dir
    client = start(real_settings)
    try:
        disk.fill()
        assert client.patch("/v1/settings/privacy", json={"never_send": ["mail", "messages", "meetings", "health", "money", "location", "photos"]}).status_code == 503
        disk.empty()
        client.app.state.june.saver.retry()
        saved = [m["text"] for m in client.get("/v1/chat/messages", params={"limit": 50}).json() if m["role"] == "june" and m["text"].startswith("Saved.")]
        assert saved == ["Saved. What you changed is on the disk now, so a restart keeps it."]
        assert "card_disk_full" not in [card["id"] for card in client.get("/v1/today").json()["cards"]]
        assert (real_settings.server.data_dir / RESERVE).exists()  # the reserve is back
    finally:
        client.__exit__(None, None, None)
    client = start(real_settings)
    try:
        assert "photos" in client.get("/v1/settings/privacy").json()["never_send"]  # the restart keeps it
    finally:
        client.__exit__(None, None, None)


def test_notification_settings_over_a_full_disk(real_settings, disk):
    disk.folder = real_settings.server.data_dir
    client = start(real_settings)
    try:
        assert client.patch("/v1/notifications", json={"private": False}).status_code == 200
        disk.fill()
        stricter = client.patch("/v1/notifications", json={"private": True})
        assert stricter.status_code == 503 and "restart would undo it" in stricter.json()["error"]["message"]
        assert client.get("/v1/notifications").json()["private"] is True  # in effect
        looser = client.patch("/v1/notifications", json={"private": False})
        assert looser.status_code == 503 and "nothing changed" in looser.json()["error"]["message"]
        assert client.get("/v1/notifications").json()["private"] is True
        disk.empty()  # room is back just before the restart: the last try at stopping saves it
    finally:
        client.__exit__(None, None, None)
    client = start(real_settings)
    try:
        assert client.get("/v1/notifications").json()["private"] is True
    finally:
        client.__exit__(None, None, None)


def test_the_gate_and_autonomy_over_a_full_disk(real_settings, disk):
    disk.folder = real_settings.server.data_dir
    client = start(real_settings)
    try:
        disk.fill()
        refused = client.patch("/v1/settings/autonomy", json={"groups": [{"id": "commands", "choice": "deny"}]})
        assert refused.status_code == 503 and "restart would undo it" in refused.json()["error"]["message"]
        assert next(group for group in client.get("/v1/settings/autonomy").json()["groups"] if group["id"] == "commands")["choice"] == "deny"
        assert client.app.state.sentinel.summary()["save_problem"]  # the gate's problem says so too
    finally:
        client.__exit__(None, None, None)  # the disk is still full when it stops: its last try fails
    path = real_settings.server.data_dir / "autonomy.json"
    assert json.loads(path.read_text()).get("groups", {}).get("commands") != "deny"  # a restart now: not saved, and they were told


# Space comes back, nothing else is saved, the server idles, and only then it restarts: what waited must be on the disk by
# itself (the break-it run found a removed phone back after exactly this). Each change that takes power away.
WAITING = ("privacy", "notifications", "autonomy", "signed only", "pause", "grant")


def make_waiting(name: str, client, disk) -> None:
    """With room: whatever the change starts from. Then, on a full disk: the change, which must be kept and say so."""
    app = client.app.state
    if name == "notifications":
        assert client.patch("/v1/notifications", json={"private": False}).status_code == 200
    made = app.june.grants.add(kind="browser.type", target="https://shop.example/basket", mode="until", until=SOON) if name == "grant" else None
    disk.fill()
    if name == "privacy":
        answer = client.patch("/v1/settings/privacy", json={"cloud": "never"})
    elif name == "notifications":
        answer = client.patch("/v1/notifications", json={"private": True})
    elif name == "autonomy":
        answer = client.patch("/v1/settings/autonomy", json={"groups": [{"id": "commands", "choice": "deny"}]})
    elif name == "grant":
        answer = client.delete(f"/v1/grants/{made.id}")
    else:
        with pytest.raises(NotSaved) as refused:
            app.sentinel.pause("away", by="terminal") if name == "pause" else app.devices.moving.set_signed_only(True)
        assert refused.value.kept
        return
    assert answer.status_code == 503 and "restart would undo it" in answer.json()["error"]["message"], name


def held_after_restart(name: str, client) -> bool:
    app = client.app.state
    if name == "privacy":
        return client.get("/v1/settings/privacy").json()["cloud"] == "never"
    if name == "notifications":
        return client.get("/v1/notifications").json()["private"] is True
    if name == "autonomy":
        return next(group for group in client.get("/v1/settings/autonomy").json()["groups"] if group["id"] == "commands")["choice"] == "deny"
    if name == "grant":
        return app.june.grants.active() == []
    return app.sentinel.paused if name == "pause" else app.devices.moving.signed_only


@pytest.mark.parametrize("name", WAITING)
def test_what_waited_is_saved_by_itself_once_there_is_room_and_a_restart_after_idling_keeps_it(real_settings, disk, monkeypatch, name):
    monkeypatch.setattr("june_server.state.SAVE_LOOK_SECONDS", 0.1)  # a real server looks every two seconds while something waits
    monkeypatch.setattr("june_server.state.SAVE_RESERVE_SECONDS", 0.5)
    disk.folder = real_settings.server.data_dir
    client = start(real_settings)
    try:
        make_waiting(name, client, disk)
        assert client.app.state.june.saver.pending, name  # kept, and waiting
        disk.empty()  # space is back; nothing else is saved from here on, and no request is made
        for _ in range(200):
            if not client.app.state.june.saver.pending:
                break
            time.sleep(0.1)
        assert not client.app.state.june.saver.pending, f"{name}: it was not saved by itself"
        assert client.app.state.june.saver.problem == ""
    finally:
        client.__exit__(None, None, None)
    client = start(real_settings)
    try:
        assert held_after_restart(name, client), f"{name}: the restart brought back what was undone"
    finally:
        client.__exit__(None, None, None)
