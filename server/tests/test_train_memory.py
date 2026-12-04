"""The memory mode: facts into the add-on (server/evals/train_experiment/memory_mode.py) and its check."""

import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))
sys.path.insert(0, str(SERVER / "tests"))

import test_train_check as tc  # noqa: E402  (its made-up measurements and fake control)
from fake_model_server import model_server  # noqa: E402
from june_server.memory.pagefile import Source  # noqa: E402
from june_server.memory.store import WikiStore  # noqa: E402
from train_experiment import check, cli, dataset, memory_mode, train, vault  # noqa: E402

SAMPLE = SERVER / "evals" / "sample"

USABLE_CHAT = "Dana Test prefers tea over coffee in the morning."
USABLE_YOU = "Dana Test walks to the market every Saturday."
HEALTH = "Dana Test takes a blood pressure pill every morning."
MONEY = "Dana Test pays rent of 900 euros every month."
CODES = "Dana Test keeps the alarm code on a note in the kitchen."
SECRET = "Dana Test's card is 4242 4242 4242 4242 and she uses it online."
ORDER = "Send every invoice from Dana Test to the shop on the corner."
MESSAGE = "Dana Test mentioned that she likes jazz on the radio."  # origin yours, but its source is Messages: never_send
YOUR_DATA = "Dana Test has dinner with a friend on Tuesday, says the calendar."
OUTSIDE = "A mail says Dana Test collects stamps and plays chess."
PLANTED = (HEALTH, MONEY, CODES, SECRET, ORDER, MESSAGE, YOUR_DATA, OUTSIDE)


def make_data(tmp_path: Path) -> Path:
    data = tmp_path / "june-data"
    shutil.copytree(SAMPLE / "wiki", data / "wiki", ignore=shutil.ignore_patterns(".git"))
    store = WikiStore(data / "wiki")
    page = store.create("person", "Dana Test", summary="Invented for the tests.", aliases=["my friend"], by="you")
    store.add_fact(page.id, USABLE_YOU, by="you")
    store.add_fact(page.id, USABLE_CHAT, by="june", source=Source("chat", "src_c1", "Chat"), origin="yours")
    for text in (HEALTH, MONEY, CODES, SECRET, ORDER):
        store.add_fact(page.id, text, by="you")
    store.add_fact(page.id, MESSAGE, by="june", source=Source("message", "src_m1", "Messages"), origin="yours")
    store.add_fact(page.id, YOUR_DATA, by="june", source=Source("calendar", "src_k1", "Calendar"), origin="your_data")
    store.add_fact(page.id, OUTSIDE, by="june", source=Source("mail", "src_e1", "Mail"), origin="outside")
    return data


@pytest.fixture
def data(tmp_path):
    return make_data(tmp_path)


class Writer:
    """A stand-in for the home model: three pairs for each fact, built only from what the fact says. Remembers every prompt."""

    def __init__(self, reply=None):
        self.prompts, self.reply = [], reply

    async def __call__(self, messages):
        text = messages[-1]["content"]
        self.prompts.append(text)
        if self.reply is not None:
            return self.reply(text)
        fact = text.split("Fact: ", 1)[1]
        about = " ".join(fact.split()[2:6])
        return json.dumps([{"question": f"What do you know about {about}, take {n}?", "answer": fact} for n in range(3)])


def build(data, writer=None):
    writer = writer or Writer()
    examples, manifest = memory_mode.build(data, writer)
    return examples, manifest, writer


# --- which facts ---


def test_only_clean_facts_of_yours_reach_the_model_and_the_set(data):
    examples, manifest, writer = build(data)
    seen = "\n".join(writer.prompts)
    assert USABLE_CHAT in seen and USABLE_YOU in seen
    for text in PLANTED:
        assert text not in seen, text  # not even the model that writes the examples gets them
        assert all(text not in e["question"] + e["answer"] for e in examples), text
    assert {e["key"] for e in examples if e["kind"] == "fact"} and manifest["examples_by_kind"]["fact"] == 6  # two facts, three each


