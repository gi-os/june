"""Invented sample data for the skeleton.

Nothing here is real: the people, places, machines and numbers are made up so
the app has something to show on every screen. Dates are relative to today, so
the data always looks fresh.
"""

from __future__ import annotations

import datetime as dt
import io
import random

from PIL import Image, ImageDraw, ImageOps

from . import clock
from .config import Settings
from .models import (
    Action,
    Agent,
    Board,
    Place,
    BoardItem,
    BoardLink,
    BoardNote,
    Card,
    Change,
    DayEntry,
    DayNext,
    DayPage,
    Fact,
    HistoryItem,
    ImageRef,
    Machine,
    MemoryRef,
    Message,
    Brain,
    ModelInfo,
    Mood,
    Night,
    Page,
    PageLink,
    Score,
    Signals,
    SkillChip,
    SourceRef,
    Status,
    ToolLine,
    VoiceCount,
)


def _days_ago(count: int) -> dt.date:
    return clock.today() - dt.timedelta(days=count)


def _src(kind: str, slug: str, title: str, when: dt.datetime) -> SourceRef:
    return SourceRef(kind=kind, id=f"src_{slug}", title=title, at=when)


# --- Images -----------------------------------------------------------------

# Invented pictures in the design's colors, painted the first time one is
# asked for. No photo files are kept in the repository.
# id: (width, height, top color, bottom color, pebble color, alt text)
_PAINTINGS = {
    "img_sample_lake": (1600, 1200, "#9DB4C8", "#F5EFE6", "#A9BCA0", "The lake at the cabin, early in the morning"),
    "img_sample_mac_mini": (1600, 1200, "#E8DFD3", "#645A51", "#B8613F", "Back of the Mac mini"),
    "img_sample_shelf": (1200, 1600, "#F5EFE6", "#C3B2D3", "#E2B56B", None),
    "img_sample_bakery": (1600, 1067, "#E2B56B", "#FFFCF7", "#B8613F", "Bakery window"),
}

IMAGES = {
    image_id: ImageRef(id=image_id, width=width, height=height, alt=alt)
    for image_id, (width, height, _, _, _, alt) in _PAINTINGS.items()
}


def paint(image_id: str) -> bytes:
    """A sample picture as JPEG bytes: a soft gradient with one clay pebble."""
    width, height, top, bottom, pebble, _ = _PAINTINGS[image_id]
    picture = ImageOps.colorize(Image.linear_gradient("L").resize((width, height)), top, bottom)
    ImageDraw.Draw(picture).ellipse((width * 0.52, height * 0.5, width * 0.86, height * 0.84), fill=pebble)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=82)
    return out.getvalue()


# --- Status and agents ------------------------------------------------------


def status(version: str, settings: Settings) -> Status:
    on_claude = settings.brain.provider == "claude"
    return Status(
        version=version,
        brain=Brain(where="cloud", model=settings.claude.default_model) if on_claude else Brain(where="local", model=settings.gpu.main_model),
        machines=[
            Machine(role="gpu", online=True, detail=f"{settings.gpu.main_model} loaded"),
            Machine(role="server", online=True, detail="Up 12 days"),
            Machine(role="mac", online=False, detail="Asleep since 02:10"),
        ],
        models=[
            ModelInfo(id=settings.gpu.main_model, where="local", ready=True),
            ModelInfo(id=settings.gpu.fast_model, where="local", ready=True),
            ModelInfo(id=settings.claude.default_model, where="cloud", ready=True),
            ModelInfo(id=settings.claude.hard_model, where="cloud", ready=False),
        ],
    )


def agents(settings: Settings) -> list[Agent]:
    return [
        Agent(id="local", name="June", model=settings.gpu.main_model, where="local", ready=True),
        Agent(
            id="local_fast",
            name="June (fast)",
            model=settings.gpu.fast_model,
            where="local",
            ready=True,
        ),
        Agent(
            id="claude",
            name="Claude",
            model=settings.claude.default_model,
            where="cloud",
            ready=True,
        ),
        Agent(
            id="claude_hard",
            name="Claude (hard tasks)",
            model=settings.claude.hard_model,
            where="cloud",
            ready=False,
        ),
    ]


