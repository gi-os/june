"""The box: ``june models``, the model list, the one-machine choice in ``june setup`` and the status fields
(contract 0.11, "The box"). Models come from a fake model server. Nothing is downloaded or installed."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import sys
import tomllib
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY

import pytest
from fastapi.testclient import TestClient

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))

import contract  # noqa: E402
from conftest import PAIR_CODE  # noqa: E402
from fake_model_server import model_server  # noqa: E402
from helpers import ok  # noqa: E402
from june_server import brain, catalog, clock, modelctl, probe  # noqa: E402
from june_server.app import create_app  # noqa: E402
from june_server.cli import june  # noqa: E402
from june_server.config import GpuSettings, MacSettings  # noqa: E402
from june_server import home  # noqa: E402
from test_setup_wizard import FakeService, Script, clean_environment, known_code, run_wizard, running_june, serve, setup  # noqa: E402,F401 (fixtures)

LISTED = ["gpt-oss-20b", "mystery-7b"]
GPU = "http://203.0.113.7:9931/v1"  # a documentation address (TEST-NET-3)


@pytest.fixture
def config(tmp_path):
    """A config that points at a model server, written where ``june models`` finds it with --config."""

    def make(url: str, main: str = "gpt-oss-20b", fast: str = "mystery-7b") -> Path:
        path = tmp_path / "june" / "config" / "june.local.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'[server]\ndata_dir = "{tmp_path / "data"}"\n\n[machines.gpu]\nbase_url = "{url}"\nmain_model = "{main}"\nfast_model = "{fast}"\n\n[you]\nname = "Sam"\n'
        )
        return path

    return make


class Out:
    def __init__(self):
        self.lines: list[str] = []

    def __call__(self, text: str = "") -> None:
        self.lines.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def command(config_path: Path, *args) -> tuple[int, str]:
    out = Out()
    code = modelctl.run(["--config", str(config_path), *args], say=out, ask=lambda prompt: "n")
    return code, out.text


# --- the model file and the docs agree -------------------------------------------------------------------


def test_the_model_file_loads_and_each_estimate_adds_up():
    models = catalog.load()
    assert len(models.entries) >= 7 and models.context_tokens == 65536
    for entry in models.entries:
        assert entry.license in models.open_licenses  # every model on the list is an open one
        if entry.size_gb is None:
            assert entry.least_memory_gb is None and entry.kv_kb_per_token is None and entry.llamacpp is None
            continue
        cache = entry.kv_kb_per_token * 1024 * models.context_tokens / 1e9
        assert math.ceil(entry.size_gb + cache + models.overhead_gb) == entry.least_memory_gb, entry.id


def test_the_docs_table_says_what_the_model_file_says():
    models = catalog.load()
    rows = [line for line in (SERVER / "docs" / "models.md").read_text().splitlines() if line.startswith("| [") and "huggingface.co" in line]
    assert len(rows) == len(models.entries)
    for row in rows:
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        entry = models.find(catalog.CARD_LINK.search(cells[0]).group(1))
        assert entry is not None, cells[0]
        assert cells[1] == entry.license
        if entry.size_gb is None:
            assert "Not checked" in cells[2] and "Not checked" in cells[3]
        else:
            assert f"{entry.size_gb:g} GB" in cells[2] and cells[3] == f"{entry.least_memory_gb:g} GB"
            assert entry.llamacpp.split(":")[0] in cells[-1]  # the run-it line names the same repo


def test_the_wheel_carries_the_model_file_and_the_bakeoff():
    wheel = tomllib.loads((SERVER / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert wheel["docs/models.json"] == "june_server/models_data.json"
    for source in wheel:
        assert (SERVER / source).is_file()


def test_the_docker_image_has_every_file_the_wheel_packages():
    """The image copies only some folders before `uv sync`; a missing force-include file breaks the build."""
    wheel = tomllib.loads((SERVER / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    copies = [line.split()[1:-1] for line in (SERVER / "Dockerfile").read_text().splitlines() if line.startswith("COPY ")]
    copied = {f"{Path(source).parent}/{Path(source).name}".removeprefix("./") for sources in copies for source in sources}
    ignored = [line.strip() for line in (SERVER / ".dockerignore").read_text().splitlines() if line.strip() and not line.startswith("#")]
    for source in wheel:
        assert source in copied, f"the Dockerfile does not COPY {source}"
        assert f"!{source}" in ignored or not any(source.startswith(rule.rstrip("*/")) for rule in ignored if not rule.startswith("!")), (
            f".dockerignore drops {source}"
        )


def test_a_damaged_model_file_is_named(tmp_path):
    bad = tmp_path / "models.json"
    bad.write_text("{}")
    with pytest.raises(catalog.CatalogError, match="not a model list"):
        catalog.load(bad)
    with pytest.raises(catalog.CatalogError, match="missing"):
        catalog.load(tmp_path / "none.json")


def test_names_are_matched_loosely():
    models = catalog.load()
    for name in ("gpt-oss-20b", "openai/gpt-oss-20b", "GPT-OSS-20B", "ggml-org/gpt-oss-20b-GGUF", "gpt-oss-20b-GGUF:MXFP4"):
        assert models.find(name).id == "gpt-oss-20b", name
    assert models.find("some-other-model") is None


# --- memory and what fits ------------------------------------------------------------------------------


def test_memory_is_read_on_linux_and_on_a_mac(tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       124000000 kB\nMemFree: 1 kB\n")
    assert catalog.memory_gb("linux", meminfo) == pytest.approx(127.0, abs=0.1)
    monkeypatch.setattr(catalog.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="68719476736\n"))
    assert catalog.memory_gb("darwin") == 68.7
    assert catalog.memory_gb("linux", tmp_path / "missing") is None


@pytest.mark.parametrize(
    "total, expected",
    [
        (128, {"gpt-oss-20b": "fits", "gpt-oss-120b": "fits"}),
        (64, {"gpt-oss-20b": "fits", "gpt-oss-120b": "too big", "qwen3-30b-a3b": "fits"}),
        (24, {"gpt-oss-20b": "tight", "qwen3-30b-a3b": "too big"}),
        (None, {"gpt-oss-20b": "unknown"}),
    ],
)
def test_what_fits(total, expected):
    models = catalog.load()
    for name, verdict in expected.items():
        assert catalog.fit(models.find(name), total, models) == verdict, (name, total)
    assert catalog.fit(models.find("qwen3-4b-instruct-2507"), 128, models) == "unknown"  # no checked download, so no number


def test_a_new_machine_starts_with_the_biggest_model_that_fits_and_a_context_to_match():
    models = catalog.load()
    assert catalog.where_to_start(128, models).id == "gpt-oss-120b"
    assert catalog.where_to_start(64, models).id == "gpt-oss-20b"
    assert catalog.where_to_start(24, models) is None
    assert catalog.where_to_start(None, models) is None
    twenty = models.find("gpt-oss-20b")
    assert catalog.context_for(twenty, 64, models) == (131072, 2)
    tokens, slots = catalog.context_for(twenty, 26, models)  # 3.9 GB spare for the cache
    assert slots == 2 and tokens % 4096 == 0 and 65536 <= tokens < 131072
    assert catalog.context_for(twenty, 24.5, models)[1] == 1  # room for one chat only
    assert catalog.context_for(twenty, 21, models) is None  # not even one chat
    line = catalog.llama_command(twenty, context=65536, slots=2)
    assert line.startswith("llama-server -hf ggml-org/gpt-oss-20b-GGUF --alias gpt-oss-20b --jinja -c 65536 -np 2") and "--host 127.0.0.1" in line


# --- june models list ----------------------------------------------------------------------------------


def test_list_shows_the_runtime_the_config_and_the_licenses(config, monkeypatch):
    monkeypatch.setattr(modelctl, "memory_gb", lambda: 64.0)
    with model_server(lambda body: "hi", models=LISTED) as fake:
        code, out = command(config(fake.url), "list")
    assert code == 0
    assert "answers with 2 models" in out and "Memory: 64 GB" in out
    names = {*LISTED, "gpt-oss-120b", "qwen3-30b-a3b"}
    rows = {line.split()[0]: line for line in out.splitlines() if line.split() and line.split()[0] in names}
    twenty = rows["gpt-oss-20b"]
    assert "yes" in twenty and "main" in twenty and "Apache-2.0" in twenty and "12.1 GB" in twenty and "fits" in twenty
    assert "fast" in rows["mystery-7b"] and "unknown" in rows["mystery-7b"]  # not on June's list: no license is guessed
    assert "too big" in rows["gpt-oss-120b"] and " no " in rows["gpt-oss-120b"]  # known, but the runtime does not have it


def test_list_says_so_when_the_runtime_is_down_or_not_set(config, tmp_path, monkeypatch):
    monkeypatch.setattr(modelctl, "memory_gb", lambda: None)
    code, out = command(config("http://127.0.0.1:9/v1"), "list")
    assert code == 0 and "does not answer" in out and "could not be read" in out
    empty = tmp_path / "empty.toml"
    empty.write_text("[you]\nname = 'Sam'\n")
    out = Out()
    assert modelctl.run(["--config", str(empty), "list"], say=out) == 0 and "not set in the config" in out.text
    assert modelctl.run(["--config", str(tmp_path / "none.toml"), "list"], say=out) == 1  # no config at all


# --- june models use -----------------------------------------------------------------------------------


def test_use_checks_a_chat_then_writes_the_config_the_way_setup_does(config):
    with model_server(lambda body: "Hello.", models=LISTED) as fake:
        path = config(fake.url, main="old-model", fast="old-model")
        code, out = command(path, "use", "gpt-oss-20b")
        assert code == 0 and "main model is now gpt-oss-20b" in out and "june restart" in out
        code, out = command(path, "use", "mystery-7b", "--fast")
        assert code == 0 and "fast model is now mystery-7b" in out
    saved = tomllib.loads(path.read_text())
    assert saved["machines"]["gpu"] == {"base_url": fake.url, "main_model": "gpt-oss-20b", "fast_model": "mystery-7b"}
    assert saved["you"] == {"name": "Sam"}  # nothing else changed
    assert [r["model"] for r in fake.requests] == ["gpt-oss-20b", "mystery-7b"]  # it asked each model for a real answer


def test_use_writes_nothing_when_the_model_is_missing_or_does_not_answer(config, capsys):
    with model_server(lambda body: "Hello.", models=LISTED) as fake:
        path = config(fake.url)
        before = path.read_text()
        assert command(path, "use", "not-here")[0] == 1
        assert "does not have not-here. It has: gpt-oss-20b, mystery-7b" in capsys.readouterr().err

        async def broken(url, model):
            raise brain.ModelError("it fell over")

        with pytest.raises(modelctl.Problem, match="did not answer a chat with gpt-oss-20b: it fell over"):
            modelctl.use_model(home.load_view(path), "gpt-oss-20b", False, Out(), hello=broken)
    assert path.read_text() == before
    assert command(config("http://127.0.0.1:9/v1"), "use", "x")[0] == 1
    assert "does not answer" in capsys.readouterr().err


# --- june models test ----------------------------------------------------------------------------------


def slow_words(body):
    return {"content": "Maya's birthday is on the fourteenth of March, I think.", "slow": 0.01}


def test_test_prints_the_numbers_and_saves_them(config, tmp_path):
    with model_server(slow_words, models=LISTED) as fake:
        code, out = command(config(fake.url), "test", "gpt-oss-20b")
    assert code == 0
    assert "Running 5 of June's tool tasks on 1 model" in out
    assert "valid tool calls   none made" in out  # this model never asked for a tool
    assert "tasks done         " in out and "seconds" in out and "words per second" in out
    saved = sorted((tmp_path / "data" / probe.BAKEOFF_FOLDER).glob("test-*.json"))
    assert len(saved) == 1
    report = json.loads(saved[0].read_text())
    assert report["quick"] is True and report["models"][0]["model"] == "gpt-oss-20b" and report["models"][0]["summary"]["tasks"] == 5
    assert fake.requests[0]["model"] == "gpt-oss-20b"


def test_test_defaults_to_the_main_and_fast_models_and_checks_the_names(config):
    with model_server(slow_words, models=LISTED) as fake:
        path = config(fake.url, main="gpt-oss-20b", fast="mystery-7b")
        code, out = command(path, "test")
        assert code == 0 and "on 2 models" in out and out.count("valid tool calls") == 2
        assert command(path, "test", "nope")[0] == 1


def test_a_full_test_gives_the_status_a_speed(config, tmp_path):
    with model_server(slow_words, models=LISTED) as fake:
        assert command(config(fake.url), "test", "--full", "gpt-oss-20b")[0] == 0
    found = probe.speeds(tmp_path / "data", clock.today())
    speed = found["gpt-oss-20b"]
    assert speed.tasks_tried == 14 and speed.days == probe.SPEED_DAYS and speed.first_word_s >= 0  # the bake-off's tasks, talk-to-you included
    assert "mystery-7b" not in found
    # the quick set alone (5 tasks) is not enough to show a speed
    quick = tmp_path / "other"
    (quick / probe.BAKEOFF_FOLDER).mkdir(parents=True)
    (quick / probe.BAKEOFF_FOLDER / "a.json").write_text(
        json.dumps({"date": clock.today().isoformat(), "models": [{"model": "m", "summary": {"finished": 3, "tasks": 5, "seconds_to_first_word": 1.0}}]})
    )
    assert probe.speeds(quick, clock.today()) == {}


def test_speed_comes_from_the_last_days_of_both_kinds_of_result(tmp_path):
    today = clock.today()

    def write(folder, name, day, models, nightly):
        path = tmp_path / folder / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"date": day.isoformat(), "bakeoff": {"models": models}} if nightly else {"date": day.isoformat(), "models": models}
        path.write_text(json.dumps(body))

    def entry(model, done, tried, first):
        return {"model": model, "summary": {"finished": done, "tasks": tried, "seconds_to_first_word": first}}

    write("evals/nightly", "a", today - dt.timedelta(days=1), [entry("m", 10, 13, 1.0)], True)
    write("evals/nightly", "b", today, [entry("m", 12, 13, 3.0)], True)
    write("evals/bakeoff", "c", today, [entry("m", 3, 5, 2.0)], False)
    write("evals/nightly", "old", today - dt.timedelta(days=30), [entry("m", 0, 100, 99.0)], True)
    (tmp_path / "evals/nightly/broken.json").write_text("{not json")
    write("evals/nightly", "error", today, "the bake-off failed", True)  # a stage that failed leaves a message, not models
    speed = probe.speeds(tmp_path, today)["m"]
    assert (speed.tasks_done, speed.tasks_tried, speed.first_word_s, speed.days) == (25, 31, 2.0, 7)


# --- june models pull ----------------------------------------------------------------------------------


def runtime_view(config, port):
    return home.load_view(config(f"http://127.0.0.1:{port}/v1"))


class Programs:
    def __init__(self, code=0):
        self.ran, self.code = [], code

    def __call__(self, argv, **more):
        self.ran.append(argv)
        return SimpleNamespace(returncode=self.code)


def pull(view, name, *, answers=("n",), which=lambda name: "/usr/bin/" + name, program=None, models=None, total=64.0, **flags):
    out, asked = Out(), list(answers)
    program = program or Programs()
    code = modelctl.pull_model(
        view,
        models or catalog.load(),
        name,
        total,
        out,
        accept_license=flags.get("accept_license", False),
        yes=flags.get("yes", False),
        ask=lambda prompt: asked.pop(0),
        program=program,
        which=which,
    )
    return code, out.text, program


def test_pull_with_lemonade_shows_size_asks_then_runs_the_runtime_command(config):
    view = runtime_view(config, 13305)
    code, out, program = pull(view, "gpt-oss-20b", answers=["n"])
    assert code == 0 and "12.1 GB" in out and "Apache-2.0" in out and "18 GB" in out and "Nothing was downloaded" in out
    assert program.ran == []
    code, out, program = pull(view, "gpt-oss-20b", answers=["y"])
    assert program.ran == [["lemonade", "pull", "ggml-org/gpt-oss-20b-GGUF:MXFP4"]] and "june models use" in out
    _, _, program = pull(view, "qwen3-30b-a3b", yes=True, answers=[])  # --yes does not ask
    assert program.ran == [["lemonade", "pull", "Qwen/Qwen3-30B-A3B-GGUF:Q4_K_M"]]
    with pytest.raises(modelctl.Problem, match="stopped with code 3"):
        pull(view, "gpt-oss-20b", yes=True, program=Programs(code=3))


def test_pull_without_the_lemonade_program_prints_the_command(config):
    code, out, program = pull(runtime_view(config, 13305), "gpt-oss-20b", which=lambda name: None)
    assert code == 0 and "lemonade pull ggml-org/gpt-oss-20b-GGUF:MXFP4" in out and program.ran == []


def test_pull_for_lemonade_on_another_computer_prints_the_command_even_with_the_program_here(config):
    for address in ("http://model-box.example:13305/v1", "http://203.0.113.7:13305/v1"):
        view = home.load_view(config(address))
        code, out, program = pull(view, "gpt-oss-20b", yes=True)  # the lemonade program exists here, but is not the one June uses
        assert code == 0 and program.ran == []
        assert "another computer" in out and "lemonade pull ggml-org/gpt-oss-20b-GGUF:MXFP4" in out
    for address in ("http://localhost:13305/v1", "http://[::1]:13305/v1"):
        _, _, program = pull(home.load_view(config(address)), "gpt-oss-20b", yes=True)
        assert program.ran == [["lemonade", "pull", "ggml-org/gpt-oss-20b-GGUF:MXFP4"]]


def test_an_address_on_this_computers_own_network_card_counts_as_this_computer(config, monkeypatch):
    """The setup step lets the owner type the machine's own LAN address; a real LAN address cannot be used in a test,
    so the bind check answers for a documentation address."""
    owned = {"203.0.113.7"}

    class FakeSocket:
        def __init__(self, family, kind):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *problem):
            return False

        def bind(self, address):
            if address[0] not in owned:
                raise OSError("Cannot assign requested address")

    monkeypatch.setattr(modelctl.socket, "socket", FakeSocket)
    _, _, program = pull(home.load_view(config("http://203.0.113.7:13305/v1")), "gpt-oss-20b", yes=True)
    assert program.ran == [["lemonade", "pull", "ggml-org/gpt-oss-20b-GGUF:MXFP4"]]  # its own address: run it here
    owned.clear()  # the same address on a computer that does not own it
    code, out, program = pull(home.load_view(config("http://203.0.113.7:13305/v1")), "gpt-oss-20b", yes=True)
    assert program.ran == [] and "another computer" in out  # someone else's address: print the command


def test_pull_with_llama_server_prints_the_exact_command_sized_to_the_memory(config):
    view = runtime_view(config, 9931)
    code, out, program = pull(view, "gpt-oss-20b", total=64.0)
    assert code == 0 and program.ran == []  # llama-server fetches the model when it starts: nothing to run here
    assert "llama-server -hf ggml-org/gpt-oss-20b-GGUF --alias gpt-oss-20b --jinja -c 131072 -np 2" in out and "--host 127.0.0.1" in out
    _, out, _ = pull(view, "gpt-oss-20b", total=26.0)
    assert "-np 2" in out and "-c 131072" not in out


def test_pull_cannot_fetch_for_lm_studio(config):
    code, out, program = pull(runtime_view(config, 1234), "gpt-oss-20b")
    assert code == 0 and "cannot fetch models for LM Studio" in out and program.ran == []


def test_pull_refuses_a_license_that_is_not_on_the_open_list(config, tmp_path):
    view = runtime_view(config, 13305)
    table = json.loads(catalog.CHECKOUT.read_text())
    table["models"][0]["license"] = "gemma"  # a license of Google's own, not on the list
    changed = tmp_path / "models.json"
    changed.write_text(json.dumps(table))
    models = catalog.load(changed)
    with pytest.raises(modelctl.Problem, match="license gemma, and the license is not on June's list of open ones"):
        pull(view, "gpt-oss-20b", models=models, yes=True)
    code, out, program = pull(view, "gpt-oss-20b", models=models, yes=True, accept_license=True)  # the owner read it and says so
    assert code == 0 and program.ran


def test_pull_refuses_a_model_it_knows_nothing_about_unless_told(config):
    view = runtime_view(config, 13305)
    with pytest.raises(modelctl.Problem, match="does not know a model called nonsense"):
        pull(view, "nonsense")
    with pytest.raises(modelctl.Problem, match="does not know the license of someone/new-model"):
        pull(view, "someone/new-model", yes=True)
    code, out, program = pull(view, "someone/new-model", yes=True, accept_license=True)
    assert program.ran == [["lemonade", "pull", "someone/new-model"]] and "license unknown" in out
    with pytest.raises(modelctl.Problem, match="No download of qwen3-4b-instruct-2507 that June has checked"):
        pull(view, "qwen3-4b-instruct-2507")  # an open license, but no GGUF was checked


def test_the_june_command_runs_models(config, capsys):
    with model_server(lambda body: "hi", models=LISTED) as fake:
        path = config(fake.url)
        june(["models", "--config", str(path), "list"])
    assert "gpt-oss-20b" in capsys.readouterr().out
    with pytest.raises(SystemExit) as stopped:
        june(["models", "--config", str(path.with_name("none.toml")), "list"])
    assert stopped.value.code == 1


# --- june setup: one machine ---------------------------------------------------------------------------


def test_setup_for_one_machine_uses_loopback_a_context_for_the_memory_and_says_what_is_slow(setup, running_june, serve, monkeypatch):
    monkeypatch.setattr(catalog, "memory_gb", lambda: 128.0)
    listed = [{"id": name, "model": name, "object": "model"} for name in ("gpt-oss-120b", "gpt-oss-20b")]

    def answer(method, path, headers, body):
        return (200, {"object": "list", "data": listed}) if path == "/v1/models" else (404, {})

    models = serve(answer)
    # data, name, brain (3: this computer), runtime (llama.cpp), address, main (Enter), fast (2), phone access, background
    script = Script(["", "", "3", "", f"{models.url}/v1", "", "2", "", ""])
    setup.pair_when_asked(script)
    assert run_wizard(setup, script, FakeService()) == 0
    out = script.out
    assert "This computer has 128 GB of memory." in out
    assert "A good model to start with here: gpt-oss-120b (Apache-2.0, about 63.4 GB)." in out
    assert "llama-server -hf ggml-org/gpt-oss-120b-GGUF --alias gpt-oss-120b --jinja -c 131072 -np 2" in out and "--host 127.0.0.1" in out
    assert "What will be slow" in out and "june models test" in out
    gpu = setup.toml()["machines"]["gpu"]
    assert gpu == {"base_url": f"{models.url}/v1", "main_model": "gpt-oss-120b", "fast_model": "gpt-oss-20b"}  # Enter took the one it suggested


def test_one_machine_saves_loopback_even_when_the_server_is_not_running_yet(setup, running_june, monkeypatch):
    monkeypatch.setattr(catalog, "memory_gb", lambda: 64.0)
    # data, name, brain (3), runtime (llama.cpp), address (nothing there), no retry, phone access, no background
    script = Script(["", "", "3", "", "http://127.0.0.1:9/v1", "n", "", "n"])
    run_wizard(setup, script, FakeService())
    assert "A good model to start with here: gpt-oss-20b" in script.out
    assert "-np 2" in script.out and "Could not reach the model server at http://127.0.0.1:9/v1." in script.out
    config = setup.toml()
    assert config["brain"] == {"provider": "local"}
    assert config["machines"]["gpu"] == {"base_url": "http://127.0.0.1:9/v1", "main_model": "gpt-oss-20b", "fast_model": "gpt-oss-20b"}
    assert "June cannot think until the model server runs" in script.out


def test_one_machine_that_is_too_small_says_so_and_saves_nothing(setup, running_june, monkeypatch):
    monkeypatch.setattr(catalog, "memory_gb", lambda: 16.0)
    script = Script(["", "", "3", "", "http://127.0.0.1:9/v1", "n", "", "n"])
    run_wizard(setup, script, FakeService())
    assert "None of the models on June's list fits here" in script.out
    assert "machines" not in setup.toml()


def test_the_default_address_of_each_open_runtime_is_a_loopback_one():
    from june_server import wizard

    for runtime in wizard.OPEN_RUNTIMES:
        assert runtime.url.replace("localhost", "127.0.0.1").startswith("http://127.0.0.1:")


# --- /status: asleep, since, fix, role, speed ----------------------------------------------------------


def probes_for(settings, tmp_path, **changes):
    return probe.Probes(dataclasses.replace(settings, source=tmp_path / "june.local.toml", **changes))


def machine(status, role):
    return next(m for m in status.machines if m.role == role)


def last_answered(tmp_path, role, minutes_ago, where=None):
    when = clock.now() - dt.timedelta(minutes=minutes_ago)
    (tmp_path / "data").mkdir(exist_ok=True)
    where = where or {"mac": "mac", "gpu": GPU}[role]
    (tmp_path / "data" / probe.SEEN_FILE).write_text(json.dumps({role: {where: when.isoformat()}}))
    return when


def test_a_mac_that_went_quiet_is_asleep_with_a_line_that_says_what_to_do(settings, tmp_path, monkeypatch):
    when = last_answered(tmp_path, "mac", 10)
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "silent")
    mac = machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="mac")).status("1"), "mac")
    assert (mac.online, mac.asleep, mac.since) == (False, True, when.isoformat())
    assert mac.fix == "Your Mac is asleep. Open it, or turn off sleep in Energy settings."


def test_a_machine_that_refuses_is_down_not_asleep(settings, tmp_path, monkeypatch):
    last_answered(tmp_path, "mac", 10)
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "refused")  # awake, nothing listening
    mac = machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="mac")).status("1"), "mac")
    assert (mac.online, mac.asleep, mac.since, mac.fix) == (False, None, None, None)


@pytest.mark.parametrize("minutes_ago", [0.5, 60 * 24 * 15])  # a blip, and gone for over two weeks
def test_a_machine_is_not_asleep_for_a_blip_or_when_it_has_long_been_gone(settings, tmp_path, monkeypatch, minutes_ago):
    last_answered(tmp_path, "mac", minutes_ago)
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "silent")
    assert machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="mac")).status("1"), "mac").asleep is None


def test_a_machine_never_seen_up_is_not_called_asleep_and_an_online_one_has_no_sleep_fields(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "silent")
    assert machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="mac")).status("1"), "mac").asleep is None  # nothing says it was awake
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "up")
    mac = machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="mac")).status("1"), "mac")
    assert mac.online and mac.asleep is None and mac.since is None and mac.fix is None
    assert "mac" in json.loads((tmp_path / "data" / probe.SEEN_FILE).read_text())  # remembered for after a restart


def test_the_model_computer_is_asleep_when_its_server_goes_silent(settings, tmp_path, monkeypatch):
    last_answered(tmp_path, "gpu", 30)
    gpu_settings = GpuSettings(base_url=GPU)
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("down", quiet=True))
    gpu = machine(probes_for(settings, tmp_path, gpu=gpu_settings).status("1"), "gpu")
    assert gpu.asleep is True and "asleep" in gpu.fix
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("down"))
    assert machine(probes_for(settings, tmp_path, gpu=gpu_settings).status("1"), "gpu").asleep is None


def test_a_new_model_computer_is_not_asleep_on_the_old_ones_last_answer(settings, tmp_path, monkeypatch):
    """The config points at another box: until it answers, the old box's answer says nothing about it."""
    monkeypatch.setattr(probe, "QUIET_BEFORE_ASLEEP", 0.0)
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("up", ["main-model"]))
    probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU)).status("1")  # the old box answers; it's kept
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("down", quiet=True))
    other = machine(probes_for(settings, tmp_path, gpu=GpuSettings(base_url="http://203.0.113.7:9932/v1")).status("1"), "gpu")
    assert (other.online, other.asleep, other.since, other.fix) == (False, None, None, None)
    same = machine(probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU + "/")).status("1"), "gpu")
    assert same.asleep is True and "asleep" in same.fix  # the same box, written with a slash at the end