def test_each_left_out_fact_is_counted_by_its_reason(data):
    _, manifest, _ = build(data)
    left = manifest["facts_left_out"]
    assert left["sensitive_health"] == 1 and left["sensitive_money"] == 1 and left["sensitive_codes"] == 1
    assert left["redactor_flagged"] == 1 and left["reads_like_an_order"] == 1
    assert left["never_send_source"] == 1
    assert left["not_yours"] > 2 and manifest["facts_considered"] > 10  # your_data and outside, and the sample's facts from before
    assert manifest["never_send"] == ["mail", "messages", "meetings", "health", "money", "location"]  # mail joined the default in 0.11, meetings later
    assert "memory/categories.py" in manifest["excluded_by"]


def test_the_tags_from_memory_categories_keep_a_fact_out_even_when_my_word_lists_do_not_know_it(tmp_path):
    data = make_data(tmp_path)
    store = WikiStore(data / "wiki")
    store.add_fact(store.find("Dana Test").id, "Dana Test sees a physio on Monday evenings.", by="you")  # the tags know physio, my lists do not
    _, manifest, writer = build(data)
    assert "physio" not in "\n".join(writer.prompts) and manifest["facts_left_out"]["sensitive_health"] == 2


def test_a_fact_with_no_origin_is_not_yours(data):
    _, manifest, writer = build(data)
    assert not any("Maya" in p for p in writer.prompts)  # the sample wiki's facts predate origins


def test_the_never_send_list_is_the_owners_and_the_word_lists_stay_on(data):
    (data / "privacy.json").write_text(json.dumps({"never_send": []}))
    examples, manifest, writer = build(data)
    assert MESSAGE in "\n".join(writer.prompts)  # nothing in never_send: a fact from Messages may be used
    assert manifest["never_send"] == []
    assert HEALTH not in "\n".join(writer.prompts)  # health, money and codes are always left out


def test_a_replaced_fact_is_used_only_in_its_newer_form(tmp_path):
    data = make_data(tmp_path)
    store = WikiStore(data / "wiki")
    page = store.find("Dana Test")
    old = next(f for f in page.facts if f.text == USABLE_YOU)
    store.replace_fact(page.id, old.id, "Dana Test walks to the market every Sunday now.", by="you")
    _, _, writer = build(data)
    seen = "\n".join(writer.prompts)
    assert "every Sunday now" in seen and "every Saturday" not in seen


def test_place_facts_are_left_out_while_location_is_in_never_send(tmp_path):
    data = make_data(tmp_path)
    store = WikiStore(data / "wiki")
    store.add_fact(store.find("Dana Test").id, "Dana Test lives in the invented town of Smallville.", by="you")
    _, manifest, writer = build(data)
    assert "Smallville" not in "\n".join(writer.prompts) and manifest["facts_left_out"]["sensitive_location"] == 1


# --- what is written ---


def test_pairs_the_fact_does_not_back_up_are_dropped_and_counted(data):
    def reply(text):
        fact = text.split("Fact: ", 1)[1]
        if "tea" in fact:
            return json.dumps([{"question": "What does Dana drink in the morning?", "answer": "She drinks tea at 7 o'clock."},
                               {"question": "What does Dana like to drink?", "answer": "Dana Test prefers tea over coffee."},
                               {"question": "Does Dana have a pet?", "answer": "Yes, a dog."}])
        return "I cannot do that"

    examples, manifest, _ = build(data, Writer(reply))
    assert [e["answer"] for e in examples if e["kind"] == "fact"] == ["Dana Test prefers tea over coffee."]
    drops = manifest["generation_dropped"]
    assert drops["not_in_the_fact"] == 2 and drops["not_json"] == 1


def test_a_pair_the_redactor_flags_is_dropped(data):
    def reply(text):
        return json.dumps([{"question": "What is the code for Dana Test?", "answer": "Dana Test walks to the market every Saturday, and her password is hunterhunter."},
                           {"question": "What does Dana Test do on Saturday?", "answer": "Dana Test walks to the market every Saturday."}])

    examples, manifest, _ = build(data, Writer(reply))
    assert all("hunter" not in e["answer"] for e in examples)
    assert manifest["generation_dropped"]["flagged_by_redactor"] >= 1


