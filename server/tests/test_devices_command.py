"""``june devices``: list the paired phones and remove one, with no server running."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from june_server import devices
from june_server.checks import Tools
from june_server.cli import main
from june_server.control import run
from june_server.devices import Devices


def setup_folder(tmp_path):
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    registry = Devices(tmp_path / "data")
    registry.pair(devices.open_window(tmp_path / "data").code, "Sam's iPhone", "owner-address")
    registry.pair(devices.open_window(tmp_path / "data").code, "iPad", "owner-address")
    return config, registry


def command(config, *args):
    lines: list[str] = []
    code = run("devices", ["--config", str(config), *args], Tools(say=lines.append))
    return code, "\n".join(lines)


def test_the_list_shows_id_name_and_dates_and_no_token(tmp_path):
    config, registry = setup_folder(tmp_path)
    code, out = command(config)
    assert code == 0
    assert "Sam's iPhone" in out and "iPad" in out
    for item in registry.listing():
        assert item["id"] in out
    saved = json.loads((tmp_path / "data" / "devices.json").read_text())
    assert not any(digest in out for digest in saved)  # not even a hash


def test_list_is_the_default_and_says_so_when_nothing_is_paired(tmp_path):
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    code, out = command(config)
    assert code == 0 and "No phones are paired" in out and "june pair" in out


def test_revoke_removes_one_device_by_id(tmp_path):
    config, registry = setup_folder(tmp_path)
    phone = next(item for item in registry.listing() if item["device_name"] == "Sam's iPhone")
    code, out = command(config, "revoke", phone["id"])
    assert code == 0 and "Removed Sam's iPhone" in out
    assert [item["device_name"] for item in Devices(tmp_path / "data").listing()] == ["iPad"]


def test_revoke_says_what_is_wrong(tmp_path):
    config, registry = setup_folder(tmp_path)
    code, out = command(config, "revoke", "dev_nope")
    assert code == 1 and "no paired device dev_nope" in out
    code, out = command(config, "revoke")
    assert code == 2 and "june devices revoke <id>" in out
    assert len(registry.listing()) == 2


def test_it_is_reachable_as_june_devices(tmp_path, capsys):
    config, _ = setup_folder(tmp_path)
    main(["devices", "--config", str(config)])
    assert "iPad" in capsys.readouterr().out


def test_the_options_can_come_after_revoke_and_the_id(tmp_path):
    config, registry = setup_folder(tmp_path)
    phone = registry.listing()[0]
    code, out = command(config, "revoke", "--data-dir", str(tmp_path / "data"), phone["id"])
    assert code == 0 and "Removed" in out


def test_a_home_folder_in_data_dir_is_expanded_without_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JUNE_HOME", str(tmp_path / "nowhere"))
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    Devices(tmp_path / "data").pair(devices.open_window(tmp_path / "data").code, "Sam's iPhone", "owner-address")
    lines: list[str] = []
    assert run("devices", ["--data-dir", "~/data"], Tools(say=lines.append)) == 0
    assert "Sam's iPhone" in "\n".join(lines) and not (tmp_path / "~").exists()


# --- a removal on a disk that cannot be written -----------------------------------------------------------------------

LIMITED = textwrap.dedent(
    """
    import resource, signal, sys
    from june_server.cli import main

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a file past its limit is an error to catch here, not the end of this process
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (100, hard))  # no file in the data folder can be written past 100 bytes
    sys.exit(main(["devices", "--config", sys.argv[1], "revoke", sys.argv[2]]))
    """
)


def test_a_removal_the_disk_cannot_take_prints_only_the_commands_own_words(tmp_path):
    """The files it works on warn in the log when a write fails. Those lines are not for the terminal: the command says what
    happened, in its own words, and nothing else."""
    import june_server

    config, registry = setup_folder(tmp_path)
    phone = next(item for item in registry.listing() if item["device_name"] == "Sam's iPhone")
    here = Path(june_server.__file__).resolve().parent.parent
    ran = subprocess.run(
        [sys.executable, "-c", LIMITED, str(config), phone["id"]], env={**os.environ, "PYTHONPATH": str(here)}, capture_output=True, text=True,
    )
    assert ran.returncode == 1
    assert "nothing was removed and it is still paired" in ran.stdout
    assert ran.stderr == ""  # not "Couldn't save devices.json ... It is applied, and kept to try again."
    assert {item["device_name"] for item in Devices(tmp_path / "data").listing()} == {"Sam's iPhone", "iPad"}  # still paired
