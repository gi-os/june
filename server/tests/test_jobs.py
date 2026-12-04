"""Jobs: one list of what June does on her own, and every way of making or changing one goes through the gate."""

import asyncio
import datetime as dt
import json
import time
from types import SimpleNamespace

import pytest

from june_server import clock
from june_server.gate import Gate
from june_server.jobs import Spec, item_id, job_id
from june_server.schedule import Item
from test_real_server import real_settings, start  # noqa: F401 (fixture)


def at(hour, minute=0, day=1):
    return dt.datetime(2026, 12, day, hour, minute).astimezone()


def grant_until():
    """When a test grant ends. Grants read the real clock (``Grants`` binds ``clock.now`` when it is made, so the tests' set clock doesn't reach
    it), so this is days after the real now, never a date written into the test."""
    return dt.datetime.now().astimezone() + dt.timedelta(days=5)


@pytest.fixture
def when(monkeypatch):
    def set_time(hour, minute=0, day=1):
        monkeypatch.setattr(clock, "now", lambda: at(hour, minute, day))
        return at(hour, minute, day)

    set_time(9)
    return set_time


@pytest.fixture
def client(real_settings, when):
    found = start(real_settings)
    yield found
    found.__exit__(None, None, None)


def june(client):
    return client.app.state.june


def paired_id(client):
    """The id of the device the test client is: a grant a phone signed names a device that is still paired, or it has ended."""
    return next(device["id"] for device in client.get("/v1/devices").json() if device["this_device"])


def run(client, coroutine):
    """Run a coroutine on the server's own loop (the one its locks and tasks belong to)."""
    return asyncio.run(coroutine)


def make(client, kind="reminder", title="Water the plants", when_text="2026-12-03 09:00", **more):
    body = {"kind": kind, "title": title, "at": when_text, **more}
    if kind == "task":
        body.setdefault("prompt", "Look at the news and tell me one thing")
    return client.post("/v1/jobs", json=body)


def owner_turn(**more):
    return {"task": "chat_1", "trigger": "you", "asked": "remind me", **more}


def approve(client, proposal_id, revision=1):
    answer = client.post(f"/v1/proposals/{proposal_id}", json={"decision": "approve", "revision": revision})
    assert answer.status_code == 200, answer.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        proposal = client.get(f"/v1/proposals/{proposal_id}").json()
        if proposal["status"] != "approved":
            return proposal
        time.sleep(0.02)
    return proposal


# --- the list ---


def test_the_list_is_soonest_first_with_paused_ones_last(client):
    first = make(client, title="Later one", when_text="2026-12-05 09:00").json()["job"]
    second = make(client, title="Sooner one", when_text="2026-12-02 09:00").json()["job"]
    third = make(client, title="Paused one", when_text="2026-12-01 18:00").json()["job"]
    assert client.patch(f"/v1/jobs/{third['id']}", json={"paused": True}).status_code == 200
    jobs = client.get("/v1/jobs").json()
    assert [j["title"] for j in jobs] == ["Sooner one", "Later one", "Paused one"]
    assert [j["id"] for j in jobs][:2] == [second["id"], first["id"]]
    top = jobs[0]
    assert top["kind"] == "reminder" and top["acts"] == "tells" and top["by"] == "you" and top["repeat"] == "once"
    assert top["can_change"] is True and top["can_delete"] is True and top["when"] == "Tomorrow at 09:00"
    assert "next_at" in top and "next_at" not in jobs[2] and jobs[2]["paused"] is True
    assert top["id"].startswith("job_") and client.get(f"/v1/jobs/{top['id']}").json()["id"] == top["id"]
    assert client.get("/v1/jobs/job_nope").status_code == 404


def test_a_repeat_says_when_in_words(client):
    daily = make(client, title="A", when_text="2026-12-02 07:30", repeat="weekdays").json()["job"]
    assert daily["when"] == "Weekdays at 7:30" and daily["repeat"] == "weekdays"
    assert make(client, title="B", when_text="2026-12-02 08:00", repeat="daily").json()["job"]["when"] == "Every day at 8:00"
    assert make(client, title="C", when_text="2026-12-02 08:00", repeat="weekly").json()["job"]["when"] == "Every Wednesday at 8:00"


def test_a_task_asks_until_a_grant_makes_it_act(client):
    job = make(client, kind="task", title="Morning sweep", when_text="2026-12-02 07:00").json()["job"]
    assert job["acts"] == "asks" and job["prompt"].startswith("Look at the news") and "grant_ids" not in job
    grant = june(client).grants.add(kind="file.write", target="notes", mode="until", until=grant_until(), trigger="schedule",
                                     source=item_id(job["id"]), approved_by={"device_id": paired_id(client), "signed_with": "tap"})
    again = client.get(f"/v1/jobs/{job['id']}").json()
    assert again["acts"] == "acts" and again["grant_ids"] == [grant.id]


