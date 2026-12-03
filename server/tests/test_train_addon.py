"""The add-on's encryption, the switch and the server watcher (server/evals/train_experiment/vault.py, serving.py)."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))
sys.path.insert(0, str(SERVER / "tests"))

import fake_llama_server  # noqa: E402
from train_experiment import serving, vault  # noqa: E402

FAKE = SERVER / "tests" / "fake_llama_server.py"
PLAIN = b"GGUF-made-up-adapter-bytes-" * 200


@pytest.fixture
def home(tmp_path):
    return tmp_path / "addon-home"


@pytest.fixture
def plain(tmp_path):
    path = tmp_path / "addon.gguf"
    path.write_bytes(PLAIN)
    return path


def seal(home, plain):
    return vault.seal(home, plain, base_model="Qwen/Qwen3-4B-Instruct-2507", set_hash="abc")


# --- encrypted at rest ---


def test_sealing_encrypts_the_file_and_removes_the_plain_one(home, plain):
    target = seal(home, plain)
    assert not plain.exists()
    blob = target.read_bytes()
    assert PLAIN[:40] not in blob and b"GGUF" not in blob
    assert vault.read_state(home)["state"] == "sealed"
    assert vault.status(home) == {"name": "style", **vault.read_state(home), "sealed_file": True, "key_file": True, "plain_copy": False}


def test_the_key_lives_with_the_secrets_and_is_private(home, plain):
    seal(home, plain)
    key = vault.key_path(home)
    assert key.parent.name == "secrets" and key.parent.parent == home
    if os.name == "posix":
        assert key.stat().st_mode & 0o077 == 0
        assert key.parent.stat().st_mode & 0o077 == 0
        assert vault.addon_path(home).stat().st_mode & 0o077 == 0


def test_a_key_other_people_can_read_is_refused(home, plain):
    seal(home, plain)
    if os.name != "posix":
        pytest.skip("modes are a POSIX thing")
    os.chmod(vault.key_path(home), 0o644)
    with pytest.raises(vault.VaultError, match="chmod 600"):
        vault.open_addon(home)


def test_opening_gives_the_same_bytes_in_a_private_folder_and_closing_removes_them(home, plain):
    seal(home, plain)
    path = vault.open_addon(home)
    assert path.read_bytes() == PLAIN
    assert vault.status(home)["plain_copy"] is True
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0 and path.parent.stat().st_mode & 0o077 == 0
    assert vault.close_addon(home) == 1
    assert vault.status(home)["plain_copy"] is False


def test_a_changed_file_or_a_wrong_key_does_not_open(home, plain, tmp_path):
    seal(home, plain)
    blob = bytearray(vault.addon_path(home).read_bytes())
    blob[-5] ^= 1
    vault.addon_path(home).write_bytes(bytes(blob))
    with pytest.raises(vault.VaultError, match="key is wrong or the file was changed"):
        vault.open_addon(home)
    other = tmp_path / "other"
    plain2 = tmp_path / "b.gguf"
    plain2.write_bytes(PLAIN)
    seal(other, plain2)
    swapped = vault.addon_path(home)
    swapped.write_bytes(vault.addon_path(other).read_bytes())  # sealed with another key
    with pytest.raises(vault.VaultError):
        vault.open_addon(home)


def test_a_sealed_add_on_is_never_replaced_and_a_key_never_overwritten(home, plain, tmp_path):
    seal(home, plain)
    again = tmp_path / "again.gguf"
    again.write_bytes(b"new")
    with pytest.raises(vault.VaultError, match="Drop it first"):
        seal(home, again)
    assert again.exists()
    with pytest.raises(vault.VaultError, match="already exists"):
        vault.make_key(home)


def test_dropping_removes_everything_and_it_cannot_be_opened_again(home, plain):
    seal(home, plain)
    vault.open_addon(home)
    state = vault.drop(home, "a check failed")
    assert state["state"] == "dropped" and state["reason"] == "a check failed"
    assert not vault.addon_path(home).exists() and not vault.key_path(home).exists() and not vault.live_dir(home).exists()
    with pytest.raises(vault.VaultError, match="no style add-on to open"):
        vault.open_addon(home)


# --- the switch, through the server's own API ---


def test_the_switch_sets_every_adapter_and_reads_it_back():
    server = fake_llama_server.make_server(adapters=["style.gguf"], applied=False)
    try:
        control = serving.LoraControl(server.url)
        assert control.is_on() is False
        control.set_scale(1.0)
        assert control.is_on() is True and control.scales() == {0: 1.0}
        control.set_scale(0.0)
        assert control.scales() == {0: 0.0}
        assert server.posts[-1] == [{"id": 0, "scale": 0.0}]
    finally:
        server.stop()


def test_no_add_on_loaded_or_no_server_is_said_plainly():
    server = fake_llama_server.make_server()
    try:
        with pytest.raises(serving.ServerError, match="No add-on is loaded"):
            serving.LoraControl(server.url).set_scale(1.0)
    finally:
        server.stop()
    with pytest.raises(serving.ServerError, match="can't be reached"):
        serving.LoraControl("http://127.0.0.1:9/v1", timeout=0.5).adapters()


def test_the_off_command_switches_the_server_and_removes_the_files(home, plain):
    seal(home, plain)
    server = fake_llama_server.make_server(adapters=["style.gguf"], applied=True)
    try:
        done = serving.off(home, server.url, names=("style",))
    finally:
        scales = server.posts[-1]
        server.stop()
    assert done == {"server": "off", "files": "removed"}
    assert scales == [{"id": 0, "scale": 0.0}]
    assert vault.read_state(home)["state"] == "dropped"
    assert not vault.addon_path(home).exists() and not vault.key_path(home).exists()


def test_off_still_removes_the_files_when_the_server_cannot_be_reached(home, plain):
    seal(home, plain)
    done = serving.off(home, "http://127.0.0.1:9/v1", names=("style",))
    assert done["server"].startswith("not reached") and done["files"] == "removed"
    assert not vault.addon_path(home).exists()


def test_off_with_nothing_to_remove_says_so(home):
    assert serving.off(home, names=("style",)) == {"files": "nothing here"}


# --- the program that serves ---


def wait_for(condition, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_serving(home, port, said):
    return serving.Serving(home, [sys.executable, str(FAKE), "--port", str(port)], say=said.append, poll=0.05, start_timeout=30)


def test_serve_loads_the_add_on_off_removes_the_plain_file_and_a_scale_of_zero_never_removes_a_file(home, plain):
    seal(home, plain)
    port, said = free_port(), []
    run = make_serving(home, port, said)
    try:
        run.start()
        control = serving.LoraControl(f"http://127.0.0.1:{port}/v1")
        assert control.scales() == {0: 0.0}  # loaded, and off
        assert vault.status(home)["plain_copy"] is False  # gone as soon as the server was up
        assert vault.read_state(home)["state"] == "off"
        assert run.watch_once() is None and not any(run.was_on.values())
        control.set_scale(1.0, "style")  # the check switches it on
        run.watch_once()
        assert run.was_on["style"] and vault.read_state(home)["state"] == "on"
        # A check's baseline, a failed check and a stranger on the network all set the scale to 0: only a switch.
        control.set_scale(0.0, "style")
        run.watch_once()
        assert vault.read_state(home)["state"] == "off" and vault.addon_path(home).exists() and vault.key_path(home).exists()
        assert run.loaded == ["style"]
        control.set_scale(1.0, "style")  # and it can be switched on again, as a second check does
        run.watch_once()
        assert vault.read_state(home)["state"] == "on"
    finally:
        run.stopping = True
        vault.close_addon(home)
        run._stop_child()


def test_only_an_off_on_the_model_machine_removes_an_add_on_and_the_server_goes_plain(home, plain):
    seal(home, plain)
    port = free_port()
    run = make_serving(home, port, [])
    try:
        run.start()
        control = serving.LoraControl(f"http://127.0.0.1:{port}/v1")
        control.set_scale(1.0, "style")
        run.watch_once()
        serving.off(home, names=("style",))
        run.watch_once()
        assert vault.read_state(home)["state"] == "dropped" and not vault.addon_path(home).exists() and not vault.key_path(home).exists()
        assert run.loaded == []
        with pytest.raises(serving.ServerError, match="No add-on is loaded"):
            control.set_scale(1.0)  # restarted without it: the plain model
        assert run.watch_once() is None
    finally:
        run.stopping = True
        vault.close_addon(home)
        run._stop_child()


def test_serve_follows_the_off_marker_when_the_server_cannot_be_asked(home, plain):
    seal(home, plain)
    port = free_port()
    run = make_serving(home, port, [])
    try:
        run.start()
        serving.marker(home, "style").write_text("off\n")
        run.watch_once()
        assert run.loaded == [] and not vault.addon_path(home).exists()
    finally:
        run._stop_child()


def test_serve_without_a_sealed_add_on_stops_with_a_reason(home):
    said = []
    code = serving.Serving(home, [sys.executable, str(FAKE), "--port", str(free_port())], say=said.append, poll=0.05).run()
    assert code == 1 and "no add-on to open" in said[-1]


def test_serve_cleans_up_the_plain_file_when_the_server_fails_to_start(home, plain):
    seal(home, plain)
    run = serving.Serving(home, [sys.executable, "-c", "import sys; sys.exit(3)"], say=lambda t: None, poll=0.05, start_timeout=5)
    assert run.run() == 1
    assert vault.status(home)["plain_copy"] is False
    assert vault.addon_path(home).exists()  # a failed start is not a drop


# --- two add-ons, two switches ---


def seal_both(home, tmp_path):
    for name in vault.NAMES:
        path = tmp_path / f"{name}-source.gguf"
        path.write_bytes(name.encode() * 500)
        vault.seal(home, path, base_model="Qwen/Qwen3-4B-Instruct-2507", name=name)


def test_each_add_on_has_its_own_file_and_state_and_the_key_is_shared(home, tmp_path):
    seal_both(home, tmp_path)
    assert vault.sealed_names(home) == ["style", "memory"]
    assert vault.addon_path(home, "style") != vault.addon_path(home, "memory")
    assert vault.open_addon(home, "memory").read_bytes() == b"memory" * 500
    assert vault.open_addon(home, "style").read_bytes() == b"style" * 500
    vault.drop(home, "x", "memory")
    assert vault.sealed_names(home) == ["style"] and vault.key_path(home).exists()  # the key stays while one is left
    assert vault.read_state(home, "style")["state"] == "sealed"
    vault.drop(home, "y", "style")
    assert not vault.key_path(home).exists()


def test_a_sealed_file_only_opens_as_the_add_on_it_was_sealed_for(home, tmp_path):
    seal_both(home, tmp_path)
    vault.addon_path(home, "memory").write_bytes(vault.addon_path(home, "style").read_bytes())
    with pytest.raises(vault.VaultError, match="different add-on"):
        vault.open_addon(home, "memory")
    with pytest.raises(vault.VaultError, match="one of: style, memory"):
        vault.addon_path(home, "other")


def test_one_switch_leaves_the_other_add_on_as_it_was():
    server = fake_llama_server.make_server(adapters=["/x/live/style/style.gguf", "/x/live/memory/memory.gguf"], applied=False)
    try:
        control = serving.LoraControl(server.url)
        control.set_scale(1.0, "memory")
        assert control.scales() == {0: 0.0, 1: 1.0} and control.is_on("memory") and not control.is_on("style")
        control.set_scale(1.0, "style")
        control.set_scale(0.0, "memory")
        assert control.scales() == {0: 1.0, 1: 0.0}
        with pytest.raises(serving.ServerError, match="say which"):
            control.find()
        with pytest.raises(serving.ServerError, match="No other add-on is loaded"):
            control.find("other")
    finally:
        server.stop()


def test_removing_one_of_two_restarts_the_server_with_the_other_still_on(home, tmp_path):
    seal_both(home, tmp_path)
    port, said = free_port(), []
    run = make_serving(home, port, said)
    try:
        run.start()
        control = serving.LoraControl(f"http://127.0.0.1:{port}/v1")
        assert control.scales() == {0: 0.0, 1: 0.0} and run.loaded == ["style", "memory"]
        control.set_scale(1.0, "style")
        control.set_scale(1.0, "memory")
        run.watch_once()
        assert run.was_on == {"style": True, "memory": True}
        control.set_scale(0.0, "memory")  # the memory check failed: only a switch
        run.watch_once()
        assert vault.addon_path(home, "memory").exists() and run.loaded == ["style", "memory"]
        serving.off(home, names=("memory",))  # the owner removes it, on the model machine
        run.watch_once()
        assert vault.read_state(home, "memory")["state"] == "dropped" and not vault.addon_path(home, "memory").exists()
        assert vault.addon_path(home, "style").exists()  # the other is kept
        assert run.loaded == ["style"]
        assert control.scales() == {0: 1.0}  # and still on, after the restart
        assert vault.read_state(home, "style")["state"] == "on"
        assert vault.status(home, "style")["plain_copy"] is False
    finally:
        run.stopping = True
        vault.close_addon(home)
        run._stop_child()


def test_turning_both_off_before_the_next_look_leaves_a_plain_server_not_a_dead_one(home, tmp_path):
    seal_both(home, tmp_path)
    port = free_port()
    run = make_serving(home, port, [])
    try:
        run.start()
        serving.off(home)  # both at once, on the model machine
        assert run.watch_once() is None
        assert run.loaded == [] and vault.sealed_names(home) == []
        assert serving.LoraControl(f"http://127.0.0.1:{port}/v1").healthy()
    finally:
        run.stopping = True
        vault.close_addon(home)
        run._stop_child()


def test_a_restart_that_cannot_load_what_is_left_starts_the_plain_model(home, tmp_path):
    seal_both(home, tmp_path)
    port, said = free_port(), []
    run = make_serving(home, port, said)
    try:
        run.start()
        real, calls = run._launch, []

        def flaky(names, switched_on):
            calls.append(list(names))
            if len(calls) == 1:
                raise serving.ServerError("no room")
            return real(names, switched_on)

        run._launch = flaky
        serving.off(home, names=("memory",))
        run.watch_once()
        assert calls == [["style"], []] and run.loaded == []
        assert any("plain model" in line for line in said)
        assert serving.LoraControl(f"http://127.0.0.1:{port}/v1").healthy()
    finally:
        run.stopping = True
        vault.close_addon(home)
        run._stop_child()


def test_off_from_another_machine_says_where_the_files_are_and_what_to_run(home):
    server = fake_llama_server.make_server(adapters=["/x/live/style/style.gguf"], applied=True)
    try:
        done = serving.off(home, server.url, names=("style",))
    finally:
        server.stop()
    assert done["server"] == "off" and "off --home" in done["files"] and "model machine" in done["files"]


def test_the_server_lists_which_set_an_add_on_was_trained_on_in_its_file_name(home, plain):
    vault.seal(home, plain, base_model="m", set_hash="0123456789abcdef" * 4)
    path = vault.open_addon(home)
    assert path.name == "style-0123456789ab.gguf"
    server = fake_llama_server.make_server(adapters=[str(path)], applied=False)
    try:
        control = serving.LoraControl(server.url)
        assert control.find("style")["path"] == str(path) and control.set_hash("style") == "0123456789ab"
        control.set_scale(1.0, "style")
        assert control.is_on("style")
        with pytest.raises(serving.ServerError, match="No memory add-on"):
            control.find("memory")
    finally:
        server.stop()
        vault.close_addon(home)


def test_off_for_one_name_or_all(home, tmp_path):
    seal_both(home, tmp_path)
    assert serving.off(home, names=("memory",)) == {"files": "removed"}
    assert vault.sealed_names(home) == ["style"]
    done = serving.off(home)
    assert done == {"style: files": "removed", "memory: files": "nothing here"}
    assert vault.sealed_names(home) == []
