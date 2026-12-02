"""Things a review found: each has a test that fails without its fix."""

from __future__ import annotations

import asyncio
import datetime as dt
import imaplib

import pytest
from fastapi.testclient import TestClient

from fake_imap import Mailbox, make_mail, serve
from inbox_rig import PASSWORD, rig, when  # noqa: F401 (the fixture)
from june_server import clock
from june_server.inbox import _Stale, chatdb
from june_server.inbox.accounts import Account
from june_server.inbox.store import Entry, InboxStore
from june_server.memory.pagefile import Source
from test_mail import add_account
from test_mcp import pair, said
from test_messages import ROBIN, SAM, ChatDb, chat, fill as fill_texts, know_robin  # noqa: F401 (the fixture)

FRIEND = "Robin Vale is a friend from the old neighborhood."


def note(rig, title, body, days=2, sender="robin", name="Robin Vale", box=None, mid=None):
    (box or rig.box).add("INBOX", when(days=days), make_mail(sender, "owner", title, body, when(days=days), mid or title, name=name))


# --- each account is read on its own clock -------------------------------------------------------


def test_every_mail_account_is_looked_at_when_its_time_comes(rig):
    boxes = {}
    ports = {}
    for host in ("imap-a.example.test", "imap-b.example.test"):
        boxes[host] = Mailbox("owner-login", PASSWORD)
        ports[host], stop = serve(boxes[host])
        rig.stops.append(stop)
    rig.inbox.connect_mail = lambda host, _port: imaplib.IMAP4("127.0.0.1", ports[host])
    for host in boxes:
        asyncio.run(rig.inbox.check_and_add(Account(host=host, port=993, user="owner-login", password=PASSWORD, label=""), rig.inbox.links.mint()))
    rig.cycle()
    boxes["imap-b.example.test"].add("INBOX", when(hours=3), make_mail("kim", "owner", "Parking", "Your spot is ready.", when(hours=3), "p1", name="Kim Alvarez"))
    for key in list(rig.inbox._next_poll):
        rig.inbox._next_poll[key] = 0.0  # a poll's time has come for both accounts
    rig.cycle(until_idle=False, refresh=False)  # one round
    assert "Parking" in {t.title for t in rig.inbox.store.threads("mail")}  # the second account was looked at too


# --- a reply does not lose what an earlier message taught ---------------------------------------


def test_a_thread_that_grows_starts_from_what_was_noted_before(rig):
    box = rig.box = rig.mailbox()
    rig.carry = rig.brain.carry = True
    note(rig, "Saturday dinner?", "Dinner at Corner Cafe on Saturday at 19:30?", box=box, mid="d1")
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}], events=[{"what": "Dinner with Robin", "when": (clock.today() + dt.timedelta(days=3)).isoformat()}])
    add_account(rig)
    rig.cycle()
    assert FRIEND in rig.facts("Robin Vale")
    box.add("INBOX", when(hours=4), make_mail("robin", "owner", "Re: Saturday dinner?", "Thanks!", when(hours=4), "d2", reply_to="d1", name="Robin Vale"))
    rig.cycle()
    second = rig.brain.seen[-1]
    assert FRIEND in second and "Already noted" in second  # the model starts from its own notes...
    assert "Corner Cafe on Saturday at 19:30" not in second  # ...because the message's own words are not kept
    assert FRIEND in rig.facts("Robin Vale")  # so a "Thanks!" does not take the plan away
    assert any(text.startswith("Dinner with Robin (") for text in rig.facts("Robin Vale"))


def test_an_answer_the_model_could_not_give_leaves_what_was_learned(rig):
    box = rig.box = rig.mailbox()
    note(rig, "Saturday dinner?", "Free Saturday?", box=box, mid="d1")
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}], waiting_on_owner=True)
    add_account(rig)
    rig.cycle()
    box.add("INBOX", when(hours=30), make_mail("robin", "owner", "Re: Saturday dinner?", "Well?", when(hours=30), "d2", reply_to="d1", name="Robin Vale"))
    rig.brain.garbage = True
    rig.cycle()
    assert rig.facts("Robin Vale") == [FRIEND]  # still there
    assert any(card["tag"] == "Reply" for card in rig.cards())  # and so is the card
    calls = len(rig.brain.seen)
    rig.cycle()
    assert len(rig.brain.seen) == calls  # not asked again until the thread changes


