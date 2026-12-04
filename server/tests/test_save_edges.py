"""A full disk at the edges (#549): a phone import and `june pair` say so in words, never a bare 500 or a traceback."""

import errno

from june_server import control
from june_server.importer import Importer
from test_import import connect
from test_setup_wizard import FakeService, Script, running_june, serve, setup  # noqa: F401 (fixtures)

BATCH = {"source": "contacts", "items": [{"id": "c1", "kind": "contact", "title": "Robin Vale"}]}


def test_a_phone_import_that_could_not_be_saved_is_a_503_in_words_and_the_same_batch_works_later(client, monkeypatch):
    connect(client, "contacts")
    works = Importer.take

    def full(self, source, items):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Importer, "take", full)
    refused = client.post("/v1/ingest", json=BATCH)
    assert refused.status_code == 503 and refused.json()["error"] == {"code": "unavailable", "message": "June couldn't save that. Try again."}
    monkeypatch.setattr(Importer, "take", works)  # room is back: the phone sends the same batch again, and the same id replaces the item
    again = client.post("/v1/ingest", json=BATCH)
    assert again.status_code == 200 and again.json()["accepted"] == 1
    assert client.app.state.june.mine.store.find("Robin Vale") is not None


def test_june_pair_on_a_full_disk_says_so_and_does_not_print_a_traceback(setup, running_june, monkeypatch):  # noqa: F811
    def full(*_):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("june_server.wizard.open_window", full)
    script = Script()
    assert control.run("pair", ["--config", str(setup.config)], script.tools(FakeService())) == 1
    assert "june pair: couldn't open pairing (No space left on device). Free some space or fix the data folder, then run it again." in script.out
    assert "Traceback" not in script.out
