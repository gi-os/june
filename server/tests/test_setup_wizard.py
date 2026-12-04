"""`june setup`, `june doctor`, the background service and the one-line install.

The wizard is driven with scripted answers and a throwaway folder. Claude and the
local model server are small fake HTTP servers, like the one in test_local_model.py.
Nothing here touches the real launchd or systemd, the real keyboard or the internet.
"""

from __future__ import annotations

import ipaddress
import json
import plistlib
import stat
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import dataclasses

from conftest import PAIR_CODE
from helpers import TAILSCALE_FIRST
from june_server import devices
from june_server.devices import Devices
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from june_server import checks, control, doctor, home, tomlwrite, wizard
from june_server.checks import Tools, Verdict
from june_server.config import CheckinSettings, WorkerSettings, claude_key, load_settings
from june_server.pair_page import PLAIN_HTTP_NOTE
from test_chat import send
from test_claude import sent_key
from test_real_server import frozen, start  # noqa: F401 (fixture)
from june_server.cli import june, main
from june_server.service import LABEL, UNIT, LaunchAgent, SystemdUser, job_for

# A made-up key. It must never show up in anything the wizard or the doctor prints.
KEY = "test-" + "key-wxyz1234"
OTHER_KEY = "test-" + "key-qrst5678"
REPO = Path(__file__).resolve().parents[2]
PHONE = "203.0.113.7"  # an address reserved for documentation


# --- stand-ins ------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "JUNE_CONFIG", "JUNE_SOUL", "PLAYWRIGHT_BROWSERS_PATH"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def serve():
    """Start a fake HTTP server. ``answer(method, path, body)`` returns ``(status, json)``."""
    servers = []

    def start(answer):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def _respond(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                seen.append(SimpleNamespace(method=method, path=self.path, headers={name.lower(): value for name, value in self.headers.items()}, body=body))
                status, payload = answer(method, self.path, self.headers, body)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802 (the name http.server wants)
                self._respond("GET")

            def do_POST(self):  # noqa: N802
                self._respond("POST")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        servers.append(server)
        return SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", port=server.server_port, requests=seen)

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def claude_api(*valid_keys):
    """A stand-in for Anthropic's API: it knows the keys it is given and nothing else."""

    def answer(method, path, headers, body):
        if headers.get("x-api-key") not in valid_keys:
            return 401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
        if method == "GET" and path.startswith("/v1/models"):
            return 200, {"data": [{"id": "claude-haiku-5-5"}], "has_more": True}
        if method == "POST" and path == "/v1/messages":
            return 200, {"type": "message", "content": [{"type": "text", "text": "H"}], "usage": {"input_tokens": 8, "output_tokens": 1}}
        return 404, {"type": "error", "error": {"type": "not_found_error", "message": "no such route"}}

    return answer


MODELS = ["alpha-70b", "beta-8b", "gamma-32b"]


def model_server(method, path, headers, body):
    """An LM Studio stand-in: it lists three models."""
    if path == "/v1/models":
        return 200, {"data": [{"id": model} for model in MODELS]}
    return 404, {}


def june_server(method, path, headers, body):
    """What a running June answers to /healthz."""
    return (200, {"ok": True}) if path == "/healthz" else (404, {})


@pytest.fixture
def claude(serve, monkeypatch):
    fake = serve(claude_api(KEY, OTHER_KEY))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    return fake


@pytest.fixture(autouse=True)
def no_real_tailscale(tmp_path, monkeypatch):
    """The wizard looks for Tailscale on PATH (a test gives it a fake `which`) and in the Mac app. A test must
    never reach a real one, whatever is installed on the machine that runs it: the address would be that machine's."""
    monkeypatch.setattr(wizard, "TAILSCALE_APP", tmp_path / "no-tailscale-app" / "Tailscale")


class FakeService:
    """A background service that records what it is asked, and never runs anything."""

    def __init__(self, installed=False, running=False, works=True):
        self._installed, self._running, self.works = installed, running, works
        self.calls = []

    def installed(self):
        return self._installed

    def running(self):
        return self._running

    def install(self, job):
        self.calls.append(("install", job))
        self._installed = True
        self._running = self.works
        return self.works

    def start(self):
        self.calls.append(("start",))
        self._running = True
        return True

    def stop(self):
        self.calls.append(("stop",))
        self._running = False

    def restart(self):
        self.calls.append(("restart",))
        self._running = True
        return True

    def remove(self):
        self.calls.append(("remove",))
        existed, self._installed, self._running = self._installed, False, False
        return existed

    def note(self):
        return ""

    def log_command(self):
        return ["true"]


class Script:
    """Scripted answers for the wizard, and everything it said and asked."""

    def __init__(self, answers=(), secrets=()):
        self.answers, self.secrets = list(answers), list(secrets)
        self.lines: list[str] = []
        self.slept = 0
        self.on_sleep = None

    def ask(self, prompt):
        self.lines.append(prompt)
        if not self.answers:
            raise EOFError  # the keyboard was closed
        return self.answers.pop(0)

    def ask_secret(self, prompt):
        self.lines.append(prompt)
        if not self.secrets:
            raise EOFError
        return self.secrets.pop(0)

    def say(self, text=""):
        self.lines.append(text)

    def sleep(self, seconds):
        self.slept += 1
        if self.on_sleep:
            self.on_sleep(self.slept)

    @property
    def out(self):
        return "\n".join(self.lines)

    def tools(self, service=None, **more) -> Tools:
        values = dict(
            ask=self.ask,
            ask_secret=self.ask_secret,
            say=self.say,
            sleep=self.sleep,
            service=service,
            lan_address=lambda: PHONE,
            which=lambda name: None,
            processes=lambda: "",  # no cloudflared running, whatever this machine runs
        )
        values.update(more)
        return Tools(**values)


class Setup:
    """A June folder in a throwaway place, with its config path and data folder."""

    def __init__(self, root: Path):
        self.root = root / "june"
        self.config = self.root / "config" / "june.local.toml"
        self.data = self.root / "data"

    def seed(self, text: str) -> None:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text)

    def toml(self) -> dict:
        return tomllib.loads(self.config.read_text())

    def pairing_code(self, code=PAIR_CODE) -> None:
        """What a running server leaves for ``june pair``."""
        home.write_private(self.data / home.PAIRING_CODE_FILE, code + "\n")

    def pair_when_asked(self, script: Script, name="Test phone", after=1) -> None:
        """Make a phone pair the ``after``th time the wizard waits."""

        def pair(count):
            if count == after:
                (self.data / "devices.json").write_text(json.dumps({"token-hash": {"device_name": name, "paired_at": "2026-12-01T10:00:00-05:00"}}))

        script.on_sleep = pair


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path)


@pytest.fixture(autouse=True)
def known_code(monkeypatch):
    """Every pairing window `june pair` opens gets this code, so the output can be checked."""
    monkeypatch.setattr("june_server.devices._new_code", lambda: PAIR_CODE)


@pytest.fixture
def running_june(serve, setup):
    """A fake June answering /healthz, and a config that points at it."""
    fake = serve(june_server)
    setup.seed(f'[server]\nhost = "0.0.0.0"\nport = {fake.port}\n')
    return fake


def run_wizard(setup, script, service=None, **more):
    return wizard.run(["--config", str(setup.config)], script.tools(service, **more))


FIRST_RUN = ["", "Sam", "", "", ""]  # data folder, name, brain (Claude), phone access (home), background (yes)


def no_secret(text, *keys):
    for key in keys:
        assert key not in text


# --- the first run, with Claude ---------------------------------------------------------------------


def test_first_run_with_claude_ends_with_a_paired_phone(setup, running_june, claude):
    script, service = Script(FIRST_RUN, [KEY]), FakeService()
    setup.pair_when_asked(script)

    assert run_wizard(setup, script, service) == 0

    # The config has exactly the shape the brain reads.
    config = setup.toml()
    assert config["brain"] == {"provider": "claude"}
    assert config["claude"] == {
        "api_key_file": "secrets/anthropic_key",
        "default_model": "claude-opus-5-5",
        "hard_model": "claude-fable-5-2",
        "fast_model": "claude-haiku-5-5",
    }
    assert config["you"] == {"name": "Sam"}
    assert config["server"]["data_dir"] == str(setup.data)
    assert config["server"]["host"] == "0.0.0.0"
    assert "machines" not in config

    # The key is alone in a file only this user can read, and nowhere else.
    key_file = setup.data / "secrets" / "anthropic_key"
    assert key_file.read_text().strip() == KEY
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(key_file.parent.stat().st_mode) == 0o700
    assert KEY not in setup.config.read_text()
    assert not any(KEY in path.read_text(errors="ignore") for path in setup.root.rglob("*") if path.is_file() and path != key_file)

    # It was checked with a real call to the (fake) API, and the result printed without the key.
    assert [(r.method, r.path) for r in claude.requests] == [("GET", "/v1/models?limit=1")]
    assert claude.requests[0].headers["x-api-key"] == KEY
    no_secret(script.out, KEY)
    assert "Key works (…1234)" in script.out

    # The background service was installed with this config, and the phone was paired.
    (kind, job), = service.calls
    assert kind == "install" and "--config" in job.program and str(setup.config) in job.program
    assert job.folder == setup.root
    assert "June is running." in script.out
    assert "june://" not in script.out and f"Code: {PAIR_CODE}" in script.out  # home network: no link, the server would refuse it
    assert "Paired: Test phone." in script.out
    assert not (setup.root / "SOUL.md").exists()  # setup downloads nothing: the installer put the release's copy there, or nobody did


# --- SOUL.md: copied by the installer from the release, never downloaded by setup ----------------------------------


def test_setup_never_downloads_the_personality_file(setup, running_june, monkeypatch):
    """Without the file, setup says so and how to get it. It asks the network for nothing."""
    import urllib.request

    def no_network(*args, **kwargs):
        raise AssertionError("setup went to the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    script = Script()
    wizard.Wizard(setup.config, script.tools()).ensure_soul()
    assert "June's personality file (SOUL.md) is not here, so June works without it." in script.out
    assert f"copy SOUL.md from the repository into {setup.root}" in script.out
    assert not (setup.root / "SOUL.md").exists()


def test_setup_leaves_the_personality_file_the_installer_copied(setup, running_june):
    (setup.root / "SOUL.md").write_text("Edited by the owner.\n")
    script = Script()
    wizard.Wizard(setup.config, script.tools()).ensure_soul()
    assert "personality file" not in script.out
    assert (setup.root / "SOUL.md").read_text() == "Edited by the owner.\n"


def test_the_key_is_read_without_echo(setup, running_june, claude):
    """The key goes through the hidden prompt, never the visible one."""
    script = Script(FIRST_RUN, [KEY])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())
    assert any("API key" in line and line.endswith("(hidden): ") for line in script.lines)
    assert KEY not in script.answers  # nothing visible was left to type
    assert script.secrets == []  # and the hidden prompt was used


def test_a_second_run_keeps_everything(setup, running_june, claude):
    first = Script(FIRST_RUN, [KEY])
    setup.pair_when_asked(first)
    run_wizard(setup, first, FakeService())
    config_text = setup.config.read_text()
    key_text = (setup.data / "secrets" / "anthropic_key").read_text()

    second = Script(["", "", "", "", ""], [""])  # Enter at every question, including the key
    (setup.data / "devices.json").unlink()
    setup.pair_when_asked(second, name="Second phone")
    service = FakeService(installed=True, running=True)
    assert run_wizard(setup, second, service) == 0

    assert setup.config.read_text() == config_text
    assert (setup.data / "secrets" / "anthropic_key").read_text() == key_text
    assert stat.S_IMODE((setup.data / "secrets" / "anthropic_key").stat().st_mode) == 0o600
    assert "A key is saved (…1234). Press Enter to keep it." in second.out
    assert "Key works (…1234)" in second.out
    assert "Restarting June with the new settings." in second.out
    assert "Paired: Second phone." in second.out
    no_secret(second.out, KEY)
    # The current values were offered as the defaults.
    assert any(f"[{setup.data}]" in line for line in second.lines)
    assert any("[Sam]" in line for line in second.lines)


