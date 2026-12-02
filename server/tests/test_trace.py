"""June's trace: one JSON line per step of her loop, with sizes and kinds, never what was said. And `june trace`."""

import dataclasses
import io
import json
import stat
import threading
import time

import pytest

from helpers import until
from june_server import trace as trace_module
from june_server.cli import main
from june_server.config import GpuSettings
from june_server.trace import Trace, follow, readable
from test_browser import call as browser_call, real_browsing  # noqa: F401 (fixture)
from test_chat import send
from test_desk_real import new_task, status as task_status
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)


def steps(june):
    return [json.loads(line) for line in june.trace.path.read_text().splitlines()]


def shape(step):
    """What a step says, without its times and ids."""
    return {k: v for k, v in step.items() if k not in ("at", "turn", "ms", "card")}


@pytest.fixture
def real_with_model(real_settings, fake_model, frozen):  # noqa: F811 (fixture)
    client = start(dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model")))
    yield client
    client.__exit__(None, None, None)


def test_one_chat_turn_with_a_tool_and_an_approval(real_browsing):
    client, june, fake, model = real_browsing
    model.replies += [
        {"tool_calls": [browser_call("browser_open", url="https://shop.example/form")]},
        {"tool_calls": [browser_call("browser_click", ref="e8")]},  # "Archive": waits for their OK
        "card's up",
    ]
    proposal = dict(send(client, text="archive the old order", agent="local"))["proposal"]
    model.replies.append("archived it")
    client.post(f"/v1/proposals/{proposal['id']}", json={"decision": "approve", "revision": 1})
    until(lambda: any(m["text"] == "archived it" for m in client.get("/v1/chat/messages").json()))
    until(lambda: steps(june)[-1]["step"] == "end" and steps(june)[-1]["kind"] == "wake")

    trail = steps(june)
    chat = [s for s in trail if s.get("kind") == "chat"]
    assert [shape(s) for s in chat] == [
        {"step": "start", "kind": "chat", "where": "local", "model": "big-model", "size": len("archive the old order")},
        {"step": "round", "kind": "chat", "round": 1, "calls": 1, "size": 0},
        {"step": "tool", "kind": "chat", "round": 1, "tool": "browser_open", "size": chat[2]["size"]},
        {"step": "round", "kind": "chat", "round": 2, "calls": 1, "size": 0},
        {"step": "card", "kind": "chat", "status": "waiting"},
        {"step": "tool", "kind": "chat", "round": 2, "tool": "browser_click", "size": chat[5]["size"]},
        {"step": "round", "kind": "chat", "round": 3, "calls": 0, "size": len("card's up")},
        {"step": "end", "kind": "chat", "rounds": 3, "tools": 2, "cards": 1, "size": len("card's up")},
    ]
    assert chat[2]["size"] > 0 and chat[4]["card"] == chat[5]["card"] == proposal["id"]
    assert len({s["turn"] for s in chat}) == 1 and all(s["ms"] >= 0 for s in chat if "ms" in s)

    # Your OK, the wake-up it brings, and the turn June goes on with.
    after = [shape(s) | ({"card": s["card"]} if "card" in s else {}) for s in trail[len(chat):]]
    assert after == [
        {"step": "card", "status": "approved", "card": proposal["id"]},
        {"step": "wake", "card": proposal["id"]},
        {"step": "card", "status": "done", "size": len("The click went through."), "card": proposal["id"]},
        {"step": "start", "kind": "wake", "where": "local", "model": "big-model", "size": after[3]["size"]},
        {"step": "round", "kind": "wake", "round": 1, "calls": 0, "size": len("archived it")},
        {"step": "end", "kind": "wake", "rounds": 1, "tools": 0, "size": len("archived it")},
    ]


def test_the_trace_holds_no_words_and_only_you_can_read_it(real_browsing):
    client, june, fake, model = real_browsing
    model.replies += [{"tool_calls": [browser_call("browser_open", url="https://shop.example/form")]}, "your order shipped tuesday"]
    send(client, text="where is my order from Maya Lindqvist", agent="local")
    raw = june.trace.path.read_text()
    for words in ("Maya", "order", "shipped", "tuesday", "shop.example", "Archive"):
        assert words not in raw
    assert stat.S_IMODE(june.trace.path.stat().st_mode) == 0o600


def test_an_error_is_traced_by_its_kind(real_settings, frozen):  # noqa: F811 (fixtures)
    client = start(dataclasses.replace(real_settings, gpu=GpuSettings(base_url="http://127.0.0.1:9/v1", main_model="test-model")))
    try:
        events = send(client, text="hello", agent="local")
        assert events[-1][0] == "error"
        june = client.app.state.june
        assert [(s["step"], s.get("error")) for s in steps(june)] == [("start", None), ("error", "ModelError")]
    finally:
        client.__exit__(None, None, None)


def test_a_desk_task_is_a_turn_of_its_own(real_with_model, fake_model):
    fake_model.replies.append("all done: the disk has room")
    task = new_task(real_with_model, "check the disk")
    until(lambda: task_status(real_with_model, task["id"]) == "done")
    june = real_with_model.app.state.june
    until(lambda: steps(june)[-1]["step"] == "end")
    trail = [shape(s) for s in steps(june) if s.get("kind") == "task"]
    assert trail == [
        {"step": "start", "kind": "task", "where": "local", "model": "test-model", "task": task["id"]},
        {"step": "round", "kind": "task", "round": 1, "calls": 0, "size": len("all done: the disk has room")},
        {"step": "end", "kind": "task", "rounds": 1, "tools": 0},
    ]


def test_a_sample_server_keeps_no_trace(model_chat, fake_model):
    fake_model.replies.append("hi")
    send(model_chat, text="hey", agent="local")
    assert model_chat.app.state.june.trace.path is None


def test_a_full_trace_moves_aside_and_starts_again(tmp_path, monkeypatch):
    monkeypatch.setattr(trace_module, "MOST_BYTES", 400)
    trace = Trace(tmp_path)
    for _ in range(12):
        trace.write("wake", size=10)
    old, new = tmp_path / "trace.jsonl.1", tmp_path / "trace.jsonl"
    assert old.exists() and new.stat().st_size <= 400 and old.stat().st_size <= 400
    assert stat.S_IMODE(new.stat().st_mode) == 0o600


# --- `june trace` ---


LINES = [
    {"at": "2026-12-02T14:02:11.204Z", "step": "start", "turn": "t_3f2a9c", "kind": "chat", "where": "local", "model": "qwen3", "size": 42},
    {"at": "2026-12-02T14:02:12.016Z", "step": "round", "turn": "t_3f2a9c", "kind": "chat", "round": 1, "ms": 812, "calls": 1, "size": 0},
    {"at": "2026-12-02T14:02:12.020Z", "step": "tool", "turn": "t_3f2a9c", "kind": "chat", "round": 1, "tool": "run_command", "ms": 4, "size": 160, "card": "prop_cmd_1"},
    {"at": "2026-12-02T14:03:40.000Z", "step": "card", "card": "prop_cmd_1", "status": "approved"},
    {"at": "2026-12-02T14:03:41.100Z", "step": "wake", "card": "prop_cmd_1", "size": 412},
    {"at": "2026-12-02T14:03:41.500Z", "step": "error", "turn": "t_77c100", "kind": "wake", "error": "ModelError", "ms": 300},
]


def test_each_step_reads_as_a_plain_line():
    assert [readable(line) for line in LINES] == [
        "14:02:11.204  chat 3f2a9c  start  local · qwen3 · asked 42 chars",
        "14:02:12.016  chat 3f2a9c  round  #1 · 812 ms · 1 tool call · 0 chars",
        "14:02:12.020  chat 3f2a9c  tool   run_command · 4 ms · 160 chars · card prop_cmd_1",
        "14:03:40.000               card   prop_cmd_1 · approved",
        "14:03:41.100               wake   after prop_cmd_1 · hands over 412 chars",
        "14:03:41.500  wake 77c100  error  ModelError · after 0.3 s",
    ]


def test_june_trace_shows_the_last_steps(tmp_path, capsys):
    (tmp_path / "trace.jsonl").write_text("".join(json.dumps(line) + "\n" for line in LINES) + "not json\n")
    main(["trace", "--data-dir", str(tmp_path), "--no-follow", "-n", "2"])
    assert capsys.readouterr().out.splitlines() == [readable(LINES[-2]), readable(LINES[-1])]
    main(["trace", "--data-dir", str(tmp_path / "nothing"), "--no-follow"])
    assert "No trace yet" in capsys.readouterr().out


def test_june_trace_follows_new_steps_even_after_the_file_moves_aside(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps(LINES[0]) + "\n")
    out, done = io.StringIO(), threading.Event()
    watcher = threading.Thread(target=follow, args=(path, 5, True, out, 0.01, done.is_set))
    watcher.start()
    try:
        until(lambda: readable(LINES[0]) in out.getvalue())
        with path.open("a") as file:
            file.write(json.dumps(LINES[1]) + "\n" + json.dumps(LINES[2])[:20])  # the second one is half written
        until(lambda: readable(LINES[1]) in out.getvalue())
        with path.open("a") as file:
            file.write(json.dumps(LINES[2])[20:] + "\n")
        until(lambda: readable(LINES[2]) in out.getvalue())
        path.rename(tmp_path / "trace.jsonl.1")
        path.write_text(json.dumps(LINES[3]) + "\n")
        until(lambda: readable(LINES[3]) in out.getvalue())
    finally:
        done.set()
        watcher.join(2)
    assert out.getvalue().count(readable(LINES[0])) == 1


def test_steps_left_in_the_file_that_moved_aside_are_still_shown(tmp_path):
    path, older = tmp_path / "trace.jsonl", tmp_path / "trace.jsonl.1"
    # Started just after a move aside: the last steps come from both files.
    older.write_text("".join(json.dumps(line) + "\n" for line in LINES[:3]))
    path.write_text(json.dumps(LINES[3]) + "\n")
    out = io.StringIO()
    follow(path, 3, keep_going=False, out=out)
    assert out.getvalue().splitlines() == [readable(line) for line in LINES[1:4]]
    # Following: a step written just before the move, and read only after it, is still shown.
    older.unlink()
    out, done = io.StringIO(), threading.Event()
    watcher = threading.Thread(target=follow, args=(path, 0, True, out, 1.0, done.is_set))
    watcher.start()
    try:
        time.sleep(0.4)  # it has read the file once and waits a second before it looks again
        with path.open("a") as file:
            file.write(json.dumps(LINES[4]) + "\n")
        path.rename(older)
        path.write_text(json.dumps(LINES[5]) + "\n")
        until(lambda: readable(LINES[5]) in out.getvalue())
    finally:
        done.set()
        watcher.join(2)
    assert out.getvalue().splitlines() == [readable(LINES[4]), readable(LINES[5])]


def test_a_tool_name_cant_drive_the_terminal():
    shown = readable({"at": "2026-12-02T14:02:12.020Z", "step": "tool", "tool": "evil\x1b[2J‮name\x07", "ms": 1, "size": 2})
    assert "\x1b" not in shown and "‮" not in shown and "\x07" not in shown and "evil[2Jname" in shown
