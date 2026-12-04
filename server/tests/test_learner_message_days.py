"""The learner counts a weekday from the day its own message was written, and writes dates, not weekday words."""

from __future__ import annotations

import datetime as dt

from june_server.inbox import learn


def test_the_learner_is_told_to_count_a_weekday_from_the_day_of_its_own_message():
    system = learn.PROMPT.format(owner="Sam", most=6, today="Monday 2026-12-07")
    assert "Turn words like" not in system  # the rule that counted from today
    assert "from the day of the line that says them, not from today" in system
    assert "never a bare weekday" in system and "(YYYY-MM-DD)" in system
    assert "Monday 2026-12-07" in system  # today is still said, for how old things are


def test_each_line_of_the_thread_carries_the_day_it_was_written():
    lines = [
        {"at": dt.datetime(2026, 12, 3, 13, 40, tzinfo=dt.timezone.utc), "sender": "Robin Vale", "me": False, "body": "want to do dinner friday?"},
        {"at": dt.datetime(2026, 12, 3, 13, 52, tzinfo=dt.timezone.utc), "sender": "You", "me": True, "body": "yes! book it"},
    ]
    text = learn.transcript("Dinner", "mail", lines, "Sam")
    stamped = [line for line in text.splitlines() if line.startswith("[2026-12-0")]
    assert len(stamped) == 2 and "want to do dinner friday?" in stamped[0]
