"""Invented sample data for what contract v0.3 added: live cards, proposals,
drafts, setup, meetings and money.

As in ``sample.py``, nothing here is real. The café, the restaurant, the bank
accounts and the people are made up.
"""

from __future__ import annotations

import datetime as dt
import random
from decimal import Decimal

from . import clock
from .models import (
    Account,
    Action,
    BalancePoint,
    Card,
    DocFile,
    DocsView,
    Draft,
    MediaView,
    Meeting,
    MeetingDoc,
    Money,
    MoneyOverview,
    MoneyView,
    Notes,
    OrderView,
    Person,
    PhotosView,
    PlaceView,
    Prep,
    ProfileItem,
    Proposal,
    ProposalDetail,
    Question,
    Source,
    SourceRef,
    TicketView,
    Transaction,
)
from .sample import IMAGES

CURRENCY = "USD"


def money(amount: str | Decimal) -> Money:
    return Money(amount=f"{Decimal(amount):.2f}", currency=CURRENCY)


def _src(kind: str, slug: str, title: str, when: dt.datetime, url: str | None = None) -> SourceRef:
    return SourceRef(kind=kind, id=f"src_{slug}", title=title, at=when, url=url)


# --- Money ------------------------------------------------------------------

_SHOPS = [
    ("Corner Café", "-6.75", "Coffee"),
    ("Greengrocer", "-23.40", "Groceries"),
    ("City Transit", "-2.90", "Transport"),
    ("Bookshop on Main", "-18.00", "Books"),
    ("Salary", "2450.00", "Income"),
    ("Hardware store", "-12.99", "Home"),
    ("The Green Table", "-48.20", "Eating out"),
    ("Streaming", "-9.99", "Subscriptions"),
    ("Pharmacy", "-7.35", None),
    ("Bakery", "-4.10", "Groceries"),
]


