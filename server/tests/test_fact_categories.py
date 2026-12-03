"""Never send health, money and location works on what June remembers, not only on what you type.

Every name, number and address here is invented.
"""

import datetime as dt
from types import SimpleNamespace

from inbox_rig import rig  # noqa: F401 (the fixture)
from june_server.brain import shielded
from june_server.memory import categories, pagefile
from june_server.memory.pagefile import Source
from june_server.memory.store import WikiStore
from test_mcp import pair, said

BANK = Source(kind="mail", id="src_bank", title="Your statement is ready")
DOCTOR = Source(kind="mail", id="src_doc", title="Appointment reminder")
PLAIN = Source(kind="mail", id="src_plain", title="Lunch on Friday")
TEXT = Source(kind="message", id="src_text", title="Messages with Sam")

BANK_FACT = "Sam Ortiz sent a bank statement: balance due 412.50 EUR."
DOCTOR_FACT = "Sam Ortiz has an appointment at the clinic with Dr. Weber on Monday."
PLAIN_FACT = "Sam Ortiz is bringing the cake on Friday."

OLD_PAGE = """---
id: pg_1
kind: person
title: Robin
aliases: []
created: 2026-11-20
updated: 2026-11-30T04:05:00-05:00
summary_by: june
---

# Robin

## Facts

- **2026-11-24** Sent an invoice. {outside} ^fact_1
- **2026-11-25** Likes the lake. [mail: A mail](src:src_1) {outside} ^fact_2

## History

## Links
"""


def sam(store):
    page = store.create("person", "Sam Ortiz")
    for text, source in ((BANK_FACT, BANK), (DOCTOR_FACT, DOCTOR), (PLAIN_FACT, PLAIN)):
        store.add_fact(page.id, text, source=source, origin="outside")
    store.add_fact(page.id, "Sam Ortiz has a balance due on a loan, the owner's own note.", by="you")
    return store.get(page.id)


def texts(pages):
    return [fact.text for page in pages for fact in page.facts]


def cloud(rig):  # noqa: F811
    return rig.state.withheld_for(SimpleNamespace(where="cloud"))


def local(rig):  # noqa: F811
    return rig.state.withheld_for(SimpleNamespace(where="local"))


# --- the rules ---------------------------------------------------------------------------------


def test_the_rules_tag_bank_doctor_and_address_words_and_leave_plain_ones():
    assert categories.tag(BANK_FACT) == ["money"]
    assert categories.tag(DOCTOR_FACT) == ["health"]
    assert categories.tag("Pay to DE89 3704 0044 0532 0130 00") == ["money"]
    assert categories.tag("Card ending in 4411 was charged") == ["money"]
    assert categories.tag("Lives at 12 Baker Street") == ["location"]
    assert categories.tag(PLAIN_FACT) == []


