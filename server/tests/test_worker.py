"""The background worker: June keeps the local model busy with useful work, and chat always goes first.

Driven step by step (``run_once``) against a fake LM Studio that answers one request at a time, the way
a GPU with one model loaded does, and a clock the test sets.
"""

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import re
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import contract
from conftest import PAIR_CODE
from helpers import ok, until
from june_server import clock, config
from june_server import worker as worker_module
from june_server.config import GpuSettings, ServerSettings, Settings, WorkerSettings, YouSettings
from june_server.errors import ApiError
from june_server.memory.pagefile import Source
from june_server.memory.store import OwnersWord, WikiError, WikiStore
from june_server.models import IngestItem
from june_server.state import State
from june_server.uploads import Uploads
from june_server.worker import Pace, Paused, grounded, in_window, merge_candidates, parse_json, review_digest, safe_to_repeat, title_words, verdict
from test_checkins import at, when  # noqa: F401 (fixture)
from test_real_server import local, real_settings, send_items, start  # noqa: F401 (fixtures)

# What a worker prompt says, to tell it from chat.
BACKGROUND = ("You keep a person's notes", "You help June get ready", "Write your line for the day page", "Answer with the word ready")


def prompt_text(body: dict) -> str:
    return "\n".join(str(message.get("content") or "") for message in body["messages"])


def default_answer(body: dict) -> str:
    text = prompt_text(body)
    if "Are these two" in text:
        return "DIFFERENT"
    if "Write the summary of the page" in text:
        return "Where the dentist visits happen."
    if "Which people and places are named" in text:
        return '{"mentions": []}'
    if "Write up to 5 short notes" in text:
        return '{"notes": []}'
    if "Write your line for the day page" in text:
        return "A dentist visit and a quiet evening."
    if "Answer with the word ready" in text:
        return "ready"
    if "New items from" in text:
        return '{"facts": [], "links": []}'
    return "ok"


class LM:
    """An LM Studio stand-in that answers one request at a time, like a GPU with one model loaded."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.answer = default_answer
        self.delay = 0.0  # before the first word
        self.slow = 0.0  # between words
        self.fail = False
        self.on_request = None  # called as each request arrives (a test's clock can tick here)
        self.dropped = 0  # streams the client closed before they ended
        self.most_background = 0  # background requests at the server at once, waiting ones too
        self._generating = threading.Lock()
        self._counting = threading.Lock()
        self._background_now = 0

    def background(self) -> list[dict]:
        return [call for call in self.calls if call["background"]]

    def handler(self):
        lm = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 (the name http.server wants)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                background = any(marker in prompt_text(body) for marker in BACKGROUND)
                with lm._counting:
                    lm.calls.append({"messages": body["messages"], "background": background, "stream": bool(body.get("stream")), "at": time.monotonic()})
                    if background:
                        lm._background_now += 1
                        lm.most_background = max(lm.most_background, lm._background_now)
                try:
                    if lm.on_request:
                        lm.on_request()
                    if lm.fail:
                        self.send_error(500, "the model is not loaded")
                        return
                    with lm._generating:
                        time.sleep(lm.delay)
                        text = lm.answer(body)
                        if not body.get("stream"):
                            payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}).encode()
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(payload)))
                            self.end_headers()
                            self.wfile.write(payload)
                            return
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        chunks = [{"reasoning_content": "thinking it over."}] + [{"content": piece} for piece in re.findall(r"\S+\s*", text)]
                        try:
                            for delta in chunks:
                                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
                                self.wfile.flush()
                                time.sleep(lm.slow)
                            self.wfile.write(b"data: [DONE]\n\n")
                        except (BrokenPipeError, ConnectionResetError):
                            lm.dropped += 1
                except (BrokenPipeError, ConnectionResetError):
                    lm.dropped += 1
                finally:
                    if background:
                        with lm._counting:
                            lm._background_now -= 1

            def log_message(self, *args):
                pass

        return Handler


@pytest.fixture
def lm():
    fake = LM()
    server = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield fake
    server.shutdown()


def build(tmp_path, url, **worker) -> State:
    """A real server's state (not behind HTTP), with the fake model and the worker not waiting between steps."""
    path = tmp_path / "june.local.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    settings = Settings(
        server=ServerSettings(data_dir=tmp_path / "data"),
        pair_code=PAIR_CODE,
        sample_delay=0,
        source=path,
        you=YouSettings(name="Sam"),
        gpu=GpuSettings(base_url=url, main_model="test-model", fast_model="fast-model"),
        worker=WorkerSettings(**worker),
    )
    state = State(settings, Uploads(settings.server.data_dir))
    state.worker.calm = 0.0
    return state


@pytest.fixture
def june(tmp_path, lm, when):
    return build(tmp_path, lm.url)


def reminder(n, title, hour=9, day=1):
    return IngestItem(id=f"r{n}", kind="reminder", at=at(hour, 0, day), title=title, data={"due": True})


def event(n, title, hour, day=1, people=None, place=None):
    return IngestItem(id=f"e{n}", kind="event", at=at(hour, 0, day), title=title, people=people, place=place)


def photo(n, place, hour=14, day=1):
    return IngestItem(id=f"p{n}", kind="photo", at=at(hour, 0, day), place=place)


def visit(n, place, hour=14, day=1):
    return IngestItem(id=f"v{n}", kind="visit", at=at(hour, 0, day), place=place)


def steps(state, most=40):
    """Steps until the worker has nothing to do or isn't allowed, and the job that took each."""

    async def go():
        names = []
        for _ in range(most):
            name = await state.worker.run_once()
            if name is None:
                break
            names.append(name)
        return names

    return asyncio.run(go())


def step(state):
    return asyncio.run(state.worker.run_once())


def asked(lm, marker):
    """The background requests whose prompt says ``marker``."""
    return [call for call in lm.background() if marker in prompt_text({"messages": call["messages"]})]


def facts_on(state, title):
    page = state.mine.store.find(title)
    return [fact.text for fact in page.facts] if page else None


def finds(facts, about="Mara", fact="Call about the cabin", kind="person", item=1):
    """An answer to an import prompt that keeps one fact."""
    return json.dumps({"facts": [{"item": item, "about": about, "kind": kind, "fact": fact}], "links": []})


def answering(lm, **by_prompt):
    """Answers by what the prompt says: ``answering(lm, **{"New items from": "..."})`` (keys with spaces via a dict)."""
    old = lm.answer

    def answer(body):
        text = prompt_text(body)
        for marker, reply in by_prompt.items():
            if marker.replace("_", " ") in text:
                return reply(body) if callable(reply) else reply
        return old(body)

    lm.answer = answer


# --- the helpers on their own ---


@pytest.mark.parametrize(
    "text, found",
    [
        ('{"facts": []}', {"facts": []}),
        ('Here you go:\n```json\n{"notes": [1]}\n```', {"notes": [1]}),
        ("nothing to see", None),
        ("[1, 2]", None),
        ('{"broken": ', None),
    ],
)
def test_json_is_found_in_an_answer(text, found):
    assert parse_json(text) == found


def test_a_fact_says_only_what_its_source_says():
    source = "Reminder: Call Mara about the cabin, due 2026-12-03"
    assert grounded("Call about the cabin", source, ["Mara"])
    assert grounded("Is due 2026-12-03", source)
    assert not grounded("Call Robin about the cabin", source)  # a name that isn't there
    assert not grounded("Call about the cabin at 15:30", source)  # a time that isn't
    assert not grounded("Call about the cabin on Friday", source)
    assert grounded("Call Mara", "something else", ["Mara"])  # the name of a page is known


@pytest.mark.parametrize(
    "window, time_of_day, inside",
    [
        ("23:00-07:00", dt.time(23, 30), True),
        ("23:00-07:00", dt.time(3, 0), True),
        ("23:00-07:00", dt.time(7, 0), False),
        ("23:00-07:00", dt.time(12, 0), False),
        ("09:00-17:00", dt.time(9, 0), True),
        ("09:00-17:00", dt.time(17, 0), False),
        ("", dt.time(3, 0), False),
        ("10:00-10:00", dt.time(10, 0), False),
    ],
)
def test_quiet_hours_may_wrap_midnight(window, time_of_day, inside):
    assert in_window(window, time_of_day) is inside


def test_settings_default_and_load(tmp_path):
    defaults = config.Settings().worker
    assert (defaults.enabled, defaults.quiet_hours, defaults.cloud_daily_tokens) == (True, "", 20_000)
    path = tmp_path / "june.toml"
    path.write_text('[worker]\nenabled = false\nquiet_hours = "23:00 - 7:00"\ncloud_daily_tokens = 5000\n')
    loaded = config.load_settings(path).worker
    assert (loaded.enabled, loaded.quiet_hours, loaded.cloud_daily_tokens) == (False, "23:00-07:00", 5000)


def test_a_typo_in_quiet_hours_stops_the_server_at_startup(tmp_path):
    path = tmp_path / "june.toml"
    path.write_text('[worker]\nquiet_hours = "late"\n')
    with pytest.raises(ValueError, match="quiet_hours"):
        config.load_settings(path)


def test_the_example_config_has_a_worker_section():
    example = Path(__file__).resolve().parents[2] / "config" / "june.example.toml"
    assert "[worker]" in example.read_text()
    assert config.load_settings(example).worker == config.WorkerSettings()  # what it shows is what you get


# --- jobs, in priority order ---


