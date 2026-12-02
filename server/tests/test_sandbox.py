"""sandbox.py: the profile's text on any machine, and the real fence on a Mac that can run sandbox-exec."""

import os
import signal
import socket
import subprocess
import sys
import threading

import pytest

from june_server import sandbox

needs_mac = pytest.mark.skipif(not sandbox.available(), reason="needs macOS sandbox-exec (not inside another sandbox)")


# --- the text of the profile -------------------------------------------------------------------


def test_profile_denies_the_network_unless_asked():
    assert "(deny network*)" in sandbox.profile()
    assert "(deny network*)" not in sandbox.profile(network=True)


def test_profile_writes_only_where_told_and_reads_no_secrets():
    text = sandbox.profile()
    assert "(deny file-write*)" in text
    assert text.index("(deny file-write*)") < text.index('(allow file-write* (subpath (param "WORKSPACE"))')
    assert '(deny file-read* (subpath (param "DATA")))' in text
    assert text.index('(deny file-read* (subpath (param "DATA")))') < text.index('(allow file-read* (subpath (param "WORKSPACE")))')
    for name in (".ssh", "Library/Keychains", "Library/Messages", ".claude"):
        assert f'"/{name}"' in text
    for program in ("/usr/bin/security", "/usr/bin/osascript", "/usr/bin/sudo"):
        assert program in text


def test_wrap_passes_paths_as_parameters_not_text(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "find_config", lambda: None)  # not the config of the machine running the tests
    workspace = tmp_path / 'work "space"'
    workspace.mkdir()
    full = sandbox.wrap(["ls", "-la"], workspace=workspace, data_dir=tmp_path, home=tmp_path / "home", temp=tmp_path / "tmp")
    assert full[:2] == [sandbox.SANDBOX_EXEC, "-p"]
    assert full[-2:] == ["ls", "-la"]
    assert str(workspace.resolve()) not in full[2]  # never inside the profile text
    assert f"WORKSPACE={workspace.resolve()}" in full
    assert any(item.startswith("CONFIG=/nonexistent") for item in full)


def test_the_command_line_can_print_the_profile(capsys):
    assert sandbox.main(["--workspace", "w", "--data", "d", "--print-profile"]) == 0
    assert "(version 1)" in capsys.readouterr().out


# --- the real thing ----------------------------------------------------------------------------


@pytest.fixture
def box(tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_test").write_text("decoy private key")
    data = tmp_path / "data"
    (data / "workspace").mkdir(parents=True)
    (data / "devices.json").write_text("decoy tokens")
    (data / "workspace" / "note.txt").write_text("hello\n")
    (tmp_path / "tmp").mkdir()
    (tmp_path / "elsewhere").mkdir()
    config = tmp_path / "june.local.toml"
    config.write_text("decoy config")

    def run(command, network=False, timeout=20):
        full = sandbox.wrap(command, workspace=data / "workspace", data_dir=data, config_file=config, home=home, temp=tmp_path / "tmp", network=network)
        return subprocess.run(full, capture_output=True, text=True, timeout=timeout)

    run.root = tmp_path
    return run


@needs_mac
def test_a_command_can_work_in_the_workspace(box):
    root = box.root
    done = box(["/bin/sh", "-c", f"cat {root}/data/workspace/note.txt && echo more > {root}/data/workspace/out.txt && cat {root}/data/workspace/out.txt"])
    assert done.returncode == 0 and done.stdout.split() == ["hello", "more"]
    assert (root / "data" / "workspace" / "out.txt").read_text().strip() == "more"


@needs_mac
def test_a_command_cannot_read_junes_secrets_or_the_owners_keys(box):
    root = box.root
    for secret in (root / "data" / "devices.json", root / "june.local.toml", root / "home" / ".ssh" / "id_test"):
        done = box(["/bin/cat", str(secret)])
        assert done.returncode != 0 and "decoy" not in done.stdout, secret


@needs_mac
def test_a_command_cannot_write_outside_the_workspace(box):
    root = box.root
    for target in (root / "elsewhere" / "x.txt", root / "data" / "devices.json", root / "home" / "x.txt"):
        done = box(["/bin/sh", "-c", f"echo no > {target}"])
        assert done.returncode != 0 and not target.read_text().startswith("no") if target.exists() else not target.exists()
    done = box(["/bin/sh", "-c", f"echo ok > {root}/tmp/x.txt"])  # its own temp folder is fine
    assert done.returncode == 0


@needs_mac
def test_a_command_cannot_use_the_network_unless_allowed(box):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    port = server.getsockname()[1]

    def accept():
        try:
            for _ in range(2):
                server.accept()
        except OSError:
            pass  # the test closed the socket

    threading.Thread(target=accept, daemon=True).start()
    connect = [sys.executable, "-c", f"import socket; socket.create_connection(('127.0.0.1', {port}), 3)"]
    try:
        assert box(connect).returncode != 0
        assert box(connect, network=True).returncode == 0
    finally:
        server.close()


@needs_mac
def test_a_command_cannot_start_the_keychain_tool_or_sudo(box):
    for program in ("/usr/bin/security", "/usr/bin/osascript", "/usr/bin/sudo"):
        done = box([program, "-h"])
        assert done.returncode != 0, program


@needs_mac
def test_a_command_cannot_stop_other_programs(box):
    victim = subprocess.Popen(["/bin/sleep", "30"])
    try:
        box(["/bin/kill", "-TERM", str(victim.pid)])
        assert victim.poll() is None  # still running
    finally:
        victim.send_signal(signal.SIGKILL)
        victim.wait()
        assert os.path.exists("/bin/sleep")


@needs_mac
def test_a_config_file_is_unreadable_even_when_no_config_was_named(box, tmp_path):
    decoy = tmp_path / "elsewhere" / "june.local.toml"
    decoy.write_text("decoy config")
    env_file = tmp_path / "elsewhere" / ".env"
    env_file.write_text("decoy env")
    full = sandbox.wrap(["/bin/cat", str(decoy)], workspace=tmp_path / "data" / "workspace", data_dir=tmp_path / "data", home=tmp_path / "home", temp=tmp_path / "tmp")
    done = subprocess.run(full, capture_output=True, text=True, timeout=20)
    assert done.returncode != 0 and "decoy" not in done.stdout
    full = sandbox.wrap(["/bin/cat", str(env_file)], workspace=tmp_path / "data" / "workspace", data_dir=tmp_path / "data", home=tmp_path / "home", temp=tmp_path / "tmp")
    done = subprocess.run(full, capture_output=True, text=True, timeout=20)
    assert done.returncode != 0 and "decoy" not in done.stdout


@needs_mac
def test_a_config_file_inside_the_workspace_is_unreadable_too(box, tmp_path):
    inside = tmp_path / "data" / "workspace" / "my-settings.cfg"
    inside.write_text("decoy config")
    full = sandbox.wrap(["/bin/cat", str(inside)], workspace=tmp_path / "data" / "workspace", data_dir=tmp_path / "data", config_file=inside, home=tmp_path / "home", temp=tmp_path / "tmp")
    done = subprocess.run(full, capture_output=True, text=True, timeout=20)
    assert done.returncode != 0 and "decoy" not in done.stdout
    other = subprocess.run(sandbox.wrap(["/bin/cat", str(tmp_path / "data" / "workspace" / "note.txt")], workspace=tmp_path / "data" / "workspace", data_dir=tmp_path / "data", config_file=inside, home=tmp_path / "home", temp=tmp_path / "tmp"), capture_output=True, text=True, timeout=20)
    assert other.returncode == 0 and "hello" in other.stdout  # the rest of the workspace still reads
