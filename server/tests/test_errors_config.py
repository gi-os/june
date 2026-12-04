"""The error shape, and reading config."""

from pathlib import Path

import pytest

from helpers import fails
from june_server import config
from june_server.cli import main

REPO = Path(__file__).resolve().parents[2]

# --- errors -----------------------------------------------------------------


def test_unknown_paths_use_the_error_shape(client):
    fails(client.get("/v1/nope"), 404, "not_found")
    fails(client.get("/elsewhere"), 404, "not_found")


def test_wrong_methods_use_the_error_shape(client):
    fails(client.delete("/v1/today"), 405, "method_not_allowed")


def test_broken_json_uses_the_error_shape(client):
    response = client.post(
        "/v1/chat/messages",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    fails(response, 422, "invalid_request")


# --- config -----------------------------------------------------------------


def test_defaults_when_there_is_no_config(tmp_path, monkeypatch):
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    settings = config.load_settings()
    assert settings.source is None
    assert (settings.server.host, settings.server.port) == ("127.0.0.1", 8787)


def test_the_example_config_loads():
    settings = config.load_settings(REPO / "config" / "june.example.toml")
    assert settings.server.port == 8787
    assert settings.gpu.main_model and settings.gpu.fast_model
    assert settings.claude.default_model == "claude-opus-5-5"
    assert settings.claude.hard_model == "claude-fable-5-2"
    # The key is named, never written down.
    assert settings.claude.api_key_env == "ANTHROPIC_API_KEY"
    assert settings.privacy.work_accounts is False


def test_the_local_config_is_found_from_a_subfolder(tmp_path, monkeypatch):
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "june.local.toml").write_text(
        '[server]\nport = 9000\ndata_dir = "elsewhere"\n\n[machines.gpu]\nmain_model = "some-model"\n'
    )
    (tmp_path / "server").mkdir()
    monkeypatch.chdir(tmp_path / "server")
    settings = config.load_settings()
    assert settings.source == tmp_path / "config" / "june.local.toml"
    assert settings.server.port == 9000
    assert settings.server.data_dir == Path("elsewhere")
    assert settings.gpu.main_model == "some-model"
    assert settings.gpu.fast_model  # untouched keys keep their defaults


def test_the_environment_can_name_the_config(tmp_path, monkeypatch):
    path = tmp_path / "june.toml"
    path.write_text("[server]\nport = 9100\n")
    monkeypatch.setenv(config.CONFIG_ENV, str(path))
    assert config.load_settings().server.port == 9100


@pytest.mark.parametrize("email", ['"june"', '"sample@users.noreply.github.com' + '.invalid"'])
def test_a_non_noreply_commit_email_is_rejected(tmp_path, email):
    path = tmp_path / "june.toml"
    path.write_text(f"[server]\ngit_commit_email = {email}\n")
    with pytest.raises(ValueError, match=r"server\.git_commit_email must be a GitHub noreply address"):
        config.load_settings(path)


def test_a_commit_email_that_is_not_text_is_rejected(tmp_path):
    path = tmp_path / "june.toml"
    path.write_text("[server]\ngit_commit_email = 7\n")
    with pytest.raises(config.ConfigError, match=r"\[server\] git_commit_email accepts only text"):
        config.load_settings(path)


def test_the_command_explains_itself(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["--help"])
    assert stopped.value.code == 0
    assert "--pair-code" in capsys.readouterr().out