def test_a_config_you_wrote_keeps_its_other_sections(setup, running_june, claude):
    setup.seed(
        f"""# my notes
[server]
port = {running_june.port}
public_url = ""

[machines.mac]
ssh_host = "studio"

[privacy]
mail = false

[actions]
daily_spending_cap = "50.00"

[claude]
api_key_env = "MY_KEY"
default_model = "my-own-model"

[custom]
anything = [1, 2]
"""
    )
    original = setup.config.read_text()
    script = Script(FIRST_RUN, [KEY])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())

    config = setup.toml()
    assert config["machines"]["mac"] == {"ssh_host": "studio"}
    assert config["privacy"] == {"mail": False}
    assert config["actions"] == {"daily_spending_cap": "50.00"}
    assert config["custom"] == {"anything": [1, 2]}
    assert config["claude"]["api_key_env"] == "MY_KEY"
    assert config["claude"]["default_model"] == "my-own-model"  # a model you chose stays
    assert config["claude"]["fast_model"] == "claude-haiku-5-5"
    assert setup.config.with_name("june.local.toml.bak").read_text() == original  # the hand-written file is kept


def test_the_config_loads_in_the_server(setup, running_june, claude):
    script = Script(FIRST_RUN, [KEY])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())
    settings = load_settings(setup.config)
    assert settings.you.name == "Sam"
    assert settings.server.data_dir == setup.data
    assert settings.brain.provider == "claude" and settings.claude.fast_model == "claude-haiku-5-5"
    assert settings.claude.api_key_file == "secrets/anthropic_key"
    assert claude_key(settings) == KEY  # the server finds the key the wizard saved, and accepts the file's mode


def test_a_server_set_up_by_the_wizard_answers_on_claude(setup, fake_claude, frozen, monkeypatch):
    """Setup, then the real server on the file it wrote: a chat message gets Claude's answer, sent with the saved key."""
    monkeypatch.setattr(wizard, "claude_key_works", lambda key: Verdict(True))  # the fake API below only streams chat
    script = Script(["", "Sam", "", "", "n"], [KEY])  # data, name, Claude, home network, no background service
    assert run_wizard(setup, script, FakeService()) == 0
    no_secret(script.out, KEY)

    settings = dataclasses.replace(
        load_settings(setup.config), pair_code=PAIR_CODE, sample_delay=0, worker=WorkerSettings(enabled=False), checkins=CheckinSettings(enabled=False)
    )
    client = start(settings)
    try:
        fake_claude.replies.append("Hi Sam, it's June.")
        done = send(client, text="hello")[-1][1]
    finally:
        client.__exit__(None, None, None)
    assert (done["where"], done["model"]) == ("cloud", "claude-opus-5-5")
    assert done["text"].startswith("Hi Sam")
    assert fake_claude.calls and all(sent_key(call) == KEY for call in fake_claude.calls)


def test_a_key_file_other_people_can_read_is_made_private(setup, running_june, claude):
    path = setup.data / "secrets" / "anthropic_key"
    path.parent.mkdir(parents=True)
    path.write_text(KEY + "\n")
    path.chmod(0o644)
    script = Script(["", "", "", "", "n"], [""])  # keep the key that is there
    run_wizard(setup, script, FakeService())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "Made the key file private" in script.out
    assert "Key works (…1234)" in script.out
    no_secret(script.out, KEY)


def test_a_key_file_that_cannot_be_made_private_does_not_stop_setup(setup, running_june, claude, monkeypatch):
    """A key file another user owns: setup says so and asks for a new key, which goes in a private file."""
    path = setup.data / "secrets" / "anthropic_key"
    path.parent.mkdir(parents=True)
    path.write_text(OTHER_KEY + "\n")
    path.chmod(0o644)
    real_chmod = wizard.os.chmod

    def refuse(target, mode):
        if Path(target) == path:
            raise PermissionError(1, "Operation not permitted")
        real_chmod(target, mode)

    monkeypatch.setattr(wizard.os, "chmod", refuse)
    # data, name, Claude; Enter keeps the saved key (it cannot be), then a new key; home network, no background service
    script = Script(["", "", "", "", "n"], ["", KEY])
    assert run_wizard(setup, script, FakeService()) == 0
    assert "The saved key file cannot be made private: Operation not permitted." in script.out
    assert "Paste a new key to replace it." in script.out
    assert path.read_text().strip() == KEY and stat.S_IMODE(path.stat().st_mode) == 0o600  # replaced, and private
    assert "Key works (…1234)" in script.out
    no_secret(script.out, KEY, OTHER_KEY)


def test_a_blank_key_file_setting_is_replaced_by_the_default(setup, running_june, claude):
    setup.seed(f'[server]\nhost = "0.0.0.0"\nport = {running_june.port}\n[claude]\napi_key_file = "   "\n')
    script = Script(FIRST_RUN[:4] + ["n"], [KEY])
    run_wizard(setup, script, FakeService())
    assert setup.toml()["claude"]["api_key_file"] == "secrets/anthropic_key"
    assert claude_key(load_settings(setup.config)) == KEY  # the server reads the key setup saved


def test_an_empty_key_file_setting_from_the_example_config_is_filled_in(setup, running_june, claude):
    setup.seed(f'[server]\nhost = "0.0.0.0"\nport = {running_june.port}\n[claude]\napi_key_env = "ANTHROPIC_API_KEY"\napi_key_file = ""\n')
    script = Script(FIRST_RUN[:4] + ["n"], [KEY])
    run_wizard(setup, script, FakeService())
    assert setup.toml()["claude"]["api_key_file"] == "secrets/anthropic_key"
    assert claude_key(load_settings(setup.config)) == KEY


# --- a key that does not work ------------------------------------------------------------------------


def test_a_wrong_key_is_not_saved_and_a_right_one_can_follow(setup, running_june, claude):
    bad = "test-" + "key-nope0000"
    # data, name, brain, then "yes" to try again, phone access, background
    script = Script(["", "", "", "y", "", ""], [bad, KEY])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())

    assert "Could not use the key: invalid key." in script.out
    no_secret(script.out, bad, KEY)
    assert (setup.data / "secrets" / "anthropic_key").read_text().strip() == KEY
    assert setup.toml()["brain"] == {"provider": "claude"}


def test_giving_up_on_the_key_leaves_the_brain_alone(setup, running_june, claude):
    script = Script(["", "", "", "n", "", "n"], ["test-" + "key-nope0000"])  # ... no to try again, and no to the background
    run_wizard(setup, script, FakeService())
    assert not (setup.data / "secrets" / "anthropic_key").exists()
    assert "brain" not in setup.toml()
    assert "The brain is not set up yet." in script.out


def test_no_network_can_still_save_the_key(setup, running_june, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")  # nothing listens here
    script = Script(["", "", "", "y", "", "n"], [KEY])  # ... save it anyway, home network, no background
    run_wizard(setup, script, FakeService())
    assert "Could not use the key: no network." in script.out
    assert (setup.data / "secrets" / "anthropic_key").read_text().strip() == KEY
    no_secret(script.out, KEY)


def test_each_kind_of_api_problem_gets_a_short_name(serve, monkeypatch):
    def kinds(status, kind, message="x"):
        fake = serve(lambda *args: (status, {"type": "error", "error": {"type": kind, "message": message}}))
        monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
        return checks.claude_key_works(KEY).kind

    assert kinds(401, "authentication_error") == "invalid key"
    assert kinds(403, "permission_error") == "not allowed"
    assert kinds(400, "invalid_request_error", "Your credit balance is too low") == "no credit"
    assert kinds(429, "rate_limit_error") == "rate limited"
    assert kinds(529, "overloaded_error") == "server error"
    assert kinds(418, "teapot") == "unexpected reply"
    assert checks.claude_key_works("two words").kind == "invalid key"  # never even sent


# --- the local model ------------------------------------------------------------------------------------


def test_first_run_with_a_model_on_the_network(setup, running_june, serve):
    models = serve(model_server)
    # data, name, brain (2), runtime (llama.cpp), address, main model (2), fast model (3), phone access, background
    script = Script(["", "", "2", "", f"{models.url}/v1", "2", "3", "", ""])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())

    config = setup.toml()
    assert config["brain"] == {"provider": "local"}
    assert config["machines"]["gpu"] == {"base_url": f"{models.url}/v1", "main_model": "beta-8b", "fast_model": "gamma-32b"}
    assert "claude" not in config
    assert not (setup.data / "secrets" / "anthropic_key").exists()
    assert "Found 3 models:" in script.out and "alpha-70b" in script.out
    assert [r.path for r in models.requests] == ["/v1/models"]
    settings = load_settings(setup.config)  # what the server reads from it
    assert settings.brain.provider == "local" and settings.gpu.main_model == "beta-8b" and settings.gpu.fast_model == "gamma-32b"


def test_the_address_can_be_typed_loosely(setup, running_june, serve):
    models = serve(model_server)
    host_and_port = models.url.removeprefix("http://")
    script = Script(["", "", "2", "", host_and_port, "1", "", "", "n"])  # no scheme, no /v1; the first model, then the same one for fast
    run_wizard(setup, script, FakeService())
    gpu = setup.toml()["machines"]["gpu"]
    assert gpu == {"base_url": f"{models.url}/v1", "main_model": "alpha-70b", "fast_model": "alpha-70b"}


def test_a_model_server_that_does_not_answer(setup, running_june):
    script = Script(["", "", "2", "", "http://127.0.0.1:9/v1", "n", "", "n"])  # runtime, address, no retry, phone access, no background
    run_wizard(setup, script, FakeService())
    assert "Could not reach the model server at http://127.0.0.1:9/v1." in script.out
    assert "machines" not in setup.toml() and "brain" not in setup.toml()


def test_switching_from_a_model_to_claude_keeps_the_model_settings(setup, running_june, claude, serve):
    models = serve(model_server)
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{models.url}/v1"\nmain_model = "beta-8b"\nfast_model = "beta-8b"\n')
    script = Script(["", "", "1", "", "n"], [KEY])
    run_wizard(setup, script, FakeService())
    config = setup.toml()
    assert config["brain"] == {"provider": "claude"}
    assert config["machines"]["gpu"]["main_model"] == "beta-8b"
    assert any(line.startswith("Pick one [2]") for line in script.lines)  # the model on the network was the default


WIDE = """tunnel: home
ingress:
  - hostname: june.example.test
    service: http://localhost:8787
  - service: http_status:404
"""


# --- how the phone reaches June ---------------------------------------------------------------------------


def tailscale_run(calls, name="studio.example-tailnet.test.", state="Running"):
    def run(command):
        calls.append(command)
        if command[1:] == ["status", "--json"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"BackendState": state, "Self": {"DNSName": name}}), stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return run


def test_tailscale_sets_the_public_address_and_turns_on_serve(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: address == running_june.url or address.endswith("example-tailnet.test"))
    calls = []
    which = lambda name: "/usr/bin/tailscale" if name == "tailscale" else None  # noqa: E731
    # data, name, brain, phone access (Tailscale), run serve, background
    script = Script(["", "", "", "2", "", ""], [KEY])
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService(), run=tailscale_run(calls), which=which)

    server = setup.toml()["server"]
    assert server["public_url"] == "https://studio.example-tailnet.test"
    assert server["host"] == "127.0.0.1"  # only tailscale serve needs to reach it
    assert ["/usr/bin/tailscale", "serve", "--bg", str(running_june.port)] in calls
    assert "https://studio.example-tailnet.test answers." in script.out
    assert "https://studio.example-tailnet.test/pair#code=" + PAIR_CODE in script.out
    assert PLAIN_HTTP_NOTE not in script.out  # over https a phone can pair and approve, so setup does not say it can't


def test_the_home_network_choice_says_a_phone_cannot_pair_or_approve(setup, running_june, claude):
    """In a container the home network stays plain http (the server can't tell who calls behind published ports), and
    over plain http the server refuses a pairing and an approval."""
    script = Script(["", "", "", ""], [KEY])  # data, name, brain, phone access (home): no background step in Docker
    run_wizard(setup, script, None, container=True)

    out = script.out
    assert "Home network only. Nothing to install. Your phone can't pair or approve, and only this machine can use June." in out  # the menu
    assert (
        "On plain http anyone on the same Wi-Fi can read what the phone and June say to each other, the phone's token included. "
        "Use it only on a Wi-Fi you trust."
    ) in out  # and what it costs, where the choice is made
    assert "Tailscale. Works anywhere, and your phone can pair and approve." in out
    assert PLAIN_HTTP_NOTE in out and "To use a phone, run june setup again and pick Tailscale." in out
    assert "home_wifi" not in setup.toml().get("server", {})  # never home Wi-Fi in a container