def test_jobs_run_in_priority_order(june, lm, when):
    answering(
        lm,
        **{
            "New items from": finds(lm),
            "Write up to 5 short notes": json.dumps({"notes": [{"kind": "tomorrow", "text": "Dentist follow-up at 09:00 tomorrow."}]}),
        },
    )
    when(14, 0)
    june.importer.take(
        "calendar",
        [
            event(1, "Dentist", 15, people=["Robin Vale"], place="Corner Clinic"),
            event(2, "Checkup", 16, people=["Robin Vale"], place="Corner Clinic"),
            event(3, "Dentist follow-up", 9, day=2, people=["Robin Vale"], place="Corner Clinic"),
        ],
    )
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])

    async def fail_a_task():
        lm.fail = True
        june.start_task("Check the disk", june.agents()[0], "Check the disk")
        deadline = asyncio.get_running_loop().time() + 30  # roomy: a loaded machine is slow, not wrong
        while june.tasks.all()[0].status != "failed":
            assert asyncio.get_running_loop().time() < deadline, "the task never failed"
            await asyncio.sleep(0.02)

    asyncio.run(fail_a_task())
    lm.fail = False

    async def go():
        names = []
        for _ in range(40):
            name = await june.worker.run_once()
            if name is None:
                break
            names.append(name)
        return names

    names = asyncio.run(go())
    order = ["import", "day", "tidy", "ahead", "tasks"]
    assert set(names) == set(order)
    assert names[0] == "import"
    assert [order.index(name) for name in names] == sorted(order.index(name) for name in names)


def test_new_work_goes_before_older_work(june, lm, when):
    june.importer.take(
        "calendar",
        [event(1, "Dentist", 15, people=["Robin Vale"]), event(2, "Checkup", 16, people=["Robin Vale"])],
    )
    assert [step(june), step(june)] == ["day", "tidy"]  # today's line, then a summary for Robin Vale
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])  # queued meanwhile
    assert step(june) == "import"


def test_nothing_queued_and_nothing_to_tidy_means_nothing_runs(june, lm):
    assert step(june) is None
    assert june.worker.why == "idle"
    assert lm.calls == []


# --- importing: facts and links ---


def test_a_reminder_becomes_a_fact_with_its_source(june, lm):
    answering(lm, **{"New items from": finds(lm)})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    assert june.worker.status()["queued"] == 1
    assert step(june) == "import"
    assert facts_on(june, "Mara") == ["Call about the cabin"]
    fact = june.mine.store.find("Mara").facts[0]
    assert (fact.source.kind, fact.source.title, fact.set_by) == ("task", "Call Mara about the cabin", "june")
    assert june.worker.status()["queued"] == 0
    prompt = prompt_text({"messages": lm.calls[0]["messages"]})
    assert "Reminder: Call Mara about the cabin" in prompt and "Never guess" in prompt


def test_photos_and_places_are_read_as_groups(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"], place="Corner Clinic")])
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic", hour=16)])
    june.importer.take("location", [visit(1, "Corner Clinic")])
    answering(lm, **{"New items from": lambda body: finds(lm, about="Corner Clinic", kind="place", fact="Took photos while at the dentist", item=1)})
    assert step(june) == "import"
    first = prompt_text({"messages": lm.calls[0]["messages"]})
    assert "3 photos taken at Corner Clinic on 2026-12-01" in first  # one group, not three items
    assert "Same day, on the calendar" in first and "15:00 Dentist" in first
    assert "Took photos while at the dentist" in facts_on(june, "Corner Clinic")


def test_a_group_of_photos_with_nothing_on_the_calendar_is_not_read_by_a_model(june, lm, when):
    when(18, 0)
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])
    answering(lm, **{"New items from": finds(lm, about="Corner Clinic", kind="place", fact="Took photos while at the dentist")})
    assert june.worker.status()["queued"] == 2
    steps(june)
    assert asked(lm, "New items from") == []  # a model was not asked: the page's own count says how many
    assert june.worker.status()["queued"] == 0
    assert facts_on(june, "Corner Clinic") == ["Took 2 photos"]


def test_what_a_calendar_event_made_of_photos_goes_when_the_event_does(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"], place="Corner Clinic")])
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])
    answering(lm, **{"New items from": finds(lm, about="Corner Clinic", kind="place", fact="Took photos while at the dentist", item=1)})
    assert step(june) == "import"
    assert "Took photos while at the dentist" in facts_on(june, "Corner Clinic")
    asks = len(asked(lm, "New items from"))
    june.importer.take("calendar", [IngestItem(id="e1", kind="event", deleted=True)])  # the appointment is deleted
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])  # the same photos arrive again
    steps(june)
    assert "Took photos while at the dentist" not in facts_on(june, "Corner Clinic")  # the note about the appointment goes
    assert len(asked(lm, "New items from")) == asks  # and no model was asked
    assert june.worker.status()["queued"] == 0


def test_withholding_the_calendar_does_not_unlearn_what_the_photos_said(june, lm, when, monkeypatch):
    when(18, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"], place="Corner Clinic")])
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])
    answering(lm, **{"New items from": finds(lm, about="Corner Clinic", kind="place", fact="Took photos while at the dentist", item=1)})
    assert step(june) == "import"
    monkeypatch.setattr(june.worker, "_withheld", lambda: {"calendar"})  # the calendar stays home from a cloud model
    asks = len(asked(lm, "New items from"))
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])  # the same photos again, event still there
    steps(june)
    assert "Took photos while at the dentist" in facts_on(june, "Corner Clinic")  # no calendar to read is not no event
    assert len(asked(lm, "New items from")) == asks
    assert june.worker.status()["queued"] == 0


def test_a_name_or_time_the_items_dont_have_is_refused(june, lm):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    for invented in (
        finds(lm, fact="Call Robin about the cabin"),  # a name that isn't there
        finds(lm, fact="Call about the cabin at 15:30"),
        finds(lm, about="Jupiter", fact="Call about the cabin"),  # a page that isn't there, and not in the items
        finds(lm, about="Cabin", kind="project", fact="Call about the cabin"),  # only people and places get new pages
        '{"facts": "none", "links": 5}',
    ):
        lm.answer = lambda body, answer=invented: answer if "New items from" in prompt_text(body) else "ok"
        june.worker.kept.pop("seen", None)  # read it afresh each time
        june.worker.queue("reminders", ["r1"])
        assert step(june) == "import"
    assert june.mine.store.find("Jupiter") is None and june.mine.store.find("Cabin") is None
    assert june.mine.store.find("Robin") is None
    assert "Reminders" in [page.title for page in june.mine.store.pages()]  # the importer's own page is all there is
    assert not any(page.facts and page.title != "Reminders" for page in june.mine.store.pages())


def test_links_need_an_item_that_names_both_pages(june, lm):
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"], place="Corner Clinic")])
    june.importer.take("reminders", [reminder(1, "Ask Robin Vale about Corner Clinic"), reminder(2, "Pay rent")])
    link = json.dumps({"facts": [], "links": [{"from": "Robin Vale", "to": "Corner Clinic"}]})
    lm.answer = lambda body: link if "New items from" in prompt_text(body) else "ok"
    assert step(june) == "import"
    store = june.mine.store
    assert "Corner Clinic" in store.find("Robin Vale").linked_titles()
    assert "Robin Vale" in store.find("Corner Clinic").linked_titles()  # both ways
    # Pay rent doesn't name either, so the same link from it is refused.
    june.importer.take("reminders", [reminder(2, "Pay rent now")])
    june.worker.queue("reminders", ["r2"])
    store.link(store.find("Robin Vale").id, "Mara")  # something else on the page, so it changes
    before = store.get(store.find("Corner Clinic").id).links
    assert step(june) == "import"
    assert store.get(store.find("Corner Clinic").id).links == before


def test_an_unusable_answer_is_tried_once_more_then_dropped(june, lm, caplog):
    lm.answer = lambda body: "sorry, I can't do that" if "New items from" in prompt_text(body) else "ok"
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    assert step(june) == "import" and june.worker.status()["queued"] == 1
    assert step(june) == "import" and june.worker.status()["queued"] == 0
    assert len(asked(lm, "New items from")) == 2
    steps(june)
    assert len(asked(lm, "New items from")) == 2  # and not again


def test_sending_an_item_again_or_forgetting_its_source_takes_the_workers_facts_out(june, lm):
    answering(lm, **{"New items from": finds(lm)})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    assert facts_on(june, "Mara") == ["Call about the cabin"]
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin today")])  # sent again
    assert facts_on(june, "Mara") == []  # taken out, and queued to be read again
    assert june.worker.status()["queued"] == 1
    assert step(june) == "import"
    assert facts_on(june, "Mara") == ["Call about the cabin"]
    june.importer.forget("reminders")
    assert facts_on(june, "Mara") == []


def test_what_the_worker_learns_shows_in_learned_and_can_be_undone(real_settings, lm, when):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model", fast_model="fast-model"))
    client = start(settings)
    june = client.app.state.june
    june.worker.calm = 0.0
    try:
        answering(lm, **{"New items from": finds(lm)})
        send_items(client, "reminders", {"id": "r1", "kind": "reminder", "at": local(9), "title": "Call Mara about the cabin", "data": {"due": True}})
        assert june.worker.status()["queued"] == 1  # the ingest route queued it
        assert step(june) == "import"
        nights = ok(client.get("/v1/learned/nights"), [contract.NIGHT])
        changes = [c for night in nights for c in night["changes"] if c["kind"] == "wiki"]
        assert [c["text"] for c in changes] == ["Added 1 fact from your reminders.", "Made a page for Mara."]
        change = changes[0]
        assert change["undo_label"] == "Remove"
        page_id = next(p["id"] for p in client.get("/v1/wiki/pages", params={"query": "Mara"}).json() if p["title"] == "Mara")
        assert [f["text"] for f in client.get(f"/v1/wiki/pages/{page_id}").json()["facts"]] == ["Call about the cabin"]
        assert client.post(f"/v1/learned/changes/{change['id']}/undo").status_code == 204
        assert client.get(f"/v1/wiki/pages/{page_id}").json()["facts"] == []
        left = [c["text"] for night in client.get("/v1/learned/nights").json() for c in night["changes"]]
        assert left == ["Made a page for Mara."]
    finally:
        client.__exit__(None, None, None)
    # The undo outlasts a restart, and so does what was learned before it.
    again = start(settings)
    try:
        left = [c["text"] for night in again.get("/v1/learned/nights").json() for c in night["changes"]]
        assert left == ["Made a page for Mara."]
    finally:
        again.__exit__(None, None, None)