# --- Today ------------------------------------------------------------------


def greeting(moment: dt.datetime) -> str:
    if moment.hour < 5:
        return "Still up?"
    if moment.hour < 12:
        return "Good morning."
    if moment.hour < 18:
        return "Good afternoon."
    return "Good evening."


def cards() -> list[Card]:
    day = clock.today()
    return [
        Card(
            id="card_server_space",
            kind="home_lab",
            tag="Home lab",
            pebble="sage",
            title="The home server is 81% full",
            body="I can clear about 6 GB of old container images. It needs your OK first.",
            actions=[
                # `run` points at a task; this one is waiting for an approval.
                Action(id="act_run_cleanup", label="Review it", kind="run", target="task_0002"),
                Action(id="act_open_home_server", label="Open the page", kind="open", target="pg_home_server"),
            ],
            sources=[_src("task", "disk_check", "Nightly disk check", clock.at(day, "03:12"))],
            created_at=clock.at(day, "06:30"),
        ),
        Card(
            id="card_cabin_photos",
            kind="promise",
            tag="Promise",
            pebble="clay",
            title="You told Sam you'd send the cabin photos three days ago",
            # Until drafts have their own endpoint, the body of a card with a
            # `draft` action is the draft.
            body="Hi Sam, here are the photos from the lake, three days late. The early morning one is my favourite.",
            actions=[
                Action(id="act_draft_photos", label="See the draft", kind="draft", target="drf_cabin_photos"),
                Action(id="act_open_sam", label="Open Sam", kind="open", target="pg_sam"),
            ],
            image=IMAGES["img_sample_lake"],
            sources=[
                _src("message", "sam_photos", "Sam: any photos from the lake?", clock.at(_days_ago(3), "19:42"))
            ],
            created_at=clock.at(day, "06:30"),
        ),
        Card(
            id="card_wiki_tidy",
            kind="overnight",
            tag="Overnight",
            pebble="lilac",
            title="I merged two pages about the Mac mini while you slept",
            # Screens in the app are `link` actions with june:// addresses.
            actions=[Action(id="act_see_learned", label="See what changed", kind="link", target="june://learned")],
            sources=[],
            created_at=clock.at(day, "04:05"),
        ),
    ]


# A short phrase: the app shows it after the date ("Monday, Nov 30 · ...").
SUMMARY = "a quiet night, a few things for you"


# --- Days -------------------------------------------------------------------

# (time, text, ink, source kind, source title)
_ENTRIES = [
    ("07:45", "Coffee, then the morning brief", "clay", None, None),
    ("08:30", "Walked to the bakery", "sage", "photo", "Bakery window"),
    ("09:15", "Call with Sam about the cabin weekend", "mist", "calendar", "Sam / cabin plans"),
    ("10:40", "Put the Mac mini on the shelf next to the home server", "sage", "note", "Home lab notes"),
    ("12:30", "Lunch on the balcony", "ochre", None, None),
    ("14:05", "Wrote two pages of trip notes", "lilac", "note", "Trip notes"),
    ("16:20", "Ordered a longer Ethernet cable", "clay", "mail", "Order confirmed: Ethernet cable"),
    ("18:45", "Ran by the river, 5 km", "sage", None, None),
    ("21:10", "Read for an hour", "mist", None, None),
    ("22:30", "Lights out", "lilac", None, None),
]

_PLANS = [
    ("09:00", "Dentist"),
    ("13:00", "Lunch with Robin"),
    ("17:30", "Pick up the cable"),
    (None, "Send Sam the cabin photos"),
    (None, "Water the plants"),
]

_MOODS = [
    ("Curious", "ochre"),
    ("Calm", "mist"),
    ("Busy", "clay"),
    ("Rested", "sage"),
    ("Dreamy", "lilac"),
]

_NOTES = [
    "A steady day. The cable arrives Thursday.",
    "You moved more than usual. Sleep should come easy.",
    "Lots of small things done. Nothing is waiting on you.",
    "A slow one, and that's fine.",
    "You kept one promise and made another.",
]


