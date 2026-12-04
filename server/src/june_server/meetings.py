"""Meetings: what to know before one, and notes after a recording.

**Before.** The sample meetings come from the day, the same way the day page does.

**Recording** (contract 0.11). The phone or a Mac makes a meeting (or picks one), starts an upload, sends the
audio in numbered parts while it records, and finishes with how many parts there are and the SHA-256 of the
whole file. A background job then asks the gate for ``model.background`` (a paused June starts nothing),
turns the audio into words with a ``Transcriber`` at home, writes notes that point at where each thing was
said, and deletes the audio. The one-request upload of 0.3 still works and joins the same job.

Everything lives under ``<data_dir>/meetings/<id>/``: ``meeting.json`` (the meeting, its transcript and where the
upload is), ``parts/`` while parts arrive, ``audio.mp4`` once they are joined. The audio is deleted as soon as
the words are saved, so a notes failure never keeps a recording around; when the words can't be made, it is
kept for 24 hours so a retry can try again, and then deleted. An upload that gets no new part for 24 hours is
deleted too.

On the sample server the same routes work with an invented transcript and invented notes.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from . import clock, sample_life
from .config import MeetingSettings
from .errors import ApiError, not_found
from .gate import Gate
from .meeting_notes import ModelNotes, NotesError, NotesWriter, SampleNotes
from .models import Meeting, MeetingProgress, Notes, Transcript, TranscriptSegment, Upload
from .redact import fence
from .transcribe import FakeTranscriber, TranscribeError, Transcriber
from .transcribe import from_settings as transcriber_from

log = logging.getLogger("june.meetings")

MAX_RECORDING_BYTES = 500 * 1024 * 1024  # in one request
RECORDING_TYPE = "audio/mp4"
KEEP = dt.timedelta(hours=24)  # an upload with no new part, and audio that couldn't be read, are kept this long
WAIT_SECONDS = 60.0  # between looks at whether June may start (she's paused, or held)
SWEEP_EVERY = 600  # seconds between sweeps for what has run out (``Meetings.sweep``)

_ID = re.compile(r"^mtg_(\d{4})(\d{2})(\d{2})_\d+$")


def _invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def _private_dir(path: Path) -> None:
    """A folder only this user can open: recordings and what was said in them are nobody else's."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _create(path: Path):
    """A new file for writing that only this user can read, whatever the umask."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")


NOTES_WAIT = "Waiting for a model at home, since meetings stay home"  # no model at home, and meetings in never_send


class _Record:
    """One recorded meeting: what the app sees, and what only the server needs."""

    def __init__(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self.transcript: list[TranscriptSegment] = []  # the words of the recording the notes were written from
        # The words of a recording still on its way to notes. They replace ``transcript`` only when its notes are
        # written, so a replacement that is cancelled or fails never takes the last meeting's words away.
        self.pending: list[TranscriptSegment] | None = None
        self.upload: dict | None = None  # id, started_at, touched_at, done, and parts and sha256 once done
        self.retry_until: dt.datetime | None = None  # a failed recording can be tried again until then
        self.job: asyncio.Task | None = None
        self.held: str | None = None  # the name of a removed device whose recording waits for the owner to say what to do
        self.sent_by: dict | None = None  # the device that sent the recording being worked on, kept after a failure (the upload is gone then)

    @property
    def stage(self) -> str | None:
        return self.meeting.progress.stage if self.meeting.progress else None

    @property
    def words(self) -> list[TranscriptSegment]:
        """The words the app is shown: always the ones the notes were written from. While there are no notes yet
        (a first recording whose notes failed), the words that are waiting for them."""
        if self.meeting.notes is not None or self.held:  # a held recording's words are not shown or read until the owner chooses
            return self.transcript
        return self.pending if self.pending is not None else self.transcript

    def dump(self) -> dict:
        return {
            "meeting": self.meeting.model_dump(mode="json", by_alias=True, exclude_none=True),
            "transcript": [segment.model_dump(mode="json", exclude_none=True) for segment in self.transcript],
            "pending": None if self.pending is None else [segment.model_dump(mode="json", exclude_none=True) for segment in self.pending],
            "upload": self.upload,
            "retry_until": self.retry_until.isoformat() if self.retry_until else None,
            "held": self.held,
            "sent_by": self.sent_by,
        }

    @classmethod
    def load(cls, data: dict) -> _Record:
        record = cls(Meeting.model_validate(data["meeting"]))
        record.transcript = [TranscriptSegment.model_validate(segment) for segment in data.get("transcript", [])]
        if data.get("pending") is not None:
            record.pending = [TranscriptSegment.model_validate(segment) for segment in data["pending"]]
        record.upload = data.get("upload")
        record.retry_until = dt.datetime.fromisoformat(data["retry_until"]) if data.get("retry_until") else None
        record.held = data.get("held") or None
        record.sent_by = data.get("sent_by") or None
        return record


class Meetings:
    def __init__(
        self,
        delay: float,
        sample: bool = True,
        *,
        folder: Path | None = None,
        settings: MeetingSettings | None = None,
        state=None,
    ) -> None:
        self._delay = delay
        self._sample = sample  # a real server has no meetings until one is recorded
        self._recording: dict[str, str] = {}
        self._notes: dict[str, Notes] = {}
        self._jobs: set[asyncio.Task] = set()
        self.settings = settings or MeetingSettings()
        self.state = state  # for the gate, the model at home and the privacy rules
        self.device_here: Callable[[str], bool] = lambda device_id: True  # whether a device is still paired (the app sets it)
        # A real server keeps its meetings; the sample server keeps them in a folder that goes with it.
        self._temp = None if folder is not None else tempfile.TemporaryDirectory(prefix="june-meetings-")
        self.folder = folder if folder is not None else Path(self._temp.name)
        self._persist = folder is not None
        if self._persist:
            _private_dir(self.folder)
        self._records: dict[str, _Record] = {}
        self.transcriber: Transcriber | None = FakeTranscriber() if sample else transcriber_from(self.settings)
        self.writer: NotesWriter | None = SampleNotes() if sample else None  # None: a model at home, found when it's needed
        self.wait_seconds = WAIT_SECONDS
        self._sweeper: asyncio.Task | None = None
        self._load()

    # --- what is kept ---

    def _dir(self, meeting_id: str) -> Path:
        return self.folder / meeting_id

    def _load(self) -> None:
        for path in sorted(self.folder.glob("mtg_*/meeting.json")) if self._persist else []:
            try:
                record = _Record.load(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError):
                log.warning("A meeting file could not be read: %s", path.parent.name)
                continue
            self._records[record.meeting.id] = record

    def _save(self, record: _Record) -> None:
        if not self._persist:
            return
        folder = self._dir(record.meeting.id)
        _private_dir(folder)
        path = folder / "meeting.json"
        temp = path.with_suffix(".tmp")
        with _create(temp) as out:
            out.write(json.dumps(record.dump()).encode("utf-8"))
        os.replace(temp, path)

    # --- reading ---

    def _current(self, meeting: Meeting) -> Meeting:
        if meeting.id in self._recording:
            meeting.recording = self._recording[meeting.id]
            meeting.notes = self._notes.get(meeting.id)
        return meeting

    def on(self, day: dt.date) -> list[Meeting]:
        mine = [
            record.meeting.model_copy(deep=True)
            for record in list(self._records.values())
            if record.meeting.starts_at.astimezone().date() == day
        ]
        if self._sample:
            kept = {meeting.id for meeting in mine}
            mine += [self._current(meeting) for meeting in sample_life.meetings(day) if meeting.id not in kept]
        return sorted(mine, key=lambda meeting: meeting.starts_at)

    def _sample_meeting(self, meeting_id: str) -> Meeting | None:
        named = _ID.match(meeting_id)
        try:
            day = dt.date(*(int(part) for part in named.groups())) if named else None
        except ValueError:
            day = None
        if not self._sample or day is None:
            return None
        return next((self._current(meeting) for meeting in sample_life.meetings(day) if meeting.id == meeting_id), None)

    def get(self, meeting_id: str) -> Meeting:
        record = self._records.get(meeting_id)
        if record is not None:
            return record.meeting.model_copy(deep=True)
        meeting = self._sample_meeting(meeting_id)
        if meeting is None:
            raise not_found("Meeting")
        return meeting

    def transcript(self, meeting_id: str) -> Transcript:
        record = self._records.get(meeting_id)
        if record is None:
            self.get(meeting_id)  # a 404 for a meeting that isn't there
        if record is None or not record.words:
            raise not_found("Transcript")
        return Transcript(meeting_id=meeting_id, segments=[segment.model_copy() for segment in record.words])

    def knows(self, meeting_id: str) -> bool:
        return meeting_id in self._records

    # --- making one ---

    def create(self, title: str | None, starts_at: dt.datetime | None) -> Meeting:
        """A meeting that isn't on the calendar, for a recording."""
        start = (starts_at or clock.now()).astimezone().replace(microsecond=0)
        name = (title or "").strip()[:200] or f"Recording at {start:%H:%M}"
        meeting = Meeting(
            id="mtg_" + secrets.token_hex(8), title=name, starts_at=start, ends_at=start, people=[], recording="none"
        )
        record = self._records[meeting.id] = _Record(meeting)
        self._save(record)
        return meeting.model_copy(deep=True)

    def _adopt(self, meeting_id: str) -> _Record:
        """The record for ``meeting_id``: a stored meeting, or a sample one the first time it is recorded."""
        record = self._records.get(meeting_id)
        if record is None:
            sample = self._sample_meeting(meeting_id)
            if sample is None:
                raise not_found("Meeting")
            record = self._records[meeting_id] = _Record(sample)
            self._save(record)
        return record

    # --- sample: a recording counted and thrown away ---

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

    # --- the upload in parts ---

    @property
    def part_size(self) -> int:
        return self.settings.part_size

    @property
    def max_bytes(self) -> int:
        return self.settings.max_megabytes * 1024 * 1024

    @property
    def max_parts(self) -> int:
        return -(-self.max_bytes // self.part_size)

    def _busy(self, record: _Record) -> bool:
        """A recording is being sent or read now (a failed one that can be tried again is not busy)."""
        return record.upload is not None or record.stage in ("uploading", "transcribing", "writing")

    def start_upload(self, meeting_id: str, content_type: str) -> Upload:
        record = self._adopt(meeting_id)
        self._expire(record)
        if content_type.split(";")[0].strip().lower() != RECORDING_TYPE:
            raise _invalid(f"Recordings are {RECORDING_TYPE}")
        if self._busy(record):
            raise ApiError(409, "conflict", "A recording of this meeting is already being sent or read")
        self._forget_audio(record)  # a new recording replaces what a failed one left; the last notes stay until it has its own
        record.upload = self._new_upload()
        record.retry_until = None
        self._progress(record, "uploading")
        self._save(record)
        return self._upload_view(record)

    @staticmethod
    def _new_upload(**more) -> dict:
        now = clock.now().isoformat()
        return {"id": "upl_" + secrets.token_hex(8), "started_at": now, "touched_at": now, "done": False, **more}

    def _parts_dir(self, record: _Record) -> Path:
        assert record.upload is not None
        return self._dir(record.meeting.id) / f"parts-{record.upload['id']}"  # one folder for each upload, so a late request of an old one can't touch the new one

    def _parts(self, record: _Record) -> dict[int, Path]:
        folder = self._parts_dir(record)
        return {int(path.name): path for path in sorted(folder.iterdir()) if path.name.isdigit()} if folder.is_dir() else {}

    def _upload_view(self, record: _Record) -> Upload:
        up = record.upload
        assert up is not None
        parts = self._parts(record)
        touched = dt.datetime.fromisoformat(up["touched_at"])
        return Upload(
            id=up["id"],
            part_size=self.part_size,
            parts=sorted(parts),
            bytes=sum(path.stat().st_size for path in parts.values()),
            expires_at=touched + KEEP,
        )

    def _open(self, meeting_id: str, upload_id: str, *, unfinished: bool = True) -> _Record:
        """The record whose upload is ``upload_id``. An unknown, expired or deleted upload is a 404."""
        record = self._records.get(meeting_id)
        if record is None:
            self.get(meeting_id)  # 404 for no such meeting
            raise not_found("Upload")
        self._expire(record)
        if record.upload is None or record.upload["id"] != upload_id or record.upload.get("single"):
            raise not_found("Upload")
        if unfinished and record.upload.get("done"):
            raise ApiError(409, "conflict", "This upload is finished")
        return record

    @staticmethod
    def _still(record: _Record, up: dict) -> bool:
        """Whether ``up`` is still the upload of its meeting: it wasn't deleted, expired or replaced while a request waited."""
        return record.upload is up

    def upload(self, meeting_id: str, upload_id: str) -> Upload:
        return self._upload_view(self._open(meeting_id, upload_id, unfinished=False))

    async def put_part(self, meeting_id: str, upload_id: str, number: int, chunks: AsyncIterator[bytes], declared: int | None) -> Upload:
        record = self._open(meeting_id, upload_id)
        up = record.upload
        assert up is not None
        if number < 1 or number > self.max_parts:
            raise _invalid(f"Parts are numbered from 1 to {self.max_parts}")
        if declared is not None and declared > self.part_size:
            raise _invalid(f"Parts are at most {self.part_size} bytes")
        began = dt.datetime.fromisoformat(up["started_at"])
        if clock.now() - began > dt.timedelta(hours=self.settings.max_hours):
            raise _invalid(f"A recording can go on for up to {self.settings.max_hours} hours")
        folder = self._parts_dir(record)
        _private_dir(self._dir(meeting_id))
        _private_dir(folder)
        temp = folder / f"{number:06d}.{secrets.token_hex(4)}.tmp"  # this request's own scratch file
        size = 0
        try:
            with _create(temp) as out:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > self.part_size:
                        raise _invalid(f"Parts are at most {self.part_size} bytes")
                    out.write(chunk)
            if not size:
                raise _invalid("This part is empty")
            if not self._still(record, up) or up.get("done"):  # it was finished, deleted or replaced while this came in
                raise ApiError(409, "conflict", "This upload is finished or was deleted")
            others = sum(path.stat().st_size for n, path in self._parts(record).items() if n != number)
            if others + size > self.max_bytes:
                raise _invalid(f"Recordings can be up to {self.settings.max_megabytes} MB")
            os.replace(temp, folder / f"{number:06d}")
        except FileNotFoundError:
            raise ApiError(409, "conflict", "This upload was deleted") from None
        finally:
            temp.unlink(missing_ok=True)
        up["touched_at"] = clock.now().isoformat()
        self._save(record)
        return self._upload_view(record)

    async def finish(self, meeting_id: str, upload_id: str, parts: int, sha256: str, by: dict | None = None) -> None:
        record = self._open(meeting_id, upload_id, unfinished=False)
        up = record.upload
        assert up is not None
        if by:
            up["by"] = by  # the device that finished it: if it is removed before the notes are done, the recording is held
        wanted = sha256.strip().lower()
        if up.get("done"):  # the same answer again (the app didn't hear the first one) is fine
            if up.get("parts") == parts and up.get("sha256") == wanted:
                return
            raise ApiError(409, "conflict", "This upload is finished")
        if parts < 1 or parts > self.max_parts:
            raise _invalid(f"A recording has 1 to {self.max_parts} parts")
        present = self._parts(record)
        missing = [n for n in range(1, parts + 1) if n not in present]
        if missing:
            shown = ", ".join(str(n) for n in missing[:10]) + (", …" if len(missing) > 10 else "")
            raise _invalid(f"Parts are missing: {shown}. Send them and finish again")
        if extra := [n for n in present if n > parts]:
            raise _invalid(f"There are more parts than {parts} (such as part {min(extra)}). Check the count and finish again")
        for n in range(1, parts):
            if present[n].stat().st_size != self.part_size:
                raise _invalid(f"Part {n} is not {self.part_size} bytes, and only the last may be smaller. Send it again")
        up["done"] = True  # nothing else may arrive while the parts are joined
        joined = self._dir(meeting_id) / f"join-{upload_id}.tmp"
        try:
            await asyncio.to_thread(self._join, [present[n] for n in range(1, parts + 1)], joined, wanted)
            if not self._still(record, up):  # deleted while the parts were being joined
                raise ApiError(409, "conflict", "This upload was deleted")
            os.replace(joined, self._audio(record))
        except ValueError as problem:
            up["done"] = False
            raise _invalid(str(problem)) from None
        except OSError:
            up["done"] = False
            if not self._still(record, up):  # the parts were deleted under the join
                raise ApiError(409, "conflict", "This upload was deleted") from None
            raise
        except BaseException:
            up["done"] = False
            raise
        finally:
            joined.unlink(missing_ok=True)
        up["parts"], up["sha256"] = parts, wanted
        folder = self._parts_dir(record)
        self._begin(record)  # saved first: the joined audio is the checkpoint, and only then do the parts go
        shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _join(parts: list[Path], joined: Path, sha256: str) -> None:
        """The parts, one after the other, as one file. Raises ``ValueError`` (and leaves the parts) when it isn't what was said."""
        digest = hashlib.sha256()
        try:
            with _create(joined) as out:
                for path in parts:
                    with path.open("rb") as source:
                        while block := source.read(1024 * 1024):
                            digest.update(block)
                            out.write(block)
            if digest.hexdigest() != sha256:
                raise ValueError("The recording doesn't match its checksum, so something was lost or changed on the way. Send the parts again and finish again")
            _check_audio(joined)
        except BaseException:
            joined.unlink(missing_ok=True)
            raise

    def cancel_upload(self, meeting_id: str, upload_id: str) -> None:
        record = self._open(meeting_id, upload_id, unfinished=False)
        if record.job is not None:
            record.job.cancel()
            record.job = None
        self._drop_upload(record)

    async def receive_recording(self, meeting_id: str, chunks: AsyncIterator[bytes], declared: int | None, by: dict | None = None) -> None:
        """The 0.3 way: the whole recording in one request. It goes the same way once it is here."""
        record = self._adopt(meeting_id)
        self._expire(record)
        if self._busy(record):
            raise ApiError(409, "conflict", "A recording of this meeting is already being read")
        too_big = _invalid("Recordings can be up to 500 MB")
        if declared is not None and declared > MAX_RECORDING_BYTES:
            raise too_big
        self._forget_audio(record)
        up = record.upload = self._new_upload(single=True, **({"by": by} if by else {}))  # one at a time, as for parts; nobody can name it
        record.retry_until = None
        self._progress(record, "uploading")
        _private_dir(self._dir(meeting_id))
        temp = self._dir(meeting_id) / f"recording-{up['id']}.tmp"
        size = 0
        try:
            with _create(temp) as out:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > MAX_RECORDING_BYTES:
                        raise too_big
                    out.write(chunk)
            if not size:
                raise _invalid("The recording is empty")
            try:
                _check_audio(temp)
            except ValueError as problem:
                raise _invalid(str(problem)) from None
            if not self._still(record, up):
                raise ApiError(409, "conflict", "This recording was cancelled")
            os.replace(temp, self._audio(record))
        except BaseException:
            if self._still(record, up):
                self._drop_upload(record)
            raise
        finally:
            temp.unlink(missing_ok=True)
        up["done"] = True
        self._begin(record)

    # --- from audio to notes ---

    def _audio(self, record: _Record) -> Path:
        return self._dir(record.meeting.id) / "audio.mp4"

    def _progress(self, record: _Record, stage: str | None, percent: int | None = None, detail: str | None = None) -> None:
        meeting = record.meeting
        if stage is None:
            meeting.progress = None
        else:
            meeting.progress = MeetingProgress(stage=stage, percent=percent, detail=detail)  # type: ignore[arg-type]
        # What an older app sees: processing while it works, and nothing to wait for once it has stopped (done, or failed,
        # when its record button comes back and a new recording replaces the failed one).
        working = stage in ("uploading", "transcribing", "writing")
        meeting.recording = "processing" if working else ("done" if meeting.notes else "none")

    def _percent(self, record: _Record, percent: int) -> None:
        if record.meeting.progress is not None:
            record.meeting.progress.percent = max(0, min(100, percent))

    def _begin(self, record: _Record, *, fresh: bool = True) -> None:
        """Start turning the audio (or, on a retry, whatever is left of the work) into notes.

        ``fresh`` is a new recording: the meeting ends when it arrived, and nothing of an earlier try counts. A retry
        leaves the end time alone."""
        if fresh:
            record.pending = None
            record.held = None  # a new recording is not the one that was held
            record.sent_by = (record.upload or {}).get("by") or None
            now = clock.now().replace(microsecond=0)
            record.meeting.ends_at = max(record.meeting.starts_at, now)
        self._progress(record, "writing" if record.pending is not None else "transcribing")
        self._save(record)
        self._run(record)

    def _run(self, record: _Record) -> None:
        job = asyncio.create_task(self._process(record))
        record.job = job
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    def retry(self, meeting_id: str) -> None:
        """Try again after a failure: from the audio if it is still here, else from the words."""
        record = self._records.get(meeting_id)
        if record is None:
            self.get(meeting_id)
            raise ApiError(409, "conflict", "Nothing was recorded for this meeting")
        self._expire(record)
        if record.stage != "failed" or (record.job is not None and not record.job.done()):
            raise ApiError(409, "conflict", "This recording hasn't failed")
        if record.held:
            raise ApiError(409, "conflict", "This recording is held. Choose Transcribe or Delete on its card")
        if record.pending is None and not self._audio(record).exists():
            raise ApiError(409, "conflict", "The recording was deleted. Record again")
        self._begin(record, fresh=False)

    async def _hold(self, record: _Record, stage: str) -> None:
        """Waits until the gate lets a background model job start: not while June is paused or held."""
        gate = getattr(self.state, "gate", None)
        if gate is None:
            return
        while True:
            # While she is paused the gate is not asked: every ask writes a line in her log, and a pause can last for
            # weeks. Whether she is paused is a look at two small files, so it can go on every minute and leave no trace.
            why = "paused" if gate.paused else gate.holds("model.background", "meeting")
            if why is None:
                break
            self._progress(record, stage, None, "Waiting for June to be switched on" if why == "paused" else "Waiting for June to be free")
            await asyncio.sleep(self.wait_seconds)
        self._progress(record, stage, 0)

    def _brain(self):
        """The model that writes a meeting's notes from its transcript: the model at home whenever the server has one.
        Claude only on a server with no model at home, and only when you have taken meetings out of never_send, which
        asks with Face ID (issue 763). The transcript is masked and fenced as outside text first (``fence``, in
        ``ModelNotes``). The audio never goes to a model. None: the notes wait."""
        brain = getattr(self.state, "local_brain", None)
        if brain is not None and getattr(brain, "where", "local") != "cloud":
            return brain
        cloud = self._cloud()
        withheld_for = getattr(self.state, "withheld_for", None)
        if cloud is not None and withheld_for is not None and "meetings" not in withheld_for(cloud):
            return cloud
        return None

    def _cloud(self):
        find = getattr(self.state, "cloud_brain", None)
        return find() if callable(find) else None

    async def _wait_for_writer(self, record: _Record) -> None:
        """Meetings stay home and there is no model at home: the notes wait, and the meeting says so. They go on by
        themselves once a model may read the transcript."""
        while self.writer is None and self._brain() is None:
            if self._cloud() is None:
                raise NotesError("June needs the model at home to write notes, and it isn't there")
            self._progress(record, "writing", None, NOTES_WAIT)
            await asyncio.sleep(self.wait_seconds)

    def _notes_writer(self, record: _Record) -> NotesWriter:
        if self.writer is not None:
            return self.writer
        brain = self._brain()
        if brain is None:
            raise NotesError("June needs the model at home to write notes, and it isn't there")

        async def wait() -> None:
            await self._hold(record, "writing")

        return ModelNotes(brain, wait)

    def _sender_gone(self, record: _Record) -> bool:
        """Whether the phone that sent this recording was removed (while the parts were joined, or while the server was off),
        and so it is held for the owner. Asked where the work starts and before the notes are written, so the hold doesn't
        depend on when the removal was seen."""
        if record.held:
            return True
        by = record.sent_by or {}
        if not by.get("id") or self.device_here(by["id"]):
            return False
        record.held = str(by.get("name") or "a removed device")
        record.job = None
        self._fail(record, "Held until you say what to do with it", keep_audio=True)
        return True

    async def _process(self, record: _Record) -> None:
        try:
            if self._sender_gone(record):
                return
            if record.pending is None:
                if self.transcriber is None:
                    raise TranscribeError("No transcription address is set in the config yet")
                audio = self._audio(record)
                if not audio.exists():
                    raise TranscribeError("The recording is gone", permanent=True)
                await self._hold(record, "transcribing")
                if self._sample:
                    await asyncio.sleep(self._delay * 2)
                if self._sender_gone(record):
                    return  # the hold stands whatever the cancel does: the audio is left for the owner
                segments = await self.transcriber.transcribe(audio, RECORDING_TYPE, lambda percent: self._percent(record, percent))
                if self._sender_gone(record):
                    return  # held while it was being read: nothing of it is kept and the audio stays
                record.pending = segments
                if segments:
                    record.meeting.ends_at = max(record.meeting.ends_at, record.meeting.starts_at + dt.timedelta(seconds=segments[-1].until_s))
                self._progress(record, "writing", 0)
                self._save(record)  # the words are saved first ...
            if self._sender_gone(record):
                return
            self._forget_audio(record)  # ... and only then does the sound go: it isn't needed again
            self._progress(record, "writing", 0)
            await self._wait_for_writer(record)
            notes = await self._notes_writer(record).write(record.pending, lambda percent: self._percent(record, percent))
            if self._sender_gone(record):
                return  # the words are kept (they were saved), and no notes are written for a held recording
            record.transcript, record.pending = record.pending, None
            record.meeting.notes = notes
            record.retry_until = None
            record.upload = None
            record.sent_by = None
            self._progress(record, "done")
            self._save(record)
        except asyncio.CancelledError:
            raise
        except TranscribeError as problem:
            self._fail(record, str(problem), keep_audio=not problem.permanent)
        except NotesError as problem:
            self._fail(record, str(problem), keep_audio=False)
        except Exception:
            log.exception("A meeting could not be turned into notes")
            self._fail(record, "Something went wrong while reading the recording", keep_audio=True)

    def _fail(self, record: _Record, detail: str, *, keep_audio: bool) -> None:
        """Stopped. The audio is kept for a day when trying again could work, else deleted at once."""
        record.upload = None
        if keep_audio and self._audio(record).exists():
            record.retry_until = clock.now() + KEEP
        else:
            self._forget_audio(record)
            record.retry_until = clock.now() + KEEP if record.pending is not None else None
        self._progress(record, "failed", None, detail)
        self._save(record)

    # --- a recording from a device that was removed ---

    def hold_for_device(self, device_id: str, name: str) -> list[str]:
        """A device was removed: a recording it sent in full whose notes are not done is not transcribed by itself. It is
        held, with its audio, until the owner says Transcribe or Delete (the server cannot tell a lost phone's own audio
        from a stranger's). The meetings held, by id."""
        held = []
        for record in self._records.values():
            up = record.upload
            by = record.sent_by or (up.get("by") if up and up.get("done") else None) or {}
            if by.get("id") != device_id or record.held:
                continue
            running = record.job is not None and not record.job.done()
            # A try that failed and waits for its retry day is held too: Retry would otherwise read it.
            waiting = record.stage == "failed" and (record.pending is not None or self._audio(record).exists())
            if not running and not waiting:
                continue
            record.held = name  # first: ``_process`` looks at it after each wait, so the hold stands whatever the cancel does
            if running:
                job, record.job = record.job, None
                self._cancel_on_its_loop(job)
                self._fail(record, "Held until you say what to do with it", keep_audio=True)
            else:
                self._progress(record, "failed", None, "Held until you say what to do with it")
                self._save(record)
            held.append(record.meeting.id)
        return held

    @staticmethod
    def _cancel_on_its_loop(job: asyncio.Task) -> None:
        """A removal runs in a route's thread; a task is cancelled from the loop it belongs to."""
        job.get_loop().call_soon_threadsafe(job.cancel)

    def held(self) -> list[tuple[str, str]]:
        """The recordings held for the owner: (meeting id, the removed device's name)."""
        return [(record.meeting.id, record.held) for record in self._records.values() if record.held and self._holds_something(record)]

    def _holds_something(self, record: _Record) -> bool:
        """Its audio, or the words already made from it (the audio goes once they are saved)."""
        return record.pending is not None or self._audio(record).exists()

    def transcribe_held(self, meeting_id: str) -> None:
        record = self._records.get(meeting_id)
        if record is None or not record.held:
            raise ApiError(409, "conflict", "Nothing is held for this meeting")
        was, record.held = record.held, None
        sender, record.sent_by = record.sent_by, None  # the owner chose: the sender being gone no longer holds it
        try:
            self.retry(meeting_id)
        except ApiError:
            record.held, record.sent_by = was, sender  # it did not start: it is still held
            raise

    def discard_held(self, meeting_id: str) -> None:
        record = self._records.get(meeting_id)
        if record is None or not record.held:
            raise ApiError(409, "conflict", "Nothing is held for this meeting")
        record.held = None
        record.pending = None  # the words made from it go with the sound
        self._drop_upload(record)

    # --- deleting ---

    def _forget_audio(self, record: _Record) -> None:
        """Delete the sound: the joined file, any parts, and the scratch files of requests still coming in."""
        folder = self._dir(record.meeting.id)
        self._audio(record).unlink(missing_ok=True)
        for path in folder.glob("*.tmp") if folder.is_dir() else []:
            path.unlink(missing_ok=True)
        for path in folder.glob("parts-*") if folder.is_dir() else []:
            shutil.rmtree(path, ignore_errors=True)

    def _drop_upload(self, record: _Record) -> None:
        """The upload is over without notes: its sound goes, and the meeting is as it was before (with its last notes, if it had any)."""
        self._forget_audio(record)
        record.upload = None
        record.sent_by = None
        record.retry_until = None
        self._progress(record, None)
        self._save(record)

    def _expire(self, record: _Record) -> None:
        now = clock.now()
        up = record.upload
        if up is not None and not up.get("done") and dt.datetime.fromisoformat(up["touched_at"]) + KEEP < now:
            self._drop_upload(record)
        if record.retry_until is not None and record.retry_until < now and (record.job is None or record.job.done()):
            self._forget_audio(record)  # a failed recording is kept for a day, then deleted
            record.retry_until = None
            if record.pending is None:
                record.held = None  # nothing is left to decide about
            self._save(record)

    def sweep(self) -> None:
        for record in list(self._records.values()):
            self._expire(record)

    # --- reading the notes in chat ---

    def read_for_model(
        self, meeting_id: str, turn: dict | None = None, *, where: str = "local", withheld: frozenset[str] | None = None,
    ) -> str | None:
        """The notes and the words of a meeting, redacted and fenced as outside text, for a model to read.

        What others said is outside text: reading it taints ``turn`` (``Gate.taint``), so the rest of that turn
        can't act on what was in it without the owner's OK. A model in the cloud gets nothing (``None``) while meetings
        are in never_send (``withheld``, what stays home from that model), and nothing when the caller didn't say."""
        meeting = self.get(meeting_id)
        if where == "cloud" and (withheld is None or "meetings" in withheld):
            return None
        Gate.taint(turn, "meeting")
        lines = [f"Meeting: {meeting.title}"]
        if meeting.notes:
            lines.append(f"Summary: {meeting.notes.summary}")
            for item in meeting.notes.items or []:
                at = f" ({item.at_s // 60}:{item.at_s % 60:02d})" if item.at_s is not None else ""
                lines.append(f"- {item.kind}{at}: {item.text}")
        record = self._records.get(meeting_id)
        if record and record.words:
            lines.append("Transcript:")
            lines += [f"[{segment.at_s // 60}:{segment.at_s % 60:02d}] {(segment.who + ': ') if segment.who else ''}{segment.text}" for segment in record.words]
        return fence("\n".join(lines), "meeting")

    # --- starting and stopping ---

    def start(self) -> None:
        """Pick up what a restart interrupted, and delete what has run out. Needs a running event loop."""
        self.sweep()
        for record in self._records.values():
            self._tidy(record)
            if record.stage in ("transcribing", "writing") and record.job is None:
                self._run(record)
        if self._sweeper is None:
            self._sweeper = asyncio.create_task(self._sweep_forever())

    def _tidy(self, record: _Record) -> None:
        """Delete what a stop left behind after its successor was saved: the audio once the words are, the parts once the audio is."""
        if record.pending is not None or record.stage == "writing":
            self._forget_audio(record)
        elif self._audio(record).exists():
            folder = self._dir(record.meeting.id)
            for path in folder.glob("parts-*"):
                shutil.rmtree(path, ignore_errors=True)

    async def _sweep_forever(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_EVERY)
            try:
                self.sweep()
            except Exception:  # a full disk or a permission error is one bad sweep, not the end of them
                log.exception("Couldn't clear out old recordings")

    async def stop(self) -> None:
        sweeper, self._sweeper = self._sweeper, None
        if sweeper is not None:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()
        for record in self._records.values():
            record.job = None
        if self._temp is not None:
            with contextlib.suppress(OSError):
                self._temp.cleanup()


def _check_audio(path: Path) -> None:
    """Raises ``ValueError`` unless the file starts like an MP4 (an ``ftyp`` box), which is what ``audio/mp4`` is."""
    with path.open("rb") as handle:
        head = handle.read(12)
    if len(head) < 12 or head[4:8] != b"ftyp":
        raise ValueError(f"That is not {RECORDING_TYPE} audio")