def test_after_an_undo_the_next_thing_learned_is_a_new_entry(june, lm):
    answering(lm, **{"New items from": lambda body: finds(lm, fact="Call about the cabin" if "cabin" in prompt_text(body) else "Pay it soon")})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    (first,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_facts")]
    june.undo(first.id)
    assert facts_on(june, "Mara") == []
    june.importer.take("reminders", [reminder(2, "Pay Mara soon")])
    step(june)
    (second,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_facts")]
    assert second.id != first.id and second.text == "Added 1 fact from your reminders."
    assert facts_on(june, "Mara") == ["Pay it soon"]  # and undoing the first didn't reach it, nor will undoing this reach the first


def test_learned_entries_add_up_through_the_day(june, lm):
    answering(lm, **{"New items from": lambda body: finds(lm, fact="Call about the cabin" if "cabin" in prompt_text(body) else "Pay it soon")})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    june.importer.take("reminders", [reminder(2, "Pay Mara soon")])
    step(june)
    changes = [c for night in june.recent_nights(7) for c in night.changes]
    assert [c.text for c in changes if c.id.startswith("chg_worker_facts")] == ["Added 2 facts from your reminders."]


# --- tidying memory ---


def _pages(state, *titles):
    return [state.mine.store.find(title) for title in titles]


def test_pages_with_nearly_the_same_name_are_merged_only_when_the_model_says_so(june, lm):
    june.importer.take(
        "calendar",
        [event(1, "Pick up the keys", 10, place="Cabin"), event(2, "Paint the door", 11, place="The cabin")],
    )
    steps(june)  # the model says DIFFERENT unless told otherwise: nothing is merged on a guess, however close the names
    assert len(asked(lm, "Are these two")) == 1
    assert june.mine.store.find("The cabin").id != june.mine.store.find("Cabin").id
    answering(lm, **{"Are these two": "SAME"})
    june.worker._tidy_head = None
    june.worker.kept["tried"] = {}  # ask again
    assert "tidy" in steps(june)
    assert june.mine.store.find("The cabin").id == june.mine.store.find("Cabin").id  # the old name still finds it
    page = june.mine.store.find("Cabin")
    assert sorted(fact.text for fact in page.facts) == ["Paint the door at The cabin", "Pick up the keys at Cabin"]
    (change,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_merge")]
    assert change.text == "Merged The cabin into Cabin." and change.undo_label == "Undo"
    # The facts are still the importer's: sending the event again replaces its fact on the merged page.
    june.importer.take("calendar", [event(2, "Paint the fence", 11, place="The cabin")])
    assert sorted(fact.text for fact in june.mine.store.find("Cabin").facts) == ["Paint the fence at The cabin", "Pick up the keys at Cabin"]
    # Once later changes have built on it, Undo says so and leaves everything as it is.
    with pytest.raises(ApiError) as refused:
        june.undo(change.id)
    assert refused.value.status == 409 and change.id not in june.undone
    assert june.mine.store.find("The cabin").id == june.mine.store.find("Cabin").id


def test_a_merge_can_be_undone_from_learned_and_the_facts_go_back_to_their_pages(june, lm):
    june.importer.take(
        "calendar",
        [event(1, "Pick up the keys", 10, place="Cabin"), event(2, "Paint the door", 11, place="The cabin")],
    )
    answering(lm, **{"Are these two": "SAME"})
    steps(june)
    (change,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_merge")]
    june.undo(change.id)
    store = june.mine.store
    assert store.find("The cabin").id != store.find("Cabin").id
    assert facts_on(june, "The cabin") == ["Paint the door at The cabin"]
    assert not [c for night in june.recent_nights(7) for c in night.changes if c.id == change.id]
    # The importer finds each fact on its own page again: sending an event again replaces it there.
    june.importer.take("calendar", [event(2, "Paint the fence", 11, place="The cabin")])
    assert facts_on(june, "The cabin") == ["Paint the fence at The cabin"]
    assert facts_on(june, "Cabin") == ["Pick up the keys at Cabin"]


def test_a_short_name_is_merged_when_the_model_says_it_is_the_same_person(june, lm):
    june.importer.take(
        "calendar",
        [event(1, "Lunch", 12, people=["Robin"]), event(2, "Dentist", 15, people=["Robin Vale"])],
    )
    answering(lm, **{"Are these two": "SAME"})
    names = steps(june)
    assert "tidy" in names
    page = june.mine.store.find("Robin Vale")
    assert june.mine.store.find("Robin").id == page.id  # the short name stays as an alias
    assert len(page.facts) == 2
    asked = [call for call in lm.background() if "Are these two" in prompt_text({"messages": call["messages"]})]
    assert len(asked) == 1


def test_a_different_answer_means_no_merge_and_no_asking_again(june, lm):
    june.importer.take(
        "calendar",
        [event(1, "Lunch", 12, people=["Robin"]), event(2, "Dentist", 15, people=["Robin Vale"])],
    )
    steps(june)
    assert june.mine.store.find("Robin").id != june.mine.store.find("Robin Vale").id
    asked = lambda: [c for c in lm.background() if "Are these two" in prompt_text({"messages": c["messages"]})]  # noqa: E731
    assert len(asked()) == 1
    steps(june)
    assert len(asked()) == 1


def test_pages_with_your_words_are_never_merged(june, lm):
    store = june.mine.store
    a, b = store.create("place", "Cabin"), store.create("place", "the cabin")
    src = Source("note", "src_a", "Notes")
    store.add_fact(a.id, "Needs a new roof", source=src)
    store.add_fact(b.id, "Key is under the mat", by="you")
    steps(june)
    assert store.find("Cabin").id != store.find("the cabin").id
    assert asked(lm, "Are these two") == []


def test_an_empty_summary_is_written_from_the_facts(june, lm):
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"]), event(2, "Checkup", 16, people=["Robin Vale"])])
    names = steps(june)
    assert "tidy" in names
    assert june.mine.store.find("Robin Vale").summary == "Where the dentist visits happen."
    (change,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_summaries")]
    assert (change.text, change.undo_label) == ("Wrote a summary for Robin Vale.", "Undo")
    asked = [c for c in lm.background() if "Write the summary" in prompt_text({"messages": c["messages"]})]
    assert len(asked) == 1
    assert "Dentist with Robin Vale" in prompt_text({"messages": asked[0]["messages"]})


def test_a_summary_you_wrote_or_an_invented_one_is_left_out(june, lm):
    store = june.mine.store
    mine = store.create("person", "Mara")
    for text in ("Likes tea", "Plays cello"):
        store.add_fact(mine.id, text, source=Source("note", "src_m", "Notes"))
    store.set_summary(mine.id, "", by="you")  # you decided it stays empty
    other = store.create("person", "Robin")
    for text in ("Likes tea", "Plays cello"):
        store.add_fact(other.id, text, source=Source("note", "src_r", "Notes"))
    lm.answer = lambda body: "Where Jupiter keeps its tea." if "Write the summary" in prompt_text(body) else default_answer(body)
    steps(june)
    assert store.find("Mara").summary == "" and store.find("Robin").summary == ""
    assert len([c for c in lm.background() if "Write the summary" in prompt_text({"messages": c["messages"]})]) == 1  # Robin, once


def test_a_name_in_a_fact_gets_a_page_of_its_own(june, lm):
    june.importer.take("calendar", [event(1, "Dinner with Mara", 19, people=["Robin Vale"])])
    answering(lm, **{"Which people and places are named": json.dumps({"mentions": [{"name": "Mara", "kind": "person", "fact": 1}, {"name": "Jupiter", "kind": "place", "fact": 1}]})})
    steps(june)
    store = june.mine.store
    mara = store.find("Mara")
    assert [fact.text for fact in mara.facts] == ["Dinner with Mara with Robin Vale"]
    assert mara.facts[0].source.kind == "calendar"
    assert "Robin Vale" in mara.linked_titles() and "Mara" in store.find("Robin Vale").linked_titles()
    assert store.find("Jupiter") is None  # not written in the fact
    (change,) = [c for night in june.recent_nights(7) for c in night.changes if c.id.startswith("chg_worker_pages")]
    assert (change.text, change.undo_label) == ("Made a page for Mara.", "Remove")
    june.importer.forget("calendar")  # the copy goes with its source
    assert facts_on(june, "Mara") == []


def test_one_question_when_someone_comes_up_a_lot_and_the_answer_is_kept(real_settings, lm, when):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model", fast_model="fast-model"))
    client = start(settings)
    june = client.app.state.june
    june.worker.calm = 0.0
    try:
        send_items(
            client,
            "calendar",
            *[{"id": f"e{n}", "kind": "event", "at": local(9 + n), "title": f"Lunch {n}", "people": ["Robin Vale"]} for n in range(4)],
            *[{"id": f"m{n}", "kind": "event", "at": local(9 + n), "title": f"Walk {n}", "people": ["Mara"]} for n in range(4)],
        )
        assert client.get("/v1/setup/questions").json() == []
        steps(june)
        (question,) = ok(client.get("/v1/setup/questions"), [contract.QUESTION])  # one, not two
        assert question["text"] in ("Who is Robin Vale to you?", "Who is Mara to you?")
        assert question["choices"] == ["Family", "Friend", "Coworker", "Someone else"]
        assert not steps(june)  # no second while this one is open
        who = question["text"][len("Who is ") : -len(" to you?")]
        assert client.post(f"/v1/setup/questions/{question['id']}", json={"answer": "Family"}).status_code == 204
        assert steps(june) == ["tidy"]
        page = june.mine.store.find(who)
        assert (page.summary, page.summary_by) == ("Family.", "you")
        changes = [c for night in client.get("/v1/learned/nights").json() for c in night["changes"]]
        assert f"Noted that {who} is family." in [c["text"] for c in changes]
        assert client.get("/v1/setup/questions").json() == []
        when(9, 0, day=3)  # not another one for a few days
        assert client.get("/v1/setup/questions").json() == [] and not steps(june)
        when(9, 0, day=5)
        steps(june)
        assert len(client.get("/v1/setup/questions").json()) == 1
    finally:
        client.__exit__(None, None, None)


def test_a_person_who_doesnt_come_up_much_gets_no_question(june, lm):
    june.importer.take("calendar", [event(1, "Lunch", 12, people=["Robin Vale"]), event(2, "Walk", 13, people=["Robin Vale"])])
    steps(june)
    assert june.onboarding.open_questions() == []


# --- the day's line ---


def test_the_days_line_is_written_before_you_ask(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15), event(2, "Dinner", 19, day=2)])
    assert steps(june).count("day") == 2  # today's, then tomorrow's
    assert june.life.day_page(clock.today()).note == "A dentist visit and a quiet evening."
    assert june.life.day_page(clock.today() + dt.timedelta(days=1)).note == "A dentist visit and a quiet evening."
    before = len(lm.calls)
    assert steps(june) == [] and len(lm.calls) == before


def test_when_the_model_doesnt_answer_the_days_line_waits_for_it(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15)])
    lm.fail = True
    assert step(june) is None and june.worker.why == "backing off"
    assert june.life.needs_note(clock.today())  # nothing was kept: not even a note that it failed
    june.worker.mono = lambda t=time.monotonic() + 1000: t
    lm.fail = False
    assert step(june) == "day"
    assert june.life.day_page(clock.today()).note == "A dentist visit and a quiet evening."


def test_a_days_line_isnt_written_again_every_minute(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15)])
    assert steps(june).count("day") == 1
    june.importer.take("calendar", [event(2, "Dinner", 19)])  # the entries changed
    assert "day" not in steps(june)  # but it was only just written
    june.worker.note_every = 0
    assert "day" in steps(june)