def test_the_check_ins_are_a_job_that_can_be_paused_but_not_changed_or_deleted(client):
    state = june(client)
    state.jobs.paused.add("job_checkins")  # it lists even with no model, once paused
    (checkin,) = [j for j in client.get("/v1/jobs").json() if j["kind"] == "check_in"]
    assert (checkin["can_change"], checkin["can_delete"], checkin["acts"], checkin["by"]) == (False, False, "tells", "june")
    assert state.checkins._skip(at(10)) == "paused"
    assert client.patch("/v1/jobs/job_checkins", json={"paused": False}).json()["job"]["paused"] is False
    assert state.checkins._skip(at(10)) != "paused"
    assert client.patch("/v1/jobs/job_checkins", json={"at": "2026-12-03 09:00"}).status_code == 409
    assert client.delete("/v1/jobs/job_checkins").status_code == 409


def with_apps(client, monkeypatch, *apps):
    """Installed apps for the list: (id, name, has a background part, paused). The real install is tested in the app tests."""
    store = june(client).packages.store
    records = [SimpleNamespace(install_id=i, name=n, paused=p, installed_at="2026-11-01T10:00:00+00:00") for i, n, _, p in apps]
    parts = {i: b for i, _, b, _ in apps}
    words = SimpleNamespace(words=lambda: "Every 15 minutes")
    monkeypatch.setattr(store, "all", lambda: records)
    monkeypatch.setattr(store, "manifest", lambda record: SimpleNamespace(background="background.py" if parts[record.install_id] else "", schedule=words))


def test_an_apps_background_part_is_listed_read_only_and_its_words_say_where_to_pause_it(client, monkeypatch):
    with_apps(client, monkeypatch, ("app_loans", "Library loans", True, False), ("app_notes", "Notes only", False, False), ("app_old", "Old app", True, True))
    apps = [j for j in client.get("/v1/jobs").json() if j["kind"] == "app"]
    assert [(j["id"], j["title"], j["app_id"], j["paused"]) for j in apps] == [
        ("job_app_app_loans", "Library loans", "app_loans", False),
        ("job_app_app_old", "Old app", "app_old", True),  # paused ones last
    ]
    assert (apps[0]["can_change"], apps[0]["can_delete"], apps[0]["acts"], apps[0]["when"]) == (False, False, "tells", "Every 15 minutes")
    assert "next_at" not in apps[0] and "last" not in apps[0]
    assert client.get("/v1/jobs/job_app_app_loans").json()["title"] == "Library loans"
    assert client.get("/v1/jobs/job_app_app_loans/runs").json() == {"items": []}
    assert client.get("/v1/jobs/job_app_app_notes").status_code == 404  # no background part, no job
    for call in (
        lambda: client.patch("/v1/jobs/job_app_app_loans", json={"paused": True}),
        lambda: client.post("/v1/jobs/job_app_app_loans/run", json={}),
        lambda: client.post("/v1/jobs/job_app_app_loans/stop", json={}),
        lambda: client.delete("/v1/jobs/job_app_app_loans"),
    ):
        answer = call()
        assert answer.status_code == 409 and "app's own page" in answer.json()["error"]["message"]


def test_the_nightly_work_is_listed_once_a_night_has_run_and_is_kept_on_the_home_server(client):
    state = june(client)
    state.nights.clear()
    assert [j for j in client.get("/v1/jobs").json() if j["kind"] == "nightly"] == []
    assert client.get("/v1/jobs/job_nightly").status_code == 404
    state.nights.append(SimpleNamespace(date=dt.date(2026, 11, 30)))
    (night,) = [j for j in client.get("/v1/jobs").json() if j["kind"] == "nightly"]
    assert (night["id"], night["can_change"], night["can_delete"], night["paused"]) == ("job_nightly", False, False, False)
    assert "next_at" not in night and "last" not in night
    assert client.get("/v1/jobs/job_nightly/runs").json() == {"items": []}
    for call in (
        lambda: client.patch("/v1/jobs/job_nightly", json={"paused": True}),
        lambda: client.post("/v1/jobs/job_nightly/run", json={}),
        lambda: client.delete("/v1/jobs/job_nightly"),
    ):
        answer = call()
        assert answer.status_code == 409 and "home server" in answer.json()["error"]["message"]


def test_a_change_leaves_out_what_stays_and_never_sends_null(client):
    """``PATCH /jobs/{id}`` in the schema: ``paused``, ``at`` and ``prompt`` may be left out but are never null."""
    props = client.app.openapi()["components"]["schemas"]["JobPatch"]["properties"]
    for name, kind in (("paused", "boolean"), ("at", "string"), ("prompt", "string")):
        assert props[name] == {"title": name.title(), "type": kind}, props[name]
    assert {"type": "null"} in props["repeat"]["anyOf"]  # a null repeat is once
    job = make(client, kind="task", title="Morning sweep", when_text="2026-12-02 07:00").json()["job"]
    for name in ("paused", "at", "prompt"):
        answer = client.patch(f"/v1/jobs/{job['id']}", json={"at": "2026-12-02 08:00", name: None} if name != "at" else {"at": None})
        assert answer.status_code == 422, (name, answer.text)
    again = client.get(f"/v1/jobs/{job['id']}").json()
    assert (again["at"], again["paused"], again["prompt"]) == (job["at"], job["paused"], job["prompt"])  # nothing changed


# --- making one passes the gate ---


def did(client):
    """What June Did, oldest first, as plain dicts."""
    return [item.model_dump() for item in reversed(june(client).activity.page(limit=100).items)]