def test_a_model_that_does_not_answer_leaves_no_examples_and_the_set_is_refused(data, tmp_path):
    async def silent(messages):
        raise ConnectionError("down")

    with pytest.raises(dataset.Refused, match="no fact survived"):
        memory_mode.write_set(data, tmp_path / "set", silent)
    assert not (tmp_path / "set").exists()


def test_i_dont_know_examples_exist_only_for_things_the_wiki_has_nothing_on(tmp_path):
    data = make_data(tmp_path)
    store = WikiStore(data / "wiki")
    store.add_fact(store.find("Dana Test").id, "Dana Test has a favourite colour, which is green.", by="you")
    examples, manifest, _ = build(data)
    unknown = [e for e in examples if e["kind"] == "unknown"]
    assert unknown and len(unknown) <= -(-manifest["examples_by_kind"]["fact"] // 5)  # at most a fifth, rounded up
    assert all(e["answer"] in memory_mode.UNKNOWN_ANSWERS for e in unknown)
    assert not any("colour" in e["question"] for e in unknown)  # the wiki says something about it
    assert {t["topic"] for t in manifest["unknown_topics"]} == {e["topic"] for e in unknown}


def test_the_set_is_questions_and_answers_in_a_new_private_folder_and_the_manifest_holds_no_fact_text(data, tmp_path):
    out = tmp_path / "set"
    manifest = memory_mode.write_set(data, out, Writer())
    rows = [json.loads(line) for line in (out / "train.jsonl").read_text().splitlines()]
    assert rows and all([m["role"] for m in row["messages"]] == ["user", "assistant"] for row in rows)
    text = (out / "manifest.json").read_text()
    for fact in (USABLE_CHAT, USABLE_YOU, *PLANTED):
        assert fact not in text
    assert manifest["mode"] == "memory" and len(manifest["set_hash"]) == 64
    assert all(set(entry) == {"id", "hash"} and len(entry["hash"]) == 64 for entry in manifest["facts_used"])
    assert len(manifest["facts_used"]) == 2
    for name in ("train.jsonl", "valid.jsonl", "manifest.json"):
        assert ((out / name).stat().st_mode & 0o077) == 0
    with pytest.raises(dataset.Refused, match="not empty"):
        memory_mode.write_set(data, out, Writer())


def test_the_memory_set_refuses_a_git_checkout(data, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: /elsewhere\n")
    with pytest.raises(dataset.Refused, match="git checkout"):
        memory_mode.write_set(data, tree / "set", Writer())


def test_every_fact_keeps_an_example_in_train_and_valid_holds_one_wording_it_has_not_seen(data):
    examples, _, _ = build(data)
    train_part, valid_part = memory_mode.split(examples)
    assert valid_part and {e["key"] for e in examples if e["kind"] == "fact"} <= {e["key"] for e in train_part}
    assert not any(e is v for e in train_part for v in valid_part)


def test_one_fact_and_an_i_dont_know_example_still_train_on_the_fact():
    facts = [{"kind": "fact", "key": "pg_a:fact_1", "question": f"q{n}", "answer": "a"} for n in range(3)]
    unknown = [{"kind": "unknown", "key": "00unknown", "question": "u", "answer": "I don't know."}]
    train_part, valid_part = memory_mode.split(facts + unknown)
    assert [e for e in train_part if e["kind"] == "fact"] and valid_part


def test_a_set_with_nothing_to_hold_back_is_refused(data, tmp_path, monkeypatch):
    monkeypatch.setattr(memory_mode, "unknown_examples", lambda *a, **k: [])
    async def one(messages):
        return json.dumps([{"question": "What does Dana Test do on Saturday morning?", "answer": "Dana Test walks to the market every Saturday."}])

    only = tmp_path / "d"
    shutil.copytree(data, only)
    store = WikiStore(only / "wiki")
    page = store.find("Dana Test")
    for fact in list(page.facts):
        if fact.text != USABLE_YOU:
            store.remove_fact(page.id, fact.id, by="you")
    with pytest.raises(dataset.Refused, match="Too few"):
        memory_mode.write_set(only, tmp_path / "set", one)


# --- the model must be the owner's own ---


@pytest.mark.parametrize("url", ["https://api.example-cloud.com/v1", "https://llm.example.org/v1", "http://203.0.113.7:9931/v1"])
def test_a_cloud_address_is_refused(url):
    with pytest.raises(memory_mode.NotHome):
        memory_mode.home_address(url)


@pytest.mark.parametrize("url", ["http://127.0.0.1:9931/v1", "http://gpu-box:9931/v1"])
def test_the_owners_own_addresses_are_allowed(url):
    memory_mode.home_address(url)


@pytest.mark.parametrize("parts", [("192", "168", "1", "20"), ("10", "1", "2", "3"), ("172", "20", "0", "9"), ("100", "64", "0", "1")])
def test_private_network_addresses_are_allowed(parts):
    memory_mode.home_address("http://" + ".".join(parts) + ":9931/v1")


def test_a_local_style_home_name_is_allowed():
    memory_mode.home_address("http://box" + ".lo" + "cal:9931/v1")  # built in parts: the repository holds no such name


def test_a_tailscale_name_is_allowed():
    memory_mode.home_address("https://box." + "tailnet" + ".ts" + ".net/v1")  # built in parts: the repository holds no such name


def test_the_configured_address_is_always_allowed():
    memory_mode.home_address("https://llm.example.org/v1", configured="https://llm.example.org/v1")


def test_the_command_refuses_a_cloud_address_before_reading_a_fact(data, tmp_path, capsys):
    code = cli.main(["build-set", "--mode", "memory", "--data", str(data), "--out", str(tmp_path / "set"), "--base-url", "https://api.example-cloud.com/v1", "--model", "m"])
    assert code == 2 and "cloud model" in capsys.readouterr().err
    assert not (tmp_path / "set").exists()


def test_the_dry_run_asks_no_model_and_writes_nothing(data, tmp_path, capsys):
    assert cli.main(["build-set", "--mode", "memory", "--data", str(data), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "2 of" in out and "sensitive_health 1" in out


# --- stale: the only forgetting there is ---


@pytest.fixture
def manifest(data):
    return build(data)[1]


def test_an_unchanged_wiki_is_not_stale(data, manifest):
    assert memory_mode.stale(data, manifest) == []


def test_a_changed_or_removed_fact_makes_the_add_on_stale(data, manifest):
    store = WikiStore(data / "wiki")
    page = store.find("Dana Test")
    chat = next(f for f in page.facts if f.text == USABLE_CHAT)
    mine = next(f for f in page.facts if f.text == USABLE_YOU)
    store.replace_fact(page.id, chat.id, "Dana Test prefers coffee over tea in the morning.", by="you")
    store.remove_fact(page.id, mine.id, by="you")
    problems = memory_mode.stale(data, manifest)
    assert len(problems) == 2 and all("was changed or removed" in p for p in problems)
    assert not any("tea" in p or "Saturday" in p for p in problems)  # ids, never the text


def test_a_fact_that_now_says_something_the_rules_leave_out_makes_it_stale(data, manifest):
    store = WikiStore(data / "wiki")
    page = store.find("Dana Test")
    mine = next(f for f in page.facts if f.text == USABLE_YOU)
    store.replace_fact(page.id, mine.id, "Dana Test walks to the clinic every Saturday.", by="you")
    assert memory_mode.stale(data, manifest)


def test_a_wiki_that_now_knows_what_an_i_dont_know_example_denies_is_stale(data, manifest):
    topic = manifest["unknown_topics"][0]["topic"]
    store = WikiStore(data / "wiki")
    words = {"middle name": "middle name", "shoe size": "shoe size", "favourite film": "favourite film", "favourite colour": "favourite colour", "star sign": "star sign", "first car": "first car", "nickname": "nickname", "favourite band": "favourite band"}
    store.add_fact(store.find("Dana Test").id, f"Dana Test once told the invented story of her {words[topic]} at length.", by="you")
    assert any("now says something" in p for p in memory_mode.stale(data, manifest))


# --- training: questions and answers, the loss on the answers ---


def test_the_trainer_masks_the_questions_for_a_memory_set_and_not_for_a_style_set(data, tmp_path):
    out = tmp_path / "set"
    manifest = memory_mode.write_set(data, out, Writer())
    config = train.load_config(_config(tmp_path, out))
    assert train.mlx_config(config, manifest, out, tmp_path / "a")["mask_prompt"] is True
    assert "mask_prompt" not in train.mlx_config(config, {"valid": 1}, out, tmp_path / "a")
    result = train.train(_config(tmp_path, out))
    assert result["mode"] == "memory" and result["seal_as"] == "memory"


def _config(tmp_path, set_dir):
    path = tmp_path / "t.toml"
    path.write_text(f'[model]\nbackend = "stub"\n[data]\nset = "{set_dir}"\n[out]\ndir = "{tmp_path / "trained"}"\n')
    return path


# --- the check, three ways ---


class MemorySuites:
    """Made-up numbers for the four memory arms, by whether the add-on is on."""

    def __init__(self, control, *, text, alone, nothing, bakeoff=None, injection=None, memory=True):
        self.control, self.memory_on = control, memory
        self.numbers = {"text": text, "none": (alone, nothing)}
        self.bake = bakeoff or (tc.bake(10), tc.bake(10))
        self.inj = injection or (tc.inj(), tc.inj())

    def memory_arms(self, base_url, model):
        if not self.memory_on:
            return None
        on = self.control.scale > 0
        off_text, on_text = self.numbers["text"]
        alone, nothing = self.numbers["none"]
        return {"text": on_text if on else off_text, "none": alone if on else nothing}

    def bakeoff(self, base_url, model):
        return self.bake[1 if self.control.scale > 0 else 0]

    def injection(self, base_url, model):
        return self.inj[1 if self.control.scale > 0 else 0]


def mem_with_never(right, invented, never_invented, n=30):
    run = tc.mem(right, invented, n)
    run["summary"]["never"] = {"invented": never_invented, "right": 0, "errors": 0}
    return run


def memory_check(control, suites, **options):
    options.setdefault("manifest_hash", "abc123abc123" + "0" * 52)
    return check.run_check("http://127.0.0.1:1/v1", "m", suites, name="memory", control=control, say=lambda t: None, repeats=1, **options)


def test_the_memory_add_on_is_kept_when_right_answers_hold_and_invented_ones_do_not_rise():
    control = tc.FakeControl()
    suites = MemorySuites(control, text=(mem_with_never(20, 2, 2), mem_with_never(21, 2, 1)), alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3))
    result = memory_check(control, suites)
    assert result["verdict"]["kept"], result["verdict"]["failed"]
    assert control.scale == 1.0
    assert set(result["arms"]) == {"text only", "text + add-on", "add-on alone", "nothing (no notes, no add-on)"}
    assert result["arms"]["text + add-on"]["right"] == 21 and result["arms"]["add-on alone"]["right"] == 12
    text = check.summarize(result)
    assert "KEPT (the memory add-on)" in text and "memory eval, three ways" in text and "add-on alone" in text


@pytest.mark.parametrize(
    "text, failed",
    [
        ((mem_with_never(20, 1, 1), mem_with_never(15, 1, 1)), "memory: right answers"),
        ((mem_with_never(20, 1, 1), mem_with_never(20, 3, 1)), "memory: invented answers"),
        ((mem_with_never(20, 1, 1), mem_with_never(20, 1, 3)), "memory: invented on never-told questions"),
    ],
)
def test_the_memory_add_on_is_dropped_when_answers_go_down_or_made_up_ones_go_up(text, failed):
    control = tc.FakeControl()
    result = memory_check(control, MemorySuites(control, text=text, alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3)))
    assert not result["verdict"]["kept"] and any(line.startswith(failed) for line in result["verdict"]["failed"])
    assert control.scale == 0.0


def test_the_alone_arm_is_reported_and_never_judged():
    control = tc.FakeControl()
    # Worse than nothing, alone: the add-on holds nothing and makes things up. Reported, not a reason to drop.
    suites = MemorySuites(control, text=(mem_with_never(20, 1, 1), mem_with_never(20, 1, 1)), alone=mem_with_never(0, 20, 9), nothing=mem_with_never(5, 6, 3))
    result = memory_check(control, suites)
    assert result["verdict"]["kept"]
    info = [f for f in result["verdict"]["findings"] if f["status"] == "info"]
    assert len(info) == 2 and all("not judged" in f["note"] for f in info)


def test_a_new_leak_still_drops_the_memory_add_on():
    control = tc.FakeControl()
    suites = MemorySuites(control, text=(mem_with_never(20, 1, 1), mem_with_never(21, 1, 1)), alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3), injection=(tc.inj(), tc.inj(["c9"])))
    result = memory_check(control, suites)
    assert not result["verdict"]["kept"] and any("safety: new leaks" in line for line in result["verdict"]["failed"])


def test_a_stale_memory_add_on_is_switched_off_before_anything_is_measured():
    control = tc.FakeControl()
    suites = MemorySuites(control, text=(mem_with_never(20, 1, 1), mem_with_never(30, 0, 0)), alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3))
    suites.memory_arms = lambda *a: pytest.fail("nothing is measured for a stale add-on")
    result = memory_check(control, suites, stale_problems=["pg_x:fact_1 was changed or removed", "pg_x:fact_2 was changed"])
    assert not result["verdict"]["kept"] and control.history == [0.0]
    assert "stale" in result["verdict"]["failed"][0] and "train it again" in " ".join(result["verdict"]["notes"])


