"""What you write yourself of the kinds that stay personal (#457, part 2): the wiki keeps it as you wrote it, and it
stays home from every cloud model and from Claude, as health facts do, with no setting to change. The examples are
mild, clinical and made up."""

from types import SimpleNamespace

from june_server.brain import shielded
from june_server.state import ALWAYS_HOME
from test_mcp import claude_code, said  # noqa: F401 (fixture)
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
