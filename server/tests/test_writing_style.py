import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from stat import S_IMODE
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from helpers import until
from june_server import clock
from june_server.app import create_app
from june_server.config import BrainSettings, GpuSettings
from june_server.inbox.accounts import LINK_MINUTES, Links
from june_server.models import Draft, Message, Privacy
from june_server.proposals import Drafts
from june_server.style import CHECK, GPUStyleModel, Writing, WritingStyle, edit_fraction


def paired(settings):
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    response = client.post("/v1/pair", json={"device_name": "Test phone", "code": PAIR_CODE})
    assert response.status_code == 200
    client.headers["Authorization"] = f"Bearer {response.json()['token']}"
    return client


def write_export(settings, source, *records):
    folder = settings.server.data_dir / "style"
    folder.mkdir(exist_ok=True, parents=True)
    (folder / f"{source}.jsonl").write_text("\n".join(json.dumps(record) for record in records))


def test_style_export_and_state_permissions(settings):
    write_export(settings, "mail", {"id": "sent", "text": "See you there.", "authored_by_you": True})
    data_dir = settings.server.data_dir
    folder = data_dir / "style"
    export = folder / "mail.jsonl"
    state = folder / "state.json"
    folder.chmod(0o755)
    export.chmod(0o644)

    style = WritingStyle(data_dir)
    style.connect("mail")
    style.approved("draft_1", "See you there.", "See you soon.")

    assert style.count("mail") == 1
    assert S_IMODE(folder.stat().st_mode) == 0o700
    assert S_IMODE(export.stat().st_mode) == 0o600
    assert S_IMODE(state.stat().st_mode) == 0o600

    state.chmod(0o644)
    assert WritingStyle(data_dir).count("mail") == 1
    assert S_IMODE(state.stat().st_mode) == 0o600


def test_style_export_connection_retries_and_accepts_a_readable_export(settings, tmp_path, monkeypatch):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    write_export(settings, "mail", {"id": "sent", "text": "See you there.", "authored_by_you": True})
    export = settings.server.data_dir / "style" / "mail.jsonl"
    export.chmod(0o640)
    client = paired(settings)
    style = client.app.state.june.style
    path = "/v1/sources/mail/connect"
    real_open = Path.open

    def denied(path, *args, **kwargs):
        if path == export:
            raise PermissionError
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", denied)
        response = client.post(path, json={})
        assert response.status_code == 200
        assert response.json()["next"] == "open_url"
        assert not style.enabled("mail")
        assert style.count("mail") == 0
        assert not WritingStyle(settings.server.data_dir).enabled("mail")
        sources = client.get("/v1/setup").json()["sources"]
        assert next(source for source in sources if source["id"] == "mail")["status"] == "connecting"

    real_chmod = os.fchmod

    def not_owner(fd, mode):
        if os.fstat(fd).st_ino == export.stat().st_ino:
            raise PermissionError
        return real_chmod(fd, mode)

    monkeypatch.setattr(os, "fchmod", not_owner)
    assert client.post(path, json={}).json()["next"] == "open_url"
    assert style.count("mail") == 1
    client.app.state.june.inbox.links.clear()
    sources = client.get("/v1/setup").json()["sources"]
    assert next(source for source in sources if source["id"] == "mail")["status"] == "connecting"
    assert WritingStyle(settings.server.data_dir).enabled("mail")
    style.read_exports()
    assert style.count("mail") == 1


