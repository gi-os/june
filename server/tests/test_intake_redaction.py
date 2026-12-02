"""What comes in is redacted, and what MCP gives out follows the privacy rules of a cloud model.

Every secret here is invented: a test card number, a made-up key, a made-up code.
"""

import json

from fake_imap import make_mail
from inbox_rig import rig, when  # noqa: F401 (the fixture)
from june_server import importer
from june_server.inbox import hidden
from june_server.inbox.redact import CODE, LINK, PASSWORD, redact
from june_server.memory.pagefile import Source
from test_import import connect, ingest
from test_local_model import fake_model  # noqa: F401 (the fixture)
from test_mail import add_account
from test_mcp import facts_reply, model_client, pair, pages, said, refused  # noqa: F401 (the fixture)

CARD = "4242 4242 4242 4242"
KEY = "sk-" + "ant-api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
ONE_TIME = "482913"


def nothing_secret(text: str) -> bool:
    return CARD not in text and "4242" not in text and KEY not in text and "A1b2C3d4" not in text and ONE_TIME not in text


def all_facts(state) -> list[str]:
    return [fact.text for page in state.mine.store.pages() for fact in page.facts]


# --- the phone ---------------------------------------------------------------------------------


def test_a_card_a_key_and_a_code_in_a_phone_item_never_reach_a_fact(client):
    state = client.app.state.june
    connect(client, "reminders", "calendar")
    ingest(
        client,
        "reminders",
        {"id": "r1", "kind": "reminder", "at": "2026-11-28T12:00:00Z", "title": f"Pay the deposit with card {CARD}"},
        {"id": "r2", "kind": "reminder", "at": "2026-11-28T12:00:00Z", "title": f"Save the key {KEY} for the build"},
        {"id": "r3", "kind": "reminder", "at": "2026-11-28T12:00:00Z", "title": f"Your verification code is {ONE_TIME}"},
        {"id": "r4", "kind": "reminder", "at": "2026-11-28T12:00:00Z", "title": "Water the plants"},
    )
    saved = all_facts(state)
    assert any("Water the plants" in text for text in saved)
    assert saved and all(nothing_secret(text) for text in saved)
    assert all(nothing_secret(page.title + page.summary) for page in state.mine.store.pages())


def test_clean_masks_secrets_and_clean_fact_drops_what_still_holds_one(monkeypatch):
    assert nothing_secret(importer.clean(f"card {CARD}, key {KEY}, verification code is {ONE_TIME}"))
    assert importer.clean_fact("The cabin needs a new roof.") == "The cabin needs a new roof."
    assert importer.clean_fact(f"Her card is {CARD}.") != ""  # masked, and the rest is kept
    before = importer.dropped_facts()
    monkeypatch.setattr(importer, "contains_secret", lambda text: ["card"])  # masking could not take it out
    assert importer.clean_fact("Anything at all") == ""
    assert importer.dropped_facts() == before + 1  # counted, and the text is nowhere


def test_a_dropped_fact_is_counted_but_its_text_is_not_logged(monkeypatch, caplog):
    monkeypatch.setattr(importer, "contains_secret", lambda text: ["card"])
    importer.clean_fact("Marker sentence that must not be logged")
    assert "Dropped a fact" in caplog.text and "Marker sentence" not in caplog.text


# --- Claude over MCP ---------------------------------------------------------------------------


def test_remember_masks_a_secret_and_refuses_one_that_stays(model_client, monkeypatch):  # noqa: F811
    token = pair(model_client)
    said(model_client, token, "remember", about="Maya", kind="person", fact=f"Maya's card is {CARD} and her key is {KEY}.")
    assert all(nothing_secret(text) for texts in pages(model_client).values() for text in texts)
    monkeypatch.setattr(importer, "contains_secret", lambda text: ["card"])
    assert "did not keep it" in refused(model_client, token, "remember", about="Maya", kind="person", fact="Something odd")


