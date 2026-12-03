"""What June Did on the sample server: a few invented items, so the screen has something to show.

Every item here is made up. Undo on the sample server only marks the item undone; nothing is really kept.
"""

from __future__ import annotations

import datetime as dt

from . import clock
from .activity import ActivityLog, Undo


def seed(log: ActivityLog) -> None:
    log.on_undo("sample", lambda args: None)  # the sample has nothing to take back
    now = clock.now()

    def ago(**delta) -> dt.datetime:
        return now - dt.timedelta(**delta)

    # Oldest first, as they would have happened.
    log.record("scheduled", "Set a reminder for Friday: call the dentist", on_her_own=False, at=ago(days=2, hours=3),
               undo=Undo("sample", "Cancel"))
    log.record("bought", "Ordered a latte", detail="Order 1234 placed", on_her_own=False, at=ago(days=1, hours=8))
    log.record("remembered", "Remembered: Sam is allergic to peanuts", detail="On the page for Sam", why="You said so in chat",
               on_her_own=True, at=ago(hours=9), undo=Undo("sample", "Forget"))
    log.record("filed", "Filed 12 emails", detail="Receipts and newsletters, into their folders", why="They were piling up in your inbox",
               on_her_own=True, count=12, noun="email", at=ago(hours=6), undo=Undo("sample", "Put back"))
    log.record("made", "Made the Budget app", detail="Spending by category, from your cards", why="You connected your cards",
               on_her_own=True, link="june://apps/app_5a3c0b01", at=ago(hours=5), undo=Undo("sample", "Remove"))
    log.record("sent", "Sent your reply to the landlord", on_her_own=False, at=ago(hours=2))
    log.record("changed", "Changed the packing-list skill", detail="Added a line for chargers", on_her_own=True, at=ago(minutes=40),
               undo=Undo("sample", "Undo", until=now + dt.timedelta(hours=23)))
