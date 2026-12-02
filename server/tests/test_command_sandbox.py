"""Approved commands run in the sandbox: no reading June's data, no writing outside the workspace."""

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from june_server import doctor, sandbox
from june_server.commands import Commands

can_sandbox = sandbox.backend() is not None
needs_sandbox = pytest.mark.skipif(not can_sandbox, reason="needs macOS sandbox-exec or Linux bubblewrap that can start here")


@pytest.fixture(autouse=True)
def sandbox_on(monkeypatch):
    monkeypatch.delenv(sandbox.OFF_VARIABLE, raising=False)


@pytest.fixture
def rig(tmp_path):
    data = tmp_path / "data"
    workspace = data / "workspace"
    workspace.mkdir(parents=True)
    (data / "devices.json").write_text("decoy tokens")
    (data / "secrets").mkdir()
    (data / "secrets" / "key").write_text("decoy key")
    (workspace / "note.txt").write_text("hello\n")
    (tmp_path / "elsewhere").mkdir()
    commands = Commands(workspace, data_dir=data)
    commands.root = tmp_path
    return commands


@needs_sandbox
def test_an_approved_command_still_works_in_the_workspace(rig):
    code, output = rig.run("cat note.txt && echo more > out.txt && cat out.txt", shell=True)
    assert (code, output.split()) == (0, ["hello", "more"])
    assert (rig.workspace / "out.txt").read_text().strip() == "more"


@needs_sandbox
@pytest.mark.parametrize("secret", ["devices.json", "secrets/key"])
def test_an_approved_cat_of_a_file_in_the_data_folder_fails(rig, secret):
    code, output = rig.run(f"cat {rig.data_dir / secret}", shell=True)
    assert code != 0 and "decoy" not in output


@needs_sandbox
def test_an_approved_command_cannot_write_outside_the_workspace(rig):
    target = rig.root / "elsewhere" / "x.txt"
    code, _ = rig.run(f"echo no > {target}", shell=True)
    assert code != 0 and not target.exists()
    rig.run(f"echo no > {rig.data_dir / 'devices.json'}", shell=True)
    assert (rig.data_dir / "devices.json").read_text() == "decoy tokens"  # on this machine's own disk, whatever the command saw


@needs_sandbox
def test_an_approved_command_has_a_private_temp_folder(rig):
    code, output = rig.run('echo scratch > "${TMPDIR:-/tmp}/june-test-file" && cat "${TMPDIR:-/tmp}/june-test-file"', shell=True)
    assert (code, output) == (0, "scratch")


@needs_sandbox
def test_a_folder_inside_the_workspace_is_the_working_folder(rig):
    (rig.workspace / "sub").mkdir()
    code, output = rig.run("pwd", shell=True, folder="sub")
    assert code == 0 and output.endswith("sub")


def test_read_only_basics_do_not_go_in_the_sandbox(rig):
    assert not rig.sandboxed("ls", shell=False)
    assert not rig.sandboxed("uptime && df -h", shell=False)
    assert rig.sandboxed("ls", shell=True)  # the same words, approved: shell, so fenced
    assert rig.sandboxed("rm -rf notes", shell=False)


def test_with_the_switch_off_it_runs_unsandboxed_and_the_doctor_says_so(rig, monkeypatch, caplog):
    secret = rig.data_dir / "devices.json"
    monkeypatch.setenv(sandbox.OFF_VARIABLE, "off")
    with caplog.at_level(logging.WARNING, logger="june.commands"):
        off = Commands(rig.workspace, data_dir=rig.data_dir)
    assert off.sandbox_off and "NOT sandboxed" in caplog.text
    assert off.run(f"cat {secret}", shell=True) == (0, "decoy tokens")  # nothing fences it
    line = doctor.Doctor.command_sandbox(None)
    assert line.state == "warn" and "not sandboxed" in line.text and sandbox.OFF_VARIABLE in line.fix


def test_the_switch_is_read_when_commands_start(rig, monkeypatch):
    monkeypatch.setenv(sandbox.OFF_VARIABLE, "off")
    off = Commands(rig.workspace)
    monkeypatch.delenv(sandbox.OFF_VARIABLE)
    assert off.sandbox_off and not Commands(rig.workspace).sandbox_off


def test_without_a_sandbox_a_command_still_runs(rig, monkeypatch):
    monkeypatch.setattr(sandbox, "backend", lambda: None)
    assert rig.run("cat note.txt", shell=True) == (0, "hello")


def test_the_doctor_reports_each_kind_of_machine(monkeypatch):
    check = lambda: doctor.Doctor.command_sandbox(None)  # noqa: E731
    monkeypatch.setattr(sandbox, "backend", lambda: "seatbelt")
    assert check().state == "ok" and "macOS" in check().text
    monkeypatch.setattr(sandbox, "backend", lambda: "bwrap")
    assert check().state == "ok" and "bubblewrap" in check().text
    monkeypatch.setattr(sandbox, "backend", lambda: None)
    line = check()
    assert line.state == "warn" and "not fenced in" in line.text


# --- the bubblewrap command line (text only, so it is checked on every machine) -------------------------------------