def test_going_back_to_the_old_model_computer_finds_its_last_answer(settings, tmp_path, monkeypatch):
    """A Mac answer written while the config named another box keeps the first box's answer for when it comes back."""
    monkeypatch.setattr(probe, "QUIET_BEFORE_ASLEEP", 0.0)
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("up", ["main-model"]))
    probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU)).status("1")
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("down", quiet=True))
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "up")
    probes_for(settings, tmp_path, gpu=GpuSettings(base_url="http://203.0.113.7:9932/v1"), mac=MacSettings(ssh_host="mac")).status("1")
    back = machine(probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU)).status("1"), "gpu")
    assert back.asleep is True and "asleep" in back.fix


def test_a_user_name_in_the_ssh_host_is_the_same_mac(settings, tmp_path, monkeypatch):
    when = last_answered(tmp_path, "mac", 10)  # kept for "mac"
    monkeypatch.setattr(probe, "reach", lambda *a, **k: "silent")
    mac = machine(probes_for(settings, tmp_path, mac=MacSettings(ssh_host="owner@mac")).status("1"), "mac")
    assert (mac.asleep, mac.since) == (True, when.isoformat())  # reach() drops the user name too


def test_the_kept_answers_are_only_for_the_owner_to_read(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("up", ["main-model"]))
    probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU)).status("1")
    kept = tmp_path / "data" / probe.SEEN_FILE
    assert kept.stat().st_mode & 0o777 == 0o600 and json.loads(kept.read_text())["gpu"] == {GPU: ANY}


