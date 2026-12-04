"""Chat can answer "Where was I on Monday?" (#506) and "What did you do for me on Wednesday?" (#533).

``day`` gives a day as the day page shows it (the same list, kept home the same way) and the newest times at a place;
``june_did`` gives What June Did for a day. Both only read. Every sample here is invented.
"""

from __future__ import annotations

import datetime as dt
import json

from fake_anthropic import fake_claude, tool_call  # noqa: F401 (fixture)
from helpers import set_privacy
from june_server import clock
from june_server.agent_tools import FROM_ACTIVITY, FROM_DAY, HOME_ONLY
from june_server.gate import Gate
from june_server.memory.pagefile import Source
from june_server.sentinel import KINDS
from june_server.gate import TOOL_KINDS, agent_kind
from test_agent_tools import SECRET, home, on_cloud, on_claude, use, work_meeting  # noqa: F401 (fixtures)
from test_chat import send
from test_claude import claude_settings, june  # noqa: F401 (fixtures)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, local, real_settings, send_items  # noqa: F401 (fixtures)
from test_skills import call as ask_for

WORDS = "Wifi password: sunflower42"  # what the cleaner masks, wherever it is in a title


def on(day: str, hour: int, minute: int = 0) -> str:
    return dt.datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").astimezone().isoformat()


def visit(n: int, place: str, day: str, hour: int = 14) -> dict:
    return {"id": f"v{n}", "kind": "visit", "at": on(day, hour), "place": place}


def photo(n: int, place: str, day: str, hour: int = 15) -> dict:
    return {"id": f"p{n}", "kind": "photo", "at": on(day, hour), "place": place}


def event(n: int, title: str, day: str, hour: int = 10, **more) -> dict:
    return {"id": f"e{n}", "kind": "event", "at": on(day, hour), "title": title, **more}


def seed_week(client) -> None:
    """Monday November 30 and today, Tuesday December 1: a visit, photos, an event and a finished reminder."""
    send_items(client, "location", visit(1, "Fitness Gym", "2026-11-30"), visit(2, "Corner Clinic", "2026-11-30", 16), visit(3, "Fitness Gym", "2026-12-01", 8))
    send_items(client, "photos", photo(1, "Lakeside Park", "2026-11-30"), photo(2, "Lakeside Park", "2026-11-30", 15))
    send_items(client, "calendar", event(1, "Standup", "2026-11-30", 9, people=["Dana Reyes"]), event(2, "Dentist", "2026-12-01", 15, place="Corner Clinic"))
    send_items(client, "reminders", {"id": "r1", "kind": "reminder", "at": on("2026-11-30", 11), "title": "Pay rent", "data": {"done": True}})


def rows(said: str) -> list[str]:
    return [line for line in said.splitlines() if line.startswith("- ")]


def page_rows(client, day: str) -> list[str]:
    """The day page's entries (the app's own list), worded as the tool words them."""
    return [f"- {entry['time']} {entry['text']}" for entry in client.get(f"/v1/days/{day}").json()["entries"]]


# --- the day: the same list as the day page --------------------------------------------------------------------


def test_a_day_is_the_list_the_day_page_shows(home, frozen):
    state = june(home)
    seed_week(home)
    said = use(home, state, "day", **{"from": "2026-11-30"})
    assert said.startswith(FROM_DAY) and "Their day, 2026-11-30:" in said
    assert rows(said) == page_rows(home, "2026-11-30")  # nothing the page lacks, and nothing left out of it
    assert rows(said) == [
        "- 09:00 Standup with Dana Reyes",
        "- 11:00 Done: Pay rent",
        "- 14:00 At Fitness Gym",
        "- 15:00 Took 2 photos at Lakeside Park",
        "- 16:00 At Corner Clinic",
    ]
    today = use(home, state, "day")  # no days: today
    assert "Their day, 2026-12-01:" in today and rows(today) == page_rows(home, "2026-12-01") == ["- 08:00 At Fitness Gym", "- 15:00 Dentist at Corner Clinic"]