def test_the_home_network_choice_serves_home_wifi_with_its_own_key(setup, running_june, claude):
    """Not in a container, the home network is https with the server's own key: the phone pairs and approves there."""
    script, service = Script(FIRST_RUN, [KEY]), FakeService()
    setup.pair_when_asked(script)
    assert run_wizard(setup, script, service) == 0

    out = script.out
    assert wizard.HOME_WIFI_CHOICE in out  # the menu
    assert "can't pair or approve" not in out.split("Pick one")[0]
    assert "On your Wi-Fi June uses https with its own key" in out
    assert setup.toml()["server"]["home_wifi"] is True
    # No key yet (the server makes it when it starts with home_wifi): pairing falls back to the plain-http answer.
    assert out.count(PLAIN_HTTP_NOTE) == 1 and "june://" not in out


def test_with_its_key_june_pair_shows_the_pinned_link_and_no_note(setup, running_june, claude):
    from june_server import home_tls

    script, service = Script(FIRST_RUN, [KEY]), FakeService()
    setup.pair_when_asked(script)
    made = home_tls.ensure(setup.data, [str(ipaddress.ip_address("203.0.113.7"))])  # as the server makes it at start
    assert run_wizard(setup, script, service) == 0

    out = script.out
    assert PLAIN_HTTP_NOTE not in out and "To pair a phone, run june setup and pick Tailscale" not in out
    assert f"pin={made.pin}" in out and home_tls.typed_string(PAIR_CODE, made.spki) in out


def test_a_key_that_cant_be_used_falls_back_to_the_plain_http_answer(setup, running_june, claude):
    from june_server import home_tls

    made = home_tls.ensure(setup.data, [str(ipaddress.ip_address("203.0.113.7"))])
    made.key_file.write_text("not a key")
    script, service = Script(FIRST_RUN, [KEY]), FakeService()
    setup.pair_when_asked(script)
    assert run_wizard(setup, script, service) == 0
    assert PLAIN_HTTP_NOTE in script.out and "june://" not in script.out


def test_the_tailscale_mac_app_is_found_when_the_command_is_not_on_path(setup, running_june, claude, tmp_path, monkeypatch):
    """The app's own command-line tool, run for real: here a fake one that prints this machine's tailnet name."""
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    app = tmp_path / "Tailscale.app" / "Contents" / "MacOS" / "Tailscale"
    app.parent.mkdir(parents=True)
    app.write_text('#!/bin/sh\nprintf \'{"BackendState": "Running", "Self": {"DNSName": "from-the-app.example-tailnet.test."}}\'\n')
    app.chmod(0o755)
    monkeypatch.setattr(wizard, "TAILSCALE_APP", app)
    script = Script(["", "", "", "2", "", "n"], [KEY])  # phone access (Tailscale), run serve, no background service
    run_wizard(setup, script, FakeService())  # the real run_command and no `which`: only the app can answer
    assert setup.toml()["server"]["public_url"] == "https://from-the-app.example-tailnet.test"
    assert "This machine is https://from-the-app.example-tailnet.test on your tailnet." in script.out


def test_no_tailscale_at_all_is_the_default_in_these_tests(setup, running_june, claude, monkeypatch):
    """With the app missing and nothing on PATH, the wizard says Tailscale is not installed, whatever this machine has."""
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    assert not wizard.TAILSCALE_APP.exists()
    script = Script(["", "", "", "2", "", "n"], [KEY])
    run_wizard(setup, script, FakeService())  # the real run_command: nothing is run, because nothing is found
    assert "Tailscale is not installed on this machine." in script.out