def test_the_bubblewrap_line_hides_data_and_home_and_puts_back_only_the_workspace(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    workspace = data / "workspace"
    workspace.mkdir(parents=True)
    home.mkdir()
    config = tmp_path / "june.local.toml"
    config.write_text("decoy")
    line = sandbox.wrap_bwrap(["ls"], workspace=workspace, data_dir=data, config_file=config, home=home)
    text = " ".join(line)
    assert line[0] == "bwrap" and line[-2:] == ["--", "ls"] or line[-1] == "ls"
    assert "--unshare-net" in line and "--die-with-parent" in line
    assert f"--tmpfs {data.resolve()}" in text and f"--tmpfs {home.resolve()}" in text
    assert text.index(f"--tmpfs {data.resolve()}") < text.index(f"--bind {workspace.resolve()} {workspace.resolve()}")
    assert f"--ro-bind /dev/null {config.resolve()}" in text
    assert text.index(f"--bind {workspace.resolve()}") < text.index(f"--remount-ro {data.resolve()}")
    assert "--unshare-net" not in sandbox.wrap_bwrap(["ls"], workspace=workspace, data_dir=data, home=home, network=True)


@needs_sandbox
def test_git_works_in_the_workspace_and_says_nothing_extra(rig):
    (rig.workspace / "repo").mkdir()
    code, output = rig.run("git init -q && echo hi > a.txt && git add -A && git commit -qm first", shell=True, folder="repo")
    assert (code, output) == (0, "")


# --- review fixes -------------------------------------------------------------------------------------------------


@pytest.mark.skipif(sandbox.backend() != "seatbelt", reason="needs the macOS sandbox")
def test_the_default_layout_workspace_inside_a_denied_home_folder_works(tmp_path, monkeypatch):
    """~/.june/data/workspace: ~/.june is denied, and the workspace inside it must still be readable."""
    home = tmp_path / "home"
    data = home / ".june" / "data"
    workspace = data / "workspace"
    workspace.mkdir(parents=True)
    (data / "devices.json").write_text("decoy tokens")
    (workspace / "note.txt").write_text("hello\n")
    (workspace / "june.local.toml").write_text("decoy config")
    monkeypatch.setattr(sandbox, "find_config", lambda: None)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    def run(command):
        full = sandbox.wrap(["/bin/sh", "-c", command], workspace=workspace, data_dir=data, home=home, temp=scratch)
        return subprocess.run(full, cwd=workspace, capture_output=True, text=True, timeout=30)

    done = run("cat note.txt && echo more > out.txt && git init -q repo && ls repo >/dev/null && pwd")
    assert done.returncode == 0, done.stderr
    assert (workspace / "out.txt").read_text() == "more\n"
    assert run(f"cat {data / 'devices.json'}").returncode != 0
    assert run("cat june.local.toml").returncode != 0  # a config file by name stays hidden, even inside the workspace
    assert run(f"ls {home / '.june'}").returncode != 0


def test_the_bubblewrap_line_masks_before_it_seals_and_hides_service_sockets(tmp_path, monkeypatch):
    import socket

    home, data = tmp_path / "home", tmp_path / "home" / ".june" / "data"
    workspace = data / "workspace"
    workspace.mkdir(parents=True)
    config = home / ".june" / "config" / "june.local.toml"  # inside the hidden home
    config.parent.mkdir(parents=True)
    config.write_text("decoy")
    short = Path(tempfile.mkdtemp(dir="/tmp"))  # a socket path has a short length limit  # noqa: S108
    sock_path = short / "docker.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(sock_path))
    monkeypatch.setattr(sandbox, "SOCKET_PATTERNS", (str(short / "*.sock"),))
    try:
        line = sandbox.wrap_bwrap(["ls"], workspace=workspace, data_dir=data, config_file=config, home=home)
    finally:
        server.close()
        shutil.rmtree(short, ignore_errors=True)
    text = " ".join(line)
    assert f"--ro-bind /dev/null {sock_path.resolve()}" in text
    assert f"--ro-bind /dev/null {config.resolve()}" in text
    # Every mask and the workspace come before the first remount-ro, or bubblewrap cannot create the mount point.
    assert text.index(f"--ro-bind /dev/null {config.resolve()}") < text.index("--remount-ro")
    assert text.index(f"--ro-bind /dev/null {sock_path.resolve()}") < text.index("--remount-ro")
    if "--tmpfs /run/user" in text:  # on a machine that has it: before anything is put back, never over it
        assert text.index("--tmpfs /run/user") < text.index(f"--bind {workspace.resolve()}")


def test_bubblewrap_is_found_once_by_absolute_path_and_a_miss_is_not_remembered(monkeypatch, tmp_path):
    fake = tmp_path / "bin" / "bwrap"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sandbox.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox, "_bwrap_found", [])
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    assert sandbox.bwrap_path() is None  # not installed yet
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: str(fake))  # installed afterwards: no restart needed
    assert sandbox.bwrap_path() == str(fake.resolve())
    workspace = tmp_path / "data" / "workspace"
    workspace.mkdir(parents=True)
    line = sandbox.wrap_bwrap(["ls"], workspace=workspace, data_dir=tmp_path / "data", home=tmp_path / "home")
    assert line[0] == str(fake.resolve())  # the same absolute path, so it starts even with a fixed PATH


def test_a_config_given_to_commands_is_the_one_the_sandbox_hides(rig, monkeypatch):
    seen = {}
    monkeypatch.setattr(sandbox, "command_wrap", lambda argv, **kw: seen.update(kw))
    config = rig.root / "elsewhere" / "my-config.toml"
    rig.config_file = config
    rig.run("echo hi", shell=True)
    assert seen["config_file"] == config