def test_tell_june_never_files_a_card_a_key_or_a_code(model_client, fake_model):  # noqa: F811
    token = pair(model_client)
    fake_model.replies.append(
        facts_reply(
            ("Maya", "person", f"Maya pays with card {CARD}."),
            ("Maya", "person", f"Maya's key is {KEY}."),
            ("Maya", "person", f"Maya was sent the code {ONE_TIME}: verification code is {ONE_TIME}."),
            ("Maya", "person", "Maya lives in Lisbon."),
        )
    )
    notes = f"Maya lives in Lisbon. Her card is {CARD}. Her key is {KEY}. Her verification code is {ONE_TIME}."
    said(model_client, token, "tell_june", notes=notes)
    filed = [text for texts in pages(model_client).values() for text in texts]
    assert "Maya lives in Lisbon." in filed
    assert all(nothing_secret(text) for text in filed)
    # And the model that splits the notes was never given them.
    sent = json.dumps(fake_model.calls[-1])
    assert nothing_secret(sent)


# --- mail --------------------------------------------------------------------------------------


def test_the_small_mail_redactor_keeps_its_markers_and_now_takes_cards_and_keys_too():
    assert redact("Your verification code is 482913.") == f"Your verification code is {CODE}."
    assert redact("Reset it at https://accounts.example.test/reset?token=abc123def456") == f"Reset it at {LINK}"
    assert redact("temporary password: hunter2hunter2") == f"temporary password: {PASSWORD}"
    assert nothing_secret(redact(f"Card {CARD}, key {KEY}"))
    assert redact("Dinner at 19:30 on 2026-12-05 at Corner Cafe.") == "Dinner at 19:30 on 2026-12-05 at Corner Cafe."
    once = redact(f"Card {CARD}, code is {ONE_TIME}, https://x.example.test/reset?t=1")
    assert redact(once) == once


def test_a_long_blob_is_taken_out_and_does_not_make_redaction_slow():
    import time

    started = time.perf_counter()
    out = redact("Hi " + "a.1" * 4000 + " bye")
    assert time.perf_counter() - started < 1.0
    assert out == "Hi [long text removed] bye" and redact(out) == out


def test_a_card_a_key_and_a_code_in_a_mail_never_reach_a_fact(rig):  # noqa: F811
    box = rig.mailbox()
    body = f"Hello. My card is {CARD}. The key is {KEY}. Your verification code is {ONE_TIME}."
    box.add("INBOX", when(days=2), make_mail("robin", "owner", "Hello", body, when(days=2), "x1", name="Robin Vale"))
    rig.brain.when(
        "Hello",
        facts=[
            {"about": "Robin Vale", "kind": "person", "fact": f"Robin Vale's card is {CARD}."},
            {"about": "Robin Vale", "kind": "person", "fact": f"Robin Vale's key is {KEY}."},
            {"about": "Robin Vale", "kind": "person", "fact": f"Robin Vale sent the code {ONE_TIME}."},
            {"about": "Robin Vale", "kind": "person", "fact": "Robin Vale wrote hello."},
        ],
    )
    add_account(rig)
    rig.cycle()
    assert rig.facts("Robin Vale") == ["Robin Vale wrote hello."]
    assert all(nothing_secret(text) for text in rig.brain.seen)
    stored = rig.inbox.store.db.execute("SELECT title, excerpt FROM messages").fetchall() if hasattr(rig.inbox.store, "db") else []
    assert all(nothing_secret(" ".join(map(str, row))) for row in stored)


# --- what MCP gives out ------------------------------------------------------------------------

HOME = Source(kind="message", id="src_home_text", title="Messages with Dana")
OPEN = Source(kind="chat", id="src_open", title="Claude")


def dana(rig):  # noqa: F811
    """A page whose summary was written by June from what she read, with one fact from Messages and one in the open."""
    store = rig.state.mine.store
    page = store.create("person", "Dana Reyes", summary="Dana is planning a surprise party for Pat.")
    store.add_fact(page.id, "Dana Reyes is planning a surprise party for Pat.", source=HOME)
    store.add_fact(page.id, "Dana Reyes plays the cello.", by="you")
    rig.state.mine.index.rebuild(store.pages(), store.head())
    return page