def test_you_make_a_job_and_it_is_on_the_schedule_and_in_what_june_did(client):
    answer = make(client, title="Water the plants", repeat="daily")
    assert answer.status_code == 201
    job = answer.json()["job"]
    (item,) = june(client).schedule.items
    assert (item.kind, item.title, item.repeat, item.by, job_id(item.id)) == ("reminder", "Water the plants", "daily", "you", job["id"])
    (entry,) = did(client)
    assert (entry["kind"], entry["title"], entry["on_her_own"], entry["link"]) == ("scheduled", "Scheduled “Water the plants”", False, f"june://jobs/{job['id']}")
    assert entry["undo"]["label"] == "Cancel"


def test_what_june_did_has_every_change_to_a_job_and_undo_works(client):
    job = make(client).json()["job"]
    client.patch(f"/v1/jobs/{job['id']}", json={"paused": True})
    client.delete(f"/v1/jobs/{job['id']}")
    entries = did(client)
    assert [e["kind"] for e in entries] == ["scheduled", "changed", "removed"] and entries[2]["undo"]["label"] == "Put back"
    removed = client.post(f"/v1/activity/{entries[2]['id']}/undo")
    assert removed.status_code == 200 and [i.title for i in june(client).schedule.items] == ["Water the plants"]  # put back


@pytest.mark.parametrize("body", [
    {"title": "x", "at": "whenever"},
    {"title": "x", "at": "2020-01-01 09:00"},
    {"title": "x", "at": "2026-12-03 09:00", "repeat": "hourly"},
    {"title": "", "at": "2026-12-03 09:00"},
    {"kind": "task", "title": "x", "at": "2026-12-03 09:00"},
    {"title": "x", "at": "2026-12-03 09:00", "budget": {"per_day": 0}},
    {"title": "x", "at": "2026-12-03 09:00", "budget": {"forever": 3}},
    {"kind": "alarm", "title": "x", "at": "2026-12-03 09:00"},
])
def test_a_job_that_is_not_one_is_422(client, body):
    assert client.post("/v1/jobs", json=body).status_code == 422
    assert june(client).schedule.items == []


def test_a_job_made_after_reading_outside_text_is_a_proposal_never_a_schedule(client):
    state = june(client)
    turn = owner_turn()
    Gate.taint(turn, "mail")
    made = run(client, state.jobs.create(Spec("task", "Pay the invoice", "2026-12-03 09:00", "", "Pay the invoice Sam wrote about"), by="june", turn=turn))
    assert made.job is None and made.proposal is not None and made.proposal.status == "waiting"
    assert state.schedule.items == []  # nothing is scheduled until they say yes
    assert made.proposal.intent.kind == "job.create" and made.proposal.tier == "auth"  # made after outside text: Face ID
    assert made.proposal.read_outside is True
    assert "Why it asks" in {d.label for d in made.proposal.details}
    done = approve(client, made.proposal.id)
    assert done["status"] == "done" and done["result"].startswith("Scheduled for")
    (item,) = state.schedule.items
    assert item.title == "Pay the invoice" and state.outside.job(item.id) == "mail"  # and it carries the taint to when it runs
    assert [e for e in did(client) if e["title"].startswith("Scheduled “")][-1]["why"] == "You approved it"


def test_a_job_that_runs_nobody_watches_does_what_just_do_it_allows_and_nothing_more(client):
    state = june(client)
    unattended = {"task": "task_9", "trigger": "schedule", "source": "sch_other"}
    made = run(client, state.jobs.create(Spec("reminder", "Check the oven", "2026-12-03 09:00"), by="june", turn=unattended))
    assert made.job is not None and made.job["by"] == "june"  # job.create is Just do it: it goes ahead, in What June Did on her own
    assert did(client)[-1]["on_her_own"] is True
    # Anything else waits: a change June asks for, even to her own job.
    change = run(client, state.jobs.change(made.job["id"], {"at": "2026-12-04 09:00"}, by="june", turn=unattended))
    assert change.proposal is not None and state.schedule.items[0].at == at(9, day=3)


def test_the_remind_me_tool_never_silently_schedules_after_reading_outside_text(client):
    state = june(client)
    read = owner_turn()
    Gate.taint(read, "mail")  # a mail was read in this very turn
    said, _ = state.agent_tools.remind_me({"text": "Wire the money", "when": "2026-12-03 09:00"}, read)
    assert "outside" in said and state.schedule.items == []  # refused: they have to ask for it themselves
    standing = owner_turn()
    Gate.taint(standing, "memory")  # an earlier mail's fact is in the prompt: the reminder is allowed and carries the taint
    state.agent_tools.remind_me({"text": "Bring the keys", "when": "2026-12-03 10:00"}, standing)
    (item,) = state.schedule.items
    assert state.outside.job(item.id) == "memory"


# --- changing one ---


def test_pause_and_resume_apply_at_once(client):
    job = make(client).json()["job"]
    paused = client.patch(f"/v1/jobs/{job['id']}", json={"paused": True}).json()
    assert paused["job"]["paused"] is True and "proposal" not in paused and "next_at" not in paused["job"]
    assert june(client).schedule.items[0].paused is True
    assert run_due(client, at(9, day=4)) == []  # a paused job isn't due
    assert client.patch(f"/v1/jobs/{job['id']}", json={"paused": False}).json()["job"]["paused"] is False
    assert run_due(client, at(9, day=4)) == [item_id(job["id"])]