# --- turning a source off or forgetting it wins over work already under way -----------------------


def test_forgetting_while_the_model_is_reading_does_not_bring_the_facts_back(rig, chat):
    fill_texts(rig, chat)
    rig.brain.on_call = lambda: rig.client.delete("/v1/sources/messages", params={"forget": "true"})  # while it "thinks"
    rig.cycle()
    for title in ("Robin Vale", "Sam Okafor", "Dinner crew"):
        page = rig.state.mine.store.find(title)
        assert page is None or page.facts == [], title
    assert rig.inbox.store.threads("messages") == []
    assert rig.sources()["messages"]["status"] == "off"


def test_a_poll_that_was_under_way_when_a_source_was_forgotten_keeps_nothing(rig, chat, monkeypatch):
    fill_texts(rig, chat)
    real_read = chatdb.read

    def read_then_forget(*args, **kwargs):
        found = real_read(*args, **kwargs)
        rig.client.delete("/v1/sources/messages", params={"forget": "true"})  # the owner forgets it mid-read
        return found

    monkeypatch.setattr(chatdb, "read", read_then_forget)
    rig.cycle()
    assert rig.inbox.store.threads("messages") == []
    assert rig.inbox.store.cursor("messages:recent") is None


def test_work_started_before_a_source_was_turned_off_is_stale(rig):
    gen = rig.inbox._gen["mail"]
    rig.inbox.disconnect("mail")
    with pytest.raises(_Stale):
        rig.inbox._commit("mail", gen, lambda: pytest.fail("should not run"))


def test_a_link_taken_back_while_signing_in_keeps_no_account(rig):
    rig.mailbox()
    token = rig.client.post("/v1/sources/mail/connect", json={}).json()["url"].split("#t=")[1]
    real_check = rig.inbox._check

    def check_then_turn_off(account):
        real_check(account)
        rig.client.delete("/v1/sources/mail")  # mail is turned off while the sign-in is being checked

    rig.inbox._check = check_then_turn_off
    public = TestClient(rig.client.app, client=("127.0.0.1", 50001))
    body = {"host": "imap.example.test", "user": "owner-login", "password": PASSWORD}
    sign_in = public.post("/connect/mail", json=body, headers={"X-Connect-Token": token})
    assert sign_in.status_code == 401
    assert "next" not in sign_in.json()
    assert rig.inbox.accounts.all() == [] and not (rig.tmp / "data" / "secrets" / "mail.json").exists()


# --- one source can't hold up another ------------------------------------------------------------


def test_a_source_that_is_off_does_not_use_up_the_threads_the_model_reads(rig, chat):
    box = rig.box = rig.mailbox()
    know_robin(rig)
    chat.say("c1", [ROBIN], "Are you around Saturday?", clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=5))
    for n in range(3):
        note(rig, f"Newer mail {n}", "Hello there.", days=1, mid=f"n{n}", box=box)
    rig.brain.when("around Saturday", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale asked about Saturday."}])
    add_account(rig)
    rig.client.post("/v1/sources/messages/connect", json={})
    rig.brain.down = True
    rig.cycle()  # everything is read, nothing is learned yet
    assert rig.inbox.store.has_pending({"mail"}) and rig.inbox.store.has_pending({"messages"})
    assert rig.client.delete("/v1/sources/mail").status_code == 204  # mail is off, its threads are still there
    rig.brain.down = False
    rig.inbox._model_down_until = 0.0
    rig.inbox._learning = asyncio.Lock()
    assert asyncio.run(rig.inbox.learn_some(limit=1)) == 1
    assert rig.facts("Robin Vale") == ["Robin Vale asked about Saturday."]  # the one slot went to Messages, not to mail that is off


# --- facts that two threads agree on -------------------------------------------------------------


def test_a_fact_two_threads_agree_on_stays_until_the_last_of_them_goes(rig):
    box = rig.box = rig.mailbox()
    note(rig, "Saturday dinner?", "Dinner?", box=box, mid="a1")
    note(rig, "Dinner plans", "Plans for dinner.", box=box, mid="b1", days=3)
    for words in ("Saturday dinner", "Dinner plans"):
        rig.brain.when(words, facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}])
    add_account(rig)
    rig.cycle()
    assert rig.facts("Robin Vale") == [FRIEND]  # one fact, not two
    box.remove("INBOX", 1)  # one of the two threads is deleted
    rig.cycle()
    assert rig.facts("Robin Vale") == [FRIEND]  # the other still says it
    box.remove("INBOX", 2)
    rig.cycle()
    assert rig.facts("Robin Vale") == []