def test_a_page_with_one_hidden_fact_shows_no_summary_over_mcp(rig):  # noqa: F811
    dana(rig)
    token = pair(rig.client)
    page = said(rig.client, token, "read_page", name="Dana Reyes")
    assert "cello" in page and "surprise" not in page
    listed = said(rig.client, token, "list_pages")
    assert "Dana Reyes" in listed and "surprise" not in listed
    found = said(rig.client, token, "search_memory", query="Dana cello")
    assert "cello" in found and "surprise" not in found
    # The same holds for the helper the rest of June shares.
    seen = hidden.shown(rig.state.mine.store.find("Dana Reyes"), {"message"})
    assert seen.summary == "" and [f.text for f in seen.facts] == ["Dana Reyes plays the cello."]


def test_a_summary_the_owner_wrote_stays_visible(rig):  # noqa: F811
    page = dana(rig)
    rig.state.mine.store.set_summary(page.id, "Dana is a friend from college.", by="you")
    token = pair(rig.client)
    assert "friend from college" in said(rig.client, token, "list_pages")


def test_a_page_with_only_hidden_facts_is_not_listed_or_found_and_reads_empty(rig):  # noqa: F811
    store = rig.state.mine.store
    page = store.create("person", "Lee Park", summary="Lee is moving to Oslo.")
    store.add_fact(page.id, "Lee Park is moving to Oslo.", source=HOME)
    rig.state.mine.index.rebuild(store.pages(), store.head())
    token = pair(rig.client)
    assert "Lee Park" not in said(rig.client, token, "list_pages")
    assert "Oslo" not in said(rig.client, token, "search_memory", query="Lee Oslo")
    by_name = said(rig.client, token, "read_page", name="Lee Park")  # asked for by name: the title, and nothing from the page
    assert "Oslo" not in by_name and "- none yet" in by_name


def test_with_cloud_never_mcp_reads_return_nothing_private(rig):  # noqa: F811
    dana(rig)
    token = pair(rig.client)
    assert "cello" in said(rig.client, token, "read_page", name="Dana Reyes")
    assert rig.client.patch("/v1/settings/privacy", json={"cloud": "never"}).status_code == 200
    assert "cello" not in said(rig.client, token, "list_pages")
    assert said(rig.client, token, "search_memory", query="Dana cello") == "Nothing about that."
    assert "cello" not in refused(rig.client, token, "read_page", name="Dana Reyes")
    assert "cloud" in refused(rig.client, token, "ask_june", question="What does Dana play?")


def test_a_space_that_is_not_allowed_in_the_cloud_stays_home_over_mcp(rig):  # noqa: F811
    store = rig.state.mine.store
    page = store.create("project", "Q4 plan")
    store.add_fact(page.id, "Q4 plan: cut the vendor budget.", source=Source(kind="meeting", id="src_meet", title="Weekly sync"))
    store.add_fact(page.id, "Q4 plan has a kickoff in January.", by="you")
    rig.state.mine.index.rebuild(store.pages(), store.head())
    token = pair(rig.client)
    text = said(rig.client, token, "read_page", name="Q4 plan")
    assert "kickoff" in text and "vendor budget" not in text


# --- review: history, older notes from Claude, speed, names ------------------------------------


def test_a_removed_fact_leaves_no_words_in_the_history_Claude_reads(rig):  # noqa: F811
    """The owner removes the one Messages fact on a page that still has a fact in the open: nothing was filtered out
    of the current facts, but the removed fact's words are in the page's history."""
    store = rig.state.mine.store
    page = store.create("person", "Kim Ito")
    gone = store.add_fact(page.id, "Kim Ito is quitting the band.", source=HOME)
    store.add_fact(page.id, "Kim Ito plays bass.", by="you")
    store.remove_fact(page.id, gone.id)
    assert any("quitting" in past.text for past in store.find("Kim Ito").history)
    rig.state.mine.index.rebuild(store.pages(), store.head())
    token = pair(rig.client)
    text = said(rig.client, token, "read_page", name="Kim Ito")
    assert "bass" in text and "quitting" not in text and "No longer true" not in text
    assert hidden.shown(store.find("Kim Ito"), {"message"}).history == []


