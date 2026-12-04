"""Proposals are kept across a restart, run out, and record who approved them."""

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import stat

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok, until
from june_server import clock
from june_server.app import create_app
from june_server.models import Money, Proposal, ProposalDetail
from june_server.proposals import NOT_DECIDED, NOT_FINISHED, Approver, Proposals
from june_server.routes.proposals import approver


def make(proposal_id="prop_a", cost=None, expires_at=None):
    return Proposal(
        id=proposal_id, kind="order" if cost else "other", title="Do a thing", summary="A thing",
        details=[ProposalDetail(id="quantity", label="Quantity", value="2", editable=True)] if cost else [],
        revision=1, cost=Money(amount=cost, currency="USD") if cost else None, can_undo=False, expires_at=expires_at, status="waiting",
    )


def keeper(tmp_path, heard=None):
    return Proposals(0, heard.append if heard is not None else None, tmp_path / "proposals.json")


def test_a_waiting_proposal_comes_back_expired_after_a_restart(tmp_path):
    first = keeper(tmp_path)
    first.add(make(), "Done", resume={"kind": "demo"})
    second = keeper(tmp_path)
    back = second.get("prop_a")
    assert back.status == "expired" and back.result == NOT_DECIDED
    assert "Ask again" in NOT_DECIDED
    assert keeper(tmp_path).get("prop_a").result == NOT_DECIDED  # and it stays that way


def test_an_approved_proposal_comes_back_failed_and_does_not_run_again(tmp_path):
    ran = []

    async def action():
        ran.append(1)
        await asyncio.sleep(10)
        return True, "Done"

    async def approve():
        first = keeper(tmp_path)
        first.add(make(), action=action)
        first.decide("prop_a", "approve", 1)
        for _ in range(500):  # the content is checked again first (off the event loop), then the action starts
            if ran:
                break
            await asyncio.sleep(0.01)
        assert ran == [1]
        await first.stop()  # the server goes away mid-way

    asyncio.run(approve())
    second = keeper(tmp_path)
    back = second.get("prop_a")
    assert back.status == "failed" and back.result == NOT_FINISHED
    assert "may or may not" in NOT_FINISHED and back.approved_by.signed_with == "none"
    assert ran == [1]  # nothing was built from the file or run again
    assert second.decide("prop_a", "approve", 1).status == "failed"  # the same answer again runs nothing
    assert ran == [1]


def test_finished_proposals_stay_as_they_were(tmp_path):
    async def run():
        first = keeper(tmp_path)
        first.add(make("prop_done", cost="3.00"))
        first.add(make("prop_no"))
        first.decide("prop_done", "approve", 1)
        first.decide("prop_no", "deny", 1)
        await until_done(first)

    async def until_done(proposals):
        while proposals.get("prop_done").status != "done":
            await asyncio.sleep(0.01)

    asyncio.run(run())
    second = keeper(tmp_path)
    assert second.get("prop_done").status == "done" and second.get("prop_done").result == "Done"
    assert second.get("prop_no").status == "denied"


def test_todays_spending_survives_a_restart(tmp_path):
    async def run():
        first = keeper(tmp_path)
        first.add(make("prop_pay", cost="6.50"))
        first.decide("prop_pay", "approve", 1)
        assert str(first.spent_today()) == "6.50"
        await first.stop()

    asyncio.run(run())
    assert str(keeper(tmp_path).spent_today()) == "6.50"


def test_the_price_of_one_survives_a_restart(tmp_path):
    first = keeper(tmp_path)
    first.add(make("prop_pay", cost="6.00"))  # two at 3.00
    again = keeper(tmp_path)
    assert again._each["prop_pay"] == 3  # the quantity can still change the total, were it waiting


def test_the_file_is_the_owners_alone(tmp_path):
    keeper(tmp_path).add(make())
    assert stat.S_IMODE((tmp_path / "proposals.json").stat().st_mode) == 0o600


def test_expiry_defaults_and_limits(tmp_path):
    proposals = Proposals(0)
    now = clock.now()
    free = proposals.add(make("prop_free"))
    paid = proposals.add(make("prop_paid", cost="5.00"))
    assert dt.timedelta(hours=23, minutes=59) < free.expires_at - now <= dt.timedelta(hours=24, seconds=2)
    assert dt.timedelta(minutes=59) < paid.expires_at - now <= dt.timedelta(hours=1, seconds=2)
    # A later time from the caller is cut down; an earlier one is kept.
    later = proposals.add(make("prop_later", expires_at=now + dt.timedelta(days=9)))
    assert later.expires_at - now <= dt.timedelta(hours=24, seconds=2)
    later_paid = proposals.add(make("prop_later_paid", cost="5.00", expires_at=now + dt.timedelta(hours=5)))
    assert later_paid.expires_at - now <= dt.timedelta(hours=1, seconds=2)
    sooner = proposals.add(make("prop_sooner", expires_at=now + dt.timedelta(minutes=5)))
    assert sooner.expires_at == now + dt.timedelta(minutes=5)


