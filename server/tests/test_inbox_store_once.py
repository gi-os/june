"""The inbox store is made once, even when two threads ask for it at the same moment (GET /setup right after mail connects)."""

import threading
import time

from june_server import inbox as inbox_module
from june_server.inbox import Inbox
from test_real_server import frozen, real, real_settings  # noqa: F401 (fixtures)


def test_two_threads_asking_at_once_get_one_store(real, monkeypatch):
    state = real.app.state.june
    made = []

    class Slow(inbox_module.InboxStore):
        """A store that takes its time to make, so every thread is asking before the first one has finished."""

        def __init__(self, path):
            made.append(path)
            time.sleep(0.2)
            super().__init__(path)

    monkeypatch.setattr(inbox_module, "InboxStore", Slow)
    fresh = Inbox(state)  # nothing made yet
    start, got, failed = threading.Barrier(8), [], []

    def ask():
        start.wait()
        try:
            got.append(fresh.store)
        except Exception as problem:  # "table cursors already exists"
            failed.append(problem)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == []
    assert len(made) == 1 and len({id(store) for store in got}) == 1 and len(got) == 8


def test_the_store_is_made_again_after_stop_and_not_during_it(real):
    import asyncio

    fresh = Inbox(real.app.state.june)
    first = fresh.store
    asyncio.run(fresh.stop())
    second = fresh.store  # asked for again: opened again, a new one
    assert second is not first and fresh.store is second
    second.close()