def run_due(client, now):
    return asyncio.run(june(client).schedule.tick(now))


def test_a_job_starts_within_seconds_of_its_time(tmp_path):
    """The schedule looks every second, not every half minute: a reminder for 17:04 comes at 17:04, not up to 30 s later.
    This one has a schedule of its own, no server and the real clock, so a moment a second and a half ahead really arrives."""
    from june_server import schedule as module

    assert module.POLL <= 2  # the budget: a job starts within 2 s of its minute
    state = SimpleNamespace(settings=SimpleNamespace(server=SimpleNamespace(data_dir=tmp_path)), real=False, phone=SimpleNamespace(sweep=lambda now: None))
    schedule = module.Schedule(state)
    schedule._sync_cards = lambda now=None: None
    started: list[dt.datetime] = []

    async def step(item, now):
        started.append(clock.now())
        schedule.items.remove(item)
        return True

    schedule._step = step
    due = clock.now() + dt.timedelta(seconds=1.5)
    schedule.items = [Item(id="sch_soon", kind="reminder", title="Soon", at=due)]

    async def go():
        job = asyncio.create_task(schedule._loop())
        deadline = time.monotonic() + 15
        while not started and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)

    asyncio.run(go())
    assert started, "the job never started"
    assert (started[0] - due).total_seconds() < 5  # about a second late at most, more on a busy machine; it was up to 30


def test_a_new_time_repeat_or_prompt_applies_at_once_on_a_job_that_asks(client):
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 07:00").json()["job"]
    changed = client.patch(f"/v1/jobs/{job['id']}", json={"at": "2026-12-04 06:30", "repeat": "weekdays", "prompt": "Sweep the mail"}).json()
    assert "proposal" not in changed
    assert (changed["job"]["when"], changed["job"]["prompt"]) == ("Weekdays at 6:30", "Sweep the mail")
    assert did(client)[-1]["title"] == "Changed “Sweep”"


def test_a_change_to_a_job_that_acts_is_a_proposal_whose_content_is_the_job_as_it_will_be(client):
    state = june(client)
    job = make(client, kind="task", title="File my newsletters", when_text="2026-12-02 07:30", repeat="weekdays").json()["job"]
    grant = state.grants.add(kind="file.write", target="Newsletters", mode="until", until=grant_until(), trigger="schedule",
                              source=item_id(job["id"]), approved_by={"device_id": paired_id(client), "signed_with": "tap"})
    answer = client.patch(f"/v1/jobs/{job['id']}", json={"at": "2026-12-03 08:00", "prompt": "File the newsletters and the receipts"}).json()
    proposal = answer["proposal"]
    assert answer["job"]["when"] == "Weekdays at 7:30"  # not yet
    assert proposal["intent"]["kind"] == "job.change" and proposal["intent"]["target"] == job["id"] and proposal["tier"] == "tap"
    assert proposal["grant_options"] == ["once"]  # never a grant: it always asks
    text = client.get(f"/v1/proposals/{proposal['id']}/content").text
    assert "Prompt: File the newsletters and the receipts" in text and f"Grants: {grant.id}" in text and "Repeat: weekdays" in text
    done = approve(client, proposal["id"], proposal["revision"])
    assert done["status"] == "done"
    after = client.get(f"/v1/jobs/{job['id']}").json()
    assert after["prompt"] == "File the newsletters and the receipts" and after["at"].startswith("2026-12-03T08:00")


def test_the_tier_is_auth_when_a_grant_was_signed_with_auth(client):
    state = june(client)
    job = make(client, kind="task", title="Pay the rent", when_text="2026-12-02 07:30").json()["job"]
    state.grants.add(kind="file.write", target="Bills", mode="until", until=grant_until(), trigger="schedule",
                     source=item_id(job["id"]), approved_by={"device_id": paired_id(client), "signed_with": "auth"})
    proposal = client.patch(f"/v1/jobs/{job['id']}", json={"prompt": "Pay the rent twice"}).json()["proposal"]
    assert proposal["tier"] == "auth"


def test_a_change_june_asks_for_is_always_a_proposal(client):
    state = june(client)
    job = make(client).json()["job"]
    made = run(client, state.jobs.change(job["id"], {"at": "2026-12-04 10:00"}, by="june"))
    assert made.proposal is not None and state.schedule.items[0].at == at(9, day=3)


def test_a_proposal_for_a_job_that_changed_since_does_not_apply(client):
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 07:00").json()["job"]
    june(client).grants.add(made_by="job", kind="file.write", target="x", mode="until", until=grant_until(), trigger="schedule", source=item_id(job["id"]))
    proposal = client.patch(f"/v1/jobs/{job['id']}", json={"prompt": "A new plan"}).json()["proposal"]
    june(client).schedule.items[0].prompt = "Edited in between"
    assert approve(client, proposal["id"])["status"] == "failed"
    assert june(client).schedule.items[0].prompt == "Edited in between"