def transactions(count: int = 12) -> list[Transaction]:
    """Recent transactions, newest first. Negative is money out."""
    today = clock.today()
    # Start somewhere different each day, then go round the list, so a dozen
    # of them always include money in, money out, and one with no category.
    start = today.toordinal()
    result = []
    for index in range(count):
        name, amount, category = _SHOPS[(start + index * 3) % len(_SHOPS)]
        day = today - dt.timedelta(days=index // 2)
        result.append(
            Transaction(
                id=f"txn_{day:%Y%m%d}_{index}",
                name=name,
                amount=money(amount),
                date=day,
                account_id="acct_card" if index % 3 == 0 else "acct_everyday",
                category=category,
            )
        )
    return result


def balance_series(days: int = 30, end: str = "1840.25") -> list[BalancePoint]:
    """One balance a day, oldest first, ending today."""
    today = clock.today()
    rng = random.Random(today.toordinal() + 7)
    balance = Decimal(end)
    points = []
    for back in range(days):
        points.append(BalancePoint(date=today - dt.timedelta(days=back), balance=money(balance)))
        balance -= Decimal(rng.randint(-90, 40))
    return points[::-1]


def money_overview() -> MoneyOverview:
    now = clock.now()
    return MoneyOverview(
        accounts=[
            Account(id="acct_everyday", name="Everyday account", kind="checking", balance=money("1840.25"), as_of=now),
            Account(id="acct_savings", name="Rainy day", kind="savings", balance=money("6200.00"), as_of=now),
            Account(id="acct_card", name="Card ending 4242", kind="card", balance=money("-312.40"), as_of=now),
        ],
        series=balance_series(),
        recent=transactions(),
    )


# --- Proposals --------------------------------------------------------------


def proposals() -> list[tuple[Proposal, str]]:
    """Each sample proposal with what "doing it" says afterwards."""
    soon = clock.now() + dt.timedelta(minutes=45)
    return [
        (
            Proposal(
                id="prop_latte",
                kind="order",
                title="Order a latte",
                summary="From the Corner Café, ready in ten minutes",
                details=[
                    ProposalDetail(id="item", label="Item", value="Latte, oat milk", editable=False),
                    # Changing the quantity changes the cost, and the revision.
                    ProposalDetail(id="quantity", label="Quantity", value="1", editable=True),
                    ProposalDetail(id="pickup", label="Pickup", value="In 10 minutes", editable=True),
                ],
                revision=1,
                cost=money("6.75"),
                pays_from="Card ending 4242",
                can_undo=False,
                expires_at=soon,
                status="waiting",
            ),
            "Order 1234 placed",
        ),
        (
            Proposal(
                id="prop_table",
                kind="booking",
                title="Book a table for two",
                summary="The Green Table, tonight at 19:30",
                details=[
                    ProposalDetail(id="people", label="People", value="2", editable=True),
                    ProposalDetail(id="time", label="Time", value="19:30", editable=True),
                    ProposalDetail(id="name", label="Name", value="Sam", editable=False),
                ],
                revision=1,
                can_undo=True,
                image=IMAGES["img_sample_bakery"],
                status="waiting",
            ),
            "Table booked, confirmation GT-0042",
        ),
        (
            Proposal(
                id="prop_landlord_email",
                kind="email",
                title="Send your reply to the landlord",
                summary="About the heating check on Thursday",
                details=[
                    ProposalDetail(id="to", label="To", value="The landlord", editable=False),
                    ProposalDetail(id="subject", label="Subject", value="Re: Heating check", editable=False),
                ],
                revision=1,
                can_undo=False,
                status="waiting",
            ),
            "Email sent",
        ),
    ]


def drafts() -> list[Draft]:
    now = clock.now()
    return [
        Draft(
            id="drf_cabin_photos",
            kind="message",
            to=["Sam"],
            text="Hi Sam, here are the photos from the lake, three days late. The early morning one is my favourite.",
            updated_at=now,
        ),
        Draft(
            id="drf_landlord_reply",
            kind="email",
            to=["The landlord"],
            subject="Re: Heating check",
            text="Thursday morning works. I'll be home until noon.",
            updated_at=now,
        ),
    ]


# --- Live cards ---------------------------------------------------------------

TRACKS = [
    ("Morning on the Water", "The Paper Boats", 210),
    ("Clay and Sage", "Field Notes Trio", 184),
    ("Slow Train North", "The Paper Boats", 246),
]

PLACES = [
    ("The Green Table", "12 Garden Street", 4.6, "$$", "https://example.com/the-green-table"),
    ("Noodle Corner", "3 Market Lane", 4.3, "$", "https://example.com/noodle-corner"),
]

ORDER_STEPS = ["Ordered", "Making", "Ready"]


def media_view(track: int, playing: bool, position: int = 0) -> MediaView:
    title, artist, length = TRACKS[track % len(TRACKS)]
    return MediaView(
        title=title, artist=artist, playing=playing, position_s=position, position_at=clock.now(), length_s=length
    )


def place_view(index: int) -> PlaceView:
    name, address, rating, price, url = PLACES[index % len(PLACES)]
    return PlaceView(
        name=name,
        address=address,
        rating=rating,
        price=price,
        url=url,
        image=IMAGES["img_sample_bakery"] if index % len(PLACES) == 0 else None,
    )


def order_view(step: int) -> OrderView:
    return OrderView(
        merchant="Corner Café",
        items=["Latte, oat milk"],
        steps=ORDER_STEPS,
        step=step,
        eta=clock.now() + dt.timedelta(minutes=10 - 4 * step) if step < len(ORDER_STEPS) - 1 else None,
    )


def live_cards() -> list[Card]:
    """One card for each kind of view. They follow the three plain cards."""
    day = clock.today()
    tomorrow = day + dt.timedelta(days=1)
    made = clock.at(day, "06:30")
    return [
        Card(
            id="card_latte",
            kind="other",
            tag="Order",
            pebble="ochre",
            title="Your usual latte before the first call?",
            body="From the Corner Café, ready in ten minutes.",
            # `approve` points at a proposal. Nothing is ordered until you say yes.
            actions=[Action(id="act_approve_latte", label="Order it", kind="approve", target="prop_latte")],
            proposal_id="prop_latte",
            sources=[],
            created_at=made,
        ),
        Card(
            id="card_now_playing",
            kind="other",
            tag="Playing",
            pebble="lilac",
            title="In the kitchen",
            # `server` actions are done by the server, which sends the card back changed.
            actions=[
                Action(id="act_play_pause", label="Pause", kind="server", target=""),
                Action(id="act_next", label="Next", kind="server", target=""),
            ],
            view=media_view(0, playing=True, position=42),
            sources=[],
            created_at=made,
        ),
        Card(
            id="card_train_ticket",
            kind="travel",
            tag="Tomorrow",
            pebble="mist",
            title="Your train to the lake leaves at 08:15",
            actions=[Action(id="act_open_tomorrow", label="See the day", kind="link", target=f"june://days/{tomorrow.isoformat()}")],
            view=TicketView(
                event="Train to the lake",
                when=clock.at(tomorrow, "08:15"),
                location="Platform 4",
                seat="12A",
                code="JUNE-SAMPLE-TICKET-0001",
                code_kind="qr",
            ),
            sources=[_src("mail", "train_ticket", "Your ticket", clock.at(day - dt.timedelta(days=2), "14:20"))],
            created_at=made,
        ),
        Card(
            id="card_money",
            kind="money",
            tag="Money",
            pebble="sage",
            title="A normal week: nothing unusual went out",
            actions=[],
            view=MoneyView(
                account="Everyday account",
                balance=money("1840.25"),
                series=balance_series(14),
                recent=transactions(3),
            ),
            sources=[],
            created_at=made,
        ),
        Card(
            id="card_call_docs",
            kind="people",
            tag="At 10:00",
            pebble="clay",
            title="Two things to read before you talk to Sam",
            actions=[Action(id="act_open_sam_page", label="Open Sam", kind="open", target="pg_sam")],
            view=DocsView(
                files=[
                    DocFile(
                        title="Cabin weekend plan",
                        kind="doc",
                        source=_src("file", "cabin_plan", "Cabin weekend plan", clock.at(day - dt.timedelta(days=4), "18:02")),
                    ),
                    DocFile(
                        title="Packing list",
                        kind="sheet",
                        source=_src("file", "packing_list", "Packing list", clock.at(day - dt.timedelta(days=1), "21:30")),
                    ),
                ]
            ),
            sources=[_src("calendar", "sam_call", "Sam / cabin plans", clock.at(day, "10:00"))],
            created_at=made,
        ),
        Card(
            id="card_dinner",
            kind="other",
            tag="Tonight",
            pebble="clay",
            title="Dinner with Sam: how about this place?",
            actions=[
                Action(id="act_sounds_good", label="Sounds good", kind="server", target=""),
                Action(id="act_something_else", label="Something else", kind="server", target=""),
            ],
            view=place_view(0),
            sources=[],
            created_at=made,
        ),
    ]


def photos_view() -> PhotosView:
    return PhotosView(images=[IMAGES["img_sample_lake"], IMAGES["img_sample_shelf"]])


# --- Setup ------------------------------------------------------------------

# id: (name, where it is read, starts as, detail, items)
SOURCES = {
    "mail": ("Mail", "server", "on", "Reading 2024", 18400),
    "calendar": ("Calendar", "phone", "on", None, 2140),
    "contacts": ("Contacts", "phone", "on", None, 312),
    "photos": ("Photos", "phone", "off", None, None),
    "health": ("Health", "phone", "off", None, None),
    "location": ("Places you go", "phone", "off", None, None),
    "reminders": ("Reminders", "phone", "off", None, None),
    "messages": ("Messages", "mac", "on", "Reading 2025", 9050),
    "notes": ("Notes", "mac", "off", None, None),
}


def sources() -> dict[str, Source]:
    return {
        source_id: Source(id=source_id, name=name, where=where, status=status, detail=detail, items=items)
        for source_id, (name, where, status, detail, items) in SOURCES.items()
    }


# The sample server's connectors (invented): Notion is connected, and June suggests two more.
CONNECTED = ("con_notion",)
SUGGESTED = (  # id, why, how long ago she noticed
    ("con_todoist", "You get mail from Todoist", dt.timedelta(hours=3)),
    ("con_calendly", "You mentioned Calendly", dt.timedelta(days=1)),
)


def questions() -> list[Question]:
    return [
        Question(id="q_day_start", text="When does your day usually start?", choices=["Before 7", "Between 7 and 9", "After 9"]),
        Question(id="q_brief_length", text="How long should the morning brief be?", choices=["Three lines", "A short page"]),
        Question(id="q_people", text="Who should I always tell you about first?"),
    ]


def profile() -> list[ProfileItem]:
    day = clock.today()

    def item(number, kind, text, source=None, status="new", page=None):
        return ProfileItem(id=f"prf_{number:03d}", kind=kind, text=text, source=source, status=status, page_id=page)

    return [
        item(1, "routine", "You run by the river on weekday evenings", _src("photo", "river_runs", "12 workouts", clock.at(day - dt.timedelta(days=2), "18:45"))),
        item(2, "person", "Sam is a close friend; you talk most weeks", _src("message", "sam_thread", "Messages with Sam", clock.at(day - dt.timedelta(days=3), "19:42")), page="pg_sam"),
        item(3, "place", "You rent a cabin by the lake a few times a year", _src("mail", "cabin_booking", "Booking confirmed", clock.at(day - dt.timedelta(days=9), "11:05")), page="pg_cabin"),
        item(4, "preference", "You like short answers"),
        item(5, "project", "You are setting up a home lab", _src("note", "home_lab_notes", "Home lab notes", clock.at(day - dt.timedelta(days=6), "10:40")), status="confirmed"),
        item(6, "other", "You read at night"),
    ]


# --- Meetings ---------------------------------------------------------------

# (start, minutes, title, place, people as (name, page id or None))
_MEETINGS = [
    ("10:00", 30, "Sam / cabin plans", None, [("Sam", "pg_sam")]),
    ("13:00", 60, "Lunch with Robin", "The Green Table", [("Robin", "pg_robin")]),
    ("15:30", 45, "Heating check", "At home", [("The landlord", None)]),
    ("17:00", 30, "Reading group", "Bookshop on Main", [("Robin", "pg_robin"), ("Alex", None)]),
]


def meetings(day: dt.date) -> list[Meeting]:
    """The meetings on a day, the same every time it is asked for."""
    rng = random.Random(day.toordinal() * 31)
    if day.weekday() >= 5 and rng.random() < 0.7:
        return []
    now = clock.now()
    result = []
    for index, (start, minutes, title, place, people) in enumerate(sorted(rng.sample(_MEETINGS, rng.randint(1, 3)))):
        starts = clock.at(day, start)
        ends = starts + dt.timedelta(minutes=minutes)
        over = ends < now
        recorded = over and rng.random() < 0.5
        result.append(
            Meeting(
                id=f"mtg_{day:%Y%m%d}_{index + 1}",
                title=title,
                starts_at=starts,
                ends_at=ends,
                location=place,
                people=[Person(name=name, page_id=page_id) for name, page_id in people],
                prep=None if over else meeting_prep(title, starts),
                notes=meeting_notes(title) if recorded else None,
                recording="done" if recorded else "none",
            )
        )
    return result


def meeting_prep(title: str, starts: dt.datetime) -> Prep:
    return Prep(
        summary=f"Last time you talked about dates and who brings what. Nothing was decided for {title.lower()}.",
        docs=[
            MeetingDoc(
                title="Cabin weekend plan",
                source=_src("file", "cabin_plan", "Cabin weekend plan", starts - dt.timedelta(days=4)),
            )
        ],
        open_items=["Pick the weekend", "Who drives"],
    )


def meeting_notes(title: str) -> Notes:
    return Notes(
        summary=f"{title}: a short, friendly call. The plan is settled apart from the food.",
        decisions=["Second weekend of the month", "Leave on Friday after work"],
        action_items=["You: send the photos", "Sam: book the train"],
    )
