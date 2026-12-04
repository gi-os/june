"""A paused research run hands back what it had read (RES-5; issue 582).

A pause stopped a run with ``failed`` and "June was paused, so this stopped.", and dropped every page it had read. A read
that was under way when the pause came was shown as "Couldn't read <site>", though the page was fine. Now a run that has
read a page stops where it is and ends ``done`` with those pages as its report, with no model call to write it up, since
June is paused. A run that has read nothing just stops, as before.
"""

from __future__ import annotations

import pytest

from june_server.research import PAUSED
from test_research import COLD, HEAT, PAGES, SEARCH, Scripted, Web, call, make_state, report, research, steps

pytestmark = pytest.mark.timeout(60)  # a run that waits for ever fails here, not in a minute


def pause_at(state, number: int):
    return lambda calls: calls == number and state.gate.sentinel.pause("checking")


def test_a_pause_after_a_page_was_read_hands_back_the_pages_it_read(tmp_path):
    state = make_state(tmp_path)
    brain = Scripted(
        call("search", query="heat pumps"), call("open_page", url=HEAT), call("open_page", url=COLD), "never", on_call=pause_at(state, 3)
    )
    web = Web(PAGES, results=[("Heat pumps", HEAT)])
    run = research(state, brain, web, "how do heat pumps work")
    assert run.task.status == "done" and steps(run)[-1] == PAUSED == "June was paused, so this stopped and gave back what it had read."
    said = report(run)
    assert said["report"] is True
    assert said["text"] == "June was paused before this was written up. These are the pages I read:\n[1] Heat pumps"
    assert [source["url"] for source in said["sources"]] == [HEAT]
    assert web.asked == [SEARCH + "heat+pumps", HEAT]  # the second page was never opened
    assert len(brain.seen) == 3 and all(choice != "none" for _, _, choice in brain.seen)  # no model call after the pause
    assert web.closed == 1  # and its room is still closed when it ends
    assert "June was paused before this was written up" in state.research.read_report(run.task.id, {})  # June can read it back


def test_a_read_the_pause_cut_short_is_not_reported_as_a_page_that_couldnt_be_read(tmp_path):
    state = make_state(tmp_path)

    class Cut(Web):
        async def read(self, url):
            if url == COLD:
                state.gate.sentinel.pause("checking")  # the pause comes while the page is being read ...
                raise ConnectionError("the room's connection was cut")  # ... and the proxy cuts it
            return await super().read(url)

    brain = Scripted(call("search", query="heat pumps"), call("open_page", url=HEAT), call("open_page", url=COLD), "never")
    web = Cut(PAGES, results=[("Heat pumps", HEAT)])
    run = research(state, brain, web, "how do heat pumps work")
    assert not [step for step in steps(run) if step.startswith("Couldn't read")]
    assert run.task.status == "done" and steps(run)[-1] == PAUSED
    assert [source["url"] for source in report(run)["sources"]] == [HEAT]  # what it had read before the cut


def test_a_pause_before_any_page_was_read_just_stops(tmp_path):
    state = make_state(tmp_path)
    brain = Scripted(call("search", query="heat pumps"), call("open_page", url=HEAT), "never", on_call=pause_at(state, 2))
    web = Web(PAGES, results=[("Heat pumps", HEAT)])
    run = research(state, brain, web, "how do heat pumps work")
    assert run.task.status == "failed" and steps(run)[-1] == "June was paused, so this stopped."
    assert [name for name, _ in run.events if name == "message"] == []  # nothing was read, so there is nothing to hand back
    assert web.asked == [SEARCH + "heat+pumps"] and web.closed == 1