def day_page(day: dt.date) -> DayPage:
    """A day page for any date, the same every time it is asked for."""
    rng = random.Random(day.toordinal())
    moment = clock.now()
    picked = sorted(rng.sample(_ENTRIES, rng.randint(3, 7)))
    plans = rng.sample(_PLANS, rng.randint(1, 2))
    mood = rng.choice(_MOODS) if rng.random() < 0.8 else None
    note = rng.choice(_NOTES)
    photos = rng.sample(list(IMAGES.values()), rng.randint(1, 2)) if rng.random() < 0.4 else None

    if day > moment.date():
        done, ahead = [], []
        mood, note, photos = None, "Nothing written yet.", None
    elif day == moment.date():
        clock_now = moment.strftime("%H:%M")
        done = [entry for entry in picked if entry[0] <= clock_now]
        ahead = [entry for entry in picked if entry[0] > clock_now]
        # A plan whose time has passed is no longer "next".
        plans = [plan for plan in plans if plan[0] is None or plan[0] > clock_now]
    else:
        done, ahead, plans = picked, [], []

    entries = [
        DayEntry(
            time=time,
            text=text,
            ink=ink,
            source=(
                _src(kind, f"{day:%Y%m%d}_{time.replace(':', '')}", title, clock.at(day, time))
                if kind
                else None
            ),
        )
        for time, text, ink, kind, title in done
    ]
    upcoming = [DayNext(time=time, text=text) for time, text, *_ in ahead]
    upcoming += [DayNext(time=time, text=text) for time, text in plans]
    upcoming.sort(key=lambda item: (item.time is None, item.time or ""))

    return DayPage(
        date=day,
        weekday=clock.weekday(day),
        moon=clock.moon(day),
        entries=entries,
        next=upcoming,
        photos=photos if entries else None,
        mood=Mood(label=mood[0], pebble=mood[1]) if mood and entries else None,
        note=note,
    )


# --- Chat -------------------------------------------------------------------


def _ref(page_id: str, title: str, days_ago: int) -> MemoryRef:
    return MemoryRef(page_id=page_id, title=title, date=_days_ago(days_ago))


def chat_history(settings: Settings) -> list[Message]:
    yesterday, day = _days_ago(1), clock.today()
    model = settings.gpu.main_model
    return [
        Message(
            id="msg_0001",
            role="you",
            text="Did the big model finish downloading?",
            created_at=clock.at(yesterday, "21:02"),
            memory=[],
            tools=[],
            skills=[],
            model="",
        ),
        Message(
            id="msg_0002",
            role="june",
            text="not yet. it's at 71%, should be done around two. i'll put it in the brief",
            created_at=clock.at(yesterday, "21:02"),
            memory=[_ref("pg_gpu_box", "GPU box", 1)],
            tools=[ToolLine(summary="Checked the model server")],
            skills=[],
            model=model,
        ),
        Message(
            id="msg_0003",
            role="you",
            text="What did I promise Sam?",
            created_at=clock.at(day, "00:20"),
            memory=[],
            tools=[],
            skills=[],
            model="",
        ),
        Message(
            id="msg_0004",
            role="june",
            text="the cabin photos. draft's ready when you are",
            created_at=clock.at(day, "00:20"),
            memory=[_ref("pg_sam", "Sam", 3), _ref("pg_cabin", "The cabin", 9)],
            tools=[ToolLine(summary="Searched messages from the last 7 days")],
            skills=[SkillChip(name="Follow up on promises", event="used")],
            model=model,
            where="local",
        ),
        Message(
            id="msg_0005",
            role="you",
            text="Which of these is the Ethernet port?",
            created_at=clock.at(day, "00:24"),
            images=[IMAGES["img_sample_mac_mini"]],
            memory=[],
            tools=[],
            skills=[],
            model="",
        ),
        Message(
            id="msg_0006",
            role="june",
            text="far right, next to the power socket",
            created_at=clock.at(day, "00:24"),
            memory=[_ref("pg_mac_mini", "Mac mini", 6)],
            tools=[ToolLine(summary="Looked at your photo")],
            skills=[],
            model=model,
            where="local",
        ),
    ]


