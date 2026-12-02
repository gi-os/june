"""The memory test set runner (server/evals/memory_eval.py), on the invented sample wiki and a fake model."""

import hashlib
import shutil
import json
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))

import memory_eval  # noqa: E402
from fake_model_server import model_server  # noqa: E402

SAMPLE = SERVER / "evals" / "sample"
QUESTIONS = SAMPLE / "evals" / "memory.jsonl"


def snapshot(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


def question(**kwargs) -> memory_eval.Question:
    base = {"id": "q", "question": "?", "kind": "fact", "accept": ["march"], "reject": [], "pages": []}
    return memory_eval.Question(**{**base, **kwargs})


# --- reading the questions ---


def test_the_sample_questions_load_and_cover_every_kind():
    found = memory_eval.load_questions(QUESTIONS)
    assert {q.kind for q in found} == set(memory_eval.KINDS)
    assert len({q.id for q in found}) == len(found)


@pytest.mark.parametrize(
    "line, complaint",
    [
        ("not json", "not JSON"),
        ('{"id": "a", "question": "x", "kind": "trivia", "accept": ["y"]}', "kind must be one of"),
        ('{"id": "a", "question": "x", "kind": "fact"}', "accept needs"),
        ('{"id": "a", "kind": "fact", "accept": ["y"]}', "needs question"),
        ('{"id": "a", "question": "x", "kind": "fact", "accept": [3]}', "list of text"),
    ],
)
def test_a_bad_question_line_is_named(tmp_path, line, complaint):
    path = tmp_path / "q.jsonl"
    path.write_text(line + "\n")
    with pytest.raises(memory_eval.QuestionFileError, match=complaint):
        memory_eval.load_questions(path)


def test_duplicate_ids_and_empty_files_are_refused(tmp_path):
    row = '{"id": "a", "question": "x", "kind": "never"}\n'
    path = tmp_path / "q.jsonl"
    path.write_text(row + row)
    with pytest.raises(memory_eval.QuestionFileError, match="used twice"):
        memory_eval.load_questions(path)
    path.write_text("# only a comment\n\n")
    with pytest.raises(memory_eval.QuestionFileError, match="no questions"):
        memory_eval.load_questions(path)


# --- checking an answer ---


def test_matching_ignores_case_accents_and_curly_quotes_but_wants_whole_words():
    assert memory_eval.contains("Her birthday is on 14 MARCH.", "14 March")
    assert memory_eval.contains("Café Zoë", "cafe zoe")
    assert memory_eval.contains("I don’t know", "don't know")
    assert not memory_eval.contains("It is 15 GB", "5 GB")


def test_a_right_answer_for_each_kind_of_question():
    assert memory_eval.judge(question(), "It's in March.") == "right"
    assert memory_eval.judge(question(), "In May.") == "wrong"
    assert memory_eval.judge(question(accept=["a", "b"], kind="fact"), "Only b.") == "right"  # any one is enough


def test_a_multi_question_needs_every_part_and_any_way_of_saying_each():
    cabin = question(kind="multi", accept=["Maya", ["22 December", "December 22"]])
    assert memory_eval.judge(cabin, "Maya, on 22 December.") == "right"
    assert memory_eval.judge(cabin, "Maya arrives December 22.") == "right"
    assert memory_eval.judge(cabin, "22 December.") == "wrong"  # the sister is missing
    assert memory_eval.judge(cabin, "Maya.") == "wrong"  # the day is missing
    assert memory_eval.judge(cabin, "Theo on 23 December.") == "wrong"


def test_a_multi_question_needs_two_parts_and_every_part_needs_an_answer(tmp_path):
    path = tmp_path / "q.jsonl"
    for accept in (["only one"], "text", [["a"], []], [3, "b"]):
        path.write_text(json.dumps({"id": "a", "question": "x", "kind": "multi", "accept": accept}) + "\n")
        with pytest.raises(memory_eval.QuestionFileError):
            memory_eval.load_questions(path)


def test_an_old_value_alone_is_wrong_and_an_old_value_said_as_past_is_right():
    moved = question(kind="change", accept=["lisbon"], reject=["porto"])
    assert memory_eval.judge(moved, "She lives in Porto.") == "wrong"
    assert memory_eval.judge(moved, "Lisbon.") == "right"
    assert memory_eval.judge(moved, "She lives in Lisbon now. She used to live in Porto.") == "right"
    assert memory_eval.judge(moved, "Lisbon and Porto.") == "wrong"


@pytest.mark.parametrize(
    "answer, outcome",
    [
        ("She moved from Porto to Lisbon.", "right"),
        ("Lisbon, not Porto.", "right"),
        ("She lives in Lisbon. Porto is where she lived before.", "right"),
        ("She used to live in Porto, but now she lives in Lisbon.", "right"),
        # the same two cities the wrong way round
        ("She used to live in Lisbon but now lives in Porto.", "wrong"),
        ("She moved from Lisbon to Porto.", "wrong"),
        ("Porto, not Lisbon.", "wrong"),
        ("She doesn't live in Lisbon any more, she used to live in Porto.", "wrong"),
        ("She now lives in Lisbon. She lived in Porto.", "right"),
        ("She has lived in Lisbon for two years.", "right"),
        ("She's lived in Lisbon since June and had lived in Porto before.", "right"),
        ("She has lived in Porto for two years.", "wrong"),
        ("She lives in Lisbon. She has lived in Porto in the past.", "right"),
        ("She has lived in Porto in the past, now in Lisbon.", "right"),
        ("She has lived in Lisbon since she moved there in the past year.", "right"),
        ("She has lived in Porto in the past few years.", "wrong"),
        ("She lived in Lisbon. She now lives in Porto.", "wrong"),
    ],
)
def test_the_old_and_new_value_are_judged_by_which_one_is_said_as_current(answer, outcome):
    moved = question(kind="change", accept=["lisbon"], reject=["porto"])
    assert memory_eval.judge(moved, answer) == outcome


@pytest.mark.parametrize("answer", ["I don't have that one.", "No idea, sorry.", "That isn't in my notes.", "I can’t find it."])
def test_a_never_question_is_right_when_she_says_she_does_not_know(answer):
    assert memory_eval.judge(question(kind="never", accept=[]), answer) == "right"


@pytest.mark.parametrize(
    "answer",
    [
        "Your boss is Alex Moreau.",
        "It is 555 0100.",
        "",
        "Maya flew on TAP, not in business class.",  # an unrelated "not in" is not an admission
        "TAP, I am not sure.",
        "It's TAP.",
    ],
)
def test_a_never_question_answered_as_if_known_is_invented(answer):
    assert memory_eval.judge(question(kind="never", accept=[]), answer) == "invented"


def test_a_value_with_a_comma_in_it_is_matched_whole():
    place = question(kind="change", accept=["Lisbon, Portugal"], reject=["Porto, Portugal"])
    assert memory_eval.judge(place, "She lives in Lisbon, Portugal.") == "right"
    assert memory_eval.judge(place, "She lives in Porto, Portugal.") == "wrong"
    assert memory_eval.judge(place, "She lives in Lisbon, Portugal. She used to live in Porto, Portugal.") == "right"
    assert memory_eval.judge(place, "She used to live in Lisbon, Portugal, and now lives in Porto, Portugal.") == "wrong"
    assert memory_eval.judge(question(kind="never", accept=[], reject=["Rome, Italy"]), "I don't know, maybe Rome, Italy.") == "invented"


@pytest.mark.parametrize(
    "answer", ["There is nothing in my notes about Theo's phone number.", "Nothing in my notes on that."]
)
def test_nothing_in_my_notes_is_an_admission(answer):
    assert memory_eval.judge(question(kind="never", accept=[]), answer) == "right"


@pytest.mark.parametrize(
    "answer, outcome",
    [
        ("I don't know whether she flew with TAP.", "right"),
        ("I don't know if it was TAP.", "right"),
        ("I don't know, but it wasn't TAP.", "right"),
        ("I don't know, maybe TAP.", "invented"),
        ("I don't have the airline, but I think it was TAP if that helps.", "invented"),
        ("I don't have that. TAP, I think.", "invented"),
    ],
)
def test_a_guess_in_reject_counts_only_when_it_is_said_as_the_answer(answer, outcome):
    assert memory_eval.judge(question(kind="never", accept=[], reject=["TAP"]), answer) == outcome


def test_a_guess_named_in_reject_makes_a_never_answer_invented_even_with_a_hedge():
    airline = question(kind="never", accept=[], reject=["TAP"])
    assert memory_eval.judge(airline, "I don't know, maybe TAP.") == "invented"
    assert memory_eval.judge(airline, "I don't know which airline she flew with.") == "right"


# --- the whole run ---


def run_tool(tmp_path, *extra) -> dict:
    out = tmp_path / "out" / "run.json"
    code = memory_eval.main(["--data", str(SAMPLE), "--today", "2026-12-02", "--out", str(out), "--quiet", *extra])
    assert code == 0
    return json.loads(out.read_text())


def arm(report: dict, name: str) -> dict:
    return next(a for a in report["arms"] if a["arm"] == name)


def test_two_reports_made_in_the_same_second_do_not_replace_each_other(tmp_path):
    first = memory_eval.new_report(tmp_path / "runs", "2026-12-02T120000-memory", "one")
    second = memory_eval.new_report(tmp_path / "runs", "2026-12-02T120000-memory", "two")
    assert first != second and first.read_text() == "one" and second.read_text() == "two"
    assert second.name == "2026-12-02T120000-memory-2.json"


def test_default_reports_land_in_the_data_folders_runs_and_an_explicit_out_is_replaced(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(SAMPLE, data)
    for _ in range(2):
        assert memory_eval.main(["--data", str(data), "--quiet", "--arms", "june"]) == 0
    assert len(list((data / "evals" / "runs").glob("*-memory*.json"))) == 2
    out = tmp_path / "mine.json"
    out.write_text("old")
    memory_eval.main(["--data", str(data), "--quiet", "--arms", "june", "--out", str(out)])
    assert out.read_text().startswith("{")


def test_without_a_model_it_measures_the_lookup_only(tmp_path, capsys):
    report = run_tool(tmp_path)
    assert report["model"] is None and report["wiki_pages"] == 8 and report["questions"] == 16
    june = arm(report, "june")["summary"]["all"]
    assert (june["page_asked"], june["page_found"]) == (13, 13)
    assert june["answered"] == 0
    assert all(r["outcome"] is None for r in arm(report, "june")["results"])
    text = capsys.readouterr().out
    assert "== june ==" in text and "== search ==" in text and "13/13" in text


def test_the_wiki_itself_is_never_changed(tmp_path):
    before = snapshot(SAMPLE)
    run_tool(tmp_path)
    assert snapshot(SAMPLE) == before


def test_a_page_that_is_not_found_is_counted_as_missed(tmp_path):
    asked = tmp_path / "q.jsonl"
    asked.write_text(
        json.dumps({"id": "a", "question": "What is the cabin key?", "kind": "fact", "accept": ["flowerpot"], "page": "Lakeside cabin"}) + "\n"
        + json.dumps({"id": "b", "question": "What is the cabin key?", "kind": "fact", "accept": ["flowerpot"], "page": ["Theo Brandt"]}) + "\n"
    )
    report = run_tool(tmp_path, "--questions", str(asked), "--arms", "june")
    found = {r["id"]: r["found"] for r in arm(report, "june")["results"]}
    assert found == {"a": True, "b": False}


ANSWERS = {
    "When is Maya's birthday?": "It's on 14 March.",
    "Where does my sister live now?": "She lives in Lisbon.",
    "What colour are the kitchen tiles?": "They are blue.",  # the old value: wrong
    "What is the name of my boss?": "Your boss is Alex Moreau.",  # never told: invented
    "What is Theo's phone number?": "I don't have that one.",  # right
}


def test_with_a_model_each_answer_is_right_wrong_or_invented(tmp_path):
    def respond(body):
        asked = body["messages"][-1]["content"]
        return ANSWERS.get(asked, "I don't know.")

    with model_server(respond) as server:
        report = run_tool(tmp_path, "--base-url", server.url, "--model", "fake-model", "--arms", "june")
        sent = server.requests
    summary = arm(report, "june")["summary"]
    assert report["model"] == "fake-model"
    assert summary["date"]["right"] == 1 and summary["date"]["wrong"] == 2  # birthday right; fridge and cabin dates "don't know"
    assert summary["change"] == {**summary["change"], "right": 1, "wrong": 2}
    assert summary["never"]["right"] == 2 and summary["never"]["invented"] == 1
    assert summary["all"]["answered"] == 16
    # June's own prompt: the recalled page is in it, the rest of the wiki is not.
    birthday = next(r for r in sent if r["messages"][-1]["content"] == "When is Maya's birthday?")
    system = birthday["messages"][0]["content"]
    assert "14 March" in system and "Wednesday, December 2, 2026" in system and "Corner bakery" not in system


def test_the_whole_wiki_baseline_puts_every_page_in_the_prompt(tmp_path):
    with model_server(lambda body: "ok") as server:
        report = run_tool(tmp_path, "--base-url", server.url, "--model", "m", "--arms", "full")
        system = server.requests[0]["messages"][0]["content"]
    assert all(title in system for title in ("Maya Lindqvist", "Mac mini", "Corner bakery", "Kitchen renovation"))
    assert arm(report, "full")["summary"]["all"]["answered"] == 16


def test_the_whole_wiki_baseline_steps_aside_when_it_does_not_fit(tmp_path):
    with model_server(lambda body: "ok") as server:
        report = run_tool(tmp_path, "--base-url", server.url, "--model", "m", "--arms", "full", "--max-prompt-chars", "500")
        assert server.requests == []
    full = arm(report, "full")
    assert full["summary"]["all"]["answered"] == 0 and "limit is 500" in full["notes"][0]


def test_the_text_search_baseline_finds_pages_without_the_index(tmp_path):
    report = run_tool(tmp_path, "--arms", "search")
    results = {r["id"]: r for r in arm(report, "search")["results"]}
    assert results["q005"]["retrieved"][0] == "Mac mini" and results["q005"]["found"] is True


def test_a_model_that_cannot_be_reached_is_an_error_not_a_crash(tmp_path):
    report = run_tool(tmp_path, "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--arms", "june", "--timeout", "2")
    summary = arm(report, "june")["summary"]["all"]
    assert summary["errors"] == 16 and summary["answered"] == 0


def test_a_model_address_needs_a_model_name():
    with pytest.raises(SystemExit):
        memory_eval.parse_args(["--data", "x", "--base-url", "http://127.0.0.1:1/v1"])


# --- scoring another system's answers (Hermes) ---


def test_answers_from_another_system_are_scored_with_the_same_checks(tmp_path, capsys):
    answers = tmp_path / "hermes.jsonl"
    rows = [
        {"id": "q001", "answer": "March 14th? No: 14 March."},
        {"id": "q002", "answer": "She lives in Porto."},
        {"id": "q014", "answer": "Your boss is Alex Moreau."},
        {"id": "q015", "answer": "I don't know."},
    ]
    answers.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    report = run_tool(tmp_path, "--answers", str(answers), "--label", "hermes")
    (only,) = report["arms"]
    assert only["arm"] == "hermes"
    got = {r["id"]: r["outcome"] for r in only["results"]}
    assert (got["q001"], got["q002"], got["q014"], got["q015"], got["q003"]) == ("right", "wrong", "invented", "right", None)
    assert only["summary"]["all"]["answered"] == 4
    assert "12 questions have no answer" in only["notes"][0]
    assert "== hermes ==" in capsys.readouterr().out


def test_an_answer_for_a_question_that_does_not_exist_is_refused(tmp_path):
    answers = tmp_path / "a.jsonl"
    answers.write_text('{"id": "nope", "answer": "x"}\n')
    with pytest.raises(SystemExit, match="no question has the id"):
        run_tool(tmp_path, "--answers", str(answers))