def test_tailscale_not_installed_falls_back_to_the_home_network(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    script = Script(["", "", "", "2", "", "n"], [KEY])  # phone access (Tailscale), nothing typed, no background
    run_wizard(setup, script, FakeService())
    assert "Tailscale is not installed on this machine." in script.out
    server = setup.toml()["server"]
    assert server["host"] == "0.0.0.0" and "public_url" not in server
    assert PLAIN_HTTP_NOTE in script.out  # the fallback is the home network, so it says what that means


def test_tailscale_address_pasted_by_hand(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    script = Script(["", "", "", "2", "june-box.example-tailnet.test/", "n"], [KEY])
    run_wizard(setup, script, FakeService())
    assert setup.toml()["server"]["public_url"] == "https://june-box.example-tailnet.test"


def test_a_tailscale_that_is_signed_out_is_explained(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    script = Script(["", "", "", "2", "", "n"], [KEY])
    run_wizard(setup, script, FakeService(), run=tailscale_run([], state="NeedsLogin"), which=lambda name: "/usr/bin/tailscale")
    assert "Tailscale is not signed in." in script.out


def test_cloudflare_tunnel_is_for_the_claude_app_and_carries_only_its_paths(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    # phone access (tunnel for the app), no Tailscale so the home network, an address that is not https, a good one, no background
    script = Script(["", "", "", "3", "", "http://june.example.test", "June.Example.test/", "n"], [KEY])
    run_wizard(setup, script, FakeService())
    server = setup.toml()["server"]
    assert server["connect_url"] == "https://june.example.test" and server["docs"] is False
    assert "public_url" not in server and server["host"] == "0.0.0.0"  # the phone stays on the home network
    assert "Enter an address that starts with https://." in script.out
    assert "cloudflared is not installed here." in script.out
    written = setup.config.parent / "cloudflared.yml"
    assert oct(written.stat().st_mode & 0o777) == "0o600"
    text = written.read_text()
    routes = [line.strip() for line in text.splitlines() if line.strip().startswith(("- hostname", "path", "service", "- service"))]
    assert routes == [
        "- hostname: june.example.test",
        "path: '^/(mcp/?|oauth/.*|\\.well-known/oauth-.*)$'",
        f"service: http://127.0.0.1:{running_june.port}",
        "- service: http_status:404",
    ]


def test_the_tunnel_route_lets_through_only_what_the_claude_app_needs():
    import re

    from june_server.tunnel import CONNECT_PATHS

    route = re.compile(CONNECT_PATHS)
    for path in ("/mcp", "/mcp/", "/oauth/register", "/oauth/approve/abc/status", "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/mcp"):
        assert route.search(path), path
    for path in ("/v1/pair", "/v1/chat/messages", "/pair", "/healthz", "/connect/mail", "/connectors/callback", "/docs", "/mcpx", "/x/mcp", "/.well-known/other"):
        assert not route.search(path), path


def test_picking_another_way_drops_the_claude_app_s_tunnel(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    setup.seed(f'[server]\nport = {running_june.port}\nconnect_url = "https://june.example.test"\n')
    script = Script(["", "", "", "1", "n"], [KEY])
    run_wizard(setup, script, FakeService())
    assert "connect_url" not in setup.toml()["server"]


def test_an_address_that_does_not_answer_yet_is_checked_again_once_june_runs(setup, running_june, claude, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: next(answers) if address.startswith("https://") else True)
    script = Script(["", "", "", "2", "https://june.example.test", ""], [KEY])  # Tailscale, its address typed by hand
    setup.pair_when_asked(script)
    run_wizard(setup, script, FakeService())
    assert "does not answer yet. That is normal until June is running." in script.out
    assert "https://june.example.test answers." in script.out


def test_the_phone_step_defaults_to_what_is_already_set(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    setup.seed(f'[server]\nport = {running_june.port}\npublic_url = "https://june.example.test"\nhost = "127.0.0.1"\n')
    script = Script(["", "", "", "", "", "", "n"], [KEY])  # Enter keeps the tunnel (3), the home network, and its address
    run_wizard(setup, script, FakeService())
    assert any(line.startswith("Pick one [3]") for line in script.lines)
    # A tunnel the phone used to go through becomes the Claude app's, and the phone moves off it.
    server = setup.toml()["server"]
    assert server["connect_url"] == "https://june.example.test" and "public_url" not in server
    # Said plainly, with the order: pair the phone on its new address first, then narrow the tunnel.
    assert "Your phone uses https://june.example.test today." in script.out
    assert "pair the phone again with the home network (step 6 shows the link) before you change the tunnel." in script.out
    assert "Pair your phone again: it used https://june.example.test, which will carry only the Claude app." in script.out


def test_a_cloudflared_already_running_is_told_what_to_add_to_its_own_config(setup, running_june, claude, monkeypatch, tmp_path):
    from june_server.tunnel import restart_hint

    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    config = tmp_path / "home" / ".cloudflared" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text(WIDE)
    ps = f"/usr/sbin/syslogd\n/opt/homebrew/bin/cloudflared --config {config} tunnel run home\n"
    script = Script(["", "", "", "3", "", "https://june.example.test", "n"], [KEY])
    run_wizard(setup, script, FakeService(), processes=lambda: ps)
    assert f"cloudflared runs here with {config}, which sends all of june.example.test to June." in script.out
    assert "    path: '^/(mcp/?|oauth/.*|\\.well-known/oauth-.*)$'" in script.lines
    assert f"Then {restart_hint()}." in script.out
    assert "And end its ingress list with:" not in script.out  # it has its catch-all already
    assert not (setup.config.parent / "cloudflared.yml").exists()  # its own file is the one that counts
    assert config.read_text() == WIDE  # and June leaves it to the owner
    assert setup.toml()["server"]["connect_url"] == "https://june.example.test"


def test_a_cloudflared_whose_routes_are_in_the_dashboard_is_told_the_path(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    ps = "/opt/homebrew/bin/cloudflared tunnel run --token not-a-real-token\n"
    script = Script(["", "", "", "3", "", "https://june.example.test", "n"], [KEY])
    run_wizard(setup, script, FakeService(), processes=lambda: ps)
    assert "cloudflared runs here with its routes in Cloudflare's dashboard. There, give june.example.test this path" in script.out
    assert "not-a-real-token" not in script.out
    assert not (setup.config.parent / "cloudflared.yml").exists()


def test_a_running_cloudflared_is_found_from_ps(tmp_path):
    from june_server.tunnel import Running, running_tunnel

    spaced = tmp_path / "My Files" / "config.yml"
    assert running_tunnel(f"/opt/homebrew/bin/cloudflared --config {spaced} tunnel run home") == Running(spaced)
    assert running_tunnel("cloudflared tunnel --config=/etc/cloudflared/config.yml run") == Running(Path("/etc/cloudflared/config.yml"))
    assert running_tunnel("/usr/local/bin/cloudflared tunnel run --token abc") == Running(None)  # routes in the dashboard
    default = tmp_path / "dot-cloudflared"
    default.mkdir()
    (default / "config.yml").write_text(WIDE)
    assert running_tunnel("cloudflared tunnel run home", places=(str(tmp_path / "none"), str(default))) == Running(default / "config.yml")
    assert running_tunnel("cloudflared tunnel run home", places=(str(tmp_path / "none"),)) == Running(None)
    assert running_tunnel("/usr/bin/python3 cloudflared.py tunnel\n/bin/zsh") is None
    assert running_tunnel("") is None


def test_a_tunnel_config_s_routes_are_read_for_june_s_address():
    from june_server.tunnel import CONNECT_PATHS, Routes, routes_for

    assert routes_for(WIDE, "june.example.test") == Routes(everything=True, connect=True, catch_all=True)
    assert routes_for(WIDE, "other.example.test") is None  # no rule names it: this file says nothing about it
    narrow = f"ingress:\n- hostname: '*.example.test'\n  path: \"{CONNECT_PATHS.replace(chr(92), chr(92) * 2)}\"\n  service: http://127.0.0.1:8787\n  originRequest:\n    noTLSVerify: true\n- service: http_status:404\n"
    assert routes_for(narrow, "June.Example.test") == Routes(everything=False, connect=True, catch_all=True)
    # A path that lets /v1 through is as good as none; a rule with no service for this host carries nothing.
    v1 = WIDE.replace("    service: http://localhost", "    path: ^/(v1|mcp)\n    service: http://localhost")
    assert routes_for(v1, "june.example.test").everything
    closed = "ingress:\n  - hostname: june.example.test\n    service: http_status:404\n  - service: http_status:404\n"
    assert routes_for(closed, "june.example.test") == Routes(everything=False, connect=False, catch_all=True)
    # Discovery and sign-in without /mcp is not enough for the Claude app.
    no_mcp = WIDE.replace("    service: http://localhost", "    path: ^/(oauth/.*|\\.well-known/oauth-.*)$\n    service: http://localhost")
    assert routes_for(no_mcp, "june.example.test") == Routes(everything=False, connect=False, catch_all=True)
    # The other way round: the Claude app's paths turned away first, and the rest of the address sent to June.
    phone_only = WIDE.replace("  - hostname: june.example.test\n", "  - hostname: june.example.test\n    path: ^/(mcp|oauth|\\.well-known)\n    service: http_status:404\n  - hostname: june.example.test\n")
    assert routes_for(phone_only, "june.example.test") == Routes(everything=True, connect=False, catch_all=True)
    assert routes_for("ingress:\n  - hostname: june.example.test\n    path: '('\n    service: http://x\n", "june.example.test") is None


def test_the_restart_hint_names_a_service_only_when_it_finds_one(tmp_path):
    from june_server.tunnel import restart_hint

    agent = tmp_path / "com.cloudflare.cloudflared.plist"
    services = [(str(agent), "launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared")]
    assert restart_hint(services) == "restart the service that runs cloudflared"  # your own launch agent has its own name
    agent.write_text("<plist/>")
    assert restart_hint(services) == "restart cloudflared: launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared"


# --- the background service and pairing ---------------------------------------------------------------------


def test_without_a_background_service_it_says_how_to_start(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: False)  # nothing is serving
    script = Script(["", "", "", "", "n"], [KEY])
    run_wizard(setup, script, FakeService())
    assert "Start it any time with: june serve" in script.out
    assert "June is not running, so a phone can't pair yet." in script.out
    assert not (setup.data / "pairing.json").exists() and not (setup.data / home.PAIRING_CODE_FILE).exists()
    assert "You can pair later with: june pair" in script.out


def test_in_docker_there_is_no_background_step(setup, running_june, claude):
    script = Script(["", "", "", ""], [KEY])  # data, name, brain, phone access
    run_wizard(setup, script, None, container=True)
    assert "In Docker, compose keeps June running: docker compose up -d" in script.out
    # June is started after this one-off container ends, so pairing is left for after that, not waited for.
    assert "docker compose run --rm june june pair" in script.out and script.slept == 0
    assert not (setup.data / "pairing.json").exists()


def test_a_service_that_does_not_start_is_reported(setup, running_june, claude):
    script = Script(["", "", "", "", ""], [KEY])
    run_wizard(setup, script, FakeService(works=False))
    assert "Could not start the background service." in script.out


def test_waiting_for_the_phone_can_be_stopped_and_can_time_out(setup, running_june, claude, monkeypatch):
    script = Script(FIRST_RUN, [KEY])
    script.on_sleep = lambda count: (_ for _ in ()).throw(KeyboardInterrupt())
    run_wizard(setup, script, FakeService())
    assert "Stopped waiting." in script.out and "You can pair later with: june pair" in script.out
    # The code is not left on disk after the command stops.
    assert not (setup.data / "pairing.json").exists() and not (setup.data / home.PAIRING_CODE_FILE).exists()

    monkeypatch.setattr(wizard, "WAIT_SECONDS", 3)
    script = Script(["", "", "", "", ""], [""])
    run_wizard(setup, script, FakeService())
    assert "No phone paired yet." in script.out
    assert script.slept == 3


def test_a_new_pairing_code_is_shown_again(setup, running_june, claude, monkeypatch):
    monkeypatch.setattr("june_server.devices._new_code", lambda: "111111")
    script = Script(FIRST_RUN, [KEY])

    def change(count):
        if count == 1:
            setup.pairing_code("222222")
        if count == 2:
            (setup.data / "devices.json").write_text(json.dumps({"hash": {"device_name": "Phone"}}))

    script.on_sleep = change
    run_wizard(setup, script, FakeService())
    assert "Code: 111111" in script.out and "Code: 222222" in script.out  # the home network shows the code alone: no link a phone could use
    assert "The pairing code changed. Use this one:" in script.out


def test_the_qr_code_is_a_scannable_square(setup):
    lines = wizard.qr_lines("june://pair?server=x&code=123456")
    assert len(lines) >= 15 and len({len(line) for line in lines}) == 1
    colored = wizard.qr_lines("june://pair?server=x&code=123456", color=True)
    assert colored[0].startswith("\x1b[30;47m") and colored[0].endswith("\x1b[0m")  # black on white in any theme


# --- stopping halfway and bad files ---------------------------------------------------------------------------


def test_stopping_halfway_keeps_what_was_finished(setup, running_june, claude, capsys):
    script = Script(["", "Sam"])  # the third answer never comes
    code = wizard.run(["--config", str(setup.config)], script.tools(FakeService()))
    assert code == 1
    assert "Stopped. What you finished is saved." in capsys.readouterr().err
    assert setup.toml()["you"] == {"name": "Sam"}


def test_a_damaged_config_is_reported(setup, capsys):
    setup.seed("[server\nport = ")
    assert wizard.run(["--config", str(setup.config)], Script().tools()) == 1
    assert "is not valid TOML" in capsys.readouterr().err


def test_a_config_that_cannot_be_written_says_so(setup, running_june, capsys):
    setup.config.parent.chmod(0o500)
    try:
        script = Script([""])
        assert wizard.run(["--config", str(setup.config)], script.tools()) == 1
    finally:
        setup.config.parent.chmod(0o700)
    assert "Could not write" in capsys.readouterr().err


def test_the_cli_reads_the_key_with_getpass(setup, running_june, claude, monkeypatch, capsys):
    """Through ``june setup`` itself: questions from input(), the key from getpass."""
    answers, secret_prompts = iter(FIRST_RUN), []
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": secret_prompts.append(prompt) or KEY)
    # The real keyboard functions (input and getpass), and a fake service and clock.
    monkeypatch.setattr(wizard, "real_tools", lambda: Tools(service=FakeService(), sleep=lambda seconds: None, lan_address=lambda: PHONE))
    monkeypatch.setattr(wizard, "WAIT_SECONDS", 1)
    june(["setup", "--config", str(setup.config)])
    out = capsys.readouterr()
    assert secret_prompts == ["Paste your API key (hidden): "]
    no_secret(out.out + out.err, KEY)
    assert "Key works (…1234)" in out.out


# --- the config writer -----------------------------------------------------------------------------------------


def test_the_writer_round_trips_what_toml_can_hold():
    data = {
        "name": 'a "quoted" word\n\x7f',
        "count": 3,
        "ratio": 1.5,
        "on": True,
        "list": [1, 2, 3],
        "machines": {"gpu": {"base_url": "http://host/v1"}, "mac": {}},
        "server": {"port": 8787, "odd key": "x"},
        "items": [{"n": 1, "sub": {"k": "v"}}, {"n": 2}],
    }
    assert tomllib.loads(tomlwrite.dumps(data)) == data


def test_merge_changes_tables_and_can_delete():
    base = {"server": {"host": "a", "public_url": "https://x"}, "keep": {"me": 1}}
    merged = tomlwrite.merge(base, {"server": {"host": "b", "public_url": tomlwrite.DELETE}, "new": {"deep": {"x": 1}}})
    assert merged == {"server": {"host": "b"}, "keep": {"me": 1}, "new": {"deep": {"x": 1}}}
    assert base["server"]["host"] == "a"  # the original is not changed


def test_the_config_file_is_private_and_only_backed_up_once(tmp_path):
    path = tmp_path / "config" / "june.local.toml"
    path.parent.mkdir()
    path.write_text("# mine\n[server]\nport = 1\n")
    tomlwrite.update_file(path, {"you": {"name": "Sam"}})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    backup = path.with_name(path.name + ".bak")
    assert backup.read_text() == "# mine\n[server]\nport = 1\n"
    tomlwrite.update_file(path, {"you": {"name": "Alex"}})
    assert backup.read_text() == "# mine\n[server]\nport = 1\n"  # the first copy stays
    assert tomllib.loads(path.read_text()) == {"server": {"port": 1}, "you": {"name": "Alex"}}


# --- the background service --------------------------------------------------------------------------------------


def test_the_launch_agent_is_a_valid_plist_that_starts_the_server(tmp_path):
    ran = []
    agent = LaunchAgent(tmp_path, run=lambda command: ran.append(command) or SimpleNamespace(returncode=0, stdout="", stderr=""), uid=501)
    job = job_for(Path("/a folder/config/june.local.toml"), Path("/a folder"), path_env="/custom/bin")
    assert agent.install(job)

    plist = plistlib.loads(agent.file().read_bytes())
    assert agent.file() == tmp_path / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    assert plist["Label"] == LABEL and plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert plist["ProgramArguments"][-2:] == ["--config", "/a folder/config/june.local.toml"]
    assert plist["ProgramArguments"][1:3] == ["-m", "june_server.cli"]
    assert plist["WorkingDirectory"] == "/a folder"
    assert plist["EnvironmentVariables"]["PATH"].startswith("/custom/bin:")  # the machine's PATH first, then the usual places
    assert "/usr/bin" in plist["EnvironmentVariables"]["PATH"]
    assert plist["StandardOutPath"] == str(tmp_path / "Library" / "Logs" / "june-server.log")
    assert stat.S_IMODE(Path(plist["StandardOutPath"]).stat().st_mode) == 0o600  # the log can show a pairing link
    # Reloaded, so a changed file takes effect.
    assert [command[:2] for command in ran] == [["launchctl", "bootout"], ["launchctl", "bootstrap"]]
    assert ran[1] == ["launchctl", "bootstrap", "gui/501", str(agent.file())]


def test_the_launch_agent_commands(tmp_path):
    ran = []
    state = {"loaded": False}

    def run(command):
        ran.append(command)
        if command[:2] == ["launchctl", "print"]:
            return SimpleNamespace(returncode=0 if state["loaded"] else 113, stdout="state = running" if state["loaded"] else "", stderr="")
        if command[:2] == ["launchctl", "bootstrap"]:
            state["loaded"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    agent = LaunchAgent(tmp_path, run=run, uid=501)
    assert not agent.running()
    assert agent.start() and ["launchctl", "bootstrap", "gui/501", str(agent.file())] in ran  # not loaded: load it
    assert agent.running()
    assert agent.restart() and ["launchctl", "kickstart", "-k", f"gui/501/{LABEL}"] in ran
    agent.stop()
    assert ["launchctl", "bootout", f"gui/501/{LABEL}"] in ran
    agent.file().parent.mkdir(parents=True, exist_ok=True)
    agent.file().write_text("x")
    assert agent.remove() and not agent.file().exists()
    assert not agent.remove()


def test_the_systemd_unit_quotes_paths_with_spaces(tmp_path):
    ran = []
    unit = SystemdUser(tmp_path, run=lambda command: ran.append(command) or SimpleNamespace(returncode=0, stdout="active\n", stderr=""))
    job = job_for(Path("/my folder/config/june.local.toml"), Path("/my folder"), path_env="/custom/bin")
    assert unit.install(job)

    text = unit.file().read_text()
    assert unit.file() == tmp_path / ".config" / "systemd" / "user" / UNIT
    assert '"/my folder/config/june.local.toml"' in text
    assert "WorkingDirectory=\"/my folder\"" in text
    assert "Restart=always" in text and "WantedBy=default.target" in text
    assert ["systemctl", "--user", "enable", UNIT] in ran and ["systemctl", "--user", "restart", UNIT] in ran
    assert unit.running()
    assert "loginctl enable-linger" in unit.note()


def test_the_service_gets_an_absolute_config_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    job = job_for(Path("june/config/june.local.toml"), Path("/elsewhere"), path_env="/bin")  # given relative, as in `june setup --config ../config/...`
    assert Path(job.program[-1]).is_absolute()
    assert job.program[-1] == str((tmp_path / "june" / "config" / "june.local.toml").resolve())


def test_the_service_files_never_hold_a_key(tmp_path):
    job = job_for(Path("/x/config/june.local.toml"), Path("/x"), path_env="/bin")
    for service in (LaunchAgent(tmp_path, uid=1), SystemdUser(tmp_path)):
        assert KEY.encode() not in service.render(job)


# --- june doctor ---------------------------------------------------------------------------------------------------


def good_install(setup, june_fake, claude_fake, **server):
    """Everything in place, so the doctor has nothing to complain about."""
    extra = "".join(f'{name} = "{value}"\n' for name, value in server.items())
    setup.seed(f'[server]\nport = {june_fake.port}\n{extra}[brain]\nprovider = "claude"\n[claude]\napi_key_file = "secrets/anthropic_key"\n')
    key = setup.data / "secrets" / "anthropic_key"
    tomlwrite.write_private(key, KEY + "\n")
    (setup.root / "SOUL.md").write_text("You are June.\n")
    setup.data.joinpath("secrets").chmod(0o700)


@pytest.fixture(autouse=True)
def no_browser_unless_a_test_wants_one(monkeypatch):
    monkeypatch.setattr(doctor, "playwright_present", lambda: False)


@pytest.fixture(autouse=True)
def the_same_machine_every_time(monkeypatch):
    """The doctor's sandbox and disk checks look at the machine running the tests: fix what they find."""
    monkeypatch.setattr(doctor.sandbox, "backend", lambda: "seatbelt")
    monkeypatch.setattr(doctor.hardening, "check_all", lambda settings, fix=False: [doctor.hardening.Finding("ok", "stubbed")])


def run_doctor(setup, script, service=None, **more):
    more.setdefault("which", lambda name: "/usr/bin/bw" if name == "bw" else None)
    return doctor.run(["--config", str(setup.config)], script.tools(service, **more))


def test_the_doctor_passes_when_everything_works(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url)
    monkeypatch.setattr(doctor, "playwright_present", lambda: True)
    monkeypatch.setattr(doctor, "chromium_installed", lambda: True)
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0

    lines = script.lines
    assert lines[0].startswith("June ")
    checks_shown = [line for line in lines if line[:3] in ("ok ", "!! ", "-- ") and " Zones " not in line]
    # Every check is ok, except Push (this install sets up no APNs key) and Research (it has no workroom), which are skipped ("--").
    assert len(checks_shown) == 15, script.out
    assert [line for line in checks_shown if not line.startswith("ok ")] == [line for line in checks_shown if (" Push " in line or " Research " in line) and line.startswith("-- ")], script.out
    assert "--  Zones        off:" in script.out  # secrets and Messages in the server's own account (zones.md)
    assert "Everything works." in script.out
    assert "Fix:" not in script.out
    # The brain check was one token to the fast model.
    call = claude.requests[-1]
    assert (call.method, call.path) == ("POST", "/v1/messages")
    assert call.body["max_tokens"] == 1 and call.body["model"] == "claude-haiku-5-5"
    no_secret(script.out, KEY)
    assert "(…1234, claude-haiku-5-5)" in script.out


def answers(codes: dict, asked: list | None = None):
    """A stand-in for ``checks.answer``: the status for each path, None (nothing answers) for any other."""

    def answer(address, path, timeout=5.0):
        if asked is not None:
            asked.append((address, path))
        return codes.get(path)

    return answer


WELL_KNOWN = "/.well-known/oauth-protected-resource"


def test_a_tunnel_that_carries_all_of_june_fails_with_its_fix(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 200, WELL_KNOWN: 200}))  # it answers for everything
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  Tunnel" in script.out and "lets the internet reach all of June" in script.out
    assert "Fix: june setup (option 3), or give the tunnel the path ^/(mcp/?|oauth/.*|\\.well-known/oauth-.*)$" in script.out


def test_a_tunnel_that_carries_only_the_claude_app_s_paths_passes(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    asked = []
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 404, WELL_KNOWN: 200, "/mcp": 401}, asked))  # the ingress turns the rest away
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True))
    assert "ok  Tunnel" in script.out and "carries only what the Claude app needs" in script.out
    assert ("https://june.example.test", "/healthz") in asked and ("https://june.example.test", "/mcp") in asked  # fetched through the tunnel


def test_a_tunnel_without_the_mcp_address_fails(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 404, WELL_KNOWN: 200, "/mcp": 404}))  # discovery, but no /mcp
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  Tunnel" in script.out and "carries only part of what the Claude app needs (/mcp, /oauth/ and /.well-known/oauth-)" in script.out


