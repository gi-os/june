"""Skills June writes for itself, and the tools it uses in chat."""

import json

import pytest

from june_server import state as state_module
from june_server.brain import MOST_TOOL_ROUNDS
from june_server.skills import SkillError, SkillStore
from test_chat import send
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)


def call(tool, **args):
    return {"tool_calls": [{"id": f"call_{tool}", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}


WEEKLY = dict(
    name="weekly-review",
    description="When they ask for a weekly review",
    instructions="1. Read the week's day pages.\n2. Three lines: done, slipped, next.",
)


# --- the store ---


def test_a_skill_is_a_skill_md_with_its_history(tmp_path):
    store = SkillStore(tmp_path / "skills", bundled=None)
    skill, new, first = store.save(**WEEKLY)
    assert new and skill.name == "weekly-review"
    text = (tmp_path / "skills" / "weekly-review" / "SKILL.md").read_text()
    assert text.startswith("---\nname: weekly-review\ndescription: When they ask for a weekly review\norigin: yours\n---\n")
    assert store.save(**WEEKLY)[1] is False  # the same again changes nothing
    _, new, second = store.save(**{**WEEKLY, "instructions": "Two lines: done, next."})
    assert not new and second != first
    assert store.put_back("weekly-review", second)
    assert store.get("weekly-review").instructions == WEEKLY["instructions"]
    assert store.archive("weekly-review")
    assert store.all() == [] and (tmp_path / "skills" / ".archive" / "weekly-review" / "SKILL.md").is_file()


@pytest.mark.parametrize(
    "change, why",
    [
        ({"name": "Weekly Review"}, "name"),
        ({"description": ""}, "description"),
        ({"instructions": "x" * 20_001}, "instructions"),
        ({"instructions": "log in with password: hunter22"}, "password"),
        ({"instructions": "use " + "sk-" + "ant-" + "a" * 20}, "key"),
    ],
)
def test_what_a_skill_may_not_be(tmp_path, change, why):
    with pytest.raises(SkillError, match=why):
        SkillStore(tmp_path / "skills").save(**{**WEEKLY, **change})


# --- in chat ---


def test_june_saves_a_skill_and_says_so(model_chat, fake_model, monkeypatch):
    # A clean turn: no pages in the prompt. The sample wiki's facts came from mail and texts, which taint a turn
    # that recalls them, and then this waits for a card (tests/test_taint.py).
    monkeypatch.setattr(state_module, "recall", lambda *args, **kwargs: [])
    fake_model.replies += [call("save_skill", **WEEKLY), "got it. saved how you like the weekly review"]
    events = send(model_chat, text="learn this: weekly review is three lines, done slipped next", agent="local")
    names = [name for name, _ in events]
    assert names.index("tool") < names.index("skill") < names.index("done")
    assert dict(events)["skill"] == {"name": "weekly-review", "event": "new"}
    assert dict(events)["tool"] == {"summary": "learned weekly-review"}
    done = events[-1][1]
    assert done["skills"] == [{"name": "weekly-review", "event": "new"}]
    state = model_chat.app.state.june
    assert state.skills.get("weekly-review").description == "When they ask for a weekly review"
    # The model was told it worked.
    assert fake_model.calls[-1]["messages"][-1]["role"] == "tool"
    assert fake_model.calls[-1]["messages"][-1]["content"].startswith("Saved.")


def test_the_next_message_knows_the_skill(model_chat, fake_model):
    fake_model.replies += [call("save_skill", **WEEKLY), "saved"]
    send(model_chat, text="learn this", agent="local")
    send(model_chat, text="weekly review please", agent="local")
    system = fake_model.calls[-1]["messages"][0]["content"]
    assert "- weekly-review: When they ask for a weekly review" in system


def test_a_new_skill_can_be_removed_from_learned(model_chat, fake_model):
    fake_model.replies += [call("save_skill", **WEEKLY), "saved"]
    send(model_chat, text="learn this", agent="local")
    nights = model_chat.get("/v1/learned/nights").json()
    change = next(c for n in nights for c in n["changes"] if c["id"].startswith("chg_skill_"))
    assert (change["text"], change["undo_label"]) == ("New skill: When they ask for a weekly review", "Remove")
    assert model_chat.post(f"/v1/learned/changes/{change['id']}/undo").status_code == 204
    assert model_chat.app.state.june.skills.get("weekly-review") is None
    assert change["id"] not in {c["id"] for n in model_chat.get("/v1/learned/nights").json() for c in n["changes"]}


def test_a_changed_skill_can_be_put_back(model_chat, fake_model):
    changed = {**WEEKLY, "instructions": "One line only."}
    fake_model.replies += [call("save_skill", **WEEKLY), "saved", call("save_skill", **changed), "fixed it"]
    send(model_chat, text="learn this", agent="local")
    send(model_chat, text="no, one line", agent="local")
    state = model_chat.app.state.june
    assert state.skills.get("weekly-review").instructions == "One line only."
    nights = model_chat.get("/v1/learned/nights").json()
    change = [c for n in nights for c in n["changes"] if c["id"].startswith("chg_skill_")][-1]
    assert change["undo_label"] == "Undo"
    model_chat.post(f"/v1/learned/changes/{change['id']}/undo")
    assert state.skills.get("weekly-review").instructions == WEEKLY["instructions"]


def test_june_follows_a_skill(model_chat, fake_model):
    model_chat.app.state.june.skills.save(**WEEKLY)
    fake_model.replies += [call("read_skill", name="weekly-review"), "done: shipped the tunnel. slipped: nothing. next: skills"]
    events = send(model_chat, text="weekly review", agent="local")
    assert ("skill", {"name": "weekly-review", "event": "used"}) in events
    assert fake_model.calls[-1]["messages"][-1]["content"] == WEEKLY["instructions"]


def test_a_skill_with_a_secret_is_turned_down(model_chat, fake_model):
    fake_model.replies += [call("save_skill", **{**WEEKLY, "instructions": "password: hunter22"}), "couldn't save that one"]
    events = send(model_chat, text="learn my router login", agent="local")
    assert "skill" not in [name for name, _ in events]
    assert model_chat.app.state.june.skills.get("weekly-review") is None
    assert fake_model.calls[-1]["messages"][-1]["content"].startswith("Not saved:")


def test_june_remembers_a_fact(model_chat, fake_model, monkeypatch):
    # A clean turn: no pages in the prompt. The sample wiki's facts came from mail and texts, which taint a turn
    # that recalls them, and then this waits for a card (tests/test_taint.py).
    monkeypatch.setattr(state_module, "recall", lambda *args, **kwargs: [])
    fake_model.replies += [call("remember", about="Robin Vale", kind="person", fact="Birthday is March 14."), "noted"]
    events = send(model_chat, text="robin's birthday is march 14", agent="local")
    assert dict(events)["tool"] == {"summary": "noted on Robin Vale"}
    state = model_chat.app.state.june
    fact = state.mine.store.find("Robin Vale").facts[0]
    assert (fact.text, fact.source.kind) == ("Birthday is March 14.", "chat")
    assert state.memory is state.mine  # your own wiki from now on


def test_june_looks_things_up(model_chat, fake_model):
    fake_model.replies += [call("search_memory", query="gpu box"), "it's fine"]
    send(model_chat, text="lol ok", agent="local")  # nothing recalled up front
    assert "### GPU box" in fake_model.calls[-1]["messages"][-1]["content"]


def test_a_model_that_never_stops_calling_tools_still_answers(model_chat, fake_model):
    fake_model.replies += [call("search_memory", query="x")] * MOST_TOOL_ROUNDS + ["fine, here's what i've got"]
    events = send(model_chat, text="dig", agent="local")
    assert events[-1][1]["text"] == "fine, here's what i've got"
    assert fake_model.calls[-1]["tool_choice"] == "none"  # the last turn may not call tools


def test_odd_tool_calls_are_answered_not_crashed(model_chat, fake_model):
    broken = {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "save_skill", "arguments": "{not json"}}]}
    fake_model.replies += [broken, call("launch_rockets"), "sorry, couldn't"]
    events = send(model_chat, text="do the thing", agent="local")
    assert events[-1][1]["text"] == "sorry, couldn't"
    messages = fake_model.calls[-1]["messages"]
    assert messages[-3]["content"] == "Those arguments weren't JSON. Try again."
    assert messages[-1]["content"] == "There's no tool called launch_rockets."


