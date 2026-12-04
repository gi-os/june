"""One person known by two names ("Robin" and "Robin Vale") is asked about, not left as two pages for good."""

from __future__ import annotations

from june_server.memory.pagefile import Source
from june_server.worker import MERGE_CHOICES
from test_checkins import when  # noqa: F401 (fixture)
from test_worker import answering, asked, june, lm, steps  # noqa: F401 (fixtures and helpers)

def two_robins(june, mine_says_something=True):
    store = june.mine.store
    short = store.create("person", "Robin")
    if mine_says_something:
        store.add_fact(short.id, "Robin is your partner.", by="you")  # in the owner's own words: June never merges this alone
    long = store.create("person", "Robin Vale")
    store.add_fact(long.id, "Robin Vale offered to book Corner Cafe.", source=Source("mail", "src_robin", "Dinner"))
    return short, long


def the_question(june):
    return [q for q in june.onboarding.open_questions() if "same person" in q.text]


def test_two_people_whose_names_fit_and_whose_facts_cannot_settle_it_are_asked_about_once(june, lm):
    two_robins(june)
    steps(june)
    (question,) = the_question(june)
    assert question.text == "Is Robin the same person as Robin Vale?" and question.choices == MERGE_CHOICES
    assert asked(lm, "Are these two") == []  # a page of the owner's own words is never sent for a guess
    steps(june)
    assert len(the_question(june)) == 1  # not asked twice
    store = june.mine.store
    assert store.find("Robin").id != store.find("Robin Vale").id  # and nothing merged on its own


def test_a_model_that_is_in_doubt_does_not_settle_it_either_the_owner_is_asked(june, lm):
    two_robins(june, mine_says_something=False)
    steps(june)  # the model says DIFFERENT unless told otherwise
    assert len(asked(lm, "Are these two")) == 1
    (question,) = the_question(june)
    assert "Robin" in question.text


def test_a_yes_merges_the_pages_as_the_owners_word_and_keeps_both_names(june, lm):
    short, long = two_robins(june)
    steps(june)
    (question,) = the_question(june)
    june.onboarding.answer(question.id, MERGE_CHOICES[0])
    names = steps(june)
    assert "tidy" in names
    store = june.mine.store
    assert store.find("Robin").id == store.find("Robin Vale").id  # one page, found by either name
    page = store.find("Robin Vale")
    assert sorted(fact.text for fact in page.facts) == ["Robin Vale offered to book Corner Cafe.", "Robin is your partner."]
    assert not the_question(june)


def test_a_no_leaves_them_apart_for_good_and_is_not_asked_again(june, lm):
    two_robins(june)
    steps(june)
    (question,) = the_question(june)
    june.onboarding.answer(question.id, MERGE_CHOICES[1])
    steps(june)
    steps(june)
    store = june.mine.store
    assert store.find("Robin").id != store.find("Robin Vale").id
    assert not the_question(june)


def test_the_question_comes_back_after_a_restart_while_it_is_unanswered(june, lm):
    two_robins(june)
    steps(june)
    (question,) = the_question(june)
    june.onboarding._questions.clear()  # a restart: Setup knows only what it is told again
    june.worker._ask_again()
    assert [q.id for q in the_question(june)] == [question.id]


def test_places_and_other_kinds_are_not_asked_about(june, lm):
    store = june.mine.store
    store.create("place", "Cabin")
    other = store.create("place", "The cabin")
    store.add_fact(other.id, "Key is under the mat", by="you")
    steps(june)
    assert not the_question(june)