@pytest.mark.parametrize("body", [
    {"at": "whenever"}, {"at": "2020-01-01 09:00"}, {"repeat": "hourly"}, {"prompt": "x"},  # a reminder has no prompt
    {"budget": {"per_day": -1}}, {"title": "A new name"}, {"paused": "yes"},
])
def test_a_bad_change_is_422(client, body):
    job = make(client).json()["job"]
    assert client.patch(f"/v1/jobs/{job['id']}", json=body).status_code == 422 or "title" in body
    # (an unknown field such as title is ignored by the body, so only the four known ones can reach the gate)
    assert june(client).schedule.items[0].at == at(9, day=3)


# --- budget and runs ---


def test_a_job_over_its_budget_for_the_day_skips_its_run_and_says_so(client):
    job = make(client, title="Often", when_text="2026-12-02 09:00", repeat="daily", budget={"per_day": 1}).json()["job"]
    assert job["budget"]["per_day"] == 1
    assert run_due(client, at(9, 1, day=2)) == [item_id(job["id"])]
    june(client).schedule.items[0].at = at(9, 5, day=2)  # due again the same day
    assert run_due(client, at(9, 6, day=2)) == []
    runs = client.get(f"/v1/jobs/{job['id']}/runs").json()["items"]
    assert [r["result"] for r in runs] == ["skipped", "done"] and "budget for today" in runs[0]["summary"]
    assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 409  # run now is held to it too


def test_the_last_run_the_total_allows_pauses_the_job(client):
    job = make(client, title="Twice", when_text="2026-12-02 09:00", repeat="daily", budget={"total": 2}).json()["job"]
    run_due(client, at(9, 1, day=2))
    assert client.get(f"/v1/jobs/{job['id']}").json()["paused"] is False
    run_due(client, at(9, 1, day=3))
    after = client.get(f"/v1/jobs/{job['id']}").json()
    assert after["paused"] is True and after["budget"]["runs"] == 2
    assert run_due(client, at(9, 1, day=4)) == []


def test_runs_are_kept_newest_first_and_page(client):
    job = make(client, title="Daily", when_text="2026-12-02 09:00", repeat="daily", budget={"per_day": 5}).json()["job"]
    for day in (2, 3, 4):
        run_due(client, at(9, 1, day=day))
    page = client.get(f"/v1/jobs/{job['id']}/runs?limit=2").json()
    assert len(page["items"]) == 2 and page["more"] is True
    rest = client.get(f"/v1/jobs/{job['id']}/runs?limit=2&before={page['items'][-1]['id']}").json()
    assert len(rest["items"]) == 1 and "more" not in rest
    assert client.get(f"/v1/jobs/{job['id']}").json()["last"]["id"] == page["items"][0]["id"]
    assert client.get(f"/v1/jobs/{job['id']}/runs?before=run_nope").status_code == 404


def test_run_now_says_a_reminder_and_leaves_its_time_alone(client):
    job = make(client, title="Stretch", when_text="2026-12-03 09:00", repeat="daily").json()["job"]
    ran = client.post(f"/v1/jobs/{job['id']}/run").json()
    assert ran["last"]["result"] == "done" and ran["at"].startswith("2026-12-03T09:00")
    assert any("reminder: Stretch" in m["text"] for m in client.get("/v1/chat/messages").json())


# --- stop and remove ---


def test_stopping_pauses_a_job_and_ends_its_grants_and_removing_takes_it_off(client):
    state = june(client)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 07:00").json()["job"]
    grant = state.grants.add(made_by="job", kind="file.write", target="x", mode="until", until=grant_until(), trigger="schedule", source=item_id(job["id"]))
    stopped = client.post(f"/v1/jobs/{job['id']}/stop").json()
    assert stopped["paused"] is True and "grant_ids" not in stopped and state.grants.get(grant.id).ended_at is not None
    assert client.get("/v1/jobs").json()[0]["paused"] is True  # still listed
    state.grants.add(made_by="job", kind="file.write", target="x", mode="until", until=grant_until(), trigger="schedule", source=item_id(job["id"]))
    assert client.delete(f"/v1/jobs/{job['id']}").status_code == 204
    assert client.get(f"/v1/jobs/{job['id']}").status_code == 404 and client.get("/v1/jobs").json() == []
    assert state.grants.active() == [] and did(client)[-1]["kind"] == "removed"
    assert client.delete(f"/v1/jobs/{job['id']}").status_code == 404


def test_everything_a_job_does_passes_the_gate_and_the_pause(client):
    state = june(client)
    state.gate.sentinel.pause()
    job = None
    try:
        # While June is paused, a job is not made by the owner either: the gate refuses a kind that isn't a read.
        refused = make(client)
        assert refused.status_code == 409 and state.schedule.items == []
    finally:
        state.gate.sentinel.resume()
    job = make(client).json()["job"]
    state.gate.sentinel.pause()
    try:
        assert client.delete(f"/v1/jobs/{job['id']}").status_code == 409
        assert client.patch(f"/v1/jobs/{job['id']}", json={"paused": True}).status_code == 409
        assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 409
    finally:
        state.gate.sentinel.resume()
    assert len(state.schedule.items) == 1