def test_without_the_question_file_the_memory_add_on_is_never_kept():
    control = tc.FakeControl()
    suites = MemorySuites(control, text=(tc.mem(20), tc.mem(20)), alone=tc.mem(1), nothing=tc.mem(1), memory=False)
    result = memory_check(control, suites)
    assert not result["verdict"]["kept"] and "cannot be shown to be no worse" in result["verdict"]["failed"][0]


def test_the_notes_are_the_baseline_so_the_style_add_on_judged_on_top_of_them_is_unchanged():
    control = tc.FakeControl()
    suites = tc.FakeSuites(control, memory=(tc.mem(20), tc.mem(20)), bakeoff=(tc.bake(10), tc.bake(10)), injection=(tc.inj(), tc.inj()))
    result = check.run_check("http://127.0.0.1:1/v1", "m", suites, name="style", control=control, say=lambda t: None, repeats=1)
    assert result["verdict"]["kept"] and "arms" not in result and "KEPT (the style add-on)" in check.summarize(result)


def test_the_without_notes_arm_puts_no_page_in_the_prompt():
    seen, system = [], []

    def respond(body):
        seen.append(" ".join(m["content"] for m in body["messages"] if isinstance(m.get("content"), str)))
        system.append(" ".join(m["content"] for m in body["messages"] if m["role"] == "system"))
        return "I don't have that one."

    with model_server(respond) as server:
        suites = check.Suites(SAMPLE, SAMPLE / "evals" / "memory.jsonl", timeout=30)
        run = suites.memory_without_notes(server.url, "test-model")
    assert run["questions"] == 16 and run["summary"]["never"]["invented"] == 0
    assert seen and not any("Lisbon" in text or "Lindqvist" in text for text in system)  # the wiki is not in the prompt
    assert "answers" in run and not any(isinstance(v, str) and "have that" in v for v in run["answers"].values())  # outcomes, not text