def test_a_tunnel_cloudflare_will_not_let_this_machine_check_says_so(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 403, WELL_KNOWN: 403, "/mcp": 403}))  # Cloudflare refuses a server
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True))
    assert "??  Tunnel" in script.out and "could not tell from here whether https://june.example.test lets the internet reach all of June (it answered 403)" in script.out
    assert "Fix: open https://june.example.test/healthz in a browser." in script.out
    assert "does not answer" not in script.out  # it is running: don't send the owner to start it


def test_a_phone_address_on_a_public_tunnel_is_checked_the_same_way(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url="https://june.example.test")
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: True)
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 200, WELL_KNOWN: 200}))
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  Tunnel" in script.out and "https://june.example.test lets the internet reach all of June" in script.out


def test_a_tunnel_that_does_not_answer_says_how_to_start_it(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 530, WELL_KNOWN: 530}))  # Cloudflare: no tunnel connected
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "does not answer for the Claude app" in script.out and "Fix: cloudflared tunnel --config" in script.out


def cloudflared_with(config: Path) -> str:
    """What ps shows for a cloudflared run as a service with ``config``."""
    return f"/usr/sbin/syslogd\n/opt/homebrew/bin/cloudflared --config {config} tunnel run home\n"


def test_the_running_cloudflared_s_own_config_is_read_without_asking_the_internet(setup, serve, claude, monkeypatch, tmp_path):
    fake = serve(june_server)
    good_install(setup, fake, claude, public_url=fake.url, connect_url="https://june.example.test")
    config = tmp_path / ".cloudflared" / "config.yml"
    config.parent.mkdir()
    config.write_text(WIDE)
    asked = []
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 403, WELL_KNOWN: 403, "/mcp": 403}, asked))
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True), processes=lambda: cloudflared_with(config)) == 1
    assert f"!!  Tunnel" in script.out and f"{config} sends all of https://june.example.test to June" in script.out
    assert f"Fix: in {config}, keep one rule for june.example.test, the one that sends it to June, with the line  path: '^/(mcp/?|oauth/.*|\\.well-known/oauth-.*)$'" in script.out
    assert asked == []  # the file was enough
    # Narrowed, the same file passes, even though Cloudflare still refuses this machine's fetches.
    config.write_text(WIDE.replace("    service: http://localhost", "    path: '^/(mcp/?|oauth/.*|\\.well-known/oauth-.*)$'\n    service: http://localhost"))
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True), processes=lambda: cloudflared_with(config))
    assert "ok  Tunnel" in script.out and f"carries only what the Claude app needs ({config})" in script.out
    # If the address still answers for everything, something other than this file carries it.
    monkeypatch.setattr(doctor, "answer", answers({"/healthz": 200, WELL_KNOWN: 200}))
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True), processes=lambda: cloudflared_with(config)) == 1
    assert f"Fix: {config} has the path, so another route serves june.example.test: look for it in Cloudflare's dashboard" in script.out


def test_every_failure_comes_with_its_fix(setup, serve, claude, monkeypatch):
    june_fake = serve(june_server)
    good_install(setup, june_fake, claude, public_url="http://127.0.0.1:9")
    key = setup.data / "secrets" / "anthropic_key"
    key.chmod(0o644)
    (setup.data / "secrets" / "bw_session").write_text("session\n")  # they use sign-ins, so bw is needed
    monkeypatch.setattr(doctor, "playwright_present", lambda: True)
    monkeypatch.setattr(doctor, "chromium_installed", lambda: False)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: False)
    script = Script()

    assert run_doctor(setup, script, FakeService(installed=True, running=False), which=lambda name: None) == 1

    out = script.out
    # A key file other people can read is one problem, and the brain is not tried with it (the server would refuse it too).
    assert "--  Brain" in out and "not checked until the key file is private" in out
    assert "!!  Key file" in out and f"Fix: chmod 600 {key}" in out
    assert "!!  Service" in out and "Fix: june start" in out
    assert "!!  Public URL" in out and "http://127.0.0.1:9 does not answer" in out
    assert "!!  Chromium" in out and "Fix: june install-browser" in out
    assert "!!  Bitwarden" in out and "Fix: brew install bitwarden-cli" in out
    assert out.count("Fix:") == 5 and "5 things to fix." in out
    assert claude.requests == []  # nothing was sent with that key
    no_secret(out, KEY)


def test_a_key_that_claude_does_not_accept_is_a_brain_failure(setup, serve, monkeypatch):
    june_fake = serve(june_server)
    rejecting = serve(claude_api("another-key"))  # does not know the saved key
    monkeypatch.setenv("ANTHROPIC_BASE_URL", rejecting.url)
    good_install(setup, june_fake, rejecting)
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  Brain" in script.out and "Claude did not answer: invalid key" in script.out
    assert "Fix: june setup" in script.out
    no_secret(script.out, KEY)


def test_the_doctor_reads_the_key_the_way_the_server_does(setup, serve, claude, monkeypatch):
    """No key file in the config: the key is in the environment variable, as config.claude_key says."""
    june_fake = serve(june_server)
    setup.seed(f'[server]\nport = {june_fake.port}\n[brain]\nprovider = "claude"\n')
    (setup.root / "SOUL.md").write_text("x")
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True))
    assert "Claude has no API key" in script.out and "Fix: june setup" in script.out
    assert "--  Key file" in script.out and "$ANTHROPIC_API_KEY, not a file" in script.out

    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0
    assert "Claude answers (…1234, claude-haiku-5-5)" in script.out
    assert claude.requests[-1].headers["x-api-key"] == KEY
    no_secret(script.out, KEY)

    # With a key file named, the file wins, as it does in the server.
    tomlwrite.write_private(setup.data / "claude.key", OTHER_KEY + "\n")
    setup.seed(setup.config.read_text() + '[claude]\napi_key_file = "claude.key"\n')
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0
    assert claude.requests[-1].headers["x-api-key"] == OTHER_KEY
    no_secret(script.out, KEY, OTHER_KEY)


def test_an_empty_key_file_is_said_without_showing_anything(setup, serve, claude):
    june_fake = serve(june_server)
    good_install(setup, june_fake, claude)
    tomlwrite.write_private(setup.data / "secrets" / "anthropic_key", "\n")
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  Brain" in script.out and "should hold only the key" in script.out
    assert str(setup.data) not in "".join(line for line in script.lines if "Brain" in line)  # the message names the file, not the path


def test_a_failure_prints_exactly_one_fix_line(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: False)
    script = Script()
    run_doctor(setup, script, FakeService(), which=lambda name: None)
    lines = script.lines
    for index, line in enumerate(lines):
        if line.startswith("!! "):
            assert lines[index + 1].lstrip().startswith("Fix: "), line
    assert "Fix: june setup" in script.out  # the service was never installed


def test_the_doctor_checks_a_local_model(setup, serve):
    models = serve(model_server)
    june_fake = serve(june_server)
    (setup.root / "SOUL.md").parent.mkdir(parents=True, exist_ok=True)
    (setup.root / "SOUL.md").write_text("x")
    setup.seed(f'[server]\nport = {june_fake.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{models.url}/v1"\nmain_model = "beta-8b"\nfast_model = "beta-8b"\n')
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0
    assert f"beta-8b answers at {models.url}/v1" in script.out
    assert "--  Key file" in script.out  # no key with a local model

    setup.seed(f'[server]\nport = {june_fake.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{models.url}/v1"\nmain_model = "not-served"\n')
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "not-served is not on the model server" in script.out


def test_the_doctor_without_a_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JUNE_HOME", str(tmp_path / "nowhere"))
    script = Script()
    assert doctor.run([], script.tools()) == 1
    assert "!!  Config" in script.out and "Fix: june setup" in script.out


def test_the_doctor_with_a_damaged_config(setup):
    setup.seed("[server\n")
    script = Script()
    assert doctor.run(["--config", str(setup.config)], script.tools()) == 1
    assert "!!  Config" in script.out and "Fix: open" in script.out


