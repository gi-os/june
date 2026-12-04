"""What you write yourself of the kinds that stay personal (#457, part 2): the wiki keeps it as you wrote it, and it
stays home from every cloud model and from Claude, as health facts do, with no setting to change. The examples are
mild, clinical and made up."""

from types import SimpleNamespace

import pytest

from june_server import clock
from june_server.brain import recall, shielded
from june_server.memory.pagefile import Source
from june_server.state import ALWAYS_HOME
from test_mcp import claude_code, refused, said  # noqa: F401 (fixture)
from test_taint import june  # noqa: F401 (fixture)

CLOUD = SimpleNamespace(where="cloud")
HEALTH = "Robin was diagnosed with asthma"
DINNER = "Dinner with Robin on Friday"


def robin(state):
    """A page with two facts you typed yourself: one of a kind that stays personal, one ordinary."""
    store = state.mine.store
    page = store.find("Robin") or store.create("person", "Robin")
    store.add_fact(page.id, HEALTH, by="you")
    store.add_fact(page.id, DINNER, by="you")
    return store.get(page.id)


def test_what_you_wrote_stays_as_written_and_stays_home_from_a_cloud_model(june):
    page = robin(june)
    assert [fact.text for fact in page.facts] == [HEALTH, DINNER]  # the wiki keeps your words
    kept_home = june.withheld_for(CLOUD)
    assert ALWAYS_HOME <= kept_home  # whatever never_send says
    (seen,) = shielded([page], kept_home)
    assert [fact.text for fact in seen.facts] == [DINNER]
    (at_home,) = shielded([page], june.withheld_for(SimpleNamespace(where="local")))
    assert [fact.text for fact in at_home.facts] == [HEALTH, DINNER]  # the model at home sees all of it


def test_a_summary_or_a_line_of_history_of_this_kind_stays_home_too(june):
    page = robin(june)
    store = june.mine.store
    store.set_summary(page.id, "Robin, diagnosed with asthma.", by="you")
    (seen,) = shielded([store.get(page.id)], june.withheld_for(CLOUD))
    assert seen.summary == "" and [fact.text for fact in seen.facts] == [DINNER]


def test_claude_reading_the_page_over_mcp_does_not_get_it(client, claude_code):
    robin(client.app.state.june)
    text = said(client, claude_code, "read_page", name="Robin")
    assert DINNER in text and HEALTH not in text


def test_the_worker_on_a_cloud_model_leaves_such_a_page_alone(june):
    page = robin(june)
    june.worker._cloud = lambda: True
    assert not june.worker._page_allowed(page, june.withheld_for(CLOUD))
    june.mine.store.forget_fact(page.id, page.facts[0].id)  # you take it out yourself
    assert june.worker._page_allowed(june.mine.store.get(page.id), june.withheld_for(CLOUD))


def test_a_cloud_job_set_up_before_this_is_not_stopped_as_if_your_settings_got_stricter(june):
    before = sorted(june.withheld_for(CLOUD) - {"personal"})  # what a job set up earlier kept home
    assert not june._tightened(CLOUD, before)
    assert june._tightened(CLOUD, [])  # a job that kept nothing of never_send home: your settings are stricter now


# --- a page's own names (the reviewer's read of 761) ----------------------------------------------------------------

CLINIC = "Fertility clinic"  # a name you gave a page yourself, in words that stay personal
PARKING = "Parking is round the back"


def a_clinic(state, title: str = CLINIC, aliases: tuple[str, ...] = ()):
    """A page you named yourself, with one ordinary fact, and Robin's page linking to it."""
    store = state.mine.store
    page = store.create("place", title, aliases=aliases, by="you")
    store.add_fact(page.id, PARKING, by="you")
    friend = store.find("Robin") or store.create("person", "Robin")
    store.add_fact(friend.id, DINNER, by="you")
    store.link(friend.id, page.title, by="you")
    state.mine.index.rebuild(store.pages(), store.head())
    return store.get(page.id)


def test_a_page_you_named_in_such_words_stays_home_whole_from_claude(client, claude_code):
    state = client.app.state.june
    a_clinic(state)
    listed = said(client, claude_code, "list_pages")
    assert CLINIC not in listed and "Robin" in listed
    asked = refused(client, claude_code, "read_page", name=CLINIC)
    assert "No page called" in asked and asked.count(CLINIC) == 1  # not there, not even by its name: only Claude's words back
    assert CLINIC not in refused(client, claude_code, "read_page", name="clinic")  # nor as a near miss
    robin_page = said(client, claude_code, "read_page", name="Robin")
    assert DINNER in robin_page and CLINIC not in robin_page  # nor as a link from another page
    found = said(client, claude_code, "search_memory", query="parking")
    assert PARKING not in found and CLINIC not in found


def test_recall_for_a_cloud_model_leaves_it_out_and_the_model_at_home_has_it(june):
    a_clinic(june)
    asked = "Where is the parking at the clinic?"
    assert CLINIC not in [page.title for page in june.shield(recall(june.memory, asked), june.withheld_for(CLOUD))]
    at_home = june.shield(recall(june.memory, asked), june.withheld_for(SimpleNamespace(where="local")))
    assert CLINIC in [page.title for page in at_home]


@pytest.mark.parametrize("title, aliases", [(CLINIC, ()), ("Dr Lee's rooms", (CLINIC,))])
def test_a_page_with_such_a_name_or_other_name_is_left_out_whole(june, title, aliases):
    page = a_clinic(june, title, aliases)
    assert shielded([page], june.withheld_for(CLOUD)) == []
    june.worker._cloud = lambda: True
    assert not june.worker._page_allowed(page, june.withheld_for(CLOUD))  # the night reader on Claude leaves it alone


def test_a_source_named_in_such_words_goes_by_its_kind(june):
    store = june.mine.store
    page = store.find("Robin") or store.create("person", "Robin")
    told = Source(kind="chat", id="src_chat_clinic", title="Told her at the fertility clinic that dinner is on Friday")
    store.add_fact(page.id, DINNER, source=told)  # the fact is ordinary; what they said around it is not
    (seen,) = shielded([store.get(page.id)], june.withheld_for(CLOUD))
    assert [(fact.text, fact.source.title) for fact in seen.facts] == [(DINNER, "Chat")]
    (at_home,) = shielded([store.get(page.id)], june.withheld_for(SimpleNamespace(where="local")))
    assert at_home.facts[0].source.title == told.title


def test_the_day_line_for_a_cloud_model_leaves_out_a_page_named_that_way(june):
    page = a_clinic(june)
    noted = Source(kind="chat", id="src_chat_parking", title="Parking")
    june.mine.store.add_fact(page.id, "The car park closes at six", source=noted)
    june.cloud_chat_sources = lambda: {noted.id}  # noted while Claude answered, so the rest of it could go to Claude
    lines = [entry.text for entry in june.life._entries(clock.today(), june.withheld_for(CLOUD))]
    assert not any(CLINIC in line for line in lines)
    assert any(CLINIC in entry.text for entry in june.life._entries(clock.today()))  # the day page in the app shows it