def test_a_few_days_come_day_by_day_and_an_empty_one_says_so(home, frozen):
    state = june(home)
    seed_week(home)
    said = use(home, state, "day", **{"from": "2026-11-29", "to": "2026-12-01"})
    assert "Their day, 2026-11-29 to 2026-12-01:" in said
    lines = said.splitlines()
    assert "Sun Nov 29: nothing recorded" in lines and "Mon Nov 30:" in lines and "Tue Dec 1:" in lines
    assert rows(said) == [*page_rows(home, "2026-11-30"), *page_rows(home, "2026-12-01")]
    nothing = use(home, state, "day", **{"from": "2026-11-20"})
    assert nothing.startswith("Nothing recorded for their day, 2026-11-20.") and "something may be missing" in nothing
    assert use(home, state, "day", **{"from": "2026-12-03", "to": "2026-12-01"}) == "to comes before from."
    assert use(home, state, "day", **{"from": "Monday"}) == "from is a day like 2026-12-03."
    assert "Their day, 2026-12-01 to 2026-12-31:" in use(home, state, "day", **{"from": "2026-12-01", "to": "2027-06-01"})  # a month at most


def test_a_long_day_is_cut_with_a_word_about_the_rest(home, frozen):
    state = june(home)
    send_items(home, "calendar", *[event(n, f"Block {n:02d}", "2026-11-30", 6 + n // 4) for n in range(45)])
    said = use(home, state, "day", **{"from": "2026-11-30"})
    assert len(rows(said)) == 40 and "(5 more. Ask for fewer days.)" in said


# --- when did I last go ---------------------------------------------------------------------------------------


def test_the_newest_times_at_a_place_come_first(home, frozen):
    state = june(home)
    send_items(home, "location", *[visit(n, "Fitness Gym", f"2026-11-{day:02d}") for n, day in enumerate(range(10, 31), 1)], visit(99, "Corner Clinic", "2026-11-29"))
    send_items(home, "photos", photo(1, "Fitness Gym Cafe", "2026-11-12"))
    said = use(home, state, "day", place="gym")
    assert said.startswith("When they were at gym, newest first:")  # no framing line: places and photos are theirs alone
    assert rows(said)[:2] == ["- Mon Nov 30 14:00 At Fitness Gym", "- Sun Nov 29 14:00 At Fitness Gym"] and len(rows(said)) == 6
    assert "Clinic" not in said
    assert rows(use(home, state, "day", place="gym cafe")) == ["- Thu Nov 12 15:00 Took photos at Fitness Gym Cafe"]  # every word must be in it
    bounded = use(home, state, "day", place="gym", **{"from": "2026-11-10", "to": "2026-11-12"})
    assert rows(bounded) == [
        "- Thu Nov 12 15:00 Took photos at Fitness Gym Cafe", "- Thu Nov 12 14:00 At Fitness Gym", "- Wed Nov 11 14:00 At Fitness Gym", "- Tue Nov 10 14:00 At Fitness Gym",
    ]  # only the days asked for, newest first
    nothing = use(home, state, "day", place="zoo")
    assert nothing.startswith("Nothing about zoo") and "can't say they never went" in nothing


def test_a_visit_is_listed_once_a_day_from_its_first_time(home, frozen):
    state = june(home)
    send_items(home, "location", visit(1, "Fitness Gym", "2026-11-30", 18), visit(2, "Fitness Gym", "2026-11-30", 7))
    assert rows(use(home, state, "day", place="gym")) == ["- Mon Nov 30 07:00 At Fitness Gym"]


# --- other people's words, masked and taken as data --------------------------------------------------------------


def test_an_event_title_is_masked_and_taints_the_turn_but_a_visit_alone_does_not(home, frozen):
    state = june(home)
    send_items(home, "calendar", event(1, f"Dinner {WORDS}", "2026-11-30", 19))
    send_items(home, "location", visit(1, f"Cafe {WORDS}", "2026-11-30", 12))
    turn: dict = {}
    said = use(home, state, "day", turn, **{"from": "2026-11-30"})
    assert "sunflower42" not in said and "(password removed)" in said  # at the hand-off, whatever the source masked or not
    assert turn["read"] is True and Gate.tainted(turn) and Gate.read_now(turn)
    refused = use(home, state, "remind_me", turn, text="call Dana", when="tomorrow at 9")
    assert refused.startswith("You read something from outside in this turn, so that waits")
    clear: dict = {}
    only_places = use(home, state, "day", clear, place="cafe")
    assert "sunflower42" not in only_places and not Gate.tainted(clear)


def test_a_note_kept_from_a_turn_that_read_outside_text_taints_the_turn_that_reads_it_back(home, frozen):
    state = june(home)
    store, chat = state.mine.store, Source(kind="chat", id="src_chat_1", title="Chat")
    page = store.create("person", "Maya")
    store.add_fact(page.id, "Maya moved to Lisbon", date=dt.date(2026, 12, 1), source=chat, origin="outside")  # saved in a turn that read a mail
    store.add_fact(page.id, "Maya likes green tea", date=dt.date(2026, 11, 30), source=chat, origin="yours")
    turn: dict = {}
    said = use(home, state, "day", turn)
    assert said.startswith(FROM_DAY) and "- 23:59 Noted on Maya: Maya moved to Lisbon" in said
    assert Gate.tainted(turn) and "lookup" in turn["sources"] and Gate.read_now(turn)  # as when search_memory finds such a note
    refused = use(home, state, "remind_me", turn, text="call Maya", when="tomorrow at 9")
    assert refused.startswith("You read something from outside in this turn, so that waits")
    own: dict = {}
    said = use(home, state, "day", own, **{"from": "2026-11-30"})
    assert "Noted on Maya: Maya likes green tea" in said and not said.startswith(FROM_DAY) and not Gate.tainted(own)  # their own words


# --- only reads, and the same kept-home rules ----------------------------------------------------------------------


def test_both_tools_only_read(home, frozen):
    state = june(home)
    seed_week(home)
    state.activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    before = (state.activity.page().items, [m.id for m in state.messages], sorted(state.importer.view("location")))
    use(home, state, "day", **{"from": "2026-11-30"})
    use(home, state, "day", place="gym")
    use(home, state, "june_did")
    assert (state.activity.page().items, [m.id for m in state.messages], sorted(state.importer.view("location"))) == before
    assert TOOL_KINDS["day"] == ("calendar.read",) and TOOL_KINDS["june_did"] == ("memory.read",)
    assert agent_kind("day", {"place": "gym"})[0] == "calendar.read" and agent_kind("june_did", {})[0] == "memory.read"
    assert KINDS["calendar.read"].reads and KINDS["memory.read"].reads  # a pause does not stop a read


def test_claude_is_not_told_where_they_went_while_places_stay_home(on_claude, frozen):
    state = june(on_claude)
    send_items(on_claude, "location", visit(1, f"Clinic {SECRET}", "2026-11-30"), visit(2, "Fitness Gym", "2026-11-30", 18))
    send_items(on_claude, "photos", photo(1, "Lakeside Park", "2026-11-30"), photo(2, "Fitness Gym", "2026-11-29"))
    send_items(on_claude, "calendar", event(1, "Standup", "2026-11-30", 9))
    assert "location" in on_cloud(state)["withheld"] and "photos" not in on_cloud(state)["withheld"]  # the defaults
    said = use(on_claude, state, "day", on_cloud(state), **{"from": "2026-11-30"})
    assert SECRET not in said and "Fitness Gym" not in said and "Standup" in said and "Took 1 photo at Lakeside Park" in said
    assert said.endswith("(Where they went is kept at home, so left out.)")
    empty = use(on_claude, state, "day", on_cloud(state), **{"from": "2026-11-15"})
    assert empty.endswith("(Where they went is kept at home, so left out.)")  # the same words whether or not something was left out
    # When they were at a place is where they were, from a visit or from a photo: with places kept home it is one answer, every time.
    for place in ("clinic", "gym", "park", "zoo"):
        assert use(on_claude, state, "day", on_cloud(state), place=place) == HOME_ONLY
    # Places let out and photos kept home: visits come, photos don't, and it says so the same way when there are none.
    set_privacy(on_claude, {"never_send": ["messages", "health", "money", "photos"]})
    gym = use(on_claude, state, "day", on_cloud(state), place="gym")
    assert rows(gym) == ["- Mon Nov 30 18:00 At Fitness Gym"] and gym.endswith("(Photos are kept at home, so left out.)")
    assert use(on_claude, state, "day", on_cloud(state), place="park").startswith("Nothing about park")
    assert "Lakeside Park" not in use(on_claude, state, "day", on_cloud(state), **{"from": "2026-11-30"})
    # Both kept home, as the owner may choose: said once, with the places.
    set_privacy(on_claude, {"never_send": ["messages", "health", "money", "location", "photos"]})
    said = use(on_claude, state, "day", on_cloud(state), **{"from": "2026-11-30"})
    assert "Lakeside Park" not in said and "(Where they went and photos are kept at home, so left out.)" in said
    # At home, nothing is left out.
    at_home = use(on_claude, state, "day", {"withheld": frozenset()}, **{"from": "2026-11-30"})
    assert f"At Clinic {SECRET}" in at_home and "Took 1 photo at Lakeside Park" in at_home and "kept at home" not in at_home
    assert len(rows(use(on_claude, state, "day", {"withheld": frozenset()}, place="gym"))) == 2  # a visit and a photo


def test_claude_gets_nothing_of_a_day_when_all_of_it_stays_home(on_claude, frozen):
    state = june(on_claude)
    seed_week(on_claude)
    set_privacy(on_claude, {"never_send": ["messages", "health", "money", "location", "photos", "calendar", "reminders"]})
    assert use(on_claude, state, "day", on_cloud(state), **{"from": "2026-11-30"}) == HOME_ONLY
    assert use(on_claude, state, "day", on_cloud(state), place="gym") == HOME_ONLY


def test_while_work_stays_home_an_event_at_a_work_meeting_s_time_is_left_out_as_the_calendar_does(on_claude, frozen):
    state = june(on_claude)
    today = clock.today()
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(14), "title": f"Budget review {SECRET}"}, {"id": "e2", "kind": "event", "at": local(16), "title": "Haircut"})
    state.privacy.add_work_space(["notes_work"])
    state.services.on = lambda day: [work_meeting(day)] if day == today else []
    state.services.work_sources = lambda: ["notes_work"]
    day = use(on_claude, state, "day", on_cloud(state), **{"from": today.isoformat()})
    calendar = use(on_claude, state, "calendar", on_cloud(state), **{"from": today.isoformat()})
    assert SECRET not in day and "Haircut" in day and SECRET not in calendar and "Haircut" in calendar  # both leave out the same event
    at_home = use(on_claude, state, "day", {"withheld": frozenset()}, **{"from": today.isoformat()})
    assert f"Budget review {SECRET}" in at_home


def test_claude_is_never_sent_a_place_by_a_chat_question(on_claude, fake_claude, frozen):
    state = june(on_claude)
    seed_week(on_claude)
    send_items(on_claude, "location", visit(7, f"Clinic {SECRET}", "2026-11-30", 18))
    fake_claude.replies += [tool_call("day", **{"from": "2026-11-30", "to": "2026-11-30"}), "i can see your standup, not where you went"]
    events = send(on_claude, text="Where was I on Monday?")
    assert events[-1][0] == "done"
    sent = json.dumps([call.body for call in fake_claude.calls])
    assert SECRET not in sent and "Fitness Gym" not in sent and "Standup" in sent
    assert state.withheld_for(state.cloud_brain()) >= {"location"}


# --- chat, with the model at home -----------------------------------------------------------------------------------


def tool_result(fake_model) -> str:
    return next(m["content"] for m in reversed(fake_model.calls[-1]["messages"]) if m["role"] == "tool")


def test_where_was_i_on_monday_is_answered_from_the_day(home, fake_model, frozen):
    seed_week(home)
    fake_model.replies += [ask_for("day", **{"from": "2026-11-30"}), "you did standup at nine, then the gym around two and the clinic at four"]
    events = send(home, text="Where was I on Monday?", agent="local")
    assert events[-1][0] == "done" and events[-1][1]["text"].startswith("you did standup at nine")
    assert [data["summary"] for name, data in events if name == "tool"] == ["looked at their day, 2026-11-30"]
    given = tool_result(fake_model)
    assert "14:00 At Fitness Gym" in given and "16:00 At Corner Clinic" in given and given.startswith(FROM_DAY)
    assert [(s["kind"], s["title"]) for s in events[-1][1]["sources"]] == [("calendar", "Their day, 2026-11-30")]


def test_when_did_i_last_go_to_the_gym_is_answered_from_the_places(home, fake_model, frozen):
    seed_week(home)
    fake_model.replies += [ask_for("day", place="gym"), "this morning, at eight"]
    events = send(home, text="When did I last go to the gym?", agent="local")
    assert events[-1][1]["text"] == "this morning, at eight"
    assert [data["summary"] for name, data in events if name == "tool"] == ["looked for when they were at gym"]
    assert rows(tool_result(fake_model)) == ["- Tue Dec 1 08:00 At Fitness Gym", "- Mon Nov 30 14:00 At Fitness Gym"]


# --- what June did ------------------------------------------------------------------------------------------------


def did(state, kind: str, title: str, day: str, hour: int = 10, **more) -> str:
    return state.activity.record(kind, title, at=dt.datetime.fromisoformat(f"{day}T{hour:02d}:00").astimezone(), **more)


def test_what_june_did_on_a_day_is_the_list_from_what_june_did(home, frozen):
    state = june(home)
    did(state, "sent", "Sent your reply to Dana", "2026-12-01", 8)  # made first, listed in the order it happened
    did(state, "made", "Made the Budget app", "2026-12-01", 7, why="You connected your cards")
    did(state, "filed", "Filed 3 emails", "2026-11-30", 9, on_her_own=True, count=3, noun="email", detail="from Cedar and Co")
    turn: dict = {}
    said = use(home, state, "june_did", turn, **{"from": "2026-12-01"})
    assert said.startswith(FROM_ACTIVITY) and "What June did, 2026-12-01:" in said
    assert rows(said) == [
        "- Tue Dec 1 07:00 Made the Budget app, because You connected your cards · when they asked",
        "- Tue Dec 1 08:00 Sent your reply to Dana · when they asked",
    ]
    assert rows(use(home, state, "june_did", **{"from": "2026-11-30"})) == ["- Mon Nov 30 09:00 Filed 3 emails (from Cedar and Co) · on her own"]
    assert turn["read"] is True and Gate.tainted(turn) and "activity" in turn["sources"]
    # The route (the app's own list) holds the same items for the same days.
    both_days = rows(use(home, state, "june_did", **{"from": "2026-11-30", "to": "2026-12-01"}))
    route = home.get("/v1/activity").json()["items"]
    assert len(both_days) == len(route) == 3
    assert all(any(item["title"] in row for row in both_days) for item in route)


def test_what_june_did_is_masked_and_a_turn_that_read_it_waits_before_it_sets_anything(home, frozen):
    state = june(home)
    did(state, "filed", f"Filed the mail {WORDS}", "2026-12-01", 9, detail=f"It said: {WORDS}", why=f"Because {WORDS}")
    turn: dict = {}
    said = use(home, state, "june_did", turn)
    assert "sunflower42" not in said and said.count("(password removed)") == 3
    refused = use(home, state, "remind_me", turn, text="check the mail", when="tomorrow at 9")
    assert refused.startswith("You read something from outside in this turn, so that waits")
    assert home.app.state.june._WAITS["activity"] == "You read what June did in this turn, and it can hold other people's words"


def test_what_june_did_has_a_default_of_today_and_says_when_there_is_nothing(home, frozen):
    state = june(home)
    did(state, "made", "Made a thing", "2026-12-01", 7, on_her_own=True)
    said = use(home, state, "june_did")
    assert "What June did, 2026-12-01:" in said and rows(said) == ["- Tue Dec 1 07:00 Made a thing · on her own"]
    assert use(home, state, "june_did", **{"from": "2026-11-20"}) == "Nothing in What June Did for 2026-11-20."
    assert use(home, state, "june_did", **{"from": "2026-12-03", "to": "2026-12-01"}) == "to comes before from."
    undone = did(state, "scheduled", "Set a reminder", "2026-12-01", 8)
    state.activity._items[-1]["undone_at"] = "2026-12-01T08:30:00+00:00"
    assert any(r.endswith("· when they asked · undone") for r in rows(use(home, state, "june_did")))


def test_claude_is_told_what_june_did_in_counts_never_what_it_was_about(on_claude, frozen):
    state = june(on_claude)
    did(state, "filed", f"Filed the {SECRET} mail", "2026-12-01", 9, on_her_own=True, count=3, noun="email", detail=f"About {SECRET}")
    did(state, "made", f"Made the {SECRET} app", "2026-12-01", 10, on_her_own=True)
    did(state, "sent", "Sent a reply", "2026-11-30", 10)
    said = use(on_claude, state, "june_did", on_cloud(state), **{"from": "2026-11-30", "to": "2026-12-01"})
    assert SECRET not in said and "About" not in said
    assert rows(said) == ["- Mon Nov 30: sent 1 message", "- Tue Dec 1: filed 3 emails, made 1 thing"]
    turn = on_cloud(state)
    use(on_claude, state, "june_did", turn)
    assert not Gate.tainted(turn)  # counts hold no one's words
    at_home = use(on_claude, state, "june_did", {"withheld": frozenset()})
    assert f"Filed the {SECRET} mail" in at_home


def test_claude_is_never_sent_what_june_did_by_a_chat_question(on_claude, fake_claude, frozen):
    state = june(on_claude)
    did(state, "filed", f"Filed the {SECRET} mail", "2026-12-01", 9, on_her_own=True, count=3, noun="email")
    fake_claude.replies += [tool_call("june_did", **{"from": "2026-12-01"}), "i filed 3 emails"]
    events = send(on_claude, text="What did you do for me today?")
    assert events[-1][0] == "done"
    sent = json.dumps([call.body for call in fake_claude.calls])
    assert SECRET not in sent and "filed 3 emails" in sent


def test_what_did_you_do_for_me_on_wednesday_is_answered_from_what_june_did(home, fake_model, frozen):
    state = june(home)
    did(state, "filed", "Filed 12 emails", "2026-11-25", 9, on_her_own=True, count=12, noun="email")
    did(state, "made", "Made the Budget app", "2026-11-25", 11, why="They asked for a budget")
    fake_model.replies += [ask_for("june_did", **{"from": "2026-11-25"}), "i filed 12 emails and made the budget app"]
    events = send(home, text="What did you do for me on Wednesday?", agent="local")
    assert events[-1][0] == "done" and events[-1][1]["text"] == "i filed 12 emails and made the budget app"
    assert [data["summary"] for name, data in events if name == "tool"] == ["looked at what I did, 2026-11-25"]
    given = tool_result(fake_model)
    assert "Filed 12 emails" in given and "Made the Budget app, because They asked for a budget" in given
    assert not events[-1][1].get("sources")  # What June Did is not one item with an id to cite