def test_the_doctor_in_a_container_points_to_compose(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude)
    setup.seed(setup.config.read_text().replace(f"port = {fake.port}", "port = 9"))  # nothing answers there
    script = Script()
    run_doctor(setup, script, None, container=True)
    assert "Fix: docker compose up -d" in script.out


def test_a_missing_personality_file_is_fixed_by_the_installer_not_by_setup(setup, serve, claude):
    """Setup downloads nothing any more, so the doctor must not send you to it."""
    fake = serve(june_server)
    good_install(setup, fake, claude)
    (setup.root / "SOUL.md").unlink()
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1
    assert "!!  SOUL.md" in script.out
    assert f"Fix: run the install line again, or copy SOUL.md from the repository into {setup.root}" in script.out
    assert "Fix: june setup" not in script.out


def test_the_doctor_says_a_phone_on_plain_http_cannot_pair_or_approve(setup, serve, claude):
    fake = serve(june_server)
    good_install(setup, fake, claude, host="0.0.0.0")  # the home network: no https address, and June listens on the network
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0  # worth a look, not a failure
    assert "??  Phone" in script.out and PLAIN_HTTP_NOTE in script.out
    assert "Fix: run june setup and pick Tailscale" in script.out


def with_home_wifi(setup) -> None:
    setup.config.write_text(setup.config.read_text().replace("[server]\n", "[server]\nhome_wifi = true\n", 1))


def test_the_doctor_with_home_wifi_and_its_key_says_the_phone_can_pair(setup, serve, claude, monkeypatch):
    from june_server import home_tls

    fake = serve(june_server)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: True)
    good_install(setup, fake, claude, host="0.0.0.0")
    with_home_wifi(setup)
    made = home_tls.ensure(setup.data, [str(ipaddress.ip_address("203.0.113.7"))])
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True))
    assert PLAIN_HTTP_NOTE not in script.out and "??  Phone" not in script.out
    assert "ok  Home Wi-Fi" in script.out and home_tls.fingerprint(made.pin) in script.out


def test_the_doctor_in_a_container_says_home_wifi_is_off_there(setup, serve, claude, monkeypatch):
    from june_server import home_tls

    fake = serve(june_server)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: True)
    good_install(setup, fake, claude, host="0.0.0.0")
    with_home_wifi(setup)
    home_tls.ensure(setup.data, [str(ipaddress.ip_address("203.0.113.7"))])
    script = Script()
    run_doctor(setup, script, None, container=True)
    assert "??  Home Wi-Fi" in script.out and "Off in a container" in script.out
    assert PLAIN_HTTP_NOTE in script.out  # and the phone can't pair there


def test_the_doctor_says_nothing_when_a_phone_can_approve(setup, serve, claude, monkeypatch):
    """Over https, over a Tailscale address, or from this machine, the server takes a pairing and an approval."""
    fake = serve(june_server)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: True)
    for server in (
        {"public_url": "https://studio.example-tailnet.test", "host": "127.0.0.1"},  # behind tailscale serve
        {"public_url": f"http://{TAILSCALE_FIRST}:8787", "host": "0.0.0.0"},  # a Tailscale address, plain http
        {"host": "127.0.0.1"},  # this machine only
        {"host": TAILSCALE_FIRST},  # June listens on a Tailscale address only
    ):
        good_install(setup, fake, claude, **server)
        script = Script()
        run_doctor(setup, script, FakeService(installed=True, running=True))
        assert PLAIN_HTTP_NOTE not in script.out, server


def test_the_doctor_in_a_container_says_it_too_unless_there_is_an_https_address(setup, serve, claude, monkeypatch):
    """The config's host says nothing in a container (compose publishes the port), so only the address counts."""
    fake = serve(june_server)
    monkeypatch.setattr(doctor, "healthy", lambda address, timeout=3.0: True)
    good_install(setup, fake, claude)
    script = Script()
    run_doctor(setup, script, None, container=True)
    assert PLAIN_HTTP_NOTE in script.out
    good_install(setup, fake, claude, public_url="https://june.example.test")
    script = Script()
    run_doctor(setup, script, None, container=True)
    assert PLAIN_HTTP_NOTE not in script.out


def test_chromium_is_looked_for_where_playwright_puts_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "not-there"))
    assert not checks.chromium_installed()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    assert not checks.chromium_installed()
    (tmp_path / "ffmpeg-1011").mkdir()  # something else Playwright keeps there
    assert not checks.chromium_installed()
    (tmp_path / "chromium-1234").mkdir()  # `playwright install chromium`
    assert checks.chromium_installed()


def test_the_headless_shell_alone_counts_as_chromium(tmp_path, monkeypatch):
    """The Docker image installs only the shell (`--only-shell`), and that is what June's headless browser runs."""
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    (tmp_path / "chromium_headless_shell-1234").mkdir()
    assert checks.chromium_installed()


def test_a_june_without_the_browser_skips_that_check(setup, serve, claude, monkeypatch):
    fake = serve(june_server)
    good_install(setup, fake, claude)
    monkeypatch.setattr(doctor, "playwright_present", lambda: False)
    script = Script()
    run_doctor(setup, script, FakeService(installed=True, running=True))
    assert "--  Chromium" in script.out


# --- start, stop, status, pair ---------------------------------------------------------------------------------------


def test_start_stop_restart_status_uninstall(setup, running_june, capsys):
    from june_server import control

    service = FakeService(installed=True, running=False)
    script = Script()
    tools = script.tools(service)
    base = ["--config", str(setup.config)]
    assert control.run("start", base, tools) == 0 and "June is running." in script.out
    assert control.run("status", base, tools) == 0
    assert "Background service: running" in script.out and "Paired phones: 0" in script.out
    assert control.run("restart", base, tools) == 0
    assert control.run("stop", base, tools) == 0 and "June stopped." in script.out
    assert [call[0] for call in service.calls] == ["start", "restart", "stop"]
    assert control.run("uninstall", base, tools) == 0 and ("remove",) in service.calls
    assert "uv tool uninstall june-server" in script.out
    assert control.run("stop", base, tools) == 1 and "Run june setup." in script.out  # no longer installed


def test_pair_opens_a_window_for_a_running_june(setup, running_june):
    from june_server import control

    script = Script()
    setup.pair_when_asked(script, name="Alex's phone")
    assert control.run("pair", ["--config", str(setup.config)], script.tools(FakeService())) == 0
    assert "Paired: Alex's phone." in script.out
    assert PLAIN_HTTP_NOTE in script.out and "june://" not in script.out  # running_june is the home network over plain http


def test_install_browser_without_playwright_says_so(monkeypatch):
    from june_server import control

    monkeypatch.setattr(control, "playwright_present", lambda: False)
    script = Script()
    assert control.install_browser(script.tools()) == 0
    assert "no browser yet" in script.out


# --- the server side of pairing ----------------------------------------------------------------------------------------


def test_the_server_never_prints_a_pairing_code_and_clears_an_old_one(tmp_path, monkeypatch, capsys):
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    data = tmp_path / "data"
    old = devices.open_window(data, seconds=60, epoch=lambda: 1.0)  # a window that ran out long ago
    code_file = data / "secrets" / "pairing_code"
    assert code_file.read_text().strip() == old.code
    seen = {}

    def run(self):
        seen["code_file"] = code_file.exists()

    monkeypatch.setattr("june_server.cli.Server.run", run)
    main(["--config", str(config)])
    out = capsys.readouterr()
    assert seen == {"code_file": False} and not (data / "pairing.json").exists()
    assert old.code not in out.out + out.err
    assert "Pairing is closed" in out.out and "june pair" in out.out


def test_a_window_keeps_its_code_in_private_files(tmp_path):
    window = devices.open_window(tmp_path / "data")
    for name in ("pairing.json", "secrets/pairing_code"):
        assert stat.S_IMODE((tmp_path / "data" / name).stat().st_mode) == 0o600
    assert (tmp_path / "data" / "secrets" / "pairing_code").read_text().strip() == window.code
    assert window.code not in (tmp_path / "data" / "pairing.json").read_text()  # only a hash of it


def test_a_server_started_by_hand_finds_the_installed_settings(tmp_path, monkeypatch, capsys):
    """After declining the background service, `june serve` from any folder uses what setup wrote."""
    install = tmp_path / "installed"
    config = install / "config" / "june.local.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[server]\nport = 8123\ndata_dir = "data"\n')
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("JUNE_HOME", str(install))
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    june(["serve", "--pair-code", PAIR_CODE])
    out = capsys.readouterr().out
    assert f"Config: {config}" in out and ":8123/v1" in out
    assert (install / "data").is_dir() and not (elsewhere / "data").exists()  # relative paths mean what they meant to setup


def test_a_relative_june_home_still_works_after_the_server_changes_folders(tmp_path, monkeypatch, capsys):
    config = tmp_path / "rel-home" / "config" / "june.local.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[server]\nport = 8125\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JUNE_HOME", "rel-home")
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    june(["serve", "--pair-code", PAIR_CODE])
    assert ":8125/v1" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # it finds the config; the one thing to fix is that this install has no SOUL.md
        june(["check"])
    assert f"ok  Config       {config}" in capsys.readouterr().out


def test_connections_use_the_installed_data_folder(tmp_path, monkeypatch, capsys):
    install = tmp_path / "installed"
    (install / "config").mkdir(parents=True)
    (install / "config" / "june.local.toml").write_text('[server]\ndata_dir = "data"\n')
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    folders = []
    monkeypatch.setattr("june_server.connect.admin.Connections", lambda folder: folders.append(folder) or SimpleNamespace(connections=lambda: [], registration_until=lambda: None))
    monkeypatch.setenv("JUNE_HOME", str(install))
    monkeypatch.chdir(elsewhere)
    june(["connections"])
    assert [folder.resolve() for folder in folders] == [(install / "data" / "connect").resolve()]
    # An explicit config still decides.
    other = tmp_path / "other.toml"
    other.write_text(f'[server]\ndata_dir = "{tmp_path / "other-data"}"\n')
    june(["connections", "--config", str(other)])
    assert folders[-1] == tmp_path / "other-data" / "connect"
    # Abbreviations count too, and a relative path means the folder it was typed in.
    monkeypatch.chdir(tmp_path)
    for flag in (["--conf", "other.toml"], ["--conf=other.toml"], ["--c", "other.toml"]):
        june(["connections", *flag])
        assert folders[-1] == tmp_path / "other-data" / "connect", flag
        assert Path.cwd() == tmp_path, flag  # it did not move to the install folder


def test_an_explicit_config_still_wins_over_the_installed_one(tmp_path, monkeypatch, capsys):
    install = tmp_path / "installed"
    (install / "config").mkdir(parents=True)
    (install / "config" / "june.local.toml").write_text("[server]\nport = 8123\n")
    other = tmp_path / "other.toml"
    other.write_text(f'[server]\nport = 8124\ndata_dir = "{tmp_path / "data"}"\n')
    monkeypatch.setenv("JUNE_HOME", str(install))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    main(["--config", str(other), "--pair-code", PAIR_CODE])
    out = capsys.readouterr().out
    assert f"Config: {other}" in out and ":8124/v1" in out


# --- the command line ----------------------------------------------------------------------------------------------------


def test_june_with_no_command_lists_them(capsys):
    june([])
    out = capsys.readouterr().out
    for command in ("setup", "doctor", "pair", "start", "stop", "logs", "install-browser", "uninstall", "serve"):
        assert f"june {command}" in out


def test_june_does_not_start_the_server_by_accident(capsys):
    with pytest.raises(SystemExit) as stop:
        june(["--port", "1"])
    assert stop.value.code == 2
    assert "is not a command" in capsys.readouterr().err


def test_the_june_command_is_installed():
    pyproject = tomllib.loads((REPO / "server" / "pyproject.toml").read_text())
    assert pyproject["project"]["scripts"]["june"] == "june_server.cli:june"
    assert pyproject["project"]["scripts"]["june-server"] == "june_server.cli:main"


# --- where a June install keeps things -------------------------------------------------------------------------------------


def test_the_config_is_found_in_junes_own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "in_container", lambda: False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JUNE_HOME", str(tmp_path / "home"))
    assert home.resolve_config() is None
    assert home.resolve_config(create=True) == tmp_path / "home" / "config" / "june.local.toml"
    (tmp_path / "home" / "config").mkdir(parents=True)
    (tmp_path / "home" / "config" / "june.local.toml").write_text("")
    assert home.resolve_config() == tmp_path / "home" / "config" / "june.local.toml"
    other = tmp_path / "elsewhere.toml"
    assert home.resolve_config(other) == other


