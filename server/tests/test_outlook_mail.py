"""Outlook, part 2: the work account's mail, read through Microsoft Graph into a store of its own (issue 391).

Microsoft is ``fake_microsoft``: no network. What is read is outside text, searchable in chat, kept home when its id or
mail is in never_send, and never learned from (R4): no wiki facts, no Today cards, no connector suggestions.
"""

from __future__ import annotations

import datetime as dt
import logging

import pytest

from fake_imap import address, make_mail
from fake_microsoft import CLIENT_ID, FakeConnection, FakeMicrosoft
from june_server import clock
from june_server.agent_tools import FROM_OTHERS, HOME_ONLY
from june_server.outlook import mail as graph
from june_server.outlook.mail import next_target, window_target
from test_agent_tools import use
from test_outlook_signin import outlook_settings, sign_in
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)
from test_zones import bw, short, start_keys  # noqa: F401 (fixtures)

ME, BOSS, SUPPLIER = "owner", "robin", "billing"  # make_mail adds the domain (fake_imap.address)
CODE = "Your sign-in code is 482913"


def days_ago(days: int, hour: int = 9) -> dt.datetime:
    return (clock.now() - dt.timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def fill(ms: FakeMicrosoft) -> None:
    """A work mailbox: a thread with the boss (sent and received), a one-time code, a big one, and one too old."""
    ms.put("sentitems", "AAMk-sent-1=", days_ago(3), make_mail(ME, BOSS, "Quarterly plan", "Draft attached, thoughts?", days_ago(3), message_id="q1"))
    ms.put("inbox", "AAMk-in-1=", days_ago(2), make_mail(BOSS, ME, "Re: Quarterly plan", "Looks good, ship it Friday.", days_ago(2), message_id="q2", reply_to="q1", name="Robin Vale"))
    ms.put("inbox", "AAMk-in-2=", days_ago(5), make_mail(SUPPLIER, ME, "Sign in", CODE, days_ago(5)))
    ms.put("inbox", "AAMk-in-3=", days_ago(10), make_mail(SUPPLIER, ME, "Invoice 4471", "Invoice text " + "x" * 90_000, days_ago(10)))
    ms.put("inbox", "AAMk-old=", days_ago(120), make_mail(BOSS, ME, "Ancient history", "From long ago", days_ago(120)))


@pytest.fixture
def ms():
    box = FakeMicrosoft()
    fill(box)
    return box


@pytest.fixture
def home(real_settings, ms):
    client = start(outlook_settings(real_settings))
    client.app.state.june.outlook.transport = ms.transport
    yield client
    client.__exit__(None, None, None)


def read_all(client) -> None:
    """Every step of the reading, as the background loop would take them."""
    inbox = client.app.state.june.inbox
    for _ in range(10):
        if not client.portal.call(inbox._read_outlook):
            break


def subjects(client) -> set[str]:
    store = client.app.state.june.inbox.outlook_store
    return {thread.title for thread in store.find([], sources={"mail"}, limit=50)}


def test_the_work_mailbox_is_read_90_days_back_into_its_own_store(home, ms):
    sign_in(home, ms)
    read_all(home)
    found = subjects(home)
    assert {"Sign in", "Invoice 4471"} <= found and any("Quarterly plan" in title for title in found)
    inbox = home.app.state.june.inbox
    assert "Ancient history" not in found  # 120 days: past the 90
    store = inbox.outlook_store
    plan = next(t for t in store.find(["quarterly"], sources={"mail"}, limit=5))
    assert plan.count == 2 and plan.key.startswith("mail:con_outlook:")  # the reply joined the thread it answers
    assert store.first_time(plan.key) is False  # the owner wrote to the boss first (Sent is read first)
    code = next(t for t in store.find(["sign"], sources={"mail"}, limit=5))
    assert "482913" not in store.last_body(code.key)  # a one-time code is masked when it is kept
    assert not (inbox.folder / "inbox.sqlite").exists() or inbox.store.count("mail") == 0  # nothing in the store learning reads


def test_the_filter_is_percent_encoded_and_every_read_is_under_the_read_paths(home, ms):
    sign_in(home, ms)
    read_all(home)
    listings = [target for method, target, _ in ms.graph if "/mailFolders/" in target]
    assert listings and all(" " not in target and "%20" in target for target in listings)
    assert all(target.startswith(("/v1.0/me/mailFolders/", "/v1.0/me/messages/", "/v1.0/me")) for _, target, _ in ms.graph)


def test_next_pages_are_followed_on_graph_and_nowhere_else(home, ms):
    sign_in(home, ms)
    ms.page_size = 1
    read_all(home)
    assert {"Sign in", "Invoice 4471"} <= subjects(home)  # page after page
    assert next_target("https://graph.example.org/v1.0/me/messages") is None
    assert next_target("https://graph.microsoft.com/v1.0/me/messages?$skip=1") == "/v1.0/me/messages?$skip=1"
    assert next_target("https://graph.microsoft.com/v1.0/me/drive/root") is None  # not a read path
    assert next_target("https://graph.microsoft.com:8443/v1.0/me/messages") is None
    assert next_target("http://graph.microsoft.com/v1.0/me/messages") is None
    assert next_target(None) is None


def test_a_window_target_passes_graph_path():
    from june_keys.microsoft import graph_path

    target = window_target("inbox", dt.date(2026, 9, 1), dt.date(2026, 10, 1))
    assert graph_path(target) == target and " " not in target


def test_a_429_waits_and_tries_again(home, ms):
    sign_in(home, ms)
    ms.throttle = 1
    read_all(home)
    assert "Sign in" in subjects(home)


# --- R4: nothing learns from it -------------------------------------------------------------------


def test_nothing_learns_from_the_work_mailbox(home, ms):
    sign_in(home, ms)
    read_all(home)
    state = home.app.state.june
    assert home.portal.call(state.inbox.learn_some) == 0  # nothing pending: learning reads another store
    assert state.inbox.cards() == []  # no Today cards
    assert state._mail_senders(clock.now() - dt.timedelta(days=365)) == []  # no connector suggestions
    assert not state.inbox.held.path.exists() or "con_outlook" not in state.inbox.held.path.read_text()


def test_the_style_and_eval_paths_dont_read_the_inbox_store():
    import inspect

    from june_server import style

    assert "inbox" not in inspect.getsource(style)
    import pathlib

    evals = pathlib.Path(__file__).resolve().parents[1] / "evals"
    assert evals.exists()
    for path in evals.rglob("*.py"):
        text = path.read_text()
        assert "outlook_store" not in text and "inbox.store" not in text, path.name


# --- chat: searchable, kept home from a model that may not see it ---------------------------------


def test_chat_finds_work_mail_and_a_cloud_model_kept_from_it_doesnt(home, ms):
    sign_in(home, ms)
    read_all(home)
    state = home.app.state.june
    found = use(home, state, "search_messages", query="quarterly")
    assert "work_" in found and "work mail" in found
    name = next(word for word in found.split() if word.startswith("work_"))
    opened = use(home, state, "read_message", id=name)
    assert "ship it Friday" in opened
    for kept in ({"con_outlook"}, {"mail"}):
        turn = {"withheld": frozenset(kept)}
        assert use(home, state, "read_message", turn=dict(turn), id=name) == HOME_ONLY
        searched = use(home, state, "search_messages", turn=dict(turn), query="quarterly")
        assert "work_" not in searched


def test_what_chat_reads_from_it_is_outside_text(home, ms):
    sign_in(home, ms)
    read_all(home)
    state = home.app.state.june
    turn: dict = {}
    found = use(home, state, "search_messages", turn=turn, query="quarterly")
    assert turn.get("read") and "mail" in turn.get("sources", set())
    assert found.startswith(FROM_OTHERS)


# --- signing out, logs, Keys ----------------------------------------------------------------------


def test_signing_out_forgets_the_work_mail_and_nothing_else(home, ms):
    sign_in(home, ms)
    read_all(home)
    state = home.app.state.june
    assert (state.inbox.folder / "outlook.sqlite").exists()
    home.delete("/v1/sources/con_outlook", params={"forget": "true"})
    assert not (state.inbox.folder / "outlook.sqlite").exists()
    assert "outlook" not in state.inbox.readable()


def test_a_reading_pass_under_way_keeps_nothing_after_a_sign_out(home, ms):
    sign_in(home, ms)
    state = home.app.state.june
    gen = state.inbox._gen["outlook"]
    state.inbox.forget_outlook()
    assert state.inbox._gen["outlook"] == gen + 1  # work started before this is dropped where it would save (_commit)


def test_the_log_names_counts_never_the_mail(home, ms, caplog):
    caplog.set_level(logging.DEBUG)
    sign_in(home, ms)
    read_all(home)
    text = caplog.text
    for secret in ("Quarterly", "Robin", address(BOSS), address(SUPPLIER), address(ME), "482913", "Invoice"):
        assert secret not in text
    assert "con_outlook: read" in text


def test_keys_on_or_off_read_the_same(real_settings, start_keys, ms, tmp_path):
    """The reviewer's point: the same mail is read whether Keys holds the tokens or Core does."""
    off = start(outlook_settings(real_settings))
    try:
        off.app.state.june.outlook.transport = ms.transport
        sign_in(off, ms)
        read_all(off)
        without_keys = subjects(off)
    finally:
        off.__exit__(None, None, None)

    import dataclasses

    from june_server.config import OutlookSettings, PrivacySettings

    running = start_keys()
    running.keys.outlook_upstream = lambda host: FakeConnection(ms, host)
    real_settings.source.write_text(f'[zones]\nkeys_socket = "{running.keys.cfg.socket}"\n')
    settings = dataclasses.replace(
        real_settings, outlook=OutlookSettings(client_id=CLIENT_ID), privacy=PrivacySettings(work_accounts=True),
        server=dataclasses.replace(real_settings.server, data_dir=tmp_path / "with-keys"),  # a server of its own, signed in afresh
    )
    on = start(settings)
    try:
        from test_outlook_keys import sign_in as keys_sign_in

        keys_sign_in(on, ms)
        read_all(on)
        assert subjects(on) == without_keys and without_keys
    finally:
        on.__exit__(None, None, None)


def test_graph_mail_waits_no_longer_than_its_limit():
    assert graph.MOST_WAIT <= 120 and graph.FETCH_BYTES == 60_000


def test_an_ok_from_before_reading_came_asks_again_before_anything_is_read(real_settings, ms):
    """The reviewer's change: 0.7.0's OK was to stay signed in. An updated server asks again before it reads any mail."""
    import json as json_module

    from test_connectors import decide, waiting_ok
    from test_outlook_signin import source, vault_file

    first = start(outlook_settings(real_settings))
    try:
        first.app.state.june.outlook.transport = ms.transport
        sign_in(first, ms)
        kept = json_module.loads(vault_file(first).read_text())
    finally:
        first.__exit__(None, None, None)
    kept.pop("covers", None)  # as 0.7.0 wrote it: approved, and nothing about what for
    vault_file_path = real_settings.server.data_dir / "secrets" / "outlook.json"
    vault_file_path.write_text(json_module.dumps(kept))
    inbox_file = real_settings.server.data_dir / "inbox" / "outlook.sqlite"
    inbox_file.unlink(missing_ok=True)

    again = start(outlook_settings(real_settings))
    try:
        again.app.state.june.outlook.transport = ms.transport
        state = again.app.state.june
        assert (source(again)["status"], source(again)["detail"]) == ("connecting", "Waiting for your OK")
        assert not state.inbox.outlook_on()
        read_all(again)
        assert not inbox_file.exists() or not subjects(again)  # nothing read before the new OK
        card = waiting_ok(again)
        assert "read your work mail" in card["summary"].lower()
        decide(again, card)
        from helpers import until

        until(lambda: source(again)["status"] == "on")
        read_all(again)
        assert "Sign in" in subjects(again)
        assert json_module.loads(vault_file(again).read_text())["covers"] >= 1
    finally:
        again.__exit__(None, None, None)


def test_a_listing_cut_short_drops_nothing(home, ms):
    sign_in(home, ms)
    read_all(home)
    before = home.app.state.june.inbox.outlook_store.count("mail")
    ms.page_size, ms.next_host = 1, "graph.example.org"  # every listing stops after its first page
    inbox = home.app.state.june.inbox
    inbox._next_poll.clear()
    inbox.outlook_store.set_cursor("outlook:history", clock.today().isoformat())  # read every window again
    read_all(home)
    assert inbox.outlook_store.count("mail") == before