def test_editing_does_not_extend_it():
    proposals = Proposals(0)
    paid = proposals.add(make("prop_paid", cost="6.00"))
    before = paid.expires_at
    proposals.edit("prop_paid", [type("E", (), {"detail_id": "quantity", "value": "3"})()])
    assert proposals.get("prop_paid").revision == 2 and proposals.get("prop_paid").expires_at == before


def test_the_stream_hears_of_an_expiry_once():
    heard = []
    proposals = Proposals(0, heard.append)
    proposals.add(make("prop_a", expires_at=clock.now() - dt.timedelta(seconds=1)))
    heard.clear()
    for _ in range(3):
        assert proposals.get("prop_a").status == "expired"
        proposals.all()
    assert [item.status for item in heard] == ["expired"]


def test_approving_after_it_ran_out_is_expired_and_runs_nothing():
    ran = []

    async def action():
        ran.append(1)
        return True, "Done"

    async def run():
        proposals = Proposals(0)
        proposals.add(make("prop_a", expires_at=clock.now() - dt.timedelta(seconds=1)), action=action)
        try:
            proposals.decide("prop_a", "approve", 1)
        except Exception as problem:
            return problem
        return None

    problem = asyncio.run(run())
    assert (problem.status, problem.code) == (409, "expired") and ran == []


def test_the_same_decision_twice_runs_once():
    ran = []

    async def action():
        ran.append(1)
        return True, "Done"

    async def run():
        proposals = Proposals(0)
        proposals.add(make("prop_a"), action=action)
        first = proposals.decide("prop_a", "approve", 1, by=Approver(device_id="dev_1", name="Phone"))
        again = proposals.decide("prop_a", "approve", 1, by=Approver(name="Other"))
        await asyncio.sleep(0.05)
        assert again is first and first.approved_by.name == "Phone"  # the first decision stands
        await proposals.stop()

    asyncio.run(run())
    assert ran == [1]


def test_a_missing_file_starts_empty(tmp_path):
    assert keeper(tmp_path).all() == []


def test_a_broken_file_does_not_stop_start_up(tmp_path, caplog):
    (tmp_path / "proposals.json").write_text('{"proposals": [ SECRET-TEXT ', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="june.drafts"):
        assert keeper(tmp_path).all() == []
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1 and "SECRET-TEXT" not in warnings[0].getMessage()
    keeper(tmp_path).add(make())  # and it saves again over the broken one
    assert json.loads((tmp_path / "proposals.json").read_text())["proposals"]


def test_one_bad_entry_does_not_lose_the_others(tmp_path):
    keeper(tmp_path).add(make())
    saved = json.loads((tmp_path / "proposals.json").read_text())
    saved["proposals"].append({"proposal": {"id": 5}})
    (tmp_path / "proposals.json").write_text(json.dumps(saved))
    assert [item.id for item in keeper(tmp_path).all()] == ["prop_a"]


def test_an_approval_that_cannot_be_saved_is_not_done(tmp_path, monkeypatch):
    ran = []

    async def action():
        ran.append(1)
        return True, "Done"

    async def run():
        proposals = keeper(tmp_path)
        proposals.add(make("prop_pay", cost="4.00"), action=action)
        monkeypatch.setattr("june_server.proposals.os.replace", lambda *_: (_ for _ in ()).throw(OSError(13, "no")))
        try:
            proposals.decide("prop_pay", "approve", 1)
        except Exception as problem:
            await asyncio.sleep(0.05)
            return proposals, problem
        raise AssertionError("it should have been refused")

    proposals, problem = asyncio.run(run())
    assert (problem.status, problem.code) == (503, "unavailable") and ran == []
    waiting = proposals.get("prop_pay")
    assert waiting.status == "waiting" and waiting.approved_by is None and proposals.spent_today() == 0


def test_saves_from_two_threads_never_leave_an_older_picture(tmp_path):
    import threading

    proposals = keeper(tmp_path)
    for number in range(30):
        proposals.add(make(f"prop_{number}", expires_at=clock.now() - dt.timedelta(seconds=1)))
    proposals.add(make("prop_last"))

    def lazily_expire():
        for _ in range(5):
            proposals.all()

    async def approve():
        proposals.decide("prop_last", "approve", 1, by=Approver(name="Phone"))
        await proposals.stop()

    threads = [threading.Thread(target=lazily_expire) for _ in range(4)]
    for thread in threads:
        thread.start()
    asyncio.run(approve())
    for thread in threads:
        thread.join()
    saved = {entry["proposal"]["id"]: entry["proposal"] for entry in json.loads((tmp_path / "proposals.json").read_text())["proposals"]}
    assert saved["prop_last"]["status"] in ("approved", "done") and saved["prop_last"]["approved_by"]["name"] == "Phone"