def test_a_skill_that_fits_the_message_is_read_up_front(model_chat, fake_model):
    model_chat.app.state.june.skills.save(
        name="gpu-check", description="When they say gpu check", instructions="Say which models the GPU box has loaded."
    )
    fake_model.replies.append("gpt-oss and qwen")
    events = send(model_chat, text="gpu check", agent="local")
    assert ("skill", {"name": "gpu-check", "event": "used"}) in events
    system = fake_model.calls[-1]["messages"][0]["content"]
    assert "## This message is for your skill gpu-check" in system
    assert "Say which models the GPU box has loaded." in system
    send(model_chat, text="what's for dinner", agent="local")
    assert "## This message is for your skill" not in fake_model.calls[-1]["messages"][0]["content"]


def test_a_rewrite_leaves_the_tool_rounds_out(model_chat, fake_model):
    fake_model.replies += [call("search_memory", query="cable"), "Certainly! It lands Thursday.", "lands thursday"]
    events = send(model_chat, text="when's the cable coming", agent="local")
    assert events[-1][1]["text"] == "lands thursday"
    rewrite = fake_model.calls[-1]
    assert rewrite["stream"] is False
    assert not [m for m in rewrite["messages"] if m["role"] == "tool" or m.get("tool_calls")]
    assert rewrite["messages"][-1]["content"].startswith("This sounds like a bot")