# --- looking ahead ---


def test_notes_for_check_ins_come_from_what_is_ahead(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 9, day=2, people=["Robin Vale"])])
    june.importer.take("reminders", [reminder(1, "Pay rent", 10)])
    notes = {"notes": [
        {"kind": "tomorrow", "text": "Dentist at 09:00 tomorrow."},
        {"kind": "prepare", "text": "Bring the insurance card for the 10:15 visit."},  # a time that isn't there
        {"kind": "loop", "text": "Rent is still due."},
        {"kind": "gossip", "text": "Something else entirely."},
    ]}
    answering(lm, **{"Write up to 5 short notes": json.dumps(notes)})
    names = steps(june)
    assert "ahead" in names
    assert june.worker.ahead_notes() == ["Dentist at 09:00 tomorrow.", "Rent is still due."]
    context = june.checkins._context(clock.now(), [])
    assert "Things you worked out ahead of time" in context and "Dentist at 09:00 tomorrow." in context
    prompt = prompt_text({"messages": [c for c in lm.background() if "Write up to 5 short notes" in prompt_text({"messages": c["messages"]})][0]["messages"]})
    assert "09:00 Dentist with Robin Vale" in prompt and "Pay rent" in prompt
    # Tomorrow's notes still count the next morning, and not two days on.
    when(8, 0, day=2)
    assert june.worker.ahead_notes() == ["Dentist at 09:00 tomorrow."]
    when(8, 0, day=3)
    assert june.worker.ahead_notes() == []


def test_a_look_ahead_waits_for_something_new_and_for_time_to_pass(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 9, day=2)])
    ahead = lambda: [c for c in lm.background() if "Write up to 5 short notes" in prompt_text({"messages": c["messages"]})]  # noqa: E731
    steps(june)
    assert len(ahead()) == 1
    when(14, 10)
    steps(june)
    assert len(ahead()) == 1  # nothing new
    june.importer.take("reminders", [reminder(1, "Pay rent", 10)])
    when(14, 20)
    steps(june)
    assert len(ahead()) == 1  # new, but only 20 minutes on
    when(14, 50)
    steps(june)
    assert len(ahead()) == 2


def test_an_unusable_look_ahead_keeps_the_old_notes(june, lm, when):
    when(14, 0)
    june.importer.take("calendar", [event(1, "Dentist", 9, day=2)])
    answering(lm, **{"Write up to 5 short notes": json.dumps({"notes": [{"kind": "tomorrow", "text": "Dentist at 09:00 tomorrow."}]})})
    steps(june)
    answering(lm, **{"Write up to 5 short notes": "sorry"})
    june.importer.take("reminders", [reminder(1, "Pay rent", 10)])
    when(15, 0)
    steps(june)
    assert june.worker.ahead_notes() == ["Dentist at 09:00 tomorrow."]


# --- Desk tasks the model let down ---


def _fail_a_task(state, lm, title="Check the disk"):
    async def go():
        lm.fail = True
        task = state.start_task(title, state.agents()[0], "Look at the disk")
        for _ in range(200):
            if state.tasks.get(task.id).task.status == "failed":
                break
            await asyncio.sleep(0.02)
        lm.fail = False
        return task

    return asyncio.run(go())


def test_a_desk_task_the_model_let_down_is_started_again_once(june, lm, when):
    when(10, 0)
    failed = _fail_a_task(june, lm)
    assert june.tasks.get(failed.id).task.status == "failed"

    async def go():
        names = []
        while (name := await june.worker.run_once()) is not None:
            names.append(name)
            if name == "tasks":
                break
        for _ in range(200):  # the new task finishes
            if all(task.status != "working" for task in june.tasks.all()):
                break
            await asyncio.sleep(0.02)
        return names

    assert asyncio.run(go())[-1] == "tasks"
    again = [task for task in june.tasks.all() if task.id != failed.id]
    assert [(task.title, task.status) for task in again] == [("Check the disk", "done")]
    assert "tasks" not in steps(june)  # not a third time, nor for the new one
    assert len(june.tasks.all()) == 2


def test_a_desk_task_that_had_changed_something_isnt_started_over(june, lm, when):
    when(10, 0)
    failed = _fail_a_task(june, lm)
    june.tasks.get(failed.id).events.insert(1, ("change", {"label": "notes/plan.md", "before": "new", "after": "2 lines"}))
    assert "tasks" not in steps(june)
    assert len(june.tasks.all()) == 1
    other = _fail_a_task(june, lm, "Another")
    june.tasks.get(other.id).events.insert(1, ("approval", {"id": "apr_1", "title": "Run it", "command": "ls", "explain": "x"}))
    assert "tasks" not in steps(june)
    assert len(june.tasks.all()) == 2


def test_a_desk_task_isnt_started_again_when_it_is_old_or_failed_for_another_reason(june, lm, when):
    when(10, 0)
    old = _fail_a_task(june, lm, "Old one")
    when(10, 0, day=3)
    assert "tasks" not in steps(june)
    assert june.tasks.get(old.id).task.status == "failed"

    when(10, 0, day=3)

    async def other_reason():
        task = june.tasks.create_real("Broke", "local", "m", lambda run: _fails(run))
        for _ in range(100):
            if june.tasks.get(task.id).task.status == "failed":
                return
            await asyncio.sleep(0.02)

    async def _fails(run):
        run.emit("message", {"text": "something else"})
        run.emit("status", {"status": "failed"})

    asyncio.run(other_reason())
    assert "tasks" not in steps(june)
    assert len(june.tasks.all()) == 2


# --- chat first ---


def test_chat_pauses_background_work_and_it_comes_back_after(june, lm):
    june.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(18)])
    june.worker.calm = 0.3

    async def go():
        chat = june.think("hello there")
        await anext(chat)  # the turn has begun
        during = await june.worker.run_once()
        why = june.worker.why
        asked_during = len(lm.background())
        async for _ in chat:
            pass
        right_after = await june.worker.run_once()
        await asyncio.sleep(0.4)
        later = await june.worker.run_once()
        return during, why, asked_during, right_after, later

    during, why, asked_during, right_after, later = asyncio.run(go())
    assert (during, why, asked_during) == (None, "busy", 0)
    assert right_after is None  # a moment of calm first
    assert later == "import"


def test_a_call_a_check_in_and_a_working_desk_task_all_go_first(june, lm):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    worker = june.worker

    async def go():
        seen = {}
        call = june.call_words("hi")
        await anext(call)
        seen["call"] = worker.blocked()
        async for _ in call:
            pass
        async with june.checkins._lock:
            seen["check-in"] = worker.blocked()
        run = june.tasks._new("Look at the disk", "local", "m")
        run.emit("status", {"status": "working"})
        seen["working"] = worker.blocked()
        run.emit("status", {"status": "needs_you"})  # waiting for your OK isn't using the model
        seen["waiting"] = worker.blocked()
        return seen

    assert asyncio.run(go()) == {"call": "busy", "check-in": "busy", "working": "busy", "waiting": None}


def test_a_background_call_doesnt_hold_up_chat(june, lm):
    """The first word of a chat reply while a background call is under way, with and without the worker
    getting out of the way. The fake model, like LM Studio, does one thing at a time."""
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    lm.slow = 0.05
    long = '{"facts": [], "links": [], "note": "' + "word " * 100 + '"}'  # five seconds of writing
    lm.answer = lambda body: long if any(m in prompt_text(body) for m in BACKGROUND) else "hi there"

    async def first_word():
        began, first = time.monotonic(), None
        async for kind, _ in june.think("hello"):
            if kind == "delta" and first is None:
                first = time.monotonic() - began
        return first

    async def started():
        for _ in range(500):
            if lm.background():
                return
            await asyncio.sleep(0.01)

    async def with_the_worker():
        job = asyncio.create_task(june.worker.run_once())
        await started()
        quick = await first_word()
        result = await job
        for _ in range(300):  # the cut-off stream winds down before the loop closes
            if lm.dropped:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        return quick, result

    async def without():
        raw = asyncio.create_task(june.brain.complete([{"role": "user", "content": "Write your line for the day page"}]))
        await started()
        slow = await first_word()
        await raw
        return slow

    quick, result = asyncio.run(with_the_worker())
    assert result is None and june.worker.why == "busy"  # the step was cut off, not waited out
    until(lambda: lm.dropped >= 1)
    assert quick < 2.5
    lm.calls.clear()
    slow = asyncio.run(without())
    assert slow > 2.5  # a background call that is left alone would have held chat up for its whole length
    assert june.worker.status()["queued"] == 1  # and the item is still there for later