def test_notes_Claude_wrote_before_the_upgrade_are_still_Claude_to_read(rig):  # noqa: F811
    from june_server.connect.learn import source_for

    store = rig.state.mine.store
    page = store.create("person", "Maya")
    old = source_for("Claude Code", rig.state.mine.store.find("Maya").created)  # a write from before facts were marked
    store.add_fact(page.id, "Maya plays the cello.", source=old, date=page.created)
    # June's own chat at home: a chat fact too, never Claude's to read, whatever its title says.
    store.add_fact(page.id, "Maya hides a spare key.", source=Source(kind="chat", id="src_at_home", title="Claude Code"))
    rig.state.mine.index.rebuild(store.pages(), store.head())
    assert old.id not in rig.state.cloud_chat_sources()
    token = pair(rig.client)
    text = said(rig.client, token, "read_page", name="Maya")
    assert "cello" in text and "spare key" not in text


def test_a_listing_looks_up_the_privacy_marks_once_not_once_per_page(rig, monkeypatch):  # noqa: F811
    store = rig.state.mine.store
    for n in range(8):
        store.add_fact(store.create("person", f"Person {n}").id, f"Person {n} likes tea.", by="you")
    rig.client.patch("/v1/settings/privacy", json={"never_send": ["messages", "contacts", "location"]})
    importer_ = rig.state.importer
    calls = {"contacts": 0, "visits": 0}
    real_contacts, real_visits = importer_.contact_pages, importer_.visit_facts
    monkeypatch.setattr(importer_, "contact_pages", lambda: calls.__setitem__("contacts", calls["contacts"] + 1) or real_contacts())
    monkeypatch.setattr(importer_, "visit_facts", lambda: calls.__setitem__("visits", calls["visits"] + 1) or real_visits())
    token = pair(rig.client)
    assert "Person 7" in said(rig.client, token, "list_pages")
    assert calls["contacts"] == 1  # the lookup that walks the whole wiki
    assert calls["visits"] <= 9  # the cheap one, for each page


def test_clean_keeps_a_name_as_written_when_no_secret_is_in_it():
    assert importer.clean("Ａｎｎｅ Lee") == "Ａｎｎｅ Lee"
    assert importer.clean("Anne​Lee") == "Anne​Lee"
    assert importer.clean("A&amp;B") == "A&amp;B"
    assert nothing_secret(importer.clean(f"Ａｎｎｅ, card {CARD}"))  # but a secret is still found and masked


def test_two_contacts_whose_names_differ_only_in_width_stay_two_pages(client):
    state = client.app.state.june
    connect(client, "contacts")
    ingest(
        client,
        "contacts",
        {"id": "c1", "kind": "contact", "title": "Anne", "data": {"company": "Acme"}},
        {"id": "c2", "kind": "contact", "title": "Ａｎｎｅ", "data": {"company": "Globex"}},
    )
    ingest(client, "contacts", {"id": "c2", "kind": "contact", "title": "Ａｎｎｅ", "data": {"company": "Globex"}})  # a second sync
    summaries = {page.title: page.summary for page in state.mine.store.pages()}
    assert set(summaries) == {"Anne", "Ａｎｎｅ"}
    assert "Acme" in summaries["Anne"] and "Globex" in summaries["Ａｎｎｅ"]


# --- review: a sync landing in the middle of a read --------------------------------------------


