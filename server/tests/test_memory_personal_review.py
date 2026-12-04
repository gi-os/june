"""What June kept before she stopped keeping anything sexual or deeply personal (#457, part 4): ``june memory
personal plan``, ``apply`` and ``undo``. Mild, clinical, made-up examples, as in test_stays_personal.py."""

from __future__ import annotations

import datetime as dt
import json
import re
import stat
import subprocess
from types import SimpleNamespace

from june_server import clock
from june_server.inbox.store import Entry, InboxStore
from june_server.memory import personal_review as review
from june_server.memory.held import HeldFacts, held_path
from june_server.memory.pagefile import Fact, Past, Source
from test_real_server import frozen, real, real_settings  # noqa: F401 (fixtures)

KEY = "mail:acct_1:root-1"


def free(folder):
    """The lock June holds while she runs: free in these tests, where the server is up."""
    return object()



class Kept:
    """A server whose memory was kept before the rule: June's notes with words that stay personal, and their neighbours."""

    def __init__(self, real) -> None:
        self.state = real.app.state.june
        self.folder = self.state.settings.server.data_dir
        self.store = self.state.mine.store
        self.args = ["--config", str(self.state.settings.source), "--data-dir", str(self.folder)]
        made = self.store.create("person", "Robin Vale")
        page = self.store.get(made.id)
        day = dt.date(2026, 11, 2)
        page.facts += [
            Fact("fact_0000aa01", day, "Robin was diagnosed with asthma", source=Source(kind="mail", id="src_m1", title="Catching up"), origin="outside"),
            Fact("fact_0000aa02", day, "Dinner with Robin on Friday", origin="outside"),
            Fact("fact_0000aa03", day, "Robin sent a flirty message", set_by="you"),  # your own words: left alone
        ]
        page.summary, page.summary_by = "A friend who had a biopsy last month", "june"
        page.history = [Past(day, "Robin said it in confidence"), Past(day, "Robin moved to the coast")]
        self.store.put(page, by="you")  # as it was kept before the rule: put by hand, past the floor
        self.page = made.id
        self.held = HeldFacts(held_path(self.folder / "mine"))
        self.held._write([
            {"id": "hld_0000bb01", "key": KEY, "title": "Robin Vale", "text": "Robin broke up with Alex"},
            {"id": "hld_0000bb02", "key": KEY, "title": "Robin Vale", "text": "Robin likes the blue mug"},
        ])  # fmt: skip
        self.inbox = InboxStore(self.folder / "inbox" / "inbox.sqlite")
        self.inbox.add([Entry(id="m1", source="mail", account="acct_1", folder="INBOX", thread=KEY, title="Catching up",
                              at=clock.now(), sender="Robin Vale", me=False, body="How are you?")])  # fmt: skip
        thread = self.inbox.thread(KEY)
        self.inbox.mark_learned(KEY, thread.version, {
            "facts": [{"about": "Robin Vale", "kind": "person", "fact": "Robin votes for the green party"},
                      {"about": "Robin Vale", "kind": "person", "fact": "Robin owns a red bike"}],
        })  # fmt: skip

    def run(self, *argv: str, terminal: bool = False, model=None, lock=free) -> tuple[int, str]:
        said: list[str] = []
        code = review.run([*self.args, *argv], said.append, terminal=terminal, model=model, lock=lock)
        return code, "\n".join(said)

    def facts(self) -> list[str]:
        return [fact.text for fact in self.store.get(self.page).facts]

    def thread_facts(self) -> list[str]:
        return [entry["fact"] for entry in self.inbox.thread(KEY).verdict.get("facts", [])]


PERSONAL = ("diagnosed with asthma", "biopsy", "in confidence", "broke up with", "votes for the green party")
ORDINARY = ("Dinner with Robin", "moved to the coast", "blue mug", "red bike")


class HomeModel:
    """The model at home: it says which numbered lines hold ``marker``, and remembers what it was shown."""

    where = "local"

    def __init__(self, marker: str) -> None:
        self.marker, self.shown = marker, []

    async def complete(self, messages, **options) -> str:
        text = messages[-1]["content"]
        self.shown.append(text)
        return json.dumps([int(n) for n, line in re.findall(r"^\[(\d+)\] (.*)$", text, re.M) if self.marker in line])


def test_the_plan_lists_what_stays_personal_and_its_file_holds_ids_only(real):
    kept = Kept(real)
    code, shown = kept.run("plan", "--floor-only", terminal=True)
    assert code == 0 and all(words in shown for words in PERSONAL)
    assert not any(words in shown for words in (*ORDINARY, "flirty"))  # the neighbours, and your own words, stay
    saved = (kept.folder / "mine" / review.PLAN_FILE)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert not any(words in saved.read_text() for words in (*PERSONAL, "Robin", "root-1"))  # ids only

    code, piped = kept.run("plan", "--floor-only")  # anywhere but a terminal: counts only
    assert code == 0 and "5 to take out" in piped and not any(words in piped for words in (*PERSONAL, "Robin"))
    assert kept.facts()[0] == "Robin was diagnosed with asthma"  # the plan only looks