def test_a_fact_from_mail_and_the_same_words_from_messages_are_two_facts_with_their_own_sources(rig, chat):
    box = rig.box = rig.mailbox()
    know_robin(rig)
    note(rig, "Saturday dinner?", "Dinner?", box=box, mid="a1")
    chat.say("c1", [ROBIN], "Are you around Saturday?", clock.now().astimezone(dt.timezone.utc) - dt.timedelta(days=2))
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}])
    rig.brain.when("around Saturday", facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}])
    add_account(rig)
    rig.client.post("/v1/sources/messages/connect", json={})
    rig.cycle()
    kinds = sorted(f.source.kind for f in rig.state.mine.store.find("Robin Vale").facts)
    assert kinds == ["mail", "message"]  # a fact is never shared across sources: forgetting one must not keep the other's words
    assert rig.client.delete("/v1/sources/messages", params={"forget": "true"}).status_code == 204
    assert [f.source.kind for f in rig.state.mine.store.find("Robin Vale").facts] == ["mail"]


# --- a newsletter the owner later wrote to ------------------------------------------------------


def test_a_newsletter_that_becomes_yours_is_read_again_with_its_text(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=4), make_mail("news", "owner", "Quarterly report", "The quarterly report for the co-op is attached.", when(days=4), "q1",
                                              extra={"List-Unsubscribe": "<https://example.test/u>"}, name="Co-op News"))
    rig.brain.when("quarterly report for the co-op", facts=[{"about": "Co-op", "kind": "place", "fact": "The co-op sent its quarterly report."}])
    add_account(rig)
    rig.cycle()
    assert rig.facts("Co-op") == []  # a newsletter: not read, its words not kept
    box.add("Sent Messages", when(days=1), make_mail("owner", "news", "Re: membership", "Please keep me on the list.", when(days=1), "q2"))
    rig.cycle()
    assert rig.facts("Co-op") == ["The co-op sent its quarterly report."]  # now it is read, with the text fetched again
    assert any("quarterly report for the co-op" in seen for seen in rig.brain.seen)


def test_a_newsletter_made_eligible_by_a_sent_message_in_a_later_window_is_read_again(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=100), make_mail("news", "owner", "Quarterly report", "The quarterly report for the co-op is attached.", when(days=100), "q1",
                                                extra={"List-Unsubscribe": "<https://example.test/u>"}, name="Co-op News"))
    box.add("Sent Messages", when(days=130), make_mail("owner", "news", "Membership", "Please keep me on the list.", when(days=130), "q0"))
    rig.brain.when("quarterly report for the co-op", facts=[{"about": "Co-op", "kind": "place", "fact": "The co-op sent its quarterly report."}])
    add_account(rig)
    rig.cycle()  # the newsletter is in one history window, the sent message in an older one: found only after it was passed
    assert rig.facts("Co-op") == ["The co-op sent its quarterly report."]
    assert {t.title: t.kind for t in rig.inbox.store.threads("mail")}["Quarterly report"] == "auto"


# --- deleting on the first day of the window ---------------------------------------------------


def test_a_message_deleted_on_the_oldest_day_of_the_recent_window_is_noticed(rig):
    box = rig.box = rig.mailbox()
    since = clock.today() - dt.timedelta(days=rig.inbox.cfg.recent_days)
    evening = dt.datetime.combine(since, dt.time(18, 0), tzinfo=dt.timezone.utc)
    box.add("INBOX", evening, make_mail("robin", "owner", "Old but in", "Still in the window.", evening, "e1", name="Robin Vale"))
    rig.brain.when("Old but in", facts=[{"about": "Robin Vale", "kind": "person", "fact": FRIEND}])
    add_account(rig)
    rig.cycle()
    assert rig.facts("Robin Vale") == [FRIEND]
    box.remove("INBOX", 1)
    rig.cycle()
    assert rig.facts("Robin Vale") == []
    assert rig.inbox.store.threads("mail") == []


# --- what Claude reads through MCP -------------------------------------------------------------


def hide(rig, title, kind, text, source_kind="message"):
    """A page with one fact from a source (Messages by default) that must not reach Claude."""
    store = rig.state.mine.store
    page = store.find(title) or store.create(kind, title, summary="")
    store.add_fact(page.id, text, source=Source(kind=source_kind, id=f"src_{title}".replace(" ", "_"), title="x"))