def test_a_new_fact_is_tagged_when_it_is_written(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = sam(store)
    assert [f.categories for f in page.facts] == [["money"], ["health"], [], None]  # the owner's own note is left undecided


def test_the_owner_can_change_a_tag_and_the_tagger_leaves_it(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = sam(store)
    plain = page.facts[2]
    assert store.set_categories(page.id, plain.id, ["money", "health"]).categories == ["health", "money"]
    store.set_categories(page.id, page.facts[0].id, [])  # the owner says the bank mail is about nothing
    assert store.tag_untagged() == 0
    assert [f.categories for f in store.get(page.id).facts][:3] == [[], ["health"], ["health", "money"]]


# --- the page file -----------------------------------------------------------------------------


def test_tags_are_written_and_read_back_and_an_old_page_loads_untagged():
    old = pagefile.parse(OLD_PAGE)
    assert [f.categories for f in old.facts] == [None, None]
    assert pagefile.render(old) == OLD_PAGE
    old.facts[0].categories = ["health", "money"]
    old.facts[1].categories = []
    written = pagefile.render(old)
    assert "{outside} {tags: health, money} ^fact_1" in written and "{outside} {tags: none} ^fact_2" in written
    assert [f.categories for f in pagefile.parse(written).facts] == [["health", "money"], []]


def test_a_fact_cannot_end_in_something_that_reads_as_its_tags():
    page = pagefile.parse(OLD_PAGE)
    page.facts[0].text, page.facts[0].origin = "Ends like {tags: health}", None  # nothing written after the words
    try:
        pagefile.render(page)
    except pagefile.PageFormatError:
        return
    raise AssertionError("expected a refusal")


# --- what a cloud model and MCP may see --------------------------------------------------------


def test_a_bank_and_a_doctor_mail_fact_stay_home_from_a_cloud_model_and_go_to_the_local_one(rig):  # noqa: F811
    store = rig.state.mine.store
    sam(store)
    pages = store.pages()
    rig.state.privacy.settings.never_send = ["messages", "health", "money", "location"]  # mail is let go: what a setup before 0.11 kept
    assert "mail" not in cloud(rig)  # so the list does not hold mail back, and only the category tags do
    seen = texts(rig.state.shield(pages, cloud(rig)))
    assert PLAIN_FACT in seen and "balance due on a loan" in " ".join(seen)  # the owner's own note stays
    assert BANK_FACT not in seen and DOCTOR_FACT not in seen
    at_home = texts(rig.state.shield(pages, local(rig)))
    assert BANK_FACT in at_home and DOCTOR_FACT in at_home and PLAIN_FACT in at_home


def test_a_bank_and_a_doctor_mail_fact_are_not_given_over_mcp(rig):  # noqa: F811
    store = rig.state.mine.store
    rig.state.privacy.settings.never_send = ["messages", "health", "money", "location"]  # mail is let go: only the category tags hold the bank and the doctor back
    sam(store)
    rig.state.mine.index.rebuild(store.pages(), store.head())
    token = pair(rig.client)
    page = said(rig.client, token, "read_page", name="Sam Ortiz")
    assert "cake" in page and "balance due 412" not in page and "Dr. Weber" not in page
    found = said(rig.client, token, "search_memory", query="Sam bank statement clinic")
    assert "balance due 412" not in found and "Dr. Weber" not in found


def test_a_fact_from_mail_or_messages_nobody_has_tagged_stays_home_until_it_is(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Sam Ortiz")
    for text, source in ((PLAIN_FACT, PLAIN), ("Sam Ortiz texted about the cake.", TEXT)):
        store.add_fact(page.id, text, source=source, origin="outside", categories=None)
    untagged = store.get(page.id)
    for fact in untagged.facts:
        fact.categories = None  # as a page from before tags would be
    withheld = {"health", "money", "location"}
    assert texts(shielded([untagged], withheld)) == []
    assert texts(shielded([untagged], {"messages"})) == [PLAIN_FACT]  # nothing it could be hiding is withheld
    store.put(untagged)
    assert store.tag_untagged() == 2  # the rules decide: about none of them
    assert len(texts(shielded([store.get(page.id)], withheld))) == 2


def test_an_owner_written_fact_is_not_affected(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Sam Ortiz")
    store.add_fact(page.id, "Sam Ortiz owes me an invoice for the clinic.", by="you")
    store.add_fact(page.id, "Sam Ortiz likes tea.", source=Source("chat", "src_chat", "what you said"))  # said in chat: yours
    kept = shielded([store.get(page.id)], {"health", "money", "location"})
    assert len(texts(kept)) == 2


def test_a_page_with_a_withheld_fact_loses_its_summary_and_history(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Sam Ortiz", summary="Sam is ill.")
    store.add_fact(page.id, DOCTOR_FACT, source=DOCTOR, origin="outside")
    store.add_fact(page.id, "Sam Ortiz is a friend.", by="you")
    kept = shielded([store.get(page.id)], {"health"})
    assert kept[0].summary == "" and texts(kept) == ["Sam Ortiz is a friend."]


def test_the_background_tagger_tags_a_page_from_before_without_a_model(rig):  # noqa: F811
    store = rig.state.mine.store
    page = store.create("person", "Robin")
    store.add_fact(page.id, "Sent an invoice.", source=BANK, origin="outside")
    old = store.get(page.id)
    old.facts[0].categories = None
    store.put(old)
    assert categories.undecided(store.get(page.id).facts[0])
    assert texts(shielded([store.get(page.id)], {"money"})) == []
    assert store.tag_untagged() == 1
    assert store.get(page.id).facts[0].categories == ["money"]


# --- review: undo, a removed fact's words, a change another process made ---------------------


def test_a_tag_added_later_does_not_stop_undoing_the_import_that_made_the_fact(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Robin")
    old = store.get(page.id)  # a fact written before tags existed, in a change of its own
    old.facts.append(pagefile.Fact(id="fact_old", date=old.created, text="Sent an invoice.", source=BANK, origin="outside"))
    store.put(old, change="chg_import")
    assert store.tag_untagged() == 1
    assert store.get(page.id).facts[0].categories == ["money"]
    store.undo("chg_import")
    assert store.get(page.id).facts == []


def test_a_review_decision_made_by_another_process_is_not_undone_by_tagging(tmp_path):
    first, second = WikiStore(tmp_path / "wiki"), None
    page = first.create("person", "Robin")
    old = first.get(page.id)
    old.facts.append(pagefile.Fact(id="fact_old", date=old.created, text="Sent an invoice.", source=BANK, origin="outside"))
    first.put(old)
    second = WikiStore(tmp_path / "wiki")  # the review command opens a store of its own
    second.forget_fact(page.id, "fact_old")
    assert first.tag_untagged() == 0  # it reads the page again under the lock and finds nothing left to tag
    assert first.get(page.id).facts == []


def test_the_words_of_a_removed_health_fact_do_not_leave_in_the_summary_or_history(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Sam Ortiz", summary="Sam is seeing a doctor at the clinic.")
    fact = store.add_fact(page.id, DOCTOR_FACT, source=DOCTOR, origin="outside")
    store.add_fact(page.id, "Sam Ortiz is a friend.", by="you")
    store.remove_fact(page.id, fact.id, by="you")
    kept = shielded([store.get(page.id)], {"health"})
    assert kept[0].summary == "" and kept[0].history == [] and texts(kept) == ["Sam Ortiz is a friend."]
    assert shielded([store.get(page.id)], {"messages"})[0].history  # nothing withheld that it could hold


def test_a_summary_the_owner_wrote_stays_but_history_with_withheld_words_goes(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Sam Ortiz", summary="Sam is a friend from college.", by="you")
    fact = store.add_fact(page.id, DOCTOR_FACT, source=DOCTOR, origin="outside")
    store.remove_fact(page.id, fact.id, by="you")
    kept = shielded([store.get(page.id)], {"health"})
    assert kept[0].summary == "Sam is a friend from college." and kept[0].history == []


def test_a_fact_noted_in_a_chat_a_cloud_model_took_part_in_is_not_held_back_by_its_tags(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Maya")
    store.add_fact(page.id, "Maya is allergic to cats.", source=Source("chat", "src_claude", "Claude"), origin="outside")
    store.add_fact(page.id, "Maya is allergic to dogs.", source=Source("chat", "src_other", "Home chat"), origin="outside")
    seen = shielded([store.get(page.id)], {"health"}, cloud_sources={"src_claude"})
    assert texts(seen) == ["Maya is allergic to cats."]


def legacy_fact(fact_id, text):
    return pagefile.Fact(id=fact_id, date=dt.date(2026, 12, 1), text=text, source=BANK, origin="outside")  # no tags: from before


def test_undoing_one_import_keeps_the_tags_of_the_facts_next_to_it(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("person", "Robin")
    for fact_id, change in (("fact_b", "chg_second"), ("fact_a", "chg_first")):
        old = store.get(page.id)
        old.facts.append(legacy_fact(fact_id, f"Sent an invoice {fact_id}."))
        store.put(old, change=change)
    store.set_categories(page.id, "fact_b", ["location"])  # the owner's own call: not what the rules would say
    assert store.tag_untagged() == 1  # fact_a gets the rules' tags, in the line next to fact_b (the owner's)
    store.undo("chg_first")
    left = store.get(page.id).facts
    assert [(f.id, f.categories) for f in left] == [("fact_b", ["location"])]


def test_undoing_the_import_that_made_a_page_works_after_its_facts_were_tagged(tmp_path):
    store = WikiStore(tmp_path / "wiki")
    made = pagefile.Page(id="pg_new", kind="person", title="Robin", created=dt.date(2026, 12, 1), updated=dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc))
    made.facts = [legacy_fact("fact_a", "Sent an invoice.")]
    store.put(made, change="chg_new_page")
    assert store.tag_untagged() == 1
    store.undo("chg_new_page")
    assert store.find("Robin") is None