# Canned replies for POST /chat/messages, used in turn. Chat is where June's
# voice lives (SOUL.md): lowercase, short, names spelled as they are, no full
# stop at the end. Cards and the day page are written in normal case.
# (text, memory refs, tool lines, skills, June's own images)
REPLIES = [
    (
        "checked the wiki. the Mac mini still needs ethernet, and the longer cable lands thursday",
        [("pg_mac_mini", "Mac mini", 6)],
        ["Searched the wiki for “Mac mini”"],
        [],
        [],
    ),
    (
        "short version: the cabin's booked, Sam's waiting on the photos, nothing else is due this week",
        [("pg_cabin", "The cabin", 9), ("pg_sam", "Sam", 3)],
        ["Read 3 wiki pages"],
        [("Weekly summary", "new")],
        ["img_sample_lake"],
    ),
    (
        "done. it's on today's page, and i'll bring it up tomorrow morning",
        [],
        ["Added an entry to today's page"],
        [("Day page", "used")],
        [],
    ),
]


# --- Wiki -------------------------------------------------------------------

# What kind of thing each sample page is about: the folder its file goes in.
PAGE_KINDS = {
    "pg_mac_mini": "device",
    "pg_gpu_box": "device",
    "pg_home_server": "device",
    "pg_june": "project",
    "pg_sam": "person",
    "pg_robin": "person",
    "pg_cabin": "place",
    "pg_reading": "project",
}