def test_a_call_that_takes_too_long_has_failed(june, lm):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    june.worker.call_limit = 0.2
    lm.delay = 0.6

    async def go():
        ran = await june.worker.run_once()
        for _ in range(300):  # the cut-off stream winds down before the loop closes
            if lm.dropped:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        return ran

    assert asyncio.run(go()) is None
    assert june.worker.pace.level == 1 and june.worker.why == "backing off"
    assert june.worker.status()["queued"] == 1  # nothing was lost


def test_a_cloud_call_under_way_is_not_cut_off_but_nothing_new_starts(tmp_path, lm):
    state = build(tmp_path, lm.url)

    class Slow(Cloud):
        started = None

        async def complete(self, messages, **options):
            self.started.set()
            await asyncio.sleep(0.3)
            return await super().complete(messages, **options)

    state.brain = Slow()
    state.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(12)])

    async def go():
        state.brain.started = asyncio.Event()
        job = asyncio.create_task(state.worker.run_once())
        await asyncio.wait_for(state.brain.started.wait(), 30)  # the call is under way, however slow the machine is
        with state.worker.busy():  # chat starts
            finished = await job
            next_one = await state.worker.run_once()
        return finished, next_one

    assert asyncio.run(go()) == ("import", None)  # the paid-for call finished; the next step waits


def test_background_calls_never_overlap(june, lm):
    june.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(24)])
    lm.delay = 0.03

    async def go():
        return await asyncio.gather(*(june.worker.run_once() for _ in range(5)))

    names = asyncio.run(go())
    assert names.count("import") == 4 and lm.most_background == 1
    assert len(lm.background()) >= 4


# --- the status, and the log ---


def test_the_status_says_what_it_is_doing_and_what_it_did(june, lm, caplog):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    seen = []
    lm.answer = lambda body: (seen.append(june.worker.status()), default_answer(body))[1]
    assert june.worker.status() == {"state": "idle", "job": None, "done_today": {}, "queued": 1, "cloud_tokens_left": None}
    with caplog.at_level(logging.INFO, logger="june.worker"):
        step(june)
    assert (seen[0]["state"], seen[0]["job"]) == ("working", "import")
    assert june.worker.status()["done_today"] == {"import": 1}
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Background import")]
    assert re.fullmatch(r"Background import: read 1 item from reminders: 0 facts, 0 links \(\d+\.\d s\)", line)


def test_the_loop_runs_by_itself_and_stops_with_the_server(real_settings, lm, when, monkeypatch):
    for name, value in {"FIRST_AFTER": 0.05, "IDLE_GAP": 0.1, "POLL": 0.05, "CALM": 0.0, "GAPS": (0.05, 0.1, 0.2, 0.4)}.items():
        monkeypatch.setattr(worker_module, name, value)
    answering(lm, **{"New items from": finds(lm)})
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model", fast_model="fast-model"))
    client = start(settings)
    try:
        send_items(client, "reminders", {"id": "r1", "kind": "reminder", "at": local(9), "title": "Call Mara about the cabin", "data": {"due": True}})
        until(lambda: [c for night in client.get("/v1/learned/nights").json() for c in night["changes"]], seconds=10)
        assert client.app.state.june.worker._loop_job is not None
    finally:
        client.__exit__(None, None, None)
    assert client.app.state.june.worker._loop_job is None


# --- kind to the GPU box ---


def test_slow_calls_and_failed_ones_back_off_in_steps(caplog):
    pace = Pace(gaps=(5.0, 30.0, 120.0, 600.0), pause=3600.0)
    for _ in range(6):
        pace.good(1.0, 100, 1000.0)  # 100 tokens a second
    assert (pace.level, pace.gap(), pace.wait(1000.0)) == (0, 5.0, 0.0)
    pace.good(5.0, 100, 1000.0)
    pace.good(5.0, 100, 1000.0)
    assert pace.level == 0  # two slow ones in a row isn't a pattern
    pace.good(1.0, 100, 1000.0)
    pace.good(5.0, 100, 1000.0)
    pace.good(5.0, 100, 1000.0)
    assert pace.level == 0  # broken up by a good one
    pace.good(5.0, 100, 1000.0)
    assert (pace.level, pace.gap(), pace.wait(1000.0)) == (1, 30.0, 30.0)  # three in a row
    pace.good(1.0, 100, 1031.0)
    assert pace.level == 0  # and it steps back down when the model does
    with caplog.at_level(logging.INFO, logger="june.worker"):
        for _ in range(4):
            pace.bad(2000.0)
    assert pace.paused and pace.wait(2000.0) == 3600.0
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "paused for 60 minutes" in warnings[0].getMessage()  # one line, not one per failure
    pace.good(1.0, 100, 6000.0)
    assert not pace.paused and len(pace.rates) == 1  # after a pause, what's usual starts again


def test_failed_calls_back_off_then_pause_then_come_back(june, lm, caplog):
    clockwork = {"t": 5000.0}
    worker = june.worker
    worker.mono = lambda: clockwork["t"]
    june.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(40)])
    lm.fail = True
    with caplog.at_level(logging.INFO, logger="june.worker"):
        assert step(june) is None and len(lm.calls) == 1
        assert worker.status()["state"] == "backing off"
        assert step(june) is None and len(lm.calls) == 1  # no call while backing off
        for waited, calls in ((31, 2), (121, 3), (601, 4)):
            clockwork["t"] += waited
            assert step(june) is None and len(lm.calls) == calls
        assert worker.status()["state"] == "paused"
        clockwork["t"] += 1000
        assert step(june) is None and len(lm.calls) == 4  # still paused
    assert len([r for r in caplog.records if r.levelno == logging.WARNING and "paused" in r.getMessage()]) == 1
    lm.fail = False
    clockwork["t"] += 3000
    assert step(june) == "import"
    assert worker.pace.level == 3  # one step down; the next good ones finish the job


def test_calls_that_get_much_slower_back_off(june, lm, monkeypatch):
    """The worker's clock ticks inside the fake model, so each call takes exactly as long as the test says."""
    monkeypatch.setattr(worker_module, "BATCH", 1)
    clockwork = {"t": 5000.0, "step": 1.0}
    june.worker.mono = lambda: clockwork["t"]
    lm.on_request = lambda: clockwork.__setitem__("t", clockwork["t"] + clockwork["step"])
    june.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(12)])
    assert steps(june, most=6) == ["import"] * 6
    assert june.worker.pace.level == 0
    clockwork["step"] = 20.0  # a laptop with its lid closed, getting hot
    assert steps(june, most=3) == ["import"] * 3
    assert june.worker.pace.level == 1
    assert step(june) is None and june.worker.why == "backing off"
    assert june.worker.status()["state"] == "backing off"
    clockwork["t"] += 31
    clockwork["step"] = 1.0
    assert step(june) == "import" and june.worker.pace.level == 0  # and it steps back down when the model does


def test_quiet_hours_keep_it_still(tmp_path, lm, when):
    state = build(tmp_path, lm.url, quiet_hours="09:00-10:00")
    state.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    when(9, 30)
    assert step(state) is None and state.worker.status()["state"] == "quiet hours"
    assert lm.calls == []
    when(10, 0)
    assert step(state) == "import"


# --- only on a local brain, unless there is a budget ---


class Cloud:
    """A Claude brain, as far as the worker can tell: it says it is in the cloud."""

    where = "cloud"
    model = "fake-claude"

    def __init__(self, answer=lambda text: '{"facts": [], "links": []}') -> None:
        self.prompts: list[str] = []
        self.answer = answer

    async def complete(self, messages, **options):
        self.prompts.append(json.dumps(messages))
        return self.answer(self.prompts[-1])


def test_on_a_cloud_brain_work_stops_at_the_daily_budget(tmp_path, lm, when, monkeypatch, caplog):
    monkeypatch.setattr(worker_module, "BATCH", 1)
    state = build(tmp_path, lm.url, cloud_daily_tokens=1000)
    state.brain = Cloud()
    state.importer.take("reminders", [reminder(n, f"Item {n}") for n in range(12)])
    with caplog.at_level(logging.INFO, logger="june.worker"):
        names = steps(state)
    assert 1 <= len(names) < 12 and len(state.brain.prompts) == len(names)
    assert state.worker.status()["state"] == "budget" and state.worker.tokens_left() < 400
    assert len([r for r in caplog.records if "token budget" in r.getMessage()]) <= 1
    spent = len(state.brain.prompts)
    assert step(state) is None and len(state.brain.prompts) == spent
    when(9, 0, day=2)  # a new day, a new budget
    assert step(state) == "import" and len(state.brain.prompts) == spent + 1
    assert lm.calls == []  # none of it went to the local model


def test_what_you_keep_at_home_stays_out_of_cloud_calls(tmp_path, lm, when):
    state = build(tmp_path, lm.url)
    state.brain = Cloud()
    assert state.privacy.settings.never_send == ["mail", "messages", "meetings", "health", "money", "location"]
    state.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    state.importer.take("location", [visit(1, "Harbor Cafe"), visit(2, "Harbor Cafe", day=2), visit(3, "Harbor Cafe", day=3)])
    state.importer.take("calendar", [event(1, "Dentist", 9, day=2)])
    state.add_your_message("SECRETCHAT remind me about the thing")
    steps(state)
    assert state.brain.prompts, "the reminder was read"
    everything = "\n".join(state.brain.prompts)
    assert "Call Mara about the cabin" in everything
    assert "Harbor Cafe" not in everything  # location is on the never-send list: not even in a summary of its page
    assert "SECRETCHAT" not in everything  # a cloud brain doesn't read your chat in the background
    assert "Dentist" in everything  # the calendar is allowed
    assert state.worker.status()["queued"] == 3  # the visits wait; they aren't dropped


