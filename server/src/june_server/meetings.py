"""Meetings: what to know before one, and notes after a recording.

The sample meetings come from the day, the same way the day page does. A
recording is counted and thrown away: this skeleton keeps no audio and
transcribes nothing. A moment later the meeting shows invented notes.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re

from . import sample_life
from .errors import ApiError, not_found
from .models import Meeting, Notes

MAX_RECORDING_BYTES = 500 * 1024 * 1024
RECORDING_TYPE = "audio/mp4"

_ID = re.compile(r"^mtg_(\d{4})(\d{2})(\d{2})_\d+$")


class Meetings:
    def __init__(self, delay: float, sample: bool = True) -> None:
        self._delay = delay
        self._sample = sample  # a real server has no meetings until one is recorded
        self._recording: dict[str, str] = {}
        self._notes: dict[str, Notes] = {}
        self._jobs: set[asyncio.Task] = set()

    def _current(self, meeting: Meeting) -> Meeting:
        if meeting.id in self._recording:
            meeting.recording = self._recording[meeting.id]
            meeting.notes = self._notes.get(meeting.id)
        return meeting

    def on(self, day: dt.date) -> list[Meeting]:
        if not self._sample:
            return []
        return [self._current(meeting) for meeting in sample_life.meetings(day)]

    def get(self, meeting_id: str) -> Meeting:
        named = _ID.match(meeting_id)
        try:
            day = dt.date(*(int(part) for part in named.groups())) if named else None
        except ValueError:
            day = None
        meeting = next((meeting for meeting in self.on(day) if meeting.id == meeting_id), None) if day else None
        if meeting is None:
            raise not_found("Meeting")
        return meeting

    def recorded(self, meeting_id: str) -> None:
        """A recording has arrived. Notes follow."""
        meeting = self.get(meeting_id)
        if meeting.recording == "processing":
            raise ApiError(409, "conflict", "A recording of this meeting is already being read")
        self._recording[meeting_id] = "processing"
        self._notes.pop(meeting_id, None)
        job = asyncio.create_task(self._write_notes(meeting_id, meeting.title))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _write_notes(self, meeting_id: str, title: str) -> None:
        await asyncio.sleep(self._delay * 6)
        self._notes[meeting_id] = sample_life.meeting_notes(title)
        self._recording[meeting_id] = "done"

    async def stop(self) -> None:
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()