def test_a_relative_data_folder_is_relative_to_the_folder_with_config_in_it(tmp_path):
    path = tmp_path / "config" / "june.local.toml"
    path.parent.mkdir()
    path.write_text('[server]\ndata_dir = "data"\n')
    assert home.load_view(path).data_dir == tmp_path.resolve() / "data"


# --- the install script and the docs ----------------------------------------------------------------------------------------


INSTALL_LINE = "curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh"


def test_the_install_script_is_valid_and_does_what_it_says():
    import subprocess

    script = REPO / "server" / "deploy" / "install.sh"
    assert script.stat().st_mode & 0o111, "the script must be executable"
    subprocess.run(["sh", "-n", str(script)], check=True)
    text = script.read_text()
    for step in ("astral.sh/uv/${UV_VERSION}/install.sh", "UV_INSTALLER_SHA256=", "uv tool install", "subdirectory=server", "june install-browser", "june setup"):
        assert step in text
    assert "astral.sh/uv/install.sh" not in text  # uv's installer is pinned and checked, never "latest"
    # It may tell you to use sudo (in a message), but it never runs it.
    for line in text.splitlines():
        if "sudo" in line:
            assert line.lstrip().startswith(("#", "stop ")), line


def test_the_docs_show_the_install_line_and_link_to_the_setup_guide():
    readme = (REPO / "README.md").read_text()
    guide = (REPO / "docs" / "setup.md").read_text()
    assert INSTALL_LINE in readme and INSTALL_LINE in guide
    assert "docs/setup.md" in readme
    deploy = (REPO / "server" / "docs" / "deploy.md").read_text()
    assert "docker compose run --rm june june setup" in deploy


def test_the_doctor_prints_each_hardening_finding_with_its_fix(setup, serve, claude, monkeypatch):
    from june_server.hardening import Finding

    june_fake = serve(june_server)
    good_install(setup, june_fake, claude)
    findings = [
        Finding("fail", "Other accounts on this Mac can open June's data folder.", "~/.june", "chmod 700 ~/.june"),
        Finding("warn", "There is no daily spending cap.", fix="Set daily_spending_cap."),
        Finding("ok", "The disk is encrypted (FileVault)."),
    ]
    monkeypatch.setattr(doctor.hardening, "check_all", lambda settings, fix=False: findings)
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 1  # the fail counts, the warn does not
    assert "!!  Hardening    Other accounts on this Mac can open June's data folder. (~/.june)" in script.out
    assert "Fix: chmod 700 ~/.june" in script.out
    assert "??  Hardening    There is no daily spending cap." in script.out
    assert "ok  Hardening    1 check passed" in script.out
    assert "1 thing to fix" in script.out


def test_the_doctor_warns_when_the_sandbox_is_off_and_still_passes(setup, serve, claude, monkeypatch):
    june_fake = serve(june_server)
    good_install(setup, june_fake, claude)
    monkeypatch.setenv(doctor.sandbox.OFF_VARIABLE, "off")
    script = Script()
    assert run_doctor(setup, script, FakeService(installed=True, running=True)) == 0
    assert "??  Sandbox      JUNE_COMMAND_SANDBOX=off, so commands June runs are not sandboxed" in script.out
    assert "Fix: unset JUNE_COMMAND_SANDBOX" in script.out


# --- june pair, without a link, without settings, and in the right folder ------------------------------------------------


def test_pairing_on_a_machine_that_listens_only_on_itself_shows_the_code_alone(setup, running_june, monkeypatch):
    setup.seed(f'[server]\nhost = "127.0.0.1"\nport = {running_june.port}\n')
    script = Script()
    setup.pair_when_asked(script)
    assert control.run("pair", ["--config", str(setup.config)], script.tools()) == 0
    assert f"Code: {PAIR_CODE}" in script.out and "no link for a phone" in script.out
    assert "june://" not in script.out and "Paired: Test phone." in script.out
    assert PLAIN_HTTP_NOTE not in script.out  # a client on this machine can pair and approve


def test_pairing_without_any_settings_uses_the_default_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JUNE_HOME", str(tmp_path / "nowhere"))
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.setattr(wizard, "healthy", lambda address, timeout=3.0: True)
    script = Script()

    def pair(count):
        if count == 1:
            # The server, started here with the defaults, accepts the code that was shown.
            Devices(tmp_path / "data").pair(PAIR_CODE, "Laptop", "here")

    script.on_sleep = pair
    monkeypatch.setattr(wizard, "devices_in", lambda folder: {} if not script.slept else json.loads((folder / "devices.json").read_text()))
    assert control.run("pair", [], script.tools()) == 0
    assert "No settings found" in script.out and f"Code: {PAIR_CODE}" in script.out
    assert (tmp_path / "data" / "devices.json").is_file()


def test_commands_use_the_configured_folder_unless_told_otherwise(tmp_path, monkeypatch):
    """A relative data_dir is the folder with config/ in it. A folder that merely exists in the current directory
    is never taken for the server's: it could belong to another installation. --data-dir says so explicitly."""
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "config" / "june.local.toml").write_text('[server]\ndata_dir = "data"\n')
    (root / "server" / "data").mkdir(parents=True)
    (root / "server" / "data" / "devices.json").write_text(json.dumps({"ab" * 32: {"device_name": "Other phone"}}))
    monkeypatch.chdir(root / "server")
    view = home.load_view(root / "config" / "june.local.toml")
    assert devices.data_folder(view) == root / "data"  # missing, but still the configured one
    assert devices.data_folder(view, Path("data")) == root / "server" / "data"
    lines = []
    config = str(root / "config" / "june.local.toml")
    control.run("devices", ["--config", config], Tools(say=lines.append))
    assert "Other phone" not in "\n".join(lines) and "No phones are paired" in "\n".join(lines)
    control.run("devices", ["--config", config, "--data-dir", "data"], Tools(say=lines.append))
    assert "Other phone" in "\n".join(lines)


# --- the model runtime: llama.cpp, Lemonade, LM Studio or another server -----------------------------------
#
# Each fake below answers the way its program does, quirks included. Nothing here starts a real runtime.


def models_answer(ids, **row):
    return 200, {"object": "list", "data": [{"id": name, "object": "model", **row} for name in ids]}


def llamacpp_server(ids=("gpt-oss-20b",), loading=0):
    """llama-server: answers 503 while it loads, names the model by its file path unless started with --alias,
    and sends the list under both ``models`` and ``data``."""
    state = {"loading": loading}

    def answer(method, path, headers, body):
        if path != "/v1/models":
            return 404, {}
        if state["loading"]:
            state["loading"] -= 1
            return 503, {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}}
        listed = [{"id": name, "model": name, "object": "model", "owned_by": "llamacpp"} for name in ids]
        return 200, {"object": "list", "models": listed, "data": listed}

    return answer


def lemonade_server(ids=("Qwen3-30B-A3B-GGUF", "nomic-embed-text-v1-GGUF")):
    """Lemonade: lists only what has been downloaded, each with labels, and its embedding models too."""

    def answer(method, path, headers, body):
        if path not in ("/v1/models", "/api/v1/models"):
            return 404, {}
        rows = [{"id": name, "object": "model", "owned_by": "lemonade", "downloaded": True, "labels": ["embeddings"] if "embed" in name else ["tool-calling"]} for name in ids]
        return 200, {"object": "list", "data": rows}

    return answer


def lmstudio_server(ids=("gpt-oss-20b", "qwen3-30b-a3b", "text-embedding-nomic-embed-text-v1.5")):
    """LM Studio: lists the models on disk, embedding models included."""

    def answer(method, path, headers, body):
        return models_answer(ids, owned_by="organization_owner") if path == "/v1/models" else (404, {})

    return answer


def keyed_server(method, path, headers, body):
    return 401, {"error": {"message": "Invalid API Key", "type": "authentication_error"}}


real_looks_like_ryzen_ai = wizard.looks_like_ryzen_ai


@pytest.fixture(autouse=True)
def no_ryzen_ai(monkeypatch):
    """Whether Lemonade is offered must never depend on the machine that runs the tests."""
    monkeypatch.setattr(wizard, "looks_like_ryzen_ai", lambda *args: False)


def lemonade_at(monkeypatch, url):
    monkeypatch.setattr(wizard, "LEMONADE", dataclasses.replace(wizard.LEMONADE, url=url))


def run_runtime_step(setup, *answers, secrets=()):
    """Choose a local model server, answer the runtime questions, then skip phone access and the service."""
    script = Script(["", "", "2", *answers, "", "n"], secrets)
    run_wizard(setup, script, FakeService())
    return script


def test_llamacpp_is_the_default_and_its_address_is_the_one_in_the_docs(setup, running_june, serve):
    script = run_runtime_step(setup, "", "", "n")  # the runtime, the default address, no retry
    assert "1. llama.cpp (llama-server). Open source. The default." in script.out
    assert [line for line in script.lines if line.startswith("Pick one")][1] == "Pick one [1]: "  # the runtime question
    assert any(line.startswith("Model server address [http://localhost:9931/v1]") for line in script.lines)


def test_llamacpp_one_model_is_used_for_both_jobs_and_nothing_is_downloaded(setup, running_june, serve):
    server = serve(llamacpp_server(["gpt-oss-20b"]))
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "", "")
    gpu = setup.toml()["machines"]["gpu"]
    assert gpu == {"base_url": f"{server.url}/v1", "main_model": "gpt-oss-20b", "fast_model": "gpt-oss-20b"}
    assert "llama-server serves one model. June uses it for both jobs." in script.out
    assert [(r.method, r.path) for r in server.requests] == [("GET", "/v1/models")]  # it only looks


def test_llamacpp_model_named_by_file_path_gets_a_hint(setup, running_june, serve):
    server = serve(llamacpp_server(["../models/gpt-oss-20b-mxfp4.gguf"]))
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "", "")
    assert setup.toml()["machines"]["gpu"]["main_model"] == "../models/gpt-oss-20b-mxfp4.gguf"
    assert "The name is a file path. Start llama-server with --alias NAME for a shorter one." in script.out


def test_llamacpp_still_loading_is_not_taken_for_down(setup, running_june, serve):
    server = serve(llamacpp_server(["gpt-oss-20b"], loading=1))
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "y", "", "", "")  # the first look gets a 503; try again
    assert "It answers but is still loading its model. Wait until it is ready, then try again." in script.out
    assert setup.toml()["machines"]["gpu"]["main_model"] == "gpt-oss-20b"


def test_llamacpp_router_mode_lists_several_models(setup, running_june, serve):
    server = serve(llamacpp_server(["ggml-org/gpt-oss-20b-GGUF:MXFP4", "Qwen/Qwen3-30B-A3B-GGUF:Q4_K_M"]))
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "1", "2")
    assert "Found 2 models:" in script.out and "llama-server serves one model" not in script.out
    gpu = setup.toml()["machines"]["gpu"]
    assert (gpu["main_model"], gpu["fast_model"]) == ("ggml-org/gpt-oss-20b-GGUF:MXFP4", "Qwen/Qwen3-30B-A3B-GGUF:Q4_K_M")


def test_nothing_answering_says_what_to_start_and_how(setup, running_june):
    script = run_runtime_step(setup, "1", "http://127.0.0.1:9/v1", "n")
    lines = script.lines
    first = lines.index("Could not reach the model server at http://127.0.0.1:9/v1.")
    assert lines[first + 1].startswith("Start the server first, for example: llama-server -hf ")
    assert "--jinja" in lines[first + 1]
    assert lines[first + 2] == "The settings June needs are in server/docs/models.md."
    assert lines[first + 3].startswith("Try again?")  # two lines, then the question
    assert "machines" not in setup.toml()


def test_each_runtime_says_its_own_start_line(setup, running_june):
    script = run_runtime_step(setup, "2", "http://127.0.0.1:9/v1", "n")  # no Lemonade here, so 2 is LM Studio
    assert "Start the LM Studio server first, for example: lms server start" in script.out
    script = run_runtime_step(setup, "3", "http://127.0.0.1:9/v1", "n")
    assert "Ollama is http://localhost:11434/v1." in script.out and "llama-server -hf" not in script.out


