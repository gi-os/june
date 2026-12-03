from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from helpers import RUN_DAY
from june_server import clock
from june_server.app import create_app
from june_server.config import ServerSettings, Settings
from june_server.memory import store as memory_store

PAIR_CODE = "123456"
ROOM_FOR_FILES = 4096


def make_room_for_files(wanted: int = ROOM_FOR_FILES) -> int:
    """Raise this run's own open-file limit, as far as the machine allows, and say what it is now.

    A Mac gives a process 256 open files unless something asks for more, and ``server/deploy/update.sh`` runs this
    suite under that default before a home server takes a release. The suite starts many small servers, proxies and
    child processes; one whole run needs more than 256 at once, and then pytest itself ends with "Too many open
    files" and a failing exit code though no test failed, which the updater reads as a release to refuse. The limit
    is raised here, and not only in the updater, because the updater that tests a new release is the old one."""
    try:
        import resource
    except ImportError:  # not a Unix: nothing to raise
        return wanted
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
    if soft == resource.RLIM_INFINITY or soft >= target:
        return wanted if soft == resource.RLIM_INFINITY else soft
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        return soft
    return target


make_room_for_files()


@pytest.fixture(autouse=True)
def no_installed_june(tmp_path_factory, monkeypatch):
    """A machine that has June installed (~/.june), or a workroom back end (Lima, Podman), must not change what a
    test finds. A test that wants a workroom builds ``rooms.Rooms`` with the fake back end itself."""
    monkeypatch.setenv("JUNE_HOME", str(tmp_path_factory.mktemp("june-home") / "none"))
    monkeypatch.setenv("JUNE_WORKROOM", "never")


@pytest.fixture
def pinned_day(monkeypatch):
    """The server's clock starts at noon on ``helpers.RUN_DAY`` and runs on from there, so "today" is that day for the
    test and for the server it calls, whatever the real time of day: a run that crosses local midnight stays on one
    day. Use it, with ``from helpers import RUN_DAY``, in a test that compares a date it computed with the server's."""
    real = clock.now
    started = real()
    noon = dt.datetime.combine(RUN_DAY, dt.time(12)).astimezone()
    monkeypatch.setattr(clock, "now", lambda: noon + (real() - started))
    monkeypatch.setattr(memory_store, "_now", lambda: clock.now())  # the wiki dates a new fact with its own clock
    return RUN_DAY


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Defaults, a throwaway data folder, a fixed code and no waiting."""
    return Settings(
        server=ServerSettings(data_dir=tmp_path / "data"),
        pair_code=PAIR_CODE,
        sample_delay=0,
    )


@pytest.fixture
def anon(settings):
    """A client that has not paired."""
    # The client says it is on this machine, as the simulator on a Mac would be.
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        yield client


@pytest.fixture
def client(anon):
    """A paired client: every request carries its device token."""
    paired = anon.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    assert paired.status_code == 200, paired.text
    anon.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    return anon
