"""What the server says about its data when it starts: sample data only when there is no config file (#451)."""

from june_server import CONTRACT_VERSION, __version__
from june_server.app import create_app
from june_server.cli import main
from test_real_server import real_settings  # noqa: F401 (fixture)


def start(tmp_path, monkeypatch, capsys, config: str | None) -> str:
    """The lines ``june-server`` prints before it listens, with a config file or without one."""
    monkeypatch.setattr("june_server.cli.Server.run", lambda self: None)
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    if config is None:
        main([])
    else:
        file = tmp_path / "june.toml"
        file.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
        main(["--config", str(file)])
    return capsys.readouterr().out


def test_a_server_with_a_config_file_does_not_say_sample_data(tmp_path, monkeypatch, capsys):
    first = start(tmp_path, monkeypatch, capsys, config="june.toml").splitlines()[0]
    assert first == f"June server {__version__} (API contract v{CONTRACT_VERSION})"


def test_a_server_with_no_config_says_sample_data(tmp_path, monkeypatch, capsys):
    first = start(tmp_path, monkeypatch, capsys, config=None).splitlines()[0]
    assert first == f"June server {__version__} (API contract v{CONTRACT_VERSION}, sample data)"


def test_the_api_summary_says_sample_data_only_without_a_config(settings, real_settings):  # noqa: F811
    assert create_app(settings).summary == f"June's home server. Implements API contract v{CONTRACT_VERSION} with sample data."
    assert create_app(real_settings).summary == f"June's home server. Implements API contract v{CONTRACT_VERSION}."