def test_a_server_that_wants_an_api_key_is_explained(setup, running_june, serve):
    server = serve(keyed_server)
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "n")
    assert "It asks for an API key, and June does not send one to the model server yet. Start it without one." in script.out
    assert "machines" not in setup.toml()


def test_lemonade_is_not_offered_without_a_ryzen_ai_machine_or_an_answer(setup, running_june):
    script = run_runtime_step(setup, "2", "http://127.0.0.1:9/v1", "n")
    assert "made by AMD" not in script.out and "2. Lemonade" not in script.out
    assert "2. LM Studio. Free to use, but not open source." in script.out


def test_lemonade_is_offered_on_a_ryzen_ai_machine(setup, running_june, monkeypatch):
    monkeypatch.setattr(wizard, "looks_like_ryzen_ai", lambda *args: True)
    script = run_runtime_step(setup, "2", "http://127.0.0.1:9/v1", "n")
    assert "2. Lemonade. Open source, made by AMD for Ryzen AI machines." in script.out
    assert "3. LM Studio." in script.out
    assert any(line.startswith("Model server address [http://localhost:13305/v1]") for line in script.lines)
    assert "Lemonade runs as a service on this machine. Check it with: lemonade status" in script.out


def test_ryzen_ai_is_read_from_the_processor_name(tmp_path):
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("processor\t: 0\nmodel name\t: AMD RYZEN AI MAX+ 395 w/ Radeon 8060S\n")
    assert real_looks_like_ryzen_ai(cpuinfo)
    cpuinfo.write_text("processor\t: 0\nmodel name\t: AMD Ryzen 7 7840U w/ Radeon 780M\nflags\t: ryzen ai\n")
    assert not real_looks_like_ryzen_ai(cpuinfo)  # only the processor name counts
    assert not real_looks_like_ryzen_ai(tmp_path / "missing")  # a Mac, or anything without /proc


def test_lemonade_is_offered_when_its_address_answers(setup, running_june, serve, monkeypatch):
    server = serve(lemonade_server())
    lemonade_at(monkeypatch, f"{server.url}/v1")
    script = run_runtime_step(setup, "2", "", "", "")  # Lemonade, its address, then the models
    assert "2. Lemonade." in script.out
    assert setup.toml()["machines"]["gpu"]["base_url"] == f"{server.url}/v1"


def test_lemonade_lists_downloaded_models_and_leaves_out_embedding_models(setup, running_june, serve, monkeypatch):
    server = serve(lemonade_server(["Qwen3-30B-A3B-GGUF", "gpt-oss-20b-GGUF", "nomic-embed-text-v1-GGUF"]))
    lemonade_at(monkeypatch, f"{server.url}/v1")
    script = run_runtime_step(setup, "2", "", "2", "1")
    assert "Found 2 models:" in script.out and "nomic" not in script.out
    gpu = setup.toml()["machines"]["gpu"]
    assert (gpu["main_model"], gpu["fast_model"]) == ("gpt-oss-20b-GGUF", "Qwen3-30B-A3B-GGUF")


def test_lemonade_with_nothing_downloaded_says_how_to_get_a_model(setup, running_june, serve, monkeypatch):
    server = serve(lemonade_server([]))
    lemonade_at(monkeypatch, f"{server.url}/v1")
    script = run_runtime_step(setup, "2", "", "my-model", "")
    assert "The server answers but lists no models." in script.out
    assert "Lemonade lists only models it has downloaded. Run lemonade pull with a model name, then run setup again." in script.out
    assert setup.toml()["machines"]["gpu"]["main_model"] == "my-model"  # an id can still be typed


def test_lmstudio_still_works_and_says_nothing_about_which_models_are_embeddings(setup, running_june, serve, monkeypatch):
    server = serve(lmstudio_server())
    monkeypatch.setattr(wizard, "LMSTUDIO", dataclasses.replace(wizard.LMSTUDIO, url=f"{server.url}/v1"))
    script = run_runtime_step(setup, "2", "", "1", "2")
    assert "Found 3 models:" in script.out  # LM Studio does not label them, so nothing is guessed from the names
    gpu = setup.toml()["machines"]["gpu"]
    assert gpu == {"base_url": f"{server.url}/v1", "main_model": "gpt-oss-20b", "fast_model": "qwen3-30b-a3b"}


def test_another_server_is_taken_at_the_address_typed(setup, running_june, serve):
    server = serve(lmstudio_server(["llama3.2:3b"]))
    script = run_runtime_step(setup, "3", f"{server.url}/v1", "", "")
    assert setup.toml()["machines"]["gpu"]["base_url"] == f"{server.url}/v1"
    assert any(line.startswith("Model server address:") for line in script.lines)  # no default address for "another"


def test_a_second_run_defaults_to_the_runtime_of_the_saved_address(setup, running_june, serve, monkeypatch):
    server = serve(lemonade_server())
    lemonade_at(monkeypatch, f"{server.url}/v1")
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{server.url}/v1"\nmain_model = "Qwen3-30B-A3B-GGUF"\nfast_model = "Qwen3-30B-A3B-GGUF"\n')
    script = run_runtime_step(setup, "", "", "", "")  # keep the runtime, the address and both models
    assert any(line.startswith("Pick one [2]") for line in script.lines)  # Lemonade, found again by its port
    assert any(line.startswith(f"Model server address [{server.url}/v1]") for line in script.lines)
    gpu = setup.toml()["machines"]["gpu"]
    assert gpu == {"base_url": f"{server.url}/v1", "main_model": "Qwen3-30B-A3B-GGUF", "fast_model": "Qwen3-30B-A3B-GGUF"}


def test_the_saved_address_is_not_offered_for_a_different_runtime(setup, running_june, monkeypatch):
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "http://localhost:1234/v1"\n')
    script = run_runtime_step(setup, "1", "n")  # LM Studio was set; llama.cpp is picked, so its own address shows
    assert any(line.startswith("Model server address [http://localhost:9931/v1]") for line in script.lines)


def test_another_server_needs_an_address_typed(setup, running_june):
    script = run_runtime_step(setup, "3", "", "http://127.0.0.1:9/v1", "n")  # nothing typed, asked again, then no retry
    assert "Type the address, like http://localhost:11434/v1." in script.out
    assert "http:///" not in script.out


def test_runtimes_are_told_apart_by_port():
    assert wizard.runtime_of("http://localhost:9931/v1") is wizard.LLAMACPP
    assert wizard.runtime_of("http://box.example.test:13305/v1") is wizard.LEMONADE
    assert wizard.runtime_of("http://localhost:1234/v1") is wizard.LMSTUDIO
    assert wizard.runtime_of("http://localhost:11434/v1") is wizard.OTHER
    assert wizard.runtime_of("") is wizard.OTHER


def test_the_probe_names_how_a_server_answered(serve):
    from june_server.probe import look_at, models_at

    up = look_at(f"{serve(llamacpp_server(['m'])).url}/v1")
    assert (up.state, up.models) == ("up", ["m"])
    assert look_at(f"{serve(llamacpp_server(['m'], loading=1)).url}/v1").state == "loading"
    assert look_at(f"{serve(keyed_server).url}/v1").state == "needs key"
    assert look_at("http://127.0.0.1:9/v1").state == "down" and models_at("http://127.0.0.1:9/v1") is None
    assert look_at("ftp://example.test/v1").state == "down"
    only_models = serve(lambda method, path, headers, body: (200, {"models": [{"model": "a"}, {"name": "b"}]}))
    assert look_at(f"{only_models.url}/v1").models == ["a", "b"]  # a list under "models" only
    not_a_list = serve(lambda method, path, headers, body: (200, {"error": "nope"}))
    assert look_at(f"{not_a_list.url}/v1").state == "down"


def test_a_chat_alias_that_says_embed_is_kept(setup, running_june, serve):
    """Names are the owner's: only a label from the server itself takes a model out of the list."""
    server = serve(llamacpp_server(["embedded-assistant", "gpt-oss-20b"]))
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{server.url}/v1"\nmain_model = "embedded-assistant"\nfast_model = "gpt-oss-20b"\n')
    script = run_runtime_step(setup, "", "", "", "")  # keep the runtime, the address and both models
    assert "Found 2 models:" in script.out
    gpu = setup.toml()["machines"]["gpu"]
    assert (gpu["main_model"], gpu["fast_model"]) == ("embedded-assistant", "gpt-oss-20b")


def test_a_server_that_says_a_model_cannot_chat_is_believed(serve):
    from june_server.probe import look_at

    def answer(method, path, headers, body):
        rows = [
            {"id": "chatty", "architecture": {"output_modalities": ["text"]}},
            {"id": "vectors", "architecture": {"output_modalities": ["embedding"]}},
            {"id": "ranker", "labels": ["reranking"]},
            {"id": "plain"},
        ]
        return 200, {"data": rows}

    seen = look_at(f"{serve(answer).url}/v1")
    assert seen.not_chat == ("vectors", "ranker")
    assert wizard.worth_picking(seen) == ["chatty", "plain"]
    only_embeddings = look_at(f"{serve(lambda *args: (200, {'data': [{'id': 'v', 'labels': ['embeddings']}]})).url}/v1")
    assert wizard.worth_picking(only_embeddings) == ["v"]  # never an empty list for a server that has models


def test_a_saved_address_with_a_bad_port_can_be_replaced(setup, running_june, serve):
    server = serve(llamacpp_server(["gpt-oss-20b"]))
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "http://box.example.test:12x/v1"\nmain_model = "gpt-oss-20b"\n')
    assert wizard.runtime_of("http://box.example.test:12x/v1") is wizard.OTHER
    script = run_runtime_step(setup, "1", f"{server.url}/v1", "", "")
    assert setup.toml()["machines"]["gpu"]["base_url"] == f"{server.url}/v1"
    assert any(line.startswith("Model server address [http://localhost:9931/v1]") for line in script.lines)


def test_an_address_with_a_bad_port_is_a_server_that_does_not_answer():
    from june_server.probe import look_at

    assert look_at("http://127.0.0.1:12x/v1").state == "down"
    assert look_at("http://127.0.0.1:99999/v1").state == "down"


def test_nothing_is_picked_for_you_among_several_models(setup, running_june, serve):
    """LM Studio does not say which models are embeddings. With an embedding model first and no saved choice,
    Enter must not save it."""
    server = serve(lmstudio_server(["text-embedding-nomic-embed-text-v1.5", "gpt-oss-20b"]))
    script = run_runtime_step(setup, "2", f"{server.url}/v1", "", "2", "")  # Enter on the main model is refused, 2 is taken, fast follows it
    assert "Pick a chat model. The list may include models that cannot chat, such as embedding models." in script.out
    assert "Pick a number from 1 to 2, or an id from the list." in script.out
    assert any(line.startswith("Main model, number or id: ") for line in script.lines)  # no default shown
    assert any(line.startswith("Fast model, number or id [2]: ") for line in script.lines)  # the fast one follows the main
    gpu = setup.toml()["machines"]["gpu"]
    assert (gpu["main_model"], gpu["fast_model"]) == ("gpt-oss-20b", "gpt-oss-20b")


def test_a_saved_model_that_the_server_no_longer_lists_is_not_kept_silently(setup, running_june, serve):
    server = serve(lmstudio_server(["alpha", "beta"]))
    setup.seed(f'[server]\nport = {running_june.port}\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{server.url}/v1"\nmain_model = "gone"\nfast_model = "gone"\n')
    script = run_runtime_step(setup, "", "", "2", "")  # the saved address is another server's: keep it, then pick 2
    assert any(line.startswith("Main model, number or id: ") for line in script.lines)


def test_odd_model_metadata_does_not_hide_the_server(serve):
    from june_server.probe import look_at

    rows = [
        {"id": "a", "architecture": "llama", "labels": [{"name": "x"}]},
        {"id": "b", "architecture": None, "labels": "vision"},
        {"id": "c", "labels": ["embeddings"]},
    ]
    seen = look_at(f"{serve(lambda *args: (200, {'data': rows})).url}/v1")
    assert (seen.state, seen.models, seen.not_chat) == ("up", ["a", "b", "c"], ("c",))