def test_a_file_from_before_addresses_were_kept_counts_for_nothing(settings, tmp_path, monkeypatch):
    when = clock.now() - dt.timedelta(minutes=30)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / probe.SEEN_FILE).write_text(json.dumps({"gpu": when.isoformat()}))
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("down", quiet=True))
    assert machine(probes_for(settings, tmp_path, gpu=GpuSettings(base_url=GPU)).status("1"), "gpu").asleep is None


def test_a_refused_connection_is_not_silence_and_a_timeout_is(monkeypatch):
    assert probe.look_at("http://127.0.0.1:9/v1", timeout=1).quiet is False  # nothing listens: the machine itself answered
    assert probe.reach("127.0.0.1", 9, timeout=1) == "refused"

    def times_out(*args, **kwargs):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(probe.urllib.request, "urlopen", times_out)
    assert probe.look_at("http://203.0.113.7:9931/v1").quiet is True


def test_status_gives_each_model_a_role_and_the_speed_from_the_last_bakeoff(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    folder = tmp_path / "data" / probe.NIGHTLY_FOLDER
    folder.mkdir(parents=True)
    summary = {"finished": 41, "tasks": 44, "seconds_to_first_word": 1.4}
    (folder / "today.json").write_text(json.dumps({"date": clock.today().isoformat(), "bakeoff": {"models": [{"model": "gpt-oss-120b", "summary": summary}]}}))
    monkeypatch.setattr(probe, "look_at", lambda *a, **k: probe.Seen("up", ["gpt-oss-120b", "qwen3-30b-a3b"]))
    configured = dataclasses.replace(settings, source=tmp_path / "june.local.toml", gpu=GpuSettings(base_url="http://203.0.113.7:9931/v1"))
    with TestClient(create_app(configured), client=("127.0.0.1", 50000)) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
        body = ok(client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}), contract.STATUS)
    models = {m["id"]: m for m in body["models"]}
    assert models["gpt-oss-120b"]["role"] == "main" and models["qwen3-30b-a3b"]["role"] == "fast"
    assert models["gpt-oss-120b"]["speed"] == {"first_word_s": 1.4, "tasks_done": 41, "tasks_tried": 44, "days": 7}
    assert "speed" not in models["qwen3-30b-a3b"]  # no result for it yet: left out, not null
    assert "role" not in models["claude-opus-5-5"] and "asleep" not in body["machines"][0]
