"""Fixtures for the end-to-end tests, and what keeps them out of the normal run.

``uv run pytest`` (the ``server`` job, the updater) skips everything in this folder, each test saying why. Name the
folder to run them: ``uv run pytest tests/e2e`` (or ``JUNE_E2E=1 uv run pytest``). They start real server processes,
so each one takes seconds, and a whole run is minutes (see README.md for what each costs).

A server is started once for each test module (``june``) and every test pairs a phone of its own, so tests in a
module share a server and must not depend on what another left. A test that changes what a server is (its
settings, a pause, a restart, its clock) asks for a server of its own with ``make_server``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .harness.model import ScriptedModel
from .harness.server import JuneServer

HERE = Path(__file__).resolve().parent
KNOWN = pytest.StashKey[list]()  # (test, what it failed with) for each test marked known_defect that failed, as expected
SERVERS = pytest.StashKey[list]()  # the servers a test made for itself
REASON = "an end-to-end test: it starts a real server. Run it with: uv run pytest tests/e2e"


def _asked_for(config: pytest.Config) -> bool:
    if os.environ.get("JUNE_E2E") == "1":
        return True
    for arg in config.invocation_params.args:
        if str(arg).startswith("-"):
            continue
        path = (config.invocation_params.dir / str(arg).split("::")[0]).resolve()
        if path == HERE or HERE in path.parents:
            return True
    return False


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "e2e: starts a real server process (the tests in tests/e2e)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    asked = _asked_for(config)
    for item in items:
        if HERE not in Path(str(item.fspath)).parents:
            continue
        item.add_marker(pytest.mark.e2e)
        item.add_marker(pytest.mark.timeout(600))  # a server that starts in 15 s on a busy Mac is not a hang
        if not asked:
            item.add_marker(pytest.mark.skip(reason=REASON))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A failed test shows the end of the server's log (what the server said is usually what went wrong), and a test marked
    ``known_defect`` that fails as expected keeps what it failed with, for the summary at the end."""
    outcome = yield
    report = outcome.get_result()
    if call.when != "call":
        return
    if report.failed:
        servers = [item.funcargs.get(name) for name in ("june", "server")] + list(item.stash.get(SERVERS, []))
        for server in [server for server in servers if isinstance(server, JuneServer)][-1:]:
            report.sections.append(("server log", server.log()[-4000:]))
    if call.excinfo is not None and item.get_closest_marker("xfail") is not None:
        item.config.stash.setdefault(KNOWN, []).append((item.nodeid, call.excinfo.exconly()))


def pytest_terminal_summary(terminalreporter) -> None:
    found = terminalreporter.config.stash.get(KNOWN, [])
    if found:
        terminalreporter.section("known defects: what each one fails with today")
        for nodeid, said in found:
            terminalreporter.write_line(nodeid.split("::", 1)[-1])
            for line in said.strip().splitlines()[:4]:
                terminalreporter.write_line("    " + line[:220])


@pytest.fixture(scope="module")
def model():
    """The model box, scripted. It is shared by the module's servers; ``_clean_script`` empties it before each test."""
    with ScriptedModel() as scripted:
        yield scripted


@pytest.fixture(autouse=True)
def _clean_script(request):
    if "model" in request.fixturenames:
        request.getfixturevalue("model").reset()
    yield


@pytest.fixture(scope="module")
def june(model, tmp_path_factory):
    """A real server on an empty data folder, for the whole module. No phone is paired: ``phone`` pairs one."""
    server = JuneServer(tmp_path_factory.mktemp("june"), model_url=model.url)
    server.start()
    yield server
    server.stop()


@pytest.fixture
def phone(june):
    """A phone that signs its approvals, paired to ``june`` the way a phone pairs."""
    return june.pair("iPhone")


@pytest.fixture
def make_server(request, tmp_path_factory, model):
    """A server of the test's own: ``make_server(config={...}, movable_clock=True)``. Stopped when the test ends."""
    made: list[JuneServer] = request.node.stash.setdefault(SERVERS, [])

    def make(**options) -> JuneServer:
        server = JuneServer(tmp_path_factory.mktemp("june"), model_url=options.pop("model_url", model.url), **options)
        made.append(server)
        server.start()
        return server

    yield make
    for server in made:
        server.stop()