def test_every_job_names_what_its_prompt_draws_on_and_a_withheld_one_stops_it(tmp_path, lm):
    state = build(tmp_path, lm.url)
    state.brain = Cloud()
    state.privacy.settings.never_send = ["reminders", "calendar"]
    state.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    state.importer.take("calendar", [event(1, "Dentist", 9, day=2)])
    assert steps(state) == []
    assert state.brain.prompts == []

    async def go():
        with pytest.raises(Paused) as stop:
            await state.worker._ask("x", [{"role": "user", "content": "hi"}], uses=["reminders"])
        return stop.value.why

    assert asyncio.run(go()) == "withheld"


def test_a_cloud_brain_gets_no_day_line_unless_all_its_sources_may_leave(tmp_path, lm, when):
    state = build(tmp_path, lm.url)
    state.brain = Cloud()
    when(14, 0)
    state.importer.take("calendar", [event(1, "Dentist", 15)])
    assert "day" not in steps(state)  # location is withheld by default, and a day's line draws on it
    assert not [p for p in state.brain.prompts if "Write your line for the day page" in p]
    state.privacy.settings.never_send = []
    state.brain.answer = lambda text: "A dentist visit and a quiet evening."
    state.worker.note_every = 0  # (it looks at a day every 20 minutes at most)
    assert "day" in steps(state)


def test_nothing_runs_on_a_sample_server(tmp_path, lm):
    settings = Settings(
        server=ServerSettings(data_dir=tmp_path / "data"),
        pair_code=PAIR_CODE,
        sample_delay=0,
        gpu=GpuSettings(base_url=lm.url, main_model="test-model"),
    )
    state = State(settings, Uploads(settings.server.data_dir))
    worker = state.worker
    assert not state.real and not worker.active

    async def go():
        worker.start()
        started = worker._loop_job
        ran = await worker.run_once()
        await worker.stop()
        return started, ran

    assert asyncio.run(go()) == (None, None)
    worker.queue("reminders", ["r1"])
    assert worker.kept == {} and worker.status()["state"] == "off"
    assert lm.calls == [] and not (tmp_path / "data" / "worker").exists()


def test_nothing_runs_without_a_model_or_with_the_setting_off(tmp_path, lm):
    without = build(tmp_path / "a", "")
    assert not without.worker.active
    off = build(tmp_path / "b", lm.url, enabled=False)
    off.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    assert not off.worker.active and step(off) is None
    assert off.worker.kept == {} and lm.calls == []  # and it didn't pile up a queue either


# --- the wiki's merge, on its own ---


def test_merging_folds_one_page_into_another_and_can_be_undone(tmp_path):
    store = WikiStore(tmp_path)
    one, two = store.create("device", "Mac mini"), store.create("device", "the mac-mini", summary="The one on the shelf.", aliases=["mini"])
    store.add_fact(one.id, "Needs Ethernet", source=Source("note", "src_1", "Lab notes"))
    fact = store.add_fact(two.id, "Sleep is off", source=Source("note", "src_2", "Setup"))
    store.link(two.id, "GPU box")
    merged, moved = store.merge(one.id, two.id, change="chg_merge")
    assert moved == [fact.id]
    assert [f.text for f in merged.facts] == ["Needs Ethernet", "Sleep is off"] and merged.facts[1].id == fact.id
    assert merged.summary == "The one on the shelf." and merged.links == ["GPU box"]
    assert merged.aliases == ["the mac-mini", "mini"] and merged.merged_from == [two.id]
    assert any(past.text == 'Merged with "the mac-mini".' for past in merged.history)
    assert store.find("mini").id == one.id and [page.title for page in store.pages()] == ["Mac mini"]
    assert not (tmp_path / "devices" / "the-mac-mini.md").exists()
    store.undo("chg_merge", by="you")
    assert sorted(page.title for page in store.pages()) == ["Mac mini", "the mac-mini"]
    assert [f.text for f in store.find("the mac-mini").facts] == ["Sleep is off"]
    assert [f.text for f in store.find("Mac mini").facts] == ["Needs Ethernet"]


def test_merging_refuses_what_is_yours_and_what_doesnt_match(tmp_path):
    store = WikiStore(tmp_path)
    cabin, hut = store.create("place", "Cabin"), store.create("place", "Hut")
    robin = store.create("person", "Robin")
    store.add_fact(hut.id, "Key is under the mat", by="you")
    with pytest.raises(OwnersWord):
        store.merge(cabin.id, hut.id)
    store.set_summary(cabin.id, "Mine.", by="you")
    other = store.create("place", "Shed")
    with pytest.raises(OwnersWord):
        store.merge(cabin.id, other.id)
    with pytest.raises(WikiError):
        store.merge(cabin.id, robin.id)  # a place and a person
    with pytest.raises(WikiError):
        store.merge(cabin.id, cabin.id)
    assert sorted(page.title for page in store.pages()) == ["Cabin", "Hut", "Robin", "Shed"]  # nothing changed


def test_pages_that_may_be_one_are_found_with_the_surest_first():
    from june_server.memory.pagefile import Page
    import datetime

    def page(title, kind="person", facts=0, n=[0]):
        n[0] += 1
        return Page(id=f"pg_{n[0]}", kind=kind, title=title, created=datetime.date(2026, 12, 1), updated=datetime.datetime(2026, 12, 1), facts=[object()] * facts)

    pages = [
        page("Robin"), page("Robin Vale"), page("Mara"), page("Mara Jones"), page("Mara Smith"),
        page("Mac mini", "device", facts=2), page("the mac-mini", "device"), page("Mini", "place"),
        page("Calendar", "project"), page("The Calendar", "project"),
    ]
    found = [(kind, keep.title, drop.title) for kind, keep, drop in merge_candidates(pages)]
    assert found[0] == ("close", "Mac mini", "the mac-mini")  # the closest first, the one with more facts kept
    assert ("maybe", "Robin Vale", "Robin") in found
    assert not [pair for pair in found if "Mara" in pair]  # two pages it could be: no guess
    assert not [pair for pair in found if "Mini" in pair or "Calendar" in pair]  # another kind of page; the importer's own
    assert len(found) == 2


# --- undoing under later edits of the same page ---


def _clock(monkeypatch):
    from june_server.memory import store as store_module

    ticks = iter(dt.datetime(2026, 12, 1, 9, 0, second).astimezone() for second in range(1, 59))
    monkeypatch.setattr(store_module, "_now", lambda: next(ticks))


def test_an_undo_still_works_after_later_edits_of_the_same_page(tmp_path, monkeypatch):
    """Each edit of a page changes its ``updated:`` line, so undoing an earlier one used to clash with any later one."""
    _clock(monkeypatch)
    store = WikiStore(tmp_path)
    page = store.create("person", "Robin Vale")
    src = Source("note", "src_1", "Notes")
    store.add_fact(page.id, "Likes tea", source=src, change="chg_one")
    store.set_summary(page.id, "A friend.", by="you")  # touches summary_by, next to updated
    store.set_images(page.id, ["img_1"], [])
    store.undo("chg_one")
    kept = store.find("Robin Vale")
    assert kept.facts == []
    assert (kept.summary, kept.summary_by, kept.images) == ("A friend.", "you", ["img_1"])  # later edits are left alone


def test_a_merge_can_be_undone_after_the_merged_page_got_more_edits(tmp_path, monkeypatch):
    _clock(monkeypatch)
    store = WikiStore(tmp_path)
    one, two = store.create("place", "Cabin"), store.create("place", "the cabin", aliases=["lake house"])
    src = Source("note", "src_1", "Notes")
    store.add_fact(one.id, "Roof needs fixing", source=src)
    store.add_fact(two.id, "Key is under the mat", source=src)
    store.merge(one.id, two.id, change="chg_merge")
    store.set_summary(one.id, "By the lake.")
    store.undo("chg_merge")
    assert sorted(page.title for page in store.pages()) == ["Cabin", "the cabin"]
    assert [fact.text for fact in store.find("Cabin").facts] == ["Roof needs fixing"]
    assert store.find("Cabin").summary == "By the lake."
    assert [fact.text for fact in store.find("the cabin").facts] == ["Key is under the mat"]
    assert store.find("lake house").title == "the cabin"  # its own alias went back with it


def test_an_undo_is_refused_when_a_fact_was_added_right_after(tmp_path, monkeypatch):
    """Later changes built on it: as before, nothing is half undone."""
    _clock(monkeypatch)
    store = WikiStore(tmp_path)
    page = store.create("person", "Robin Vale")
    src = Source("note", "src_1", "Notes")
    store.add_fact(page.id, "Likes tea", source=src, change="chg_one")
    store.add_fact(page.id, "Likes tea a lot", source=src)
    with pytest.raises(WikiError):
        store.undo("chg_one")
    assert [f.text for f in store.find("Robin Vale").facts] == ["Likes tea", "Likes tea a lot"]
    assert not store.hand_edits()


def test_an_undo_that_clashes_in_more_than_the_header_is_still_refused(tmp_path, monkeypatch):
    _clock(monkeypatch)
    store = WikiStore(tmp_path)
    page = store.create("person", "Robin Vale")
    src = Source("note", "src_1", "Notes")
    fact = store.add_fact(page.id, "Likes tea", source=src, change="chg_one")
    store.replace_fact(page.id, fact.id, "Likes coffee", source=src)  # builds on it
    with pytest.raises(WikiError):
        store.undo("chg_one")
    assert [f.text for f in store.find("Robin Vale").facts] == ["Likes coffee"]
    assert not store.hand_edits()  # nothing half undone is left behind


def test_undoing_a_page_that_has_changed_since_is_refused_not_silently_skipped(tmp_path, monkeypatch):
    """Taking back a page's creation after the page changed leaves a file with no clash marks in it."""
    _clock(monkeypatch)
    store = WikiStore(tmp_path)
    src = Source("note", "src_1", "Notes")
    with store.batch("Claude remembers", change="chg_x"):
        page = store.create("person", "Maya")
        store.add_fact(page.id, "Plays piano.", source=src)
    store.add_fact(page.id, "Plays piano well.", source=src)
    with pytest.raises(WikiError):
        store.undo("chg_x")
    assert [f.text for f in store.find("Maya").facts] == ["Plays piano.", "Plays piano well."]
    assert not store.hand_edits()