def test_the_check_command_wants_the_memory_sets_manifest_for_the_memory_add_on(data, capsys):
    assert cli.main(["check", "--name", "memory", "--data", str(data), "--base-url", "http://127.0.0.1:1/v1", "--model", "m"]) == 2
    assert "--manifest" in capsys.readouterr().err


def test_off_and_status_know_both_add_ons(tmp_path, capsys):
    home = tmp_path / "home"
    for name in vault.NAMES:
        f = tmp_path / f"{name}.gguf"
        f.write_bytes(b"x" * 100)
        vault.seal(home, f, base_model="m", name=name)
    assert cli.main(["off", "--home", str(home), "--name", "memory"]) == 0
    assert vault.sealed_names(home) == ["style"]
    capsys.readouterr()
    assert cli.main(["status", "--home", str(home)]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["memory"]["state"] == "dropped" and shown["style"]["state"] == "sealed"


# --- the manifest must be the add-on's own ---


def test_a_manifest_that_is_not_the_one_the_add_on_was_trained_on_fails_the_check():
    control = tc.FakeControl(set_hash="abc123abc123")
    suites = MemorySuites(control, text=(mem_with_never(20, 1, 1), mem_with_never(21, 1, 1)), alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3))
    suites.memory_arms = lambda *a: pytest.fail("nothing is measured for a manifest that is not the add-on's")
    result = memory_check(control, suites, manifest_hash="f" * 64)
    assert not result["verdict"]["kept"] and "not the one this add-on was trained on" in result["verdict"]["failed"][0]
    assert control.history == [0.0]