def test_retained_mail_writing_does_not_replace_account_sign_in(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    write_export(settings, "mail", {"id": "sent", "text": "See you there.", "authored_by_you": True})
    style = WritingStyle(settings.server.data_dir)
    style.connect("mail")
    (settings.server.data_dir / "style" / "mail.jsonl").unlink()
    client = paired(settings)

    result = client.post("/v1/sources/mail/connect", json={}).json()
    assert result["next"] == "open_url"
    assert "/connect/mail#t=" in result["url"]
    assert client.get("/connect/mail").status_code == 200
    assert client.app.state.june.style.count("mail") == 1


def test_mail_style_can_be_turned_off_after_sign_in_expires(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    write_export(settings, "mail", {"id": "sent", "text": "See you there.", "authored_by_you": True})
    client = paired(settings)
    state = client.app.state.june
    now = 0
    state.inbox.links = Links(now=lambda: now)

    def mail_source():
        return next(source for source in client.get("/v1/setup").json()["sources"] if source["id"] == "mail")

    assert mail_source()["status"] == "off"
    assert client.post("/v1/sources/mail/connect").json()["next"] == "open_url"
    now += LINK_MINUTES * 60
    assert not state.inbox.links.active()
    assert state.inbox.view("mail")[0] == "off"
    assert state.style.enabled("mail")
    assert mail_source()["status"] == "connecting"
    assert mail_source()["detail"] == "Writing style is on. No mail account is connected."
    assert client.delete("/v1/sources/mail").status_code == 204
    assert not WritingStyle(settings.server.data_dir).enabled("mail")
    assert mail_source()["status"] == "off"


def test_claude_brain_is_never_used_to_learn_writing(settings, tmp_path, monkeypatch):
    settings = replace(settings, source=tmp_path / "june.local.toml", brain=BrainSettings(provider="claude"),
                       gpu=GpuSettings(base_url="http://localhost"))
    cloud = object()
    monkeypatch.setattr("june_server.state.State.claude_brain", lambda *args, **kwargs: cloud)
    client = paired(settings)
    state = client.app.state.june
    assert state.brain is cloud
    assert state.style_model is None
    state.style.connect("chat", [Writing(id="saved", text="My writing.", authored_by_you=True)])
    assert state.style.pending_check() is not None
    source_ids = {source["id"] for source in client.get("/v1/setup").json()["sources"]}
    for source in ("chat", "docs"):
        assert source not in source_ids
        assert client.post(f"/v1/sources/{source}/connect").status_code == 404
    assert client.get("/v1/setup/style-check").status_code == 204
    assert client.post(f"/v1/setup/style-check/{CHECK.id}", json={"choice_id": "a"}).status_code == 404


def test_claude_can_forget_retained_style_sources(settings, tmp_path, monkeypatch):
    settings = replace(settings, source=tmp_path / "june.local.toml", brain=BrainSettings(provider="claude"))
    write_export(settings, "docs", {"id": "doc", "text": "My document.", "authored_by_you": True})
    style = WritingStyle(settings.server.data_dir)
    style.connect("docs")
    style.connect("chat", [Writing(id="chat", text="My chat.", authored_by_you=True)])
    asyncio.run(style.train(GPUStyleModel(StubLocalModel())))
    style.disconnect("chat", forget=False)
    monkeypatch.setattr("june_server.state.State.claude_brain", lambda *args, **kwargs: object())
    client = paired(settings)

    for source in ("docs", "chat"):
        assert client.delete(f"/v1/sources/{source}", params={"forget": "true"}).status_code == 204
        saved = WritingStyle(settings.server.data_dir)
        assert not saved.enabled(source)
        assert saved.count(source) == 0
    assert not (settings.server.data_dir / "style" / "docs.jsonl").exists()
    assert saved.items() == []


class StubLocalModel:
    def __init__(self):
        self.training = []
        self.evaluations = []

    async def complete(self, messages, *, max_tokens):
        inputs = json.loads(messages[-1]["content"])
        if isinstance(inputs, list):
            self.training.append(inputs)
            return json.dumps({
                "tone": "casual" if len(inputs) == 1 else "formal",
                "made_up": inputs[0],
            })
        self.evaluations.append(inputs)
        return "b"


def test_style_redacts_stored_samples_and_model_input(settings):
    data_dir = settings.server.data_dir
    redactable = "Your verification code is 482913."
    rejected = {
        "card": "Card: " + "4111" + "1" * 12,
        "key": "The key is " + "gh" + "p_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJkL2m",
        "pem": "-" * 5 + "BEGIN RSA PRIVATE KEY" + "-" * 5 + "\ninvented contents",
        "password": "password: invented-secret",
    }
    write_export(settings, "mail",
                 {"id": "keep", "text": redactable, "authored_by_you": True},
                 *({"id": key, "text": text, "authored_by_you": True} for key, text in rejected.items()))
    style = WritingStyle(data_dir)
    style.connect("mail")
    state_path = data_dir / "style" / "state.json"
    state = json.loads(state_path.read_text())
    assert list(state["samples"]["mail"]) == ["keep"]
    assert state["samples"]["mail"]["keep"]["text"] == "Your verification code is [code removed]."

    state["samples"]["mail"]["keep"]["text"] = redactable
    state["samples"]["mail"]["legacy"] = {"id": "legacy", "text": rejected["password"], "authored_by_you": True}
    state_path.write_text(json.dumps(state))
    restarted = WritingStyle(data_dir)
    assert list(json.loads(state_path.read_text())["samples"]["mail"]) == ["keep"]
    assert "482913" not in state_path.read_text()

    restarted._data["samples"]["mail"]["keep"]["text"] = redactable
    restarted._data["samples"]["mail"]["legacy"] = state["samples"]["mail"]["legacy"]
    stub = StubLocalModel()
    asyncio.run(restarted.train(GPUStyleModel(stub)))
    assert stub.training == [["Your verification code is [code removed]."]]


def test_style_reload_keeps_bounded_normalized_text_and_skips_invalid_samples(settings):
    data_dir = settings.server.data_dir
    write_export(settings, "mail", {"id": "keep", "text": "ﬃ" * 32000, "authored_by_you": True})
    style = WritingStyle(data_dir)
    style.connect("mail")
    path = data_dir / "style" / "state.json"
    state = json.loads(path.read_text())
    samples = state["samples"]["mail"]
    assert samples["keep"]["text"] == ("ffi" * 32000)[:32000]

    samples["too-long"] = {"id": "too-long", "text": "a" * 32001, "authored_by_you": True}
    samples["bad-record"] = None
    path.write_text(json.dumps(state))
    restarted = WritingStyle(data_dir)
    assert restarted.enabled("mail")
    assert restarted.count("mail") == 2
    assert list(json.loads(path.read_text())["samples"]["mail"]) == ["keep", "too-long"]


def test_style_reload_recovers_overlong_sample_without_its_export(settings):
    data_dir = settings.server.data_dir
    write_export(settings, "mail", {"id": "sent", "text": "Original writing.", "authored_by_you": True})
    style = WritingStyle(data_dir)
    style.connect("mail")
    folder = data_dir / "style"
    (folder / "mail.jsonl").unlink()
    path = folder / "state.json"
    state = json.loads(path.read_text())
    sample = state["samples"]["mail"]["sent"]
    sample["text"] = "Your verification code is 482913. " + "ﬃ" * 32001
    path.write_text(json.dumps(state))

    restarted = WritingStyle(data_dir)
    expected = ("Your verification code is [code removed]. " + "ffi" * 32001)[:32000]
    assert restarted.count("mail") == 1
    assert json.loads(path.read_text())["samples"]["mail"]["sent"] == {**sample, "text": expected}
    stub = StubLocalModel()
    asyncio.run(restarted.train(GPUStyleModel(stub)))
    assert stub.training == [[expected[:2000]]]


def test_failed_connect_does_not_keep_or_train_on_imported_writing(settings, monkeypatch):
    data_dir = settings.server.data_dir
    style = WritingStyle(data_dir)
    write_export(settings, "mail", {"id": "sent", "text": "Previously approved.", "authored_by_you": True})
    style.connect("mail")
    style.disconnect("mail", forget=False)
    write_export(settings, "mail", {"id": "sent", "text": "Not approved.", "authored_by_you": True},
                 {"id": "new", "text": "Also not approved.", "authored_by_you": True})
    chat = [Writing(id="chat", text="Chat history.", authored_by_you=True)]

    def failed_save():
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(style, "_save", failed_save)
        for source in ("mail", "chat"):
            with pytest.raises(OSError):
                style.connect(source, chat if source == "chat" else ())
            assert not style.enabled(source)

    restarted = WritingStyle(data_dir)
    assert restarted.count("mail") == 1
    assert restarted.count("chat") == 0
    assert not restarted.enabled("mail")
    assert not restarted.enabled("chat")

    (data_dir / "style" / "mail.jsonl").unlink()
    style.connect("mail")
    stub = StubLocalModel()
    asyncio.run(style.train(GPUStyleModel(stub)))
    assert stub.training == [["Previously approved."]]

    style.connect("chat", chat)
    assert style.count("chat") == 1


def test_cloud_style_note_requires_consent_for_every_teaching_source(settings):
    style = WritingStyle(settings.server.data_dir)
    for source in ("mail", "notes"):
        write_export(settings, source, {"id": "own", "text": "Thanks!", "authored_by_you": True})
        style.connect(source)
    asyncio.run(style.train(GPUStyleModel(StubLocalModel())))

    privacy = Privacy(cloud="allowed", never_send=[], remembered=[])
    shares = frozenset({"mail", "messages", "notes"})
    assert style.note() == "Uses a more formal tone"
    assert style.note(cloud_shares=shares) is None
    assert style.note(cloud_shares=shares - {"messages"}, privacy=privacy) is None
    assert style.note(cloud_shares=shares - {"mail"}, privacy=privacy) is None
    assert style.note(cloud_shares=shares - {"notes"}, privacy=privacy) is None
    assert style.note(cloud_shares=shares, privacy=privacy) == "Uses a more formal tone"

    privacy.never_send = ["notes"]
    assert style.note(cloud_shares=shares, privacy=privacy) is None
    privacy.never_send = ["messages"]
    assert style.note(cloud_shares=shares, privacy=privacy) is None
    privacy.never_send = []
    privacy.cloud = "never"
    assert style.note(cloud_shares=shares, privacy=privacy) is None
    assert style.note() == "Uses a more formal tone"


def test_private_style_learning_matching_review_and_forget(settings, tmp_path, monkeypatch):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    write_export(settings, "mail",
                 {"id": "1", "text": "Sent this morning", "authored_by_you": True, "person": "contact-sam",
                  "person_label": "Sam", "thread": "first", "place": "Work"},
                 {"id": "2", "text": "Sent yesterday", "authored_by_you": True, "person": "contact-sam",
                  "person_label": "Sam", "thread": "second", "place": "Work"},
                 {"id": "3", "text": "Received copy", "authored_by_you": False})
    write_export(settings, "docs", {"id": "1", "text": "A document of my own", "authored_by_you": True})
    client = paired(settings)
    state = client.app.state.june
    stub = StubLocalModel()

    def unexpected_connection(*args, **kwargs):
        raise AssertionError("style opened a network connection instead of using the stub local GPU")

    monkeypatch.setattr("socket.create_connection", unexpected_connection)
    assert client.patch("/v1/settings/privacy", json={"cloud": "allowed"}).status_code == 200
    assert client.get("/v1/setup/style-check").status_code == 204
    assert client.post("/v1/sources/mail/connect", json={}).json()["next"] == "open_url"
    assert client.post("/v1/sources/docs/connect", json={}).json() == {"next": "done"}
    check = client.get("/v1/setup/style-check").json()
    assert check["id"] == CHECK.id and len(check["choices"]) == 2
    answer = f"/v1/setup/style-check/{check['id']}"
    assert client.post("/v1/setup/style-check/unknown", json={"choice_id": "a"}).status_code == 404
    assert client.post(answer, json={"choice_id": "unknown"}).status_code == 422
    assert client.post(answer, json={"choice_id": "b"}).status_code == 204
    assert client.post(answer, json={"choice_id": "b"}).status_code == 204
    assert client.post(answer, json={"choice_id": "a"}).status_code == 409
    assert client.get("/v1/setup/style-check").status_code == 204

    asyncio.run(state.style.train(GPUStyleModel(stub)))
    assert sorted({text for batch in stub.training for text in batch}) == [
        "A document of my own", "Sent this morning", "Sent yesterday",
    ]
    assert stub.evaluations == [{"style": ["Uses a more formal tone"], "choices": check["choices"]}]

    draft = Draft(id="drf_test", kind="email", to=["CONTACT-SAM"], text="A reply", updated_at=clock.now(),
                  style_thread="first", style_place="Work")
    state.drafts = Drafts([draft], state.proposals)
    path = "/v1/drafts/drf_test"
    assert client.get(path).json()["style_note"] == "Keeps it casual"
    assert "style_thread" not in client.get(path).json()
    assert client.patch(path, json={"to": ["contact-other"]}).json()["style_note"] == "Uses a more formal tone"
    assert state.style.note(place="Work") == "Uses a more formal tone"

    items = client.get("/v1/learned/style").json()
    assert "Sent this morning" not in str(items)
    general = next(item for item in items if item["scope"] == "general")
    review = f"/v1/learned/style/{general['id']}"
    assert client.post("/v1/learned/style/unknown", json={"decision": "hide"}).status_code == 404
    assert client.post(review, json={"decision": "fix", "text": " "}).status_code == 422
    assert client.post(review, json={"decision": "fix", "text": "a" * 241}).status_code == 422
    assert client.post(review, json={"decision": "hide"}).json()["status"] == "hidden"
    assert state.style.note() is None
    assert client.post(review, json={"decision": "fix", "text": "  More direct  "}).json()["text"] == "More direct"
    assert state.style.note() == "More direct"

    assert client.delete("/v1/sources/mail", params={"forget": "true"}).status_code == 204
    assert client.get("/v1/learned/style").json() == []
    assert not (settings.server.data_dir / "style" / "mail.jsonl").exists()
    assert "style_note" not in client.get(path).json()
    restored = paired(settings).app.state.june
    assert restored.style.count("mail") == 0
    assert restored.style.count("docs") == 1
    assert restored.style.items() == []
    asyncio.run(restored.style.train(GPUStyleModel(StubLocalModel())))
    assert restored.style.note() == "Keeps it casual"


def test_forget_invalidates_a_run_thats_in_flight(tmp_path):
    style = WritingStyle(tmp_path)
    style.connect("chat", [
        Writing(id="a", authored_by_you=True, text="Chat writing", place="Work"),
    ])

    class Interrupted:
        calls = 0

        async def train(self, examples):
            self.calls += 1
            style.disconnect("chat", forget=True)
            return {"length": "brief"}

    model = Interrupted()
    assert asyncio.run(style.train(model)) is False
    assert model.calls == 1
    assert style.items() == []
    style.connect("chat", [Writing(id="a", authored_by_you=True, text="Old chat writing")])
    assert style.count("chat") == 0


def test_answer_and_review_mid_run_do_not_abort_training(tmp_path):
    style = WritingStyle(tmp_path)
    style.connect("chat", [Writing(id="sample", text="My usual writing.", authored_by_you=True)])
    assert asyncio.run(style.train(GPUStyleModel(StubLocalModel())))
    existing, = style.items()

    class Model:
        async def train(self, examples):
            assert examples == ["My usual writing."]
            style.answer_check(CHECK.id, "a")
            style.review(existing.id, "fix", "My preferred style")
            return {"length": "brief"}

        async def evaluate(self, traits, check):
            assert traits == ["Short and plain", "My preferred style"]
            assert check == CHECK
            return "a"

    assert asyncio.run(style.train(Model()))
    assert style.note() == "Short and plain · My preferred style"
    assert json.loads((tmp_path / "style" / "state.json").read_text())["evaluated"] is True


def test_style_worker_retries_aborted_run_without_waiting_for_night(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    state = paired(settings).app.state.june
    state.style.connect("chat", [Writing(id="first", text="First message.", authored_by_you=True)])
    batches = []

    class Model:
        async def train(self, examples):
            batches.append(examples)
            if len(batches) == 1:
                state.style.add("chat", Writing(id="second", text="Second message.", authored_by_you=True))
            else:
                retried.set()
            return {"length": "brief"}

    async def run():
        task = asyncio.create_task(state._style_nights())
        try:
            await asyncio.wait_for(retried.wait(), timeout=2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    retried = asyncio.Event()
    state.style_model = Model()
    asyncio.run(run())
    assert batches == [["First message."], ["Second message.", "First message."]]
    assert state.style.note() == "Short and plain"


def test_style_worker_logs_error_kind_and_can_run_again(settings, tmp_path, monkeypatch, caplog):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    state = paired(settings).app.state.june
    state.style.connect("chat", [Writing(id="sample", text="A chat sample.", authored_by_you=True)])
    failed = asyncio.Event()
    trained = asyncio.Event()

    class Model:
        async def train(self, examples):
            trained.set()
            return {"length": "brief"}

    async def run():
        loop = asyncio.get_running_loop()

        def read_exports():
            if not failed.is_set():
                loop.call_soon_threadsafe(failed.set)
                raise PermissionError("private details")

        monkeypatch.setattr(state.style, "read_exports", read_exports)
        task = asyncio.create_task(state._style_nights())
        try:
            await asyncio.wait_for(failed.wait(), timeout=2)
            state._style_wake.set()
            await asyncio.wait_for(trained.wait(), timeout=2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    state.style_model = Model()
    asyncio.run(run())
    assert "Writing style run failed (PermissionError)" in caplog.text
    assert "private details" not in caplog.text
    assert state.style.note() == "Short and plain"


def test_general_style_training_keeps_samples_from_each_source(settings):
    write_export(settings, "mail", *(
        {"id": str(number), "authored_by_you": True, "text": f"Mail sample {number}"}
        for number in range(24)
    ))
    style = WritingStyle(settings.server.data_dir)
    style.connect("chat", [Writing(id="a", authored_by_you=True, text="Chat sample")])
    style.connect("mail")
    stub = StubLocalModel()
    asyncio.run(style.train(GPUStyleModel(stub)))
    (batch,) = stub.training
    assert len(batch) == 24
    assert "Chat sample" in batch
    assert "Mail sample 23" in batch
    assert "Mail sample 0" not in batch
    style.disconnect("chat", forget=True)
    assert style.items() == []


def test_disabled_writing_is_retained_but_not_used_for_training_or_notes(settings):
    style = WritingStyle(settings.server.data_dir)
    write_export(settings, "mail", {"id": "mail", "text": "Private mail sample.", "authored_by_you": True})
    style.connect("mail")
    style.connect("chat", [Writing(id="chat", text="Chat sample.", authored_by_you=True)])
    asyncio.run(style.train(GPUStyleModel(StubLocalModel())))
    assert style.note() is not None

    style.disconnect("mail", forget=False)
    assert style.count("mail") == 1
    assert style.note() is None
    stub = StubLocalModel()
    asyncio.run(style.train(GPUStyleModel(stub)))
    assert stub.training == [["Chat sample."]]
    assert style.note() == "Keeps it casual"


def test_paused_source_fix_does_not_shadow_rebuilt_style(settings):
    style = WritingStyle(settings.server.data_dir)
    write_export(settings, "mail", {"id": "mail", "text": "A sent message.", "authored_by_you": True})
    style.connect("mail")
    asyncio.run(style.train(GPUStyleModel(StubLocalModel())))
    item, = style.items()
    style.review(item.id, "fix", "My mail tone")
    assert style.note() == "My mail tone"
    style.disconnect("mail", forget=False)
    style.connect("chat", [Writing(id="chat", text="My chat writing.", authored_by_you=True)])
    style.answer_check(CHECK.id, "b")
    stub = StubLocalModel()
    asyncio.run(style.train(GPUStyleModel(stub)))

    style = WritingStyle(settings.server.data_dir)
    rebuilt, = style.items()
    assert rebuilt.id == item.id
    assert rebuilt.status == "learned"
    assert style.note() == "Keeps it casual"
    assert "Keeps it casual" in str(stub.evaluations)
    style.review(rebuilt.id, "fix", "My chat tone")
    style = WritingStyle(settings.server.data_dir)
    assert style.note() == "My chat tone"
    style.connect("mail")
    style.disconnect("chat", forget=False)
    assert style.note() == "My mail tone"
    style.disconnect("mail", forget=True)
    style.connect("chat")
    assert style.note() == "My chat tone"


def test_hide_still_applies_when_another_source_rebuilds_the_trait(settings):
    style = WritingStyle(settings.server.data_dir)
    write_export(settings, "mail", {"id": "mail", "text": "A sent message.", "authored_by_you": True})
    style.connect("mail")
    asyncio.run(style.train(GPUStyleModel(StubLocalModel())))
    item, = style.items()
    style.review(item.id, "hide", None)
    style.disconnect("mail", forget=False)
    style.connect("chat", [Writing(id="chat", text="My chat writing.", authored_by_you=True)])
    style.answer_check(CHECK.id, "b")
    stub = StubLocalModel()
    asyncio.run(style.train(GPUStyleModel(stub)))

    style = WritingStyle(settings.server.data_dir)
    hidden, = style.items()
    assert hidden.id == item.id
    assert hidden.status == "hidden"
    assert style.note() is None
    assert stub.evaluations == []
    style.review(hidden.id, "fix", "My chat tone")
    assert style.note() == "My chat tone"


def test_connecting_chat_wakes_training_and_reads_only_your_turns(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    client = paired(settings)
    state = client.app.state.june
    fields = {"created_at": clock.now(), "memory": [], "tools": [], "skills": [], "model": "local"}
    state.messages.extend([
        Message(id="msg_own", role="you", text="My local writing", **fields),
        Message(id="msg_reply", role="june", text="June's reply", **fields),
    ])
    stub = StubLocalModel()
    state.style_model = GPUStyleModel(stub)
    with client:
        assert client.post("/v1/sources/chat/connect", json={}).status_code == 200
        assert until(lambda: client.get("/v1/learned/style").json())[0]["text"] == "Keeps it casual"
        assert stub.training == [["My local writing"]]


def test_chat_learning_keeps_generated_ids_with_card_like_digits(settings, tmp_path, monkeypatch):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    client = paired(settings)
    state = client.app.state.june
    card_like = "4111" + "1" * 12
    generated = UUID(hex="abcdefab" + card_like + "abcdefab")
    monkeypatch.setattr("june_server.state.uuid4", lambda: generated)
    assert client.post("/v1/sources/chat/connect", json={}).status_code == 200
    message = state.add_your_message("My clean chat writing")

    restarted = WritingStyle(settings.server.data_dir)
    samples = json.loads((settings.server.data_dir / "style" / "state.json").read_text())["samples"]["chat"]
    assert message.id == f"msg_{generated.hex}"
    assert samples[message.id]["text"] == message.text
    stub = StubLocalModel()
    asyncio.run(restarted.train(GPUStyleModel(stub)))
    assert stub.training == [[message.text]]


def test_disconnect_without_forget_stays_off_after_restart(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    before = paired(settings)
    state = before.app.state.june
    assert before.post("/v1/sources/chat/connect", json={}).status_code == 200
    state.add_your_message("Keep what I already taught.")
    assert state.style.count("chat") == 1
    assert before.delete("/v1/sources/chat", params={"forget": "false"}).status_code == 204

    after = paired(settings)
    restarted = after.app.state.june
    sources = after.get("/v1/setup").json()["sources"]
    assert next(source for source in sources if source["id"] == "chat")["status"] == "off"
    assert not restarted.style.enabled("chat")
    restarted.add_your_message("Don't learn this.")
    assert restarted.style.count("chat") == 1


def test_restarting_with_truncated_chat_history_keeps_old_writing_samples(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml")
    state = create_app(settings).state.june
    path = settings.server.data_dir / "chat.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {"created_at": clock.now(), "memory": [], "tools": [], "skills": [], "model": "local"}
    with path.open("w", encoding="utf-8") as log:
        for number in range(1, state.MOST_CHAT_KEPT + 3):
            message = Message(id=f"msg_{number:04d}", role="you", text=f"Turn {number}", **fields)
            log.write(message.model_dump_json() + "\n")

    before = paired(settings)
    assert before.post("/v1/sources/chat/connect", json={}).status_code == 200
    restarted = create_app(settings).state.june
    assert restarted.style.count("chat") == state.MOST_CHAT_KEPT
    latest = restarted.add_your_message("My latest writing")
    assert latest.id not in {message.id for message in restarted.messages[:-1]}
    assert restarted.style.count("chat") == state.MOST_CHAT_KEPT + 1


def test_first_draft_approval_records_one_nightly_score(settings, tmp_path):
    settings = replace(settings, source=tmp_path / "june.local.toml", sample_delay=0)
    with paired(settings) as client:
        state = client.app.state.june
        draft = Draft(id="drf_test", kind="message", text="abcd", updated_at=clock.now())
        state.drafts = Drafts([draft], state.proposals)
        path = "/v1/drafts/drf_test"

        def propose():
            return client.post(f"{path}/send").json()

        def decide(proposal, decision):
            return client.post(f"/v1/proposals/{proposal['id']}", json={
                "decision": decision, "revision": proposal["revision"],
            })

        def score():
            nights = client.get("/v1/learned/nights").json()
            return next((night.get("draft_edit_score") for night in nights if night["date"] == str(clock.today())), None)

        original = propose()
        assert client.patch(path, json={"text": "xbcd"}).status_code == 200
        assert decide(original, "approve").status_code == 409
        assert decide(propose(), "deny").status_code == 200
        assert score() is None
        approved = propose()
        assert decide(approved, "approve").json()["status"] == "approved"
        assert decide(approved, "approve").status_code == 200
        assert client.patch(path, json={"text": "dddd"}).status_code == 200
        assert decide(propose(), "approve").status_code == 200
        assert score() == {"percent": 25, "drafts": 1}
    assert paired(settings).get("/v1/learned/nights").json()[-1]["draft_edit_score"] == {"percent": 25, "drafts": 1}


def test_draft_score_save_error_does_not_fail_approval(settings, monkeypatch, caplog):
    client = paired(settings)
    state = client.app.state.june
    draft = Draft(id="drf_test", kind="message", text="My draft.", updated_at=clock.now())
    state.drafts = Drafts([draft], state.proposals)
    proposal = client.post("/v1/drafts/drf_test/send").json()

    def cannot_save():
        raise OSError("private details")

    monkeypatch.setattr(state.style, "_save", cannot_save)
    response = client.post(f"/v1/proposals/{proposal['id']}", json={
        "decision": "approve", "revision": proposal["revision"],
    })
    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    assert "Could not save draft edit score (OSError)" in caplog.text
    assert "private details" not in caplog.text


def test_edit_distance_is_normalized_by_the_longer_body():
    assert edit_fraction("kitten", "sitting") == 3 / 7
    assert edit_fraction("same", "same") == 0
    assert edit_fraction("", "new text") == 1