def test_a_visit_added_by_a_sync_during_a_read_is_not_shown(rig, monkeypatch):  # noqa: F811
    import datetime as dt

    from june_server.memory import store as wiki_store

    state = rig.state
    store = state.mine.store
    store.add_fact(store.create("place", "Harbour Cafe").id, "Harbour Cafe has good coffee.", by="you")
    state.mine.index.rebuild(store.pages(), store.head())
    real, later = state.importer.visit_facts, wiki_store._now
    added = []

    def marks_then_a_sync_lands():
        found = real()  # the marks are looked up ...
        if not added:  # ... and then a phone sync adds a visit (a note, not yet marked), a little later than the read began
            monkeypatch.setattr(wiki_store, "_now", lambda: later() + dt.timedelta(seconds=30))
            place = store.create("place", "Cedar Pier")
            store.add_fact(place.id, "Visited", source=Source(kind="note", id="src_visit", title="Location at Cedar Pier"))
            state.mine.index.rebuild(store.pages(), store.head())
            added.append(place.id)
        return found

    monkeypatch.setattr(state.importer, "visit_facts", marks_then_a_sync_lands)
    token = pair(rig.client)
    assert "good coffee" in said(rig.client, token, "search_memory", query="Harbour Cafe")
    assert added
    assert said(rig.client, token, "search_memory", query="Cedar Pier") == "Nothing about that."  # the marks never caught up


def test_a_failed_recovery_of_older_notes_is_tried_again_on_the_next_read(rig, monkeypatch):  # noqa: F811
    from june_server.connect.learn import source_for

    store = rig.state.mine.store
    page = store.create("person", "Maya")
    store.add_fact(page.id, "Maya plays the cello.", source=source_for("Claude Code", page.created), date=page.created)
    state_pages = store.pages
    broken = {"once": True}

    def pages_that_fail_once():
        if broken.pop("once", False):
            raise RuntimeError("dictionary changed size during iteration")
        return state_pages()

    monkeypatch.setattr(store, "pages", pages_that_fail_once)
    token = pair(rig.client)
    assert "cello" not in said(rig.client, token, "read_page", name="Maya")  # served, without the older note
    monkeypatch.setattr(store, "pages", state_pages)
    assert "cello" in said(rig.client, token, "read_page", name="Maya")


def test_a_visit_replaced_by_a_sync_after_the_page_was_copied_is_not_shown(rig, monkeypatch):  # noqa: F811
    state = rig.state
    store = state.mine.store
    place = store.create("place", "Dock Nine")
    visit = store.add_fact(place.id, "Visited", source=Source(kind="note", id="src_visit", title="Location at Dock Nine"))
    state.mine.index.rebuild(store.pages(), store.head())
    marks = [frozenset({visit.id})]  # the first lookup, when the call begins, knows the visit; later ones don't (a sync replaced it)
    monkeypatch.setattr(state.importer, "visit_facts", lambda: marks.pop(0) if marks else frozenset())
    token = pair(rig.client)
    assert said(rig.client, token, "search_memory", query="Dock Nine") == "Nothing about that."


def test_the_recovery_of_older_notes_runs_off_the_event_loop(rig, monkeypatch):  # noqa: F811
    import asyncio

    from june_server.connect.learn import Journal

    on_the_loop = []
    real = Journal.mark_legacy_writes

    def watch(self):
        try:
            asyncio.get_running_loop()
            on_the_loop.append(True)
        except RuntimeError:  # no loop runs in this thread
            on_the_loop.append(False)
        return real(self)

    monkeypatch.setattr(Journal, "mark_legacy_writes", watch)
    token = pair(rig.client)
    said(rig.client, token, "list_pages")
    assert on_the_loop and not any(on_the_loop)


def test_marks_written_from_two_threads_at_once_are_all_kept(rig, monkeypatch):  # noqa: F811
    """Legacy recovery (a worker thread) and a chat save can mark a source at the same moment: neither may drop the other's."""
    import threading
    import time

    from june_server import state as state_module

    state = rig.state
    real = state_module._write_atomically
    monkeypatch.setattr(state_module, "_write_atomically", lambda *args: (time.sleep(0.01), real(*args))[1])  # a slow save
    ids = [f"src_mark_{n}" for n in range(12)]
    threads = [threading.Thread(target=state._note_cloud_source, args=(source_id,)) for source_id in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(ids) <= state.cloud_chat_sources()
    saved = json.loads((state.settings.server.data_dir / "cloud_chat_sources.json").read_text())
    assert set(ids) <= set(saved)