def test_pages_only_hidden_facts_match_do_not_take_the_place_of_ones_that_match_in_the_open(rig):
    for name in ("Alpha", "Beta", "Gamma", "Delta"):  # four pages that only a Messages fact ties to the question
        hide(rig, name, "place", f"{name} has a woodland cabin")
    hide(rig, "Epsilon", "place", "Epsilon has a cabin by the lake", source_kind="note")  # visible, and ranked below them
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    token = pair(rig.client)
    found = said(rig.client, token, "search_memory", query="woodland cabin")
    assert "### Epsilon" in found
    assert not any(f"### {name}" in found for name in ("Alpha", "Beta", "Gamma", "Delta"))
    assert "woodland" not in found


def test_a_search_without_accents_still_finds_the_page_with_them(rig):
    hide(rig, "José Alvarez", "person", "José Alvarez lives by the river", source_kind="note")
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    token = pair(rig.client)
    assert "### José Alvarez" in said(rig.client, token, "search_memory", query="Jose river")


def test_a_search_matches_the_way_the_index_does_for_underscores_and_look_alike_letters(rig):
    hide(rig, "Deployment", "project", "Run deploy_backend.sh", source_kind="note")  # the index splits at the underscore
    hide(rig, "Cabin", "place", "Cabin has finance plans")  # Messages: hidden
    token = pair(rig.client)
    rig.state.mine.store.add_fact(rig.state.mine.store.find("Cabin").id, "Plans for the \ufb01nal week", source=Source(kind="note", id="src_cabin_note", title="x"))
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    assert "### Deployment" in said(rig.client, token, "search_memory", query="backend")
    # "fin" is only in a hidden fact ("finance"): a ligature in a visible one ("\ufb01nal") is not the same letters to the index
    assert said(rig.client, token, "search_memory", query="fin") == "Nothing about that."


def test_a_hyphenated_search_matches_its_parts_in_any_order_like_the_index(rig):
    hide(rig, "Mail", "project", "June can only read mail", source_kind="note")  # visible: both parts, in the other order
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    token = pair(rig.client)
    assert "### Mail" in said(rig.client, token, "search_memory", query="read-only")


def test_a_search_uses_the_indexs_own_idea_of_a_word_for_characters_python_and_sqlite_split_differently(rig):
    # U+058D is a symbol SQLite's tokenizer keeps inside a word and Python's \w does not: "xx\u058dabc" is one word to the index.
    hide(rig, "Cabin", "place", "Cabin has abc plans")  # Messages: hidden
    hide(rig, "Cabin", "place", "A note on xx\u058dabc", source_kind="note")  # visible, but no word "abc" in it for the index
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    token = pair(rig.client)
    assert said(rig.client, token, "search_memory", query="abc") == "Nothing about that."


def test_claude_is_not_told_what_messages_said_by_ask_june_a_search_or_a_removed_fact(rig, chat):
    fill_texts(rig, chat)
    rig.cycle()
    page = rig.state.mine.store.find("Robin Vale")
    unique = "zzyzx"
    rig.state.mine.store.add_fact(page.id, f"Robin Vale keeps a {unique} in the garage.", source=page.facts[0].source)  # a Messages fact, matched only by that word
    rig.state.mine.index.rebuild(rig.state.mine.store.pages(), rig.state.mine.store.head())
    token = pair(rig.client)

    # A search that only a hidden fact matches does not even bring the page back.
    assert said(rig.client, token, "search_memory", query=unique) == "Nothing about that."

    # Ask June answers Claude from notes with the Messages facts left out.
    said(rig.client, token, "ask_june", question="What does Robin Vale say about dinner Saturday?")
    asked = rig.brain.system[-1]
    assert "invited you to dinner" not in asked and unique not in asked

    # A fact taken off the page in the app leaves its words in the page's history: not shown to Claude.
    fact = rig.state.mine.store.find("Robin Vale").facts[0]
    rig.client.patch(f"/v1/wiki/pages/{page.id}", json={"remove_fact_ids": [fact.id]})
    assert any("invited you to dinner" in past.text for past in rig.state.mine.store.find("Robin Vale").history)
    read = said(rig.client, token, "read_page", name="Robin Vale")
    assert "invited you to dinner" not in read and "No longer true" not in read