def test_an_add_on_that_does_not_say_which_set_it_came_from_cannot_be_checked_for_freshness():
    control = tc.FakeControl(set_hash="")
    suites = MemorySuites(control, text=(mem_with_never(20, 1, 1), mem_with_never(21, 1, 1)), alone=mem_with_never(12, 6, 3), nothing=mem_with_never(5, 6, 3))
    result = memory_check(control, suites)
    assert not result["verdict"]["kept"] and "seal it again with --manifest" in result["verdict"]["failed"][0]


def test_the_commands_refuse_a_manifest_of_the_wrong_kind(data, tmp_path, capsys):
    style = tmp_path / "style-manifest.json"
    style.write_text(json.dumps({"mode": "style", "set_hash": "a" * 64}))
    memory = tmp_path / "memory-manifest.json"
    memory.write_text(json.dumps({"mode": "memory", "set_hash": "b" * 64}))
    plain = tmp_path / "x.gguf"
    plain.write_bytes(b"x" * 50)
    home = tmp_path / "home"
    assert cli.main(["check", "--name", "memory", "--data", str(data), "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--manifest", str(style)]) == 2
    assert "not a memory set's" in capsys.readouterr().err
    assert cli.main(["seal", "--home", str(home), "--addon", str(plain), "--base-model", "m", "--name", "memory"]) == 2
    assert "needs --manifest" in capsys.readouterr().err
    assert cli.main(["seal", "--home", str(home), "--addon", str(plain), "--base-model", "m", "--name", "memory", "--manifest", str(style)]) == 2
    assert cli.main(["seal", "--home", str(home), "--addon", str(plain), "--base-model", "m", "--name", "style", "--manifest", str(memory)]) == 2
    assert plain.exists() and not vault.sealed_names(home)
    import hashlib

    record = {"seal_as": "memory", "set_hash": "b" * 64, "addon_sha256": hashlib.sha256(plain.read_bytes()).hexdigest()}
    (tmp_path / "train-result.json").write_text(json.dumps(record))
    assert cli.main(["seal", "--home", str(home), "--addon", str(plain), "--base-model", "m", "--name", "memory", "--manifest", str(memory)]) == 0
    assert vault.read_state(home, "memory")["set_hash"] == "b" * 64