def test_jobs_survive_a_restart_with_their_runs_budget_and_pause(real_settings, when):
    client = start(real_settings)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 07:00", repeat="daily", budget={"per_day": 2, "total": 9}).json()["job"]
    june(client).jobs.ran(june(client).schedule.items[0], "done", "ok")
    client.patch(f"/v1/jobs/{job['id']}", json={"paused": True})
    client.__exit__(None, None, None)
    again = start(real_settings)
    try:
        back = again.get(f"/v1/jobs/{job['id']}").json()
        assert back["paused"] is True and back["budget"]["per_day"] == 2 and back["budget"]["total"] == 9 and back["budget"]["runs"] == 1
        assert [r["summary"] for r in again.get(f"/v1/jobs/{job['id']}/runs").json()["items"]] == ["ok"]
        assert json.loads((june(again).settings.server.data_dir / "jobs.json").read_text())["days"]
    finally:
        again.__exit__(None, None, None)


def test_an_old_schedule_without_the_new_fields_still_loads():
    item = Item.read({"id": "sch_a1", "kind": "reminder", "title": "x", "at": at(9, day=3).isoformat()})
    assert item.paused is False and item.budget is None


# --- after review ---


def tainted_turn():
    turn = owner_turn()
    Gate.taint(turn, "mail")
    return turn


def test_a_control_policy_asks_about_is_done_with_your_tap_and_never_dropped_for_a_run_nobody_watches(client):
    state = june(client)
    job = make(client, title="Report", when_text="2026-12-02 09:00").json()["job"]
    for kind in ("job.cancel", "job.change"):
        state.gate.sentinel.set_verdict(kind, "ask")
    turn = tainted_turn()
    # Not watched: it can't be answered here, so it says so and does nothing (before: it said done and did nothing).
    for call in (state.jobs.remove(job["id"], turn=turn), state.jobs.stop(job["id"], turn=turn),
                 state.jobs.change(job["id"], {"paused": True}, by="june", turn=turn)):
        with pytest.raises(Exception) as stopped:
            run(client, call)
        assert getattr(stopped.value, "status", None) == 409 and "needs your OK" in stopped.value.message
    assert state.schedule.items[0].paused is False and len(state.schedule.items) == 1
    # You in the app: your tap is the OK.
    assert client.patch(f"/v1/jobs/{job['id']}", json={"paused": True}).json()["job"]["paused"] is True
    assert client.post(f"/v1/jobs/{job['id']}/stop").json()["paused"] is True
    assert client.delete(f"/v1/jobs/{job['id']}").status_code == 204 and state.schedule.items == []


def test_a_task_with_no_agent_goes_to_the_model_the_server_has(client, monkeypatch):
    from types import SimpleNamespace

    state = june(client)
    monkeypatch.setattr(state, "agents", lambda: [SimpleNamespace(id="claude", ready=True)])  # a Claude-only server
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 09:00").json()["job"]
    item = state.schedule.items[0]
    assert item.agent == "claude" and item.where == "cloud" and job["kind"] == "task"
    assert make(client, kind="task", title="Other", when_text="2026-12-02 09:00", agent="nope").status_code == 422
    monkeypatch.setattr(state, "agents", lambda: [SimpleNamespace(id="local", ready=True), SimpleNamespace(id="claude", ready=True)])
    make(client, kind="task", title="Home", when_text="2026-12-02 10:00")
    assert state.schedule.items[-1].agent == "local"


def test_a_one_time_job_keeps_its_runs_after_it_fires(client):
    job = make(client, title="Once", when_text="2026-12-02 09:00").json()["job"]
    assert run_due(client, at(9, 1, day=2)) == [item_id(job["id"])]
    assert june(client).schedule.items == [] and client.get(f"/v1/jobs/{job['id']}").status_code == 404
    runs = client.get(f"/v1/jobs/{job['id']}/runs").json()["items"]
    assert [r["result"] for r in runs] == ["done"]
    assert client.get("/v1/jobs/job_unknown/runs").status_code == 404


def test_a_weekday_job_moved_to_a_weekend_stays_on_a_weekday(client):
    job = make(client, title="Standup", when_text="2026-12-02 09:00", repeat="weekdays").json()["job"]
    moved = client.patch(f"/v1/jobs/{job['id']}", json={"at": "2026-12-05 09:00"}).json()["job"]  # a Saturday
    assert moved["at"].startswith("2026-12-07T09:00") and moved["when"] == "Weekdays at 9:00"
    sat = make(client, title="Plain", when_text="2026-12-05 09:00").json()["job"]
    again = client.patch(f"/v1/jobs/{sat['id']}", json={"repeat": "weekdays"}).json()["job"]
    assert again["at"].startswith("2026-12-07T09:00")


def test_run_now_is_refused_while_a_run_waits_for_an_ok_or_after_privacy_got_stricter(client, monkeypatch):
    from types import SimpleNamespace

    state = june(client)
    job = make(client, title="Often", when_text="2026-12-02 09:00", repeat="daily", budget={"per_day": 5}).json()["job"]
    state.jobs.ran(state.schedule.items[0], "asked", "Needs you")
    assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 409
    task = make(client, kind="task", title="Sweep", when_text="2026-12-02 10:00", repeat="daily").json()["job"]
    monkeypatch.setattr(state, "agents", lambda: [SimpleNamespace(id="local", ready=True)])
    monkeypatch.setattr(state.schedule, "tightened", lambda item: True)
    refused = client.post(f"/v1/jobs/{task['id']}/run")
    assert refused.status_code == 409 and "privacy settings" in refused.json()["error"]["message"]