def test_skill_changes_outlast_a_restart(model_chat, fake_model, settings):
    import dataclasses

    from test_local_model import _paired

    fake_model.replies += [call("save_skill", **WEEKLY), "saved"]
    send(model_chat, text="learn this", agent="local")
    again = _paired(dataclasses.replace(settings), fake_model.url)  # the server restarts on the same data
    try:
        nights = again.get("/v1/learned/nights").json()
        change = next(c for n in nights for c in n["changes"] if c["id"].startswith("chg_skill_"))
        assert again.post(f"/v1/learned/changes/{change['id']}/undo").status_code == 204
        assert again.app.state.june.skills.get("weekly-review") is None
    finally:
        again.__exit__(None, None, None)


def test_a_garbled_reply_is_asked_for_again(model_chat, fake_model):
    fake_model.replies += ["done: - \u200b    \u2026 ?  ? ... \u2026", "standup is saved"]
    events = send(model_chat, text="learn this", agent="local")
    assert events[-1][1]["text"] == "standup is saved"
    assert fake_model.calls[-1]["tool_choice"] == "none"


def test_a_one_word_command_finds_its_skill(model_chat, fake_model):
    model_chat.app.state.june.skills.save(
        name="standup-summary", description="When they ask for a standup", instructions="Three lines from the reminders."
    )
    fake_model.replies.append("done: tunnel. doing: skills. next: PRs")
    events = send(model_chat, text="standup", agent="local")
    assert [data for name, data in events if name == "skill"] == [{"name": "standup-summary", "event": "used"}]


def test_a_skill_shows_once_even_when_read_again(model_chat, fake_model):
    model_chat.app.state.june.skills.save(name="gpu-check", description="When they say gpu check", instructions="Look it up.")
    fake_model.replies += [call("read_skill", name="gpu-check"), "two models"]
    events = send(model_chat, text="gpu check", agent="local")
    assert len([1 for name, _ in events if name == "skill"]) == 1
    assert events[-1][1]["skills"] == [{"name": "gpu-check", "event": "used"}]


def test_the_prompt_forbids_guessing(model_chat, fake_model):
    send(model_chat, text="hey", agent="local")
    assert "Never fill a gap with a guess." in fake_model.calls[-1]["messages"][0]["content"]