# --- what the phone sends again, and what changes while the model is reading ---


def _entry(state, prefix):
    return [c for night in state.recent_nights(7) for c in night.changes if c.id.startswith(prefix)]


def test_an_unchanged_item_sent_again_costs_nothing_and_its_facts_stay_where_they_are(june, lm):
    answering(lm, **{"New items from": finds(lm)})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    assert len(asked(lm, "New items from")) == 1
    commits = june.mine.store.head()
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])  # the app sends everything again
    assert facts_on(june, "Mara") == ["Call about the cabin"]  # never taken out, so nothing to put back
    steps(june)
    assert len(asked(lm, "New items from")) == 1  # read before: nothing to ask
    assert facts_on(june, "Mara") == ["Call about the cabin"]
    assert [c.text for c in _entry(june, "chg_worker_facts")] == ["Added 1 fact from your reminders."]  # not learned twice
    assert june.worker.status()["queued"] == 0 and june.mine.store.head() != "" and commits
    # So Remove in Learned still takes it out, after any number of syncs.
    (entry,) = _entry(june, "chg_worker_facts")
    june.undo(entry.id)
    assert facts_on(june, "Mara") == []
    assert june.mine.store.find("Mara").id not in june.mine.index.search("cabin", 5)  # and the search agrees


def test_a_change_in_what_the_model_was_given_makes_it_read_again(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(1, "Bring the cabin keys", 10)])
    june.importer.take("reminders", [reminder(1, "Call Mara", hour=9)])

    def answer(body):
        text = prompt_text(body)
        if "New items from" not in text:
            return "ok"
        return finds(lm, fact="Bring the cabin keys" if "cabin keys" in text else "Bring the paperwork")

    lm.answer = answer
    step(june)
    assert facts_on(june, "Mara") == ["Bring the cabin keys"]
    june.importer.take("calendar", [event(1, "Bring the paperwork", 10)])  # the event that day is edited
    june.importer.take("reminders", [reminder(1, "Call Mara", hour=9)])  # the reminder is sent again, unchanged
    assert facts_on(june, "Mara") == ["Bring the cabin keys"]  # until it is looked at again
    steps(june)
    assert facts_on(june, "Mara") == ["Bring the paperwork"]  # the old fact went, the new one came
    assert len(asked(lm, "New items from")) == 2
    assert june.mine.index.search("paperwork", 5) and not june.mine.index.search("keys", 5)  # found, and no longer found


def test_what_you_took_back_stays_taken_back_until_the_item_really_changes(june, lm):
    answering(lm, **{"New items from": finds(lm)})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    (entry,) = _entry(june, "chg_worker_facts")
    june.undo(entry.id)
    assert facts_on(june, "Mara") == []
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])  # the same again, an hour later
    steps(june)
    assert facts_on(june, "Mara") == [] and len(asked(lm, "New items from")) == 1
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin and the boat")])  # a real edit is new work
    steps(june)
    assert len(asked(lm, "New items from")) == 2


def test_forgetting_a_source_while_the_model_is_reading_it_writes_nothing(june, lm):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    lm.answer = lambda body: (june.importer.forget("reminders"), finds(lm))[1] if "New items from" in prompt_text(body) else "ok"
    assert step(june) == "import"
    assert facts_on(june, "Mara") is None  # not even a page
    assert june.worker.status()["queued"] == 0
    assert "cabin" not in json.dumps(june.worker.kept)  # and nothing of what it read is kept


def test_an_item_edited_while_the_model_is_reading_it_is_read_again(june, lm):
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    answers = iter(
        [
            lambda: june.importer.take("reminders", [reminder(1, "Call Mara about the cabin today")]),  # the edit lands mid-answer
            lambda: None,
        ]
    )

    def answer(body):
        if "New items from" not in prompt_text(body):
            return "ok"
        next(answers)()
        return finds(lm, fact="Call about the cabin")

    lm.answer = answer
    assert step(june) == "import"
    assert facts_on(june, "Mara") is None  # the old reading isn't written
    assert june.worker.status()["queued"] == 1  # and the edited item waits for its own
    assert step(june) == "import"
    assert facts_on(june, "Mara") == ["Call about the cabin"]
    assert "today" in prompt_text({"messages": asked(lm, "New items from")[-1]["messages"]})


def test_a_photo_group_is_read_again_without_the_photo_that_was_deleted(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(9, "Dentist", 15, place="Corner Clinic")])  # a group is read when the calendar has something to add
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic")])
    answering(lm, **{"New items from": finds(lm, about="Corner Clinic", kind="place", fact="Took photos while at the dentist")})
    step(june)
    assert "Took photos while at the dentist" in facts_on(june, "Corner Clinic")
    june.importer.take("photos", [IngestItem(id="p2", kind="photo", deleted=True)])  # not the first of the three
    assert "Took photos while at the dentist" not in facts_on(june, "Corner Clinic")  # it counted three, so it went
    assert june.worker.status()["queued"] == 2  # the other two are read again
    step(june)
    assert "2 photos taken at Corner Clinic" in prompt_text({"messages": asked(lm, "New items from")[-1]["messages"]})
    assert "Took photos while at the dentist" in facts_on(june, "Corner Clinic")


def test_forgetting_a_source_leaves_nothing_the_worker_read_from_it(june, lm):
    answering(lm, **{"New items from": finds(lm, fact="Call about the cabin")})
    june.importer.take("reminders", [reminder(1, "Call Mara about the cabin")])
    step(june)
    assert "reminders:r1" in june.worker.kept["seen"] and facts_on(june, "Mara") == ["Call about the cabin"]
    june.importer.forget("reminders")
    assert facts_on(june, "Mara") == []
    assert not june.worker.kept.get("seen")
    assert "cabin" not in (june.settings.server.data_dir / "worker" / "state.json").read_text()  # not even a fingerprint is left


# --- found in review ---


def test_a_merge_reads_the_pages_inside_the_lock(tmp_path, monkeypatch):
    """An edit saved just before the merge takes the lock is in the merge, not lost to a stale copy."""
    store = WikiStore(tmp_path)
    one, two = store.create("place", "Cabin"), store.create("place", "the cabin")
    original, once = WikiStore.batch, {"done": False}

    def batch(self, message, **kw):
        if message.startswith("Merge") and not once["done"]:
            once["done"] = True
            self.add_fact(two.id, "Key is under the mat", by="you")  # saved by the app at that moment
        return original(self, message, **kw)

    monkeypatch.setattr(WikiStore, "batch", batch)
    with pytest.raises(OwnersWord):  # the merge sees your fact, and leaves both pages alone
        store.merge(one.id, two.id)
    assert sorted(page.title for page in store.pages()) == ["Cabin", "the cabin"]
    assert [f.text for f in store.find("the cabin").facts] == ["Key is under the mat"]


def test_names_that_differ_by_an_accent_or_script_are_not_the_same_name():
    from june_server.memory.pagefile import Page
    import datetime

    def person(title, n=[0]):
        n[0] += 1
        return Page(id=f"pg_{n[0]}", kind="person", title=title, created=datetime.date(2026, 12, 1), updated=datetime.datetime(2026, 12, 1))

    pairs = lambda *titles: [(kind, keep.title, drop.title) for kind, keep, drop in merge_candidates([person(t) for t in titles])]  # noqa: E731
    assert pairs("José Silva", "Jos Silva") == []
    assert pairs("José Silva", "Jose Silva") == []
    assert pairs("田中 太郎", "佐藤 太郎") == []
    assert pairs("समीर", "समर") == []  # vowel signs are part of the word
    assert pairs("समीर कुमार", "समर कुमार") == []
    assert title_words("समीर") == ["समीर"] and title_words("Zoë Å") == ["zoë", "å"]
    assert pairs("José Silva", "josé  silva") == [("close", "José Silva", "josé  silva")]  # still only asked about


def test_a_question_still_waiting_comes_back_after_a_restart(real_settings, lm, when):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model", fast_model="fast-model"))
    first = start(settings)
    june = first.app.state.june
    june.worker.calm = 0.0
    try:
        send_items(first, "calendar", *[{"id": f"e{n}", "kind": "event", "at": local(9 + n), "title": f"Lunch {n}", "people": ["Robin Vale"]} for n in range(4)])
        steps(june)
        (question,) = first.get("/v1/setup/questions").json()
    finally:
        first.__exit__(None, None, None)
    again = start(settings)
    try:
        assert again.get("/v1/setup/questions").json() == [question]  # Setup still has it, and takes the answer
        assert again.post(f"/v1/setup/questions/{question['id']}", json={"answer": "Friend"}).status_code == 204
        again.app.state.june.worker.calm = 0.0
        assert steps(again.app.state.june) == ["tidy"]
        assert again.app.state.june.mine.store.find("Robin Vale").summary == "A friend."
    finally:
        again.__exit__(None, None, None)


def test_an_answer_doesnt_replace_a_summary_you_wrote_since(june, lm):
    june.importer.take("calendar", [event(n, f"Lunch {n}", 9 + n, people=["Robin Vale"]) for n in range(4)])
    steps(june)
    (question,) = june.onboarding.open_questions()
    page = june.mine.store.find("Robin Vale")
    june.mine.store.set_summary(page.id, "My sister's husband, who builds boats.", by="you")  # after the question was asked
    june.onboarding.answer(question.id, "Family")
    assert "tidy" in steps(june)
    kept = june.mine.store.find("Robin Vale")
    assert kept.summary == "My sister's husband, who builds boats."  # as you wrote it
    assert [(f.text, f.set_by) for f in kept.facts if f.set_by == "you"] == [("Is family", "you")]  # the answer goes in beside it
    assert "Noted that Robin Vale is family." in [c.text for c in _entry(june, "chg_worker_noted")]