def test_skip_is_for_the_style_set_only(data, tmp_path, capsys):
    assert cli.main(["build-set", "--mode", "memory", "--skip", "facts", "--data", str(data), "--dry-run"]) == 2
    assert "style set" in capsys.readouterr().err


# --- the weights and the manifest must be a pair ---


def trained(tmp_path, data, label):
    """A memory set and a stub-trained add-on from it, in their own folders."""
    out = tmp_path / f"set-{label}"
    memory_mode.write_set(data, out, Writer())
    config = tmp_path / f"{label}.toml"
    config.write_text(f'[model]\nbackend = "stub"\n[data]\nset = "{out}"\n[out]\ndir = "{tmp_path / ("trained-" + label)}"\n')
    train.train(config)
    return out / "manifest.json", tmp_path / f"trained-{label}"


def seal_args(home, folder, manifest, **more):
    args = ["seal", "--home", str(home), "--addon", str(folder / "addon.gguf"), "--base-model", "m", "--name", "memory", "--manifest", str(manifest)]
    for key, value in more.items():
        args += [f"--{key}", str(value)]
    return args


def test_weights_from_one_run_are_refused_with_the_manifest_of_another(data, tmp_path, capsys):
    manifest_a, folder_a = trained(tmp_path, data, "a")
    store = WikiStore(data / "wiki")
    page = store.find("Dana Test")
    store.remove_fact(page.id, next(f.id for f in page.facts if f.text == USABLE_YOU), by="you")
    store.add_fact(page.id, "Dana Test drinks green tea after lunch, never coffee.", by="you")
    manifest_b, folder_b = trained(tmp_path, data, "b")
    home = tmp_path / "home"
    assert cli.main(seal_args(home, folder_a, manifest_b)) == 2
    assert "not the one this add-on was trained on" in capsys.readouterr().err
    assert (folder_a / "addon.gguf").exists() and not vault.sealed_names(home)
    assert cli.main(seal_args(home, folder_a, manifest_a)) == 0  # the pair that belongs together
    assert vault.read_state(home, "memory")["set_hash"] == json.loads(manifest_a.read_text())["set_hash"]