def pages() -> list[Page]:
    def fact(number, days, text, set_by="june", source=None, image=None):
        return Fact(
            id=f"fact_{number:04d}", date=_days_ago(days), text=text, set_by=set_by, source=source, image=image
        )

    def updated(days, time):
        return clock.at(_days_ago(days), time)

    link = {
        "pg_mac_mini": "Mac mini",
        "pg_gpu_box": "GPU box",
        "pg_home_server": "Home server",
        "pg_june": "June",
        "pg_sam": "Sam",
        "pg_robin": "Robin",
        "pg_cabin": "The cabin",
        "pg_reading": "Reading notes",
    }

    def links(*ids):
        return [PageLink(id=page_id, title=link[page_id]) for page_id in ids]

    return [
        Page(
            id="pg_mac_mini",
            title="Mac mini",
            summary="The Mac that reads Messages, Notes and Mail for June. "
            "It sits on the shelf next to the home server.",
            images=[IMAGES["img_sample_shelf"], IMAGES["img_sample_mac_mini"]],
            facts=[
                fact(
                    1,
                    6,
                    "Needs Ethernet. Wi-Fi drops overnight.",
                    source=_src("note", "home_lab_notes", "Home lab notes", updated(6, "10:40")),
                    image=IMAGES["img_sample_mac_mini"],
                ),
                fact(2, 2, "Sleep is turned off in Energy settings.", set_by="you"),
                fact(
                    3,
                    1,
                    "Full Disk Access is granted to the import tool.",
                    source=_src("file", "import_setup_log", "Import setup log", updated(1, "20:15")),
                ),
            ],
            history=[
                HistoryItem(date=_days_ago(6), text="On Wi-Fi in the study.", replaced_by="fact_0001"),
                HistoryItem(date=_days_ago(1), text="Merged with the page “Mini on the shelf”."),
            ],
            links=links("pg_home_server", "pg_gpu_box", "pg_june"),
            updated_at=updated(0, "04:05"),
        ),
        Page(
            id="pg_gpu_box",
            title="GPU box",
            summary="Runs June's models. 128 GB of memory, 96 GB of it given to the GPU.",
            facts=[
                fact(4, 1, "Battery limit is set to 80%.", set_by="you"),
                fact(
                    5,
                    0,
                    "Finished downloading the big model (63 GB) at 02:14.",
                    source=_src("file", "model_download_log", "Model download log", updated(0, "02:14")),
                ),
            ],
            history=[],
            links=links("pg_home_server", "pg_june"),
            updated_at=updated(0, "02:14"),
        ),
        Page(
            id="pg_home_server",
            title="Home server",
            summary="Always on. Runs the June API, the wiki and the nightly jobs.",
            facts=[fact(6, 12, "Restarted after a system update. Up since then.")],
            history=[],
            links=links("pg_mac_mini", "pg_gpu_box", "pg_june"),
            updated_at=updated(12, "03:30"),
        ),
        Page(
            id="pg_june",
            title="June",
            summary="A personal AI that runs at home: a wiki, a day page, a morning brief.",
            facts=[fact(7, 2, "The app shows every screen with sample data.")],
            history=[],
            links=links("pg_home_server", "pg_gpu_box", "pg_mac_mini"),
            updated_at=updated(2, "23:10"),
        ),
        Page(
            id="pg_sam",
            title="Sam",
            summary="A close friend. Planning the cabin weekend with you.",
            facts=[
                fact(
                    8,
                    3,
                    "Asked for the photos from the lake.",
                    source=_src("message", "sam_photos", "Sam: any photos from the lake?", updated(3, "19:42")),
                ),
                fact(9, 20, "Prefers a call to a long text.", set_by="you"),
                fact(10, 40, "Birthday is in March."),
            ],
            history=[HistoryItem(date=_days_ago(40), text="Birthday is in May.", replaced_by="fact_0010")],
            links=links("pg_cabin"),
            updated_at=updated(3, "19:45"),
        ),
        Page(
            id="pg_robin",
            title="Robin",
            summary="Your neighbor. Waters the plants when you travel.",
            facts=[fact(11, 15, "Has a spare key.", set_by="you")],
            history=[],
            links=[],
            updated_at=updated(15, "08:00"),
        ),
        Page(
            id="pg_cabin",
            title="The cabin",
            summary="A rented cabin by the lake, two hours north.",
            images=[IMAGES["img_sample_lake"]],
            facts=[
                fact(
                    12,
                    9,
                    "Booked for a weekend next month.",
                    source=_src("mail", "cabin_booking", "Booking confirmed", updated(9, "11:05")),
                ),
                fact(13, 9, "No signal past the last village. Download maps first."),
            ],
            history=[],
            links=links("pg_sam"),
            updated_at=updated(9, "11:10"),
        ),
        Page(
            id="pg_reading",
            title="Reading notes",
            summary="Notes from books and articles, about a page a week.",
            facts=[fact(14, 4, "Halfway through a book about gardens.")],
            history=[],
            links=[],
            updated_at=updated(4, "21:40"),
        ),
    ]


# --- Map --------------------------------------------------------------------


def places() -> list[Place]:
    """One invented place, on the cabin's page: not anywhere real."""
    return [
        Place(
            id="plc_sample_cabin",
            name="The cabin",
            lat=44.123,
            lon=-71.456,
            count=3,
            last_seen=clock.at(_days_ago(9), "11:10"),
            page_id="pg_cabin",
        )
    ]


def boards() -> list[Board]:
    def board(board_id, title, pebble, items, links=(), notes=()):
        return Board(
            id=board_id,
            title=title,
            pebble=pebble,
            count=len(items),
            items=list(items),
            links=[BoardLink(from_=source, to=target) for source, target in links],
            notes=[BoardNote(text=text, x=x, y=y) for text, x, y in notes],
        )

    return [
        board(
            "bd_home_lab",
            "Home lab",
            "sage",
            [
                BoardItem(page_id="pg_gpu_box", title="GPU box", subtitle="Models ready", status="ok", x=0.22, y=0.3),
                BoardItem(
                    page_id="pg_home_server", title="Home server", subtitle="Always on", status="ok", x=0.55, y=0.22
                ),
                BoardItem(
                    page_id="pg_mac_mini",
                    title="Mac mini",
                    subtitle="Wi-Fi drops",
                    status="warn",
                    image=IMAGES["img_sample_mac_mini"],
                    x=0.72,
                    y=0.62,
                ),
            ],
            links=[("pg_gpu_box", "pg_home_server"), ("pg_mac_mini", "pg_home_server")],
            notes=[("needs Ethernet!", 0.78, 0.82)],
        ),
        board(
            "bd_people",
            "People",
            "lilac",
            [
                BoardItem(page_id="pg_sam", title="Sam", subtitle="Waiting on photos", status="warn", x=0.3, y=0.4),
                BoardItem(page_id="pg_robin", title="Robin", subtitle="Next door", x=0.68, y=0.55),
            ],
            notes=[("call, don't text", 0.2, 0.7)],
        ),
        board(
            "bd_projects",
            "Projects",
            "ochre",
            [
                BoardItem(page_id="pg_june", title="June", subtitle="Sample data everywhere", status="ok", x=0.25, y=0.28),
                BoardItem(page_id="pg_cabin", title="The cabin", subtitle="Next month", on_map=True, x=0.6, y=0.45),
                BoardItem(page_id="pg_reading", title="Reading notes", subtitle="A page a week", x=0.4, y=0.75),
            ],
            links=[("pg_june", "pg_cabin")],
        ),
    ]