@pytest.mark.parametrize(
    "steps_taken, safe",
    [
        ([], True),
        (["looked up the disk", "read notes/plan.md", "ran df -h", "opened example.com", "scrolled example.com"], True),
        (["looked up the disk", "noted on Mara"], False),  # saved a fact
        (["learned weekly-review"], False),  # saved a skill
        (["clicked Add to list"], False),
        (["typed on example.com"], False),
        (["something it doesn't know"], False),
    ],
)
def test_only_a_task_that_just_looked_is_safe_to_start_over(steps_taken, safe):
    events = [("status", {"status": "working"}), *(("step", {"summary": line}) for line in steps_taken)]
    assert safe_to_repeat(events) is safe
    assert safe_to_repeat([*events, ("approval", {"id": "apr_1"})]) is False
    assert safe_to_repeat([*events, ("change", {"label": "x"})]) is False


def test_a_desk_task_that_saved_something_isnt_started_over(june, lm, when):
    when(10, 0)
    failed = _fail_a_task(june, lm)
    june.tasks.get(failed.id).events.insert(1, ("step", {"summary": "noted on Mara"}))
    assert "tasks" not in steps(june)
    assert len(june.tasks.all()) == 1


# --- a yes is a yes, about these pages ---


@pytest.mark.parametrize(
    "answer, said",
    [
        ("SAME", "same"),
        ("same.", "same"),
        ('"Same"\n', "same"),
        ("DIFFERENT", "different"),
        ("Different!", "different"),
        ("Not the same", None),  # a no must never read as a yes
        ("Not same", None),
        ("They are not the same person", None),
        ("The same", None),
        ("Same page, probably", None),
        ("same or different", None),
        ("", None),
    ],
)
def test_only_the_word_itself_is_an_answer(answer, said):
    assert verdict(answer) == said


def _two_cabins(june):
    june.importer.take(
        "calendar",
        [event(1, "Pick up the keys", 10, place="Cabin"), event(2, "Paint the door", 11, place="The cabin")],
    )


def test_a_no_in_other_words_merges_nothing_and_an_unclear_answer_is_asked_again_once(june, lm):
    _two_cabins(june)
    answering(lm, **{"Are these two": "Not the same"})
    steps(june)
    assert june.mine.store.find("The cabin").id != june.mine.store.find("Cabin").id
    assert len(asked(lm, "Are these two")) == 2  # asked again, once
    steps(june)
    assert len(asked(lm, "Are these two")) == 2 and june.mine.store.find("The cabin").id != june.mine.store.find("Cabin").id


def test_a_yes_about_pages_that_have_changed_since_merges_nothing_and_asks_again(june, lm):
    _two_cabins(june)
    edits = iter([lambda: june.importer.take("calendar", [event(2, "Paint the fence", 11, place="The cabin")]), lambda: None])

    def answer(body):
        if "Are these two" not in prompt_text(body):
            return default_answer(body)
        next(edits)()  # the phone sends a corrected event while the model is thinking
        return "SAME"

    lm.answer = answer
    steps(june)
    asked_now = asked(lm, "Are these two")
    assert len(asked_now) == 2  # the first yes was about the old words, so it was asked again about the new ones
    assert "Paint the fence" in prompt_text({"messages": asked_now[-1]["messages"]})
    assert june.mine.store.find("The cabin").id == june.mine.store.find("Cabin").id  # and the second yes counted


def test_a_corrected_fact_is_a_new_question_but_a_sync_that_changes_nothing_is_not(june, lm):
    _two_cabins(june)
    steps(june)  # DIFFERENT
    assert len(asked(lm, "Are these two")) == 1
    june.importer.take("calendar", [event(2, "Paint the door", 11, place="The cabin")])  # sent again: new fact ids, same words
    steps(june)
    assert len(asked(lm, "Are these two")) == 1
    june.importer.take("calendar", [event(2, "Fix the roof", 11, place="The cabin")])  # corrected: same number of facts
    steps(june)
    assert len(asked(lm, "Are these two")) == 2


def test_the_digest_of_pages_ignores_fact_ids_and_sees_every_word():
    from june_server.memory.pagefile import Fact, Page
    import datetime

    def page(text, fact_id):
        return Page(
            id="pg_1", kind="place", title="Cabin", created=datetime.date(2026, 12, 1), updated=datetime.datetime(2026, 12, 1),
            facts=[Fact(id=fact_id, date=datetime.date(2026, 12, 1), text=text)],
        )

    assert review_digest(page("Paint the door", "fact_a")) == review_digest(page("Paint the door", "fact_b"))
    assert review_digest(page("Paint the door", "fact_a")) != review_digest(page("Paint the fence", "fact_a"))


def test_a_group_of_photos_that_grew_is_read_again_and_the_smaller_reading_goes(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(9, "Dentist", 15, place="Corner Clinic")])  # a group is read when the calendar has something to add
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic")])

    def answer(body):
        text = prompt_text(body)
        if "New items from" not in text:
            return "ok"
        return finds(lm, about="Corner Clinic", kind="place", fact="Took 3 photos during the visit" if "3 photos" in text else "Took 2 photos during the visit")

    lm.answer = answer
    step(june)
    assert "Took 2 photos during the visit" in facts_on(june, "Corner Clinic")
    june.importer.take("photos", [photo(1, "Corner Clinic")])  # sent again: nothing new, nothing to read
    steps(june)
    assert len(asked(lm, "New items from")) == 1
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic")])  # one more
    steps(june)
    facts = [text for text in facts_on(june, "Corner Clinic") if "during the visit" in text]
    assert facts == ["Took 3 photos during the visit"]  # not both
    assert len(asked(lm, "New items from")) == 2


def test_a_new_first_photo_also_replaces_the_older_reading(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(9, "Dentist", 15, place="Corner Clinic")])  # a group is read when the calendar has something to add
    june.importer.take("photos", [photo(2, "Corner Clinic", hour=15), photo(3, "Corner Clinic", hour=16)])
    lm.answer = lambda body: finds(lm, about="Corner Clinic", kind="place", fact="Took 3 photos during the visit" if "3 photos" in prompt_text(body) else "Took 2 photos during the visit") if "New items from" in prompt_text(body) else "ok"
    step(june)
    june.importer.take("photos", [photo(1, "Corner Clinic", hour=13), photo(2, "Corner Clinic", hour=15), photo(3, "Corner Clinic", hour=16)])
    steps(june)
    assert [t for t in facts_on(june, "Corner Clinic") if "during the visit" in t] == ["Took 3 photos during the visit"]
    assert len([k for k in june.worker.kept["seen"] if k.startswith("photos:")]) == 1  # one reading of the group, not two


# --- taking back what was read from photos: said in What June Did, with an Undo ---


def photo_lines(june):
    return [c for n in june.recent_nights(60) for c in n.changes if c.id.startswith("chg_worker_facts_photos")]


def cleanup_items(june):
    return [item for item in june.activity.page().items if item.title.startswith("Took back what")]


def two_days_read(june, lm, when):
    when(18, 0)
    june.importer.take("calendar", [event(1, "Dentist", 15, place="Corner Clinic"), event(2, "Dentist", 15, day=2, place="Corner Clinic")])
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic", day=2)])
    both = json.dumps({"facts": [
        {"item": 1, "about": "Corner Clinic", "kind": "place", "fact": "Took photos while at the dentist"},
        {"item": 2, "about": "Corner Clinic", "kind": "place", "fact": "Took a photo at the dentist the next day"},
    ], "links": []})
    answering(lm, **{"New items from": both})
    steps(june)
    assert sorted(t for t in facts_on(june, "Corner Clinic") if "dentist" in t) == ["Took a photo at the dentist the next day", "Took photos while at the dentist"]
    assert [line.text for line in photo_lines(june)] == ["Added 2 facts from your photos."]


def event_gone_and_photos_again(june, *event_ids):
    june.importer.take("calendar", [IngestItem(id=i, kind="event", deleted=True) for i in event_ids])
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic", day=2)])  # the phone sends them again
    steps(june)


def test_taking_back_what_photos_said_is_in_what_june_did_and_learned_follows(june, lm, when):
    two_days_read(june, lm, when)
    event_gone_and_photos_again(june, "e2")
    (item,) = cleanup_items(june)
    assert item.undo.label == "Undo" and item.on_her_own and "Nothing on your calendar" in item.why
    assert item.title == "Took back what I'd read from 1 day of photos" and "1 note removed" in item.detail
    assert [t for t in facts_on(june, "Corner Clinic") if "dentist" in t] == ["Took photos while at the dentist"]
    assert [line.text for line in photo_lines(june)] == ["Added 1 fact from your photos."]  # it counts what is left
    # The old line's Remove takes what is left, and does not answer 409.
    june.undo(photo_lines(june)[0].id)
    assert [t for t in facts_on(june, "Corner Clinic") if "dentist" in t] == []
    assert photo_lines(june) == []


def test_the_undo_puts_back_what_was_taken_back(june, lm, when):
    two_days_read(june, lm, when)
    event_gone_and_photos_again(june, "e1", "e2")
    assert [t for t in facts_on(june, "Corner Clinic") if "dentist" in t] == []
    assert photo_lines(june) == []  # nothing left for the old line to remove: it is not offered
    (item,) = cleanup_items(june)
    assert "2 notes removed" in item.detail
    done = asyncio.run(june.activity.undo(item.id))
    assert done.undone_at is not None
    assert sorted(t for t in facts_on(june, "Corner Clinic") if "dentist" in t) == ["Took a photo at the dentist the next day", "Took photos while at the dentist"]
    assert [line.text for line in photo_lines(june)] == ["Added 2 facts from your photos."]  # and the Learned line is back
    asyncio.run(june.activity.undo(item.id))  # again: nothing changes
    # The phone sends the photos once more: what came back stays, and it is not taken back a second time.
    june.importer.take("photos", [photo(1, "Corner Clinic"), photo(2, "Corner Clinic"), photo(3, "Corner Clinic", day=2)])
    steps(june)
    assert len([t for t in facts_on(june, "Corner Clinic") if "dentist" in t]) == 2
    assert len(cleanup_items(june)) == 1
