"""Facts waiting for the owner that today's rules mask are kept with the mask in them at start, not dropped.

Every value here is invented.
"""

from __future__ import annotations

import pytest

from fake_imap import make_mail
from inbox_rig import rig as shared_rig
from inbox_rig import when
from june_server.inbox.store import InboxStore
from june_server.memory import review
from june_server.memory.held import HeldFacts, held_path
from test_mail import add_account

_first_time = InboxStore.first_time


@pytest.fixture
def rig(shared_rig, monkeypatch):
    monkeypatch.setattr(InboxStore, "first_time", _first_time)
    return shared_rig


# (a waiting fact as an older server wrote it, the values that must be gone)
SECRET = [
    ("Your temporary password is: tango-61-lemon-zebra", "tango-61-lemon-zebra"),
    ("Keep these backup codes safe: ABCD-EFGH-IJKL, 1234-5678-9012", "ABCD-EFGH-IJKL"),
    ("Robin Vale's sign-in code is 482913 for the portal.", "482913"),
    ("Ihr Passwort lautet Sonnenblume42", "Sonnenblume42"),
]
# Ordinary texts the rules alter today: each stays on the list, masked.
ALTERED = [
    "The door code is with reception on floor 2, room 1204.",
    "Booking code: ABC123 for the hotel, see you Friday.",
]
READABLE = "Robin Vale booked Corner Cafe for Saturday."


def held(rig) -> HeldFacts:
    return HeldFacts(held_path(rig.state.settings.server.data_dir / "mine"))


def start_with(rig, texts: list[str]) -> list[dict]:
    """The inbox with a first-time mail read, so the held file is in its place, and then these facts written into it as an older server did."""
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=2), make_mail("robin", "owner", "Saturday dinner?", "Free Saturday? I booked Corner Cafe.", when(days=2), "m1", name="Robin Vale"))
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": READABLE}])
    add_account(rig)
    rig.cycle()
    (first,) = held(rig).all()
    old = [{**first, "id": f"hld_old{n}", "text": text, "page": "Robin Vale"} for n, text in enumerate(texts)]
    held(rig)._write([first, *old])
    return old


def test_facts_the_rules_now_mask_stay_on_the_list_with_the_mask_in_them(rig):
    start_with(rig, [text for text, _ in SECRET] + ALTERED)
    rig.inbox._mask_unsafe_held()
    items = held(rig).all()
    raw = held(rig).path.read_text(encoding="utf-8")
    for _, value in SECRET:
        assert value not in raw, value  # nothing that was a secret is left in the file
    assert len(items) == 1 + len(SECRET) + len(ALTERED)  # none gone
    texts = {item["id"]: item["text"] for item in items}
    assert all("removed" in texts[f"hld_old{n}"] for n in range(len(SECRET)))
    assert "room 1204" not in texts[f"hld_old{len(SECRET)}"] and "Booking code" in texts[f"hld_old{len(SECRET) + 1}"] and "ABC123" not in raw
    assert READABLE in texts.values()  # what was not touched is as it was
    assert all(item["source"] and item["key"] and item["page"] == "Robin Vale" for item in items)  # source and page stay
    listed = review.waiting(rig.state.mine.store.pages(), items)
    assert len(listed) == len(items)  # all of them are still on the review list


def test_the_owner_is_told_once_with_a_count_and_none_of_the_words(rig):
    start_with(rig, [text for text, _ in SECRET])
    rig.inbox._mask_unsafe_held()
    told = [i for i in rig.state.activity.page().items if "waiting for your review" in i.title]
    assert [i.title for i in told] == [f"Masked {len(SECRET)} facts waiting for your review"]
    assert not any(value in f"{i.title} {i.detail}" for i in told for _, value in SECRET)
    rig.inbox._mask_unsafe_held()  # the next start: nothing to mask, nothing more said
    assert len([i for i in rig.state.activity.page().items if "waiting for your review" in i.title]) == 1


def test_a_fact_with_nothing_readable_left_goes_and_a_declined_one_stays_declined(rig):
    start_with(rig, ["Your password is: tango-61-lemon-zebra", "4242 4242 4242 4242"])
    # the second is only a card number: nothing is left once it is masked
    held(rig)._write(held(rig).all(), [{"id": "hld_x", "key": "k", "words": "w"}])
    rig.inbox._mask_unsafe_held()
    texts = [item["text"] for item in held(rig).all()]
    assert len(texts) == 2 and not any("4242" in t for t in texts)
    assert held(rig)._load()[1] == [{"id": "hld_x", "key": "k", "words": "w"}]  # what the owner removed stays removed
    told = [i for i in rig.state.activity.page().items if "waiting for your review" in i.title]
    assert len(told) == 1 and "1 fact had nothing safe left to keep" in told[0].detail


def test_the_title_and_the_source_label_are_masked_too(rig):
    old = start_with(rig, ["Plain words about a dinner."])
    items = held(rig).all()
    items[1]["page"] = "Robin, code 482913"
    items[1]["source"] = {**items[1]["source"], "title": "Re: your sign-in code is 482913"}
    held(rig)._write(items)
    rig.inbox._mask_unsafe_held()
    raw = held(rig).path.read_text(encoding="utf-8")
    assert "482913" not in raw