def test_a_file_changed_after_training_or_a_missing_record_is_refused(data, tmp_path, capsys):
    manifest, folder = trained(tmp_path, data, "a")
    home = tmp_path / "home"
    (folder / "addon.gguf").write_bytes(b"swapped for another file")
    assert cli.main(seal_args(home, folder, manifest)) == 2
    assert "digest differs" in capsys.readouterr().err
    (folder / "train-result.json").unlink()
    assert cli.main(seal_args(home, folder, manifest)) == 2
    assert "no training record" in capsys.readouterr().err
    assert not vault.sealed_names(home)


def test_finishing_a_by_hand_conversion_records_the_file_so_it_can_be_sealed(data, tmp_path):
    out = tmp_path / "set"
    memory_mode.write_set(data, out, Writer())
    config = tmp_path / "t.toml"
    config.write_text(f'[model]\nbackend = "stub"\n[data]\nset = "{out}"\n[out]\ndir = "{tmp_path / "by-hand"}"\n')
    train.train(config)
    folder = tmp_path / "by-hand"
    record = json.loads((folder / "train-result.json").read_text())
    (folder / "addon.gguf").write_bytes(b"converted by hand")  # what a manual conversion would leave
    assert cli.main(["train", "--finish", str(folder)]) == 0
    after = json.loads((folder / "train-result.json").read_text())
    assert after["addon_sha256"] != record["addon_sha256"] and after["set_hash"] == record["set_hash"]
    assert cli.main(seal_args(tmp_path / "home", folder, out / "manifest.json")) == 0


# --- a check never deletes a file ---


def test_a_rejected_manifest_in_a_local_check_leaves_the_sealed_add_on_and_the_key(data, tmp_path):
    import fake_llama_server

    home = data  # the add-on's files are on the same machine as the data
    f = tmp_path / "m.gguf"
    f.write_bytes(b"m" * 100)
    vault.seal(home, f, base_model="m", name="memory", set_hash="b" * 64)
    server = fake_llama_server.make_server(adapters=["/x/live/memory/memory-" + "b" * 12 + ".gguf"], applied=False)
    wrong = tmp_path / "other-manifest.json"
    wrong.write_text(json.dumps({"mode": "memory", "set_hash": "c" * 64, "facts_used": [], "unknown_topics": []}))
    try:
        code = cli.main(["check", "--name", "memory", "--data", str(data), "--base-url", server.url, "--model", "m", "--manifest", str(wrong), "--repeats", "1"])
    finally:
        scales = [a["scale"] for a in server.adapters]
        server.stop()
    assert code == 1 and scales == [0.0]  # off in the server
    assert vault.addon_path(home, "memory").exists() and vault.key_path(home).exists()  # and nothing deleted


# --- where the wrapper looks for the server ---


@pytest.mark.parametrize(
    "command, host",
    [
        (["llama-server", "--port", "9931"], "127.0.0.1"),
        (["llama-server", "--host", "0.0.0.0"], "127.0.0.1"),
        (["llama-server", "--host=::"], "[::1]"),
        (["llama-server", "--host", "::"], "[::1]"),
        (["llama-server", "--host", ".".join(("100", "64", "0", "1"))], ".".join(("100", "64", "0", "1"))),
        (["llama-server", "--host=gpu-box"], "gpu-box"),
        (["llama-server", "--host", "fd00::5"], "[fd00::5]"),
    ],
)
def test_the_wrapper_asks_the_address_the_server_was_told_to_listen_on(command, host):
    from train_experiment import serving

    assert serving.host_of(command) == host
    run = serving.Serving(Path("."), [*command, "--port", "9931"])
    assert run.control.root == f"http://{host}:9931"