# --- over HTTP ---


def decide(client, proposal_id, **extra):
    revision = client.get(f"/v1/proposals/{proposal_id}").json()["revision"]
    return client.post(f"/v1/proposals/{proposal_id}", json={"decision": "approve", "revision": revision, **extra})


def test_who_approved_is_stored_and_returned(client):
    approved = ok(decide(client, "prop_table"), contract.PROPOSAL)
    by = approved["approved_by"]
    assert by["name"] == "Test phone" and by["signed_with"] == "none" and "at" in by
    assert "device_id" not in by or by["device_id"].startswith("dev_")
    again = ok(decide(client, "prop_table"), contract.PROPOSAL)
    assert again["approved_by"] == by
    until(lambda: client.get("/v1/proposals/prop_table").json()["status"] == "done")
    assert client.get("/v1/proposals/prop_table").json()["approved_by"] == by
    denied = ok(client.post("/v1/proposals/prop_latte", json={"decision": "deny", "revision": 1}), contract.PROPOSAL)
    assert "approved_by" not in denied


def test_approving_after_it_ran_out_is_409_expired_over_http(client):
    client.app.state.june.proposals.get("prop_table").expires_at = clock.now() - dt.timedelta(minutes=1)
    fails(decide(client, "prop_table"), 409, "expired")
    assert client.get("/v1/proposals/prop_table").json()["status"] == "expired"
    denied = client.post("/v1/proposals/prop_table", json={"decision": "deny", "revision": 1})
    fails(denied, 409, "conflict")  # only approving says "expired"


def test_the_lookup_uses_the_id_where_devices_have_one():
    class Numbered:
        def name_of(self, token):
            return "Phone"

        def listing(self):
            return [{"id": "dev_1", "device_name": "Phone"}, {"id": "dev_2", "device_name": "Tablet"}]

    class Twins(Numbered):
        def listing(self):
            return [{"id": "dev_1", "device_name": "Phone"}, {"id": "dev_2", "device_name": "Phone"}]

    class Direct(Numbered):
        def id_of(self, token):
            return "dev_9"

    class Nameless:
        def name_of(self, token):
            return None

    def call(devices, header="Bearer tok"):
        state = type("S", (), {"devices": devices})()
        request = type("R", (), {"headers": {"authorization": header} if header else {}, "app": type("A", (), {"state": state})()})()
        return approver(request)

    assert call(Numbered()) == Approver(device_id="dev_1", name="Phone")
    assert call(Twins()) == Approver(device_id=None, name="Phone")  # two with one name: no guess
    assert call(Direct()) == Approver(device_id="dev_9", name="Phone")
    assert call(Nameless()) is None
    assert call(Numbered(), header=None) is None


def real_settings(settings, tmp_path):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    return dataclasses.replace(settings, source=config)


def test_a_real_server_keeps_proposals_across_a_restart(settings, tmp_path):
    real = real_settings(settings, tmp_path)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"}).json()["token"]
        first.headers["Authorization"] = f"Bearer {token}"
        first.app.state.june.proposals.add(make("prop_keep"))
        assert first.get("/v1/proposals/prop_keep").json()["status"] == "waiting"
    assert (settings.server.data_dir / "proposals.json").is_file()
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as second:
        second.headers["Authorization"] = f"Bearer {token}"
        back = second.get("/v1/proposals/prop_keep").json()
        assert back["status"] == "expired" and back["result"] == NOT_DECIDED
        fails(decide(second, "prop_keep"), 409, "expired")


def test_a_save_from_another_thread_never_keeps_an_approval_that_was_undone(tmp_path, monkeypatch):
    import threading

    async def run():
        proposals = keeper(tmp_path)
        proposals.add(make("prop_pay", cost="4.00"))
        proposals.add(make("prop_old", expires_at=clock.now() - dt.timedelta(seconds=1)))
        real_save = proposals._save
        other_done = threading.Event()
        started = []

        def save():
            if not started:  # just before the approval's own write, another thread expires something and saves
                started.append(1)
                threading.Thread(target=lambda: (proposals.get("prop_old"), other_done.set())).start()
                other_done.wait(0.3)  # with the approval in the open it would save it here; held back, it waits
            return real_save()

        proposals._save = save
        real_replace, failed = __import__("os").replace, []

        def replace(source, target):
            if not failed:  # only the approval's own write fails
                failed.append(1)
                raise OSError(13, "no")
            real_replace(source, target)

        monkeypatch.setattr("june_server.proposals.os.replace", replace)
        try:
            proposals.decide("prop_pay", "approve", 1)
        except Exception as problem:
            assert problem.code == "unavailable"
        other_done.wait(2)

    asyncio.run(run())
    saved = {entry["proposal"]["id"]: entry["proposal"] for entry in json.loads((tmp_path / "proposals.json").read_text())["proposals"]}
    assert saved["prop_pay"]["status"] == "waiting" and "approved_by" not in saved["prop_pay"]
    assert str(keeper(tmp_path).spent_today()) == "0"