# Facts that say the password is or was something: some say a value, some only a notice. None of them goes, and a later start leaves the file alone.
SAY_PASSWORD = [
    ("The password was reset by Robin.", []),
    ("Your password was changed yesterday. If this wasn't you, contact us right away.", []),
    ("Your temporary password was emailed to your manager.", []),
    ("Your password was updated on 3 December.", []),
    ("Your password was changed to Sunflower42", ["Sunflower42"]),
    ("Your old password was tango-61-lemon.", ["tango-61-lemon"]),
    ("The password is now Sunflower42.", ["Sunflower42"]),
    ("The Wi-Fi password was Sunflower42 until Monday.", ["Sunflower42"]),
]


def test_facts_that_say_the_password_was_something_stay_and_the_next_start_leaves_the_file_alone(rig):
    start_with(rig, [text for text, _ in SAY_PASSWORD])
    rig.inbox._mask_unsafe_held()
    items = held(rig).all()
    assert len(items) == 1 + len(SAY_PASSWORD)  # none dropped
    first = held(rig).path.read_bytes()
    raw = first.decode("utf-8")
    assert not any(value in raw for _, values in SAY_PASSWORD for value in values)
    for _ in range(2):
        rig.inbox._mask_unsafe_held()
        assert held(rig).path.read_bytes() == first  # a start that finds nothing new writes nothing


def test_a_title_or_label_with_nothing_readable_left_is_replaced_not_kept(rig):
    start_with(rig, ["Plain words about a dinner."])
    items = held(rig).all()
    items[1]["page"] = "The password is tango-61-lemon"
    items[1]["source"] = {**items[1]["source"], "title": "Your password was Sunflower42"}
    held(rig)._write(items)
    rig.inbox._mask_unsafe_held()
    raw = held(rig).path.read_text(encoding="utf-8")
    assert "tango-61-lemon" not in raw and "Sunflower42" not in raw
    (changed,) = [item for item in held(rig).all() if item["id"] == "hld_old0"]
    assert changed["page"] and changed["source"]["title"]  # still something to show


# A fact that writes the password after a colon or an equals sign is the usual one: kept, masked once, and a later start leaves it alone.
WRITTEN_DOWN = [
    ("Wifi password: sunflower42", ["sunflower42"]),
    ("Router admin page is on the hall shelf note, password: sunflower42, change it every year", ["sunflower42"]),
    ("The portal login is sam and the password = Xk9#mPq2 until Friday", ["Xk9#mPq2"]),
    ("Password: hunter2-Tiger", ["hunter2-Tiger"]),
    ("tango-61-lemon is your new password", ["tango-61-lemon"]),
]


def test_facts_with_the_password_after_a_colon_or_an_equals_sign_stay_and_are_not_dropped(rig):
    start_with(rig, [text for text, _ in WRITTEN_DOWN])
    rig.inbox._mask_unsafe_held()
    assert len(held(rig).all()) == 1 + len(WRITTEN_DOWN)  # none gone
    first = held(rig).path.read_bytes()
    assert not any(value in first.decode("utf-8") for _, values in WRITTEN_DOWN for value in values)
    told = [i for i in rig.state.activity.page().items if "waiting for your review" in i.title]
    assert [i.title for i in told] == [f"Masked {len(WRITTEN_DOWN)} facts waiting for your review"] and "removed" not in told[0].detail
    for _ in range(3):
        rig.inbox._mask_unsafe_held()
        assert held(rig).path.read_bytes() == first


def test_the_name_of_the_sender_is_masked_like_the_label_and_the_address_stays(rig):
    start_with(rig, ["Plain words about a dinner."])
    items = held(rig).all()
    items[1]["senders"] = [{"name": "Your code is 482913", "address": "@".join(("robin", "example.test"))}, {"name": "Robin Vale", "address": "@".join(("rv", "example.test"))}]
    held(rig)._write(items)
    rig.inbox._mask_unsafe_held()
    raw = held(rig).path.read_text(encoding="utf-8")
    assert "482913" not in raw
    (changed,) = [item for item in held(rig).all() if item["id"] == "hld_old0"]
    assert changed["senders"][0]["address"].startswith("robin@") and changed["senders"][1] == {"name": "Robin Vale", "address": "@".join(("rv", "example.test"))}
    again = held(rig).path.read_bytes()
    rig.inbox._mask_unsafe_held()
    assert held(rig).path.read_bytes() == again


def test_a_long_number_in_a_waiting_fact_is_masked_and_the_fact_stays(rig):
    start_with(rig, ["The account 123456789012345 is the one for rent.", "Order 1234567890 arrives Monday.", "Call 555 123 4567 after nine."])
    rig.inbox._mask_unsafe_held()
    raw = held(rig).path.read_text(encoding="utf-8")
    assert not any(number in raw for number in ("123456789012345", "1234567890", "555 123 4567"))
    texts = [item["text"] for item in held(rig).all() if item["id"].startswith("hld_old")]
    assert texts == ["The account (number) is the one for rent.", "Order (number) arrives Monday.", "Call (number) after nine."]
    first = held(rig).path.read_bytes()
    for _ in range(2):
        rig.inbox._mask_unsafe_held()
        assert held(rig).path.read_bytes() == first
    told = [i for i in rig.state.activity.page().items if "waiting for your review" in i.title]
    assert [i.title for i in told] == ["Masked 3 facts waiting for your review"]