# --- Learned ----------------------------------------------------------------

_CHANGES = [
    ("habit", "You usually answer Sam in the evening, so I'll hold drafts until then.", "Undo"),
    ("style", "Shorter morning briefs: three cards, one line each.", "Undo"),
    ("skill", "New skill: checking free space on the home server.", "Remove"),
    ("model", "Trained a small add-on on last week's corrections.", "Roll back"),
    ("wiki", "Merged two pages about the Mac mini.", "Undo"),
    ("wiki", "Rewrote the summary on Sam's page.", "Undo"),
    ("habit", "You read at night. I'll keep the evening quiet after nine.", "Undo"),
]

_MERGE = _CHANGES[4]

_NIGHT_NOTES = [
    "A light night. I mostly tidied.",
    "I learned one new thing about your evenings.",
    "Trained a little, tested a lot. The score went up.",
    "Nothing big. Two small fixes to the wiki.",
]

_PEBBLES = ("lilac", "mist", "sage", "ochre", "clay")


def _voice_count(rng: random.Random) -> VoiceCount:
    flagged = rng.randint(0, 4)
    tested = rng.random() < 0.6  # some nights had a test set to check, some did not
    return VoiceCount(
        checked=rng.randint(60, 140),
        flagged=flagged,
        rewritten=flagged,
        test_flagged=rng.randint(0, 2) if tested else None,
        test_questions=20 if tested else None,
    )


def nights(count: int = 10) -> list[Night]:
    """The last ``count`` nights, oldest first."""
    result = []
    for back in range(count, 0, -1):
        day = _days_ago(back)
        rng = random.Random(day.toordinal())
        picked = rng.sample(_CHANGES, rng.randint(1, 3))
        if back == 1 and _MERGE not in picked:
            # The morning card says "I merged two pages": it has to be here.
            picked = [_MERGE, *picked[:2]]
        before = rng.randint(64, 74)
        # The oldest night shows a night with no score and no counts, the
        # newest one with both, whatever the dice say for the rest.
        scored = back == 1 or (back != count and rng.random() < 0.75)
        counted = back == 1 or (back != count and rng.random() < 0.7)
        result.append(
            Night(
                date=day,
                pebble=rng.choice(_PEBBLES),
                note=rng.choice(_NIGHT_NOTES),
                changes=[
                    Change(id=f"chg_{day:%Y%m%d}_{index}", kind=kind, text=text, undo_label=label)
                    for index, (kind, text, label) in enumerate(picked, start=1)
                ],
                score=Score(before=before, after=before + rng.randint(0, 5), questions=42) if scored else None,
                # What you taught June that day: edits, thumbs, chats, approvals.
                signals=(
                    Signals(
                        edits=rng.randint(0, 14),
                        ratings=rng.randint(0, 6),
                        chats=rng.randint(3, 40),
                        approvals=rng.randint(0, 4),
                    )
                    if counted
                    else None
                ),
                # How often June sounded like a bot that day, and on the test set.
                voice=_voice_count(rng) if counted else None,
            )
        )
    return result