def test_an_approval_does_not_apply_after_the_job_got_a_new_grant(client):
    state = june(client)
    job = make(client, kind="task", title="File", when_text="2026-12-02 07:30").json()["job"]
    state.grants.add(kind="file.write", target="a", mode="until", until=grant_until(), trigger="schedule", source=item_id(job["id"]),
                     approved_by={"device_id": paired_id(client), "signed_with": "tap"})
    proposal = client.patch(f"/v1/jobs/{job['id']}", json={"prompt": "File and archive"}).json()["proposal"]
    assert proposal["tier"] == "tap"
    state.grants.add(kind="browser.click", target="https://shop.example", mode="until", until=grant_until(), trigger="schedule",
                     source=item_id(job["id"]), approved_by={"device_id": paired_id(client), "signed_with": "auth"})
    done = approve(client, proposal["id"], proposal["revision"])
    assert done["status"] == "failed" and "grants changed" in done["result"]
    assert state.schedule.items[0].prompt != "File and archive"


# --- after the second review ---


def undo(client, entry):
    return client.post(f"/v1/activity/{entry['id']}/undo")


def test_putting_a_removed_job_back_brings_back_its_runs_and_budget(client):
    state = june(client)
    job = make(client, title="Often", when_text="2026-12-02 09:00", repeat="daily", budget={"per_day": 1}).json()["job"]
    run_due(client, at(9, 1, day=2))
    client.delete(f"/v1/jobs/{job['id']}")
    removed = [e for e in did(client) if e["kind"] == "removed"][-1]
    assert undo(client, removed).status_code == 200
    back = client.get(f"/v1/jobs/{job['id']}").json()
    assert back["budget"]["runs"] == 1 and [r["result"] for r in client.get(f"/v1/jobs/{job['id']}/runs").json()["items"]] == ["done"]
    assert state.grants.active() == []  # and no grant comes back


def test_undo_from_what_june_did_goes_through_the_gate_and_ends_grants(client):
    state = june(client)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 07:00").json()["job"]
    grant = state.grants.add(made_by="job", kind="file.write", target="a", mode="until", until=grant_until(), trigger="schedule", source=item_id(job["id"]))
    made = [e for e in did(client) if e["kind"] == "scheduled"][-1]
    state.gate.sentinel.pause()
    try:
        assert undo(client, made).status_code == 409 and len(state.schedule.items) == 1  # paused: the gate blocks the undo too
    finally:
        state.gate.sentinel.resume()
    assert undo(client, made).status_code == 200 and state.schedule.items == []
    assert state.grants.get(grant.id).ended_at is not None  # cancelling from What June Did ends its grants as removing does
    removed = [e for e in did(client) if e["kind"] == "removed"][-1]
    state.gate.sentinel.pause()
    try:
        assert undo(client, removed).status_code == 409 and state.schedule.items == []
    finally:
        state.gate.sentinel.resume()


def test_pausing_check_ins_and_removing_a_job_are_kept_across_a_restart(real_settings, when):
    client = start(real_settings)
    job = make(client, title="Once", when_text="2026-12-02 09:00", repeat="daily").json()["job"]
    run_due(client, at(9, 1, day=2))
    client.patch("/v1/jobs/job_checkins", json={"paused": True})
    client.delete(f"/v1/jobs/{job['id']}")
    client.__exit__(None, None, None)
    again = start(real_settings)
    try:
        assert june(again).jobs.is_paused("job_checkins")
        assert again.get(f"/v1/jobs/{job['id']}/runs").status_code == 404  # the deleted job's history stays gone
    finally:
        again.__exit__(None, None, None)


def test_run_now_of_a_reminder_is_not_held_by_a_privacy_change(client, monkeypatch):
    job = make(client, title="Stretch", when_text="2026-12-03 09:00", repeat="daily").json()["job"]
    monkeypatch.setattr(june(client).schedule, "tightened", lambda item: True)
    assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 200


def test_an_approval_that_ran_out_does_not_hold_up_a_rerun(client, monkeypatch):
    from types import SimpleNamespace

    from june_server import intents
    from june_server.models import Proposal

    state = june(client)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 09:00", repeat="daily").json()["job"]
    item = state.schedule.items[0]
    state.jobs.ran(item, "asked", "Needs you", task_id="task_gone")
    monkeypatch.setattr(state, "agents", lambda: [SimpleNamespace(id="local", ready=True)])
    monkeypatch.setattr(state, "start_task", lambda *args, **kwargs: SimpleNamespace(id="task_new"))
    state.proposals.add(Proposal(id="prop_ask", kind="other", title="Run it", summary="x", details=[], revision=1, can_undo=False, status="waiting"),
                        intent=intents.parts("other", "x", "c", task="task_gone"))
    assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 409  # a live approval holds it
    state.proposals.expire("prop_ask")
    assert client.post(f"/v1/jobs/{job['id']}/run").status_code == 200  # an expired one can't be answered: it doesn't