def _ask_in_chat(june, proposal_id, action=None):
    """A card June raised in the chat, as a model's tool call would."""
    from june_server.models import Message

    june.proposals.add(make(proposal_id), action=action)
    june.keep(Message(
        id=f"msg_{proposal_id}", role="june", text="I need your OK for that.", created_at=clock.now(),
        where="local", memory=[], tools=[], skills=[], model="", proposals=[june.proposals.get(proposal_id)],
    ))


def test_after_a_restart_in_the_middle_of_a_command_the_owner_is_told(settings, tmp_path):
    real = real_settings(settings, tmp_path)
    ran = []

    async def slow():
        ran.append(1)
        await asyncio.sleep(30)
        return True, "Done"

    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"}).json()["token"]
        first.headers["Authorization"] = f"Bearer {token}"
        june = first.app.state.june
        _ask_in_chat(june, "prop_run", slow)
        _ask_in_chat(june, "prop_wait")
        assert decide(first, "prop_run").status_code == 200
        until(lambda: ran)
    for _ in range(2):  # a second start says nothing more
        with TestClient(create_app(real), client=("127.0.0.1", 50000)) as second:
            second.headers["Authorization"] = f"Bearer {token}"
            assert second.get("/v1/proposals/prop_run").json()["status"] == "failed"
            lines = [m["text"] for m in second.get("/v1/chat/messages?limit=100").json() if m["id"].startswith("msg_say_restart_")]
            assert sorted(lines) == sorted([
                "I restarted before that finished. It may or may not have happened. Check before asking again.",
                "I restarted before you answered that. Ask again if you still want it.",
            ])
            titles = [item["title"] for item in second.get("/v1/activity").json()["items"]]
            assert titles.count("Did not finish: do a thing") == 1 and titles.count("Did not run: do a thing") == 1
            cards = [c for c in second.get("/v1/today").json()["cards"] if c["proposal_id"] == "prop_run"]
            assert len(cards) == 1 and cards[0]["tag"] == "Did not finish" and cards[0]["body"] == NOT_FINISHED
            assert not [c for c in second.get("/v1/today").json()["cards"] if c["proposal_id"] == "prop_wait"]  # nothing ran: no card


def test_the_restart_card_stays_until_it_is_closed(settings, tmp_path):
    real = real_settings(settings, tmp_path)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"}).json()["token"]
        first.headers["Authorization"] = f"Bearer {token}"
        ran = []

        async def slow():
            ran.append(1)
            await asyncio.sleep(30)
            return True, "Done"

        _ask_in_chat(first.app.state.june, "prop_run", slow)
        assert decide(first, "prop_run").status_code == 200
        until(lambda: ran)
    for closed in (False, True):
        with TestClient(create_app(real), client=("127.0.0.1", 50000)) as again:
            again.headers["Authorization"] = f"Bearer {token}"
            cards = [c for c in again.get("/v1/today").json()["cards"] if c["proposal_id"] == "prop_run"]
            assert bool(cards) is not closed
            if not closed:
                done = again.post(f"/v1/cards/{cards[0]['id']}/actions/{cards[0]['actions'][0]['id']}")
                assert done.status_code == 200 and done.json()["actions"] == []
                assert not [c for c in again.get("/v1/today").json()["cards"] if c["proposal_id"] == "prop_run"]


def test_a_desk_task_a_restart_cut_off_is_told_once_in_the_chat_and_what_june_did(settings, tmp_path):
    real = real_settings(settings, tmp_path)

    async def hang(run):
        await asyncio.sleep(60)

    async def start(june):
        return june.tasks.create_real("Sort the photos", "local", "m", hang).id

    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"}).json()["token"]
        first.headers["Authorization"] = f"Bearer {token}"
        task_id = first.portal.call(start, first.app.state.june)
    for _ in range(2):
        with TestClient(create_app(real), client=("127.0.0.1", 50000)) as again:
            again.headers["Authorization"] = f"Bearer {token}"
            assert again.get("/v1/tasks").json()[-1]["status"] == "failed"
            lines = [m["text"] for m in again.get("/v1/chat/messages?limit=100").json() if m["id"] == f"msg_say_restart_{task_id}"]
            assert lines == ["I restarted before “Sort the photos” finished. Start it again if you still need it."]
            titles = [item["title"] for item in again.get("/v1/activity").json()["items"]]
            assert titles.count("Did not finish: sort the photos") == 1
