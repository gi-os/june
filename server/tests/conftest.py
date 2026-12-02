from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from june_server.app import create_app
from june_server.config import ServerSettings, Settings

PAIR_CODE = "123456"


@pytest.fixture(autouse=True)
def no_installed_june(tmp_path_factory, monkeypatch):
    """A machine that has June installed (~/.june) must not change what a test finds."""
    monkeypatch.setenv("JUNE_HOME", str(tmp_path_factory.mktemp("june-home") / "none"))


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


@pytest.fixture(autouse=True)
def paired_the_old_way(request, monkeypatch):
    """The tests written before signed approvals (contract 0.10) pair like an older app: without keys,
    approving unsigned. So their devices count as paired before 0.10, as on a server that moved to 0.10 with
    them. Tests marked ``signed`` get the real rule: only devices the server had when it moved may."""
    if request.node.get_closest_marker("signed"):
        return
    from june_server.signing import Moving

    monkeypatch.setattr(Moving, "paired_before", lambda self, device_id: True)