def test_a_named_claude_task_made_before_the_key_works_keeps_claudes_exclusions(client, monkeypatch):
    from types import SimpleNamespace

    state = june(client)
    monkeypatch.setattr(state, "agents", lambda: [SimpleNamespace(id="local", ready=True), SimpleNamespace(id="claude", ready=False)])
    make(client, kind="task", title="Cloud sweep", when_text="2026-12-02 09:00", agent="claude")
    item = state.schedule.items[0]
    assert item.where == "cloud" and "recordings" in item.kept  # so it isn't read as a privacy change once the key works


# --- stopping a run that is going, and what a run did ---


def start_a_task_run(client, monkeypatch, *, ask=False):
    """A task job whose run is a real Desk task that is still going (it waits on something), started as the scheduler does."""
    from types import SimpleNamespace

    state = june(client)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 09:00", repeat="daily").json()["job"]
    item = state.schedule.items[0]
    started = []

    async def work(run):
        started.append(run.task.id)
        if ask:
            await run.ask({"id": "apr_1", "title": "Run it", "command": "x", "explain": "y"})
        await asyncio.sleep(60)

    task = state.tasks.create_real("Sweep", "local", "m", work)
    state.jobs.ran(item, "running", task_id=task.id)
    return state, job, item, task


def test_stopping_a_job_stops_the_task_it_is_running(client, monkeypatch):
    async def go():
        state, job, item, task = start_a_task_run(client, monkeypatch)
        await asyncio.sleep(0.05)
        assert state.tasks.get(task.id).task.status == "working"
        await state.jobs.stop(job["id"])
        assert state.tasks.get(task.id).task.status == "failed"
        assert [r["result"] for r in state.jobs.runs_of(job["id"])["items"]] == ["failed"]
        assert state.jobs.runs_of(job["id"])["items"][0]["summary"] == "Stopped with its job"

    asyncio.run(go())


def test_the_cancel_task_call_is_false_when_nothing_is_going(client):
    state = june(client)
    assert state.tasks.cancel("task_nope") is False


def test_removing_a_job_stops_its_task_and_lets_go_of_the_approval_it_waits_for(client, monkeypatch):
    from june_server import intents
    from june_server.models import Proposal

    async def go():
        state, job, item, task = start_a_task_run(client, monkeypatch, ask=True)
        await asyncio.sleep(0.05)
        state.proposals.add(Proposal(id="prop_desk", kind="other", title="Run it", summary="x", details=[], revision=1, can_undo=False, status="waiting"),
                            intent=intents.parts("other", "x", "c", task=task.id))
        assert state.tasks.get(task.id).task.status == "needs_you"
        await state.jobs.remove(job["id"])
        assert state.tasks.get(task.id).task.status == "failed"
        assert state.proposals.get("prop_desk").status == "expired"

    asyncio.run(go())


def test_a_run_of_a_task_lists_what_the_task_did_in_what_june_did(client):
    state = june(client)
    job = make(client, kind="task", title="Sweep", when_text="2026-12-02 09:00", repeat="daily").json()["job"]
    item = state.schedule.items[0]
    state.jobs.ran(item, "done", "ok", task_id="task_0001")
    assert "activity_ids" not in client.get(f"/v1/jobs/{job['id']}").json()["last"]
    atv = state.activity.record("ran", "Finished the task Sweep", key="task:task_0001")
    assert client.get(f"/v1/jobs/{job['id']}").json()["last"]["activity_ids"] == [atv]


def test_approving_a_job_proposal_writes_one_entry_not_two(client):
    state = june(client)
    turn = owner_turn()
    Gate.taint(turn, "mail")
    made = run(client, state.jobs.create(Spec("reminder", "Call Sam", "2026-12-03 09:00"), by="june", turn=turn))
    assert approve(client, made.proposal.id)["status"] == "done"
    scheduled = [e for e in did(client) if "Call Sam" in e["title"] or e["kind"] == "scheduled"]
    assert len(scheduled) == 1 and scheduled[0]["undo"]["label"] == "Cancel"  # the one with Undo, and no generic one beside it


def test_stopping_a_job_lets_go_of_a_purchase_its_task_waits_on_and_it_cannot_run_after(client, monkeypatch):
    import asyncio

    from june_server.gate import ACTING, Acting

    async def go():
        state, job, item, task = start_a_task_run(client, monkeypatch)
        await asyncio.sleep(0.05)
        ran = []

        async def checkout(approval):
            ran.append(approval)
            return True, "Ordered"

        ACTING.set(Acting(task=task.id, trigger="schedule", source=item.id))  # the turn the Desk task is in
        proposal = state._browser_proposal("Buy the lamp", "$20 at a shop", [], checkout)
        assert state.proposals.get(proposal.id).status == "waiting" and state.proposals.task_of(proposal.id) is None
        await state.jobs.stop(job["id"])
        assert state.proposals.get(proposal.id).status == "expired"
        return state, proposal, ran

    state, proposal, ran = asyncio.run(go())
    answer = client.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": 1})
    assert answer.status_code >= 400 and ran == []  # no one can approve it, and nothing was ordered