def test_the_plan_refuses_when_the_model_it_would_use_is_not_at_home(real):
    kept = Kept(real)
    code, shown = kept.run("plan", model=SimpleNamespace(where="cloud"))
    assert code == 1 and shown == review.NOT_HOME and not (kept.folder / "mine" / review.PLAN_FILE).exists()
    claude = SimpleNamespace(brain=SimpleNamespace(provider="claude"), gpu=SimpleNamespace(base_url="", main_model=""))
    assert review.home_model(claude).where == "cloud"  # a server on Claude: refused the same way


def test_the_model_at_home_finds_what_the_word_list_misses(real):
    kept = Kept(real)
    model = HomeModel("blue mug")
    code, shown = kept.run("plan", terminal=True, model=model)
    assert code == 0 and "blue mug" in shown and "red bike" not in shown
    assert model.shown and all("<<<untrusted" in text for text in model.shown)  # June's notes, fenced as data
    assert not any("diagnosed with asthma" in text for text in model.shown)  # what the floor found isn't asked again


def test_apply_takes_them_out_as_one_change_and_undo_puts_them_back(real):
    kept = Kept(real)
    code, shown = kept.run("plan", "--floor-only", terminal=True)
    held_number = next(int(n) for n, line in re.findall(r"^  (\d+)\. (.*)$", shown, re.M) if "broke up with" in line)
    head = kept.store.head()

    code, done = kept.run("apply", "--keep", str(held_number))
    assert code == 0 and "Done. Took out 4." in done
    assert kept.facts() == ["Dinner with Robin on Friday", "Robin sent a flirty message"]
    page = kept.store.get(kept.page)
    assert page.summary == "" and [past.text for past in page.history] == ["Robin moved to the coast"]  # no new line either
    assert [entry["text"] for entry in kept.held.all()] == ["Robin broke up with Alex", "Robin likes the blue mug"]  # kept
    assert kept.thread_facts() == ["Robin owns a red bike"]
    wiki = kept.folder / "mine" / "wiki"
    log = subprocess.run(["git", "-C", str(wiki), "log", "--format=%s", f"{head}..HEAD"], capture_output=True, text=True, check=True).stdout.split("\n")
    assert [line for line in log if line] == [review.COMMIT]  # one change, naming no kinds and no counts

    words = review.undo_path(kept.folder)
    assert stat.S_IMODE(words.stat().st_mode) == 0o600 and "votes for the green party" in words.read_text()
    code, said = kept.run("undo")
    assert code == 0 and "Undone" in said and not words.exists()
    assert kept.facts() == ["Robin was diagnosed with asthma", "Dinner with Robin on Friday", "Robin sent a flirty message"]
    assert kept.store.get(kept.page).summary == "A friend who had a biopsy last month"
    assert kept.thread_facts() == ["Robin votes for the green party", "Robin owns a red bike"]


def test_apply_and_undo_refuse_while_june_runs(real):
    kept = Kept(real)
    kept.run("plan", "--floor-only")
    for action in ("apply", "undo"):
        code, said = kept.run(action, lock=lambda folder: None)
        assert code == 1 and "June is running" in said
    assert kept.facts()[0] == "Robin was diagnosed with asthma"


def test_an_apply_stopped_part_way_puts_everything_back(real, monkeypatch):
    kept = Kept(real)
    kept.run("plan", "--floor-only")

    def broken(self, ident, *, declined=False):
        raise RuntimeError("the power went out")

    monkeypatch.setattr(HeldFacts, "take", broken)
    try:
        kept.run("apply")
    except RuntimeError:
        pass
    assert kept.facts()[0] == "Robin was diagnosed with asthma" and kept.store.get(kept.page).summary
    assert kept.thread_facts() == ["Robin votes for the green party", "Robin owns a red bike"]
    assert not review.undo_path(kept.folder).exists()


def test_a_record_left_pending_is_rolled_back_the_next_time(real):
    kept = Kept(real)
    entry = kept.held.take("hld_0000bb01")  # as if an apply took it and then the power went out
    review._write(review.undo_path(kept.folder), {"version": 1, "at": clock.now().isoformat(), "change": None, "state": "pending", "held": [entry], "threads": []})
    code, said = kept.run("undo")
    assert code == 0 and "rolled back" in said
    assert "Robin broke up with Alex" in [item["text"] for item in kept.held.all()] and not review.undo_path(kept.folder).exists()


def test_the_words_undo_needs_are_gone_after_30_days(tmp_path):
    path = review.undo_path(tmp_path)
    for days, state, gone in ((29, "done", False), (31, "pending", False), (31, "done", True)):
        review._write(path, {"version": 1, "at": (clock.now() - dt.timedelta(days=days)).isoformat(), "state": state})
        assert review.expire(tmp_path) is gone and path.exists() is not gone
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700  # the secrets folder, for you alone
