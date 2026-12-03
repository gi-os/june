"""Apps June builds on her own: offered as a suggestion, kept only when you approve, and rare."""

import asyncio
import dataclasses
import datetime as dt
import json

import pytest

import contract
from apps_rig import ECHO, PlainRunner
from helpers import empty, fails, ok, until
from june_server import clock
from june_server.app_suggestions import PREFIX
from june_server.apps import AppError, Outcome
from june_server.config import GpuSettings, WorkerSettings
from june_server.sample_apps import budget_code
from june_server.errors import ApiError
from june_server.state import State
from june_server.uploads import Uploads
from test_apps_tools import MONEY, PRIVATE, prepare
from test_claude import claude_settings  # noqa: F401 (fixture)
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)
from test_worker import lm, steps  # noqa: F401 (fixture)

WHY = "Your spending is in June, and there's no budget yet"


class Failing(PlainRunner):
    def run(self, folder, request):
        return Outcome(problem="it took longer than 10 seconds")


class NoSandbox(PlainRunner):
    def ready(self):
        return False


@pytest.fixture
def home(real_settings, lm, frozen):
    """A real home server with a model at home (the fake LM Studio), money in it, and apps that run without the profile."""
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model", fast_model="fast-model"))
    client = start(settings)
    prepare(client)
    client.app.state.june.worker.calm = 0.0
    client.settings = settings
    yield client
    client.__exit__(None, None, None)


def state_of(client) -> State:
    return client.app.state.june


def look(client):
    return asyncio.run(state_of(client).suggestions.look())


def offered(client):
    """Let her look, and return the one suggested app (its summary, from ``GET /apps``)."""
    assert look(client) == "offered the Budget app"
    listed = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    (app,) = [a for a in listed if a["status"] == "suggested"]
    return app


def today_cards(client):
    return ok(client.get("/v1/today"), contract.TODAY)["cards"]


def decide(client, proposal_id, decision, revision=1):
    response = client.post(f"/v1/proposals/{proposal_id}", json={"decision": decision, "revision": revision})
    assert response.status_code == 200, response.text
    until(lambda: client.get(f"/v1/proposals/{proposal_id}").json()["status"] != "approved")
    return client.get(f"/v1/proposals/{proposal_id}").json()


# --- she offers an app ------------------------------------------------------------------------------------


def test_with_money_here_and_no_budget_she_offers_the_one_that_ships(home):
    app = offered(home)
    assert (app["title"], app["pebble"], app["status"], app["why"]) == ("Budget", "sage", "suggested", WHY)
    assert app["proposal_id"].startswith(PREFIX) and app["summary"] == "$77.31 spent this month"
    view = ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW)
    assert (view["status"], view["why"], view["proposal_id"]) == ("suggested", WHY, app["proposal_id"])
    assert {"stats", "list", "form"} <= {block["type"] for block in view["blocks"]}  # it ran once, so there is something to show

    proposal = ok(home.get(f"/v1/proposals/{app['proposal_id']}"), contract.PROPOSAL)
    assert (proposal["kind"], proposal["title"], proposal["status"], proposal["summary"]) == ("other", "Keep the Budget app?", "waiting", WHY)
    assert [(d["label"], d["editable"]) for d in proposal["details"]] == [("Reads", False), ("Runs", False)]
    assert "cost" not in proposal


def test_the_offer_is_one_card_with_a_look_and_a_keep(home):
    app = offered(home)
    cards = [card for card in today_cards(home) if app["proposal_id"] in json.dumps(card)]
    assert len(cards) == 1  # not also the generic "Waiting on you"
    (card,) = cards
    assert (card["tag"], card["title"], card["body"], card["pebble"], card["kind"]) == ("New app", "Keep the Budget app?", WHY, "sage", "other")
    assert card["proposal_id"] == app["proposal_id"]
    assert [(a["kind"], a["target"]) for a in card["actions"]] == [("link", f"june://apps/{app['id']}"), ("approve", app["proposal_id"]), ("server", "")]
    assert card["stream"]["from"] == "suggestion" and card["stream"]["checked"] is True and card["stream"]["app"]["id"] == app["id"]
    assert not any(c["tag"] == "Waiting on you" and c.get("proposal_id") == app["proposal_id"] for c in today_cards(home))


def test_what_she_says_about_the_offer_holds_none_of_your_numbers(home):
    app = offered(home)
    shown = json.dumps([home.get(f"/v1/proposals/{app['proposal_id']}").json(), today_cards(home), app["why"]])
    assert not any(word in shown for word in PRIVATE)  # the card, the proposal and the line are fixed words


def test_approving_keeps_the_app_and_it_works_like_any_other(home):
    app = offered(home)
    done = decide(home, app["proposal_id"], "approve")
    assert (done["status"], done["result"]) == ("done", "Kept the Budget app. It's in Apps.")
    view = ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW)
    assert view["status"] == "ready" and "why" not in view and "proposal_id" not in view
    assert not any(app["proposal_id"] in json.dumps(card) for card in today_cards(home))  # the card is gone
    result = ok(home.post(f"/v1/apps/{app['id']}/actions/set_limit", json={"values": {"category": "Coffee", "limit": "40"}}), contract.ACTION_RESULT)
    assert result["message"] == "Limit for Coffee saved"
    assert ok(home.get("/v1/apps"), [contract.APP_SUMMARY])[0]["status"] == "ready"


def test_denying_removes_the_app_and_she_never_offers_it_again(home):
    app = offered(home)
    assert decide(home, app["proposal_id"], "deny")["status"] == "denied"
    fails(home.get(f"/v1/apps/{app['id']}"), 404, "not_found")
    assert ok(home.get("/v1/apps"), [contract.APP_SUMMARY]) == []
    assert not any(app["proposal_id"] in json.dumps(card) for card in today_cards(home))
    for _ in range(2):
        assert look(home) is None  # the money is still here, and there's still no budget: she doesn't ask again


def test_she_does_not_ask_again_after_a_restart_either(home, tmp_path):
    app = offered(home)
    decide(home, app["proposal_id"], "deny")
    again = State(home.settings, Uploads(home.settings.server.data_dir))
    again.apps.runner = PlainRunner()
    again.app_data = lambda kind: MONEY
    again.apps.data = again.app_data
    assert asyncio.run(again.suggestions.look()) is None


def test_deleting_an_offered_app_from_the_phone_is_a_no(home):
    app = offered(home)
    empty(home.delete(f"/v1/apps/{app['id']}"))
    assert home.get(f"/v1/proposals/{app['proposal_id']}").json()["status"] == "expired"  # it can't be approved now
    assert not any(app["proposal_id"] in json.dumps(card) for card in today_cards(home))
    assert look(home) is None


def test_an_offered_app_that_is_gone_when_you_approve_says_so(home):
    app = offered(home)
    state_of(home).apps.remove(app["id"], tell=False)  # gone behind the proposal's back
    done = decide(home, app["proposal_id"], "approve")
    assert (done["status"], done["result"]) == ("failed", "The Budget app is gone.")


# --- until you keep it ------------------------------------------------------------------------------------


def test_an_offered_app_only_shows_its_view_its_actions_are_409(home):
    app = offered(home)
    before = ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW)
    saved = (state_of(home).apps.root / app["id"] / "state.json").read_text()
    for action, body in (("set_limit", {"values": {"category": "Coffee", "limit": "40"}}), ("set_limit", {}), ("anything", {})):
        fails(home.post(f"/v1/apps/{app['id']}/actions/{action}", json=body), 409, "conflict")
    assert (state_of(home).apps.root / app["id"] / "state.json").read_text() == saved
    assert ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW) == before  # nothing ran, nothing changed
    fails(home.post("/v1/apps/app_12345678/actions/set_limit"), 404, "not_found")  # an app that isn't there is still a 404


def test_an_offered_app_does_not_refresh_by_itself_but_a_kept_one_does(home):
    state = state_of(home)
    app = offered(home)
    seen = ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW)
    state.app_data = lambda kind: {"accounts": [], "transactions": [{**MONEY["transactions"][0], "id": "t2", "name": "Late Bus", "amount": {"amount": "-9.00", "currency": "USD"}}]}
    state.apps.data = state.app_data
    assert ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW) == seen  # the money changed; the offered view didn't
    decide(home, app["proposal_id"], "approve")
    kept = ok(home.get(f"/v1/apps/{app['id']}"), contract.APP_VIEW)
    assert kept["status"] == "ready" and kept["blocks"] != seen["blocks"]
    assert kept["blocks"][0]["items"][0]["value"] == "$9"  # once it's yours it follows the money again


def test_a_pull_to_refresh_on_an_offered_app_just_shows_its_view(home):
    app = offered(home)
    view = ok(home.post(f"/v1/apps/{app['id']}/refresh"), contract.APP_VIEW)
    assert view["status"] == "suggested" and view["proposal_id"] == app["proposal_id"]


# --- rare --------------------------------------------------------------------------------------------------


def test_she_offers_nothing_when_there_is_no_use(home):
    state = state_of(home)
    for money in ({"accounts": [], "transactions": []}, {}):
        state.app_data = lambda kind, money=money: money
        state.apps.data = state.app_data
        assert look(home) is None  # nothing about money is here
    state.app_data = lambda kind: MONEY
    state.apps.data = state.app_data
    state.apps.create("budget", "mist", ECHO, [])  # they made one of their own (in chat, say): not hers to offer
    assert look(home) is None


def test_at_most_one_offer_is_open_at_a_time(home):
    state = state_of(home)
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])
    pending = state.suggestions.propose_change(meta.id, ECHO.replace("runs:", "times:"), "Say times", "Reads better")
    assert pending is not None
    assert look(home) is None  # a change is waiting for your OK: no second offer on top of it
    decide(home, pending.id, "deny")
    app = offered(home)  # now she may
    assert look(home) is None and state.suggestions.open_offer()  # and then there is one open
    assert len([a for a in home.get("/v1/apps").json() if a["status"] == "suggested"]) == 1
    assert state.suggestions.propose_change(meta.id, ECHO.replace("runs:", "ran:"), "Say ran", "x") is None  # nor a change beside it
    decide(home, app["proposal_id"], "approve")
    assert not state.suggestions.open_offer()


def test_the_worker_looks_not_often_and_only_in_its_idle_time(home):
    worker = state_of(home).worker
    ran = asyncio.run(_steps(worker))
    assert ran.count("apps") == 1  # it made the offer
    assert state_of(home).suggestions.open_offer()
    asyncio.run(_steps(worker))
    assert len([a for a in home.get("/v1/apps").json()]) == 1
    worker.apps_every = 600.0
    before = worker._apps_looked
    assert asyncio.run(worker._apps()) is None and worker._apps_looked == before  # not again so soon


async def _steps(worker):
    names = []
    for _ in range(40):
        name = await worker.run_once()
        if name is None:
            break
        names.append(name)
    return names


def test_in_quiet_hours_she_does_not_build(real_settings, lm, frozen):
    settings = dataclasses.replace(
        real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model"), worker=WorkerSettings(quiet_hours="00:00-23:59")
    )
    client = start(settings)
    try:
        prepare(client)
        assert asyncio.run(_steps(state_of(client).worker)) == []
        assert client.get("/v1/apps").json() == []
    finally:
        client.__exit__(None, None, None)


def test_a_failed_first_run_is_not_offered_and_not_tried_again_all_day(home, monkeypatch):
    state = state_of(home)
    state.apps.runner = Failing()
    assert look(home) is None
    assert home.get("/v1/apps").json() == []  # nothing made, nothing offered
    state.apps.runner = PlainRunner()
    assert look(home) is None  # she tried today: not every minute
    monkeypatch.setattr(clock, "today", lambda: clock.now().date() + dt.timedelta(days=1))
    assert look(home) == "offered the Budget app"  # tomorrow she may try again


def test_where_the_sandbox_cannot_run_she_does_not_try(home):
    state = state_of(home)
    state.apps.runner = NoSandbox()
    assert look(home) is None and home.get("/v1/apps").json() == []


# --- local, and the data stays home -------------------------------------------------------------------------


def test_building_on_her_own_asks_no_model(home, lm):
    before = len(lm.calls)
    assert look(home) == "offered the Budget app"
    assert len(lm.calls) == before  # the program ships with the server: nobody was asked to write it


def test_on_a_claude_server_she_builds_without_a_word_to_claude(claude_settings, fake_claude, frozen):
    client = start(claude_settings)
    try:
        state = prepare(client)
        privacy = client.get("/v1/settings/privacy").json()
        assert "money" in privacy["never_send"]
        worker = state.worker
        assert worker.active and worker._cloud()  # the owner set the brain to Claude
        worker.calm = 0.0
        assert asyncio.run(worker._apps()) == "offered the Budget app"
        assert fake_claude.calls == []  # nothing was sent: not the money, not the app, not a question
        assert worker.kept.get("tokens") is None  # and no token budget was spent
        assert [a["status"] for a in client.get("/v1/apps").json()] == ["suggested"]
    finally:
        client.__exit__(None, None, None)


def test_with_a_model_at_home_and_a_claude_key_she_still_does_not_use_claude(real_settings, lm, fake_claude, frozen):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=lm.url, main_model="test-model"))
    client = start(settings)
    try:
        state = prepare(client)
        assert not state.worker._cloud()
        assert asyncio.run(state.worker._apps()) == "offered the Budget app"
        assert fake_claude.calls == []
    finally:
        client.__exit__(None, None, None)


# --- after a restart ---------------------------------------------------------------------------------------


def test_after_a_restart_an_offer_still_open_gets_its_proposal_and_card_again(home):
    app = offered(home)
    fresh = State(home.settings, Uploads(home.settings.server.data_dir))  # a new process: proposals and cards are gone
    fresh.apps.runner = PlainRunner()
    assert fresh.proposals.all("waiting") == []  # (the old one was kept, and ended: "June restarted before this was decided")
    fresh.suggestions.resume()
    (proposal,) = fresh.proposals.all("waiting")
    assert proposal.id.startswith(PREFIX) and proposal.id != app["proposal_id"] and proposal.title == "Keep the Budget app?"
    assert fresh.apps.meta(app["id"]).proposal_id == proposal.id
    assert [card.proposal_id for card in fresh.today.cards.values()] == [proposal.id]


def test_after_a_restart_a_kept_app_stops_pointing_at_a_change_that_was_never_decided(home):
    state = state_of(home)
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])
    state.suggestions.propose_change(meta.id, ECHO.replace("runs:", "times:"), "Say times", "Reads better")
    assert state.apps.meta(meta.id).proposal_id
    fresh = State(home.settings, Uploads(home.settings.server.data_dir))
    fresh.suggestions.resume()
    assert fresh.apps.meta(meta.id).proposal_id == "" and fresh.apps.meta(meta.id).why == ""


# --- changes to an app you kept ------------------------------------------------------------------------------


def kept_app(client, code=ECHO):
    meta, ran = state_of(client).apps.create("Echo", "mist", code, [])
    assert ran.ok
    return meta.id


NEWER = ECHO.replace("runs:", "times:")


def test_a_change_she_wants_is_a_proposal_on_that_app(home):
    app_id = kept_app(home)
    state_of(home).apps.act(app_id, "tap", None)
    proposal = state_of(home).suggestions.propose_change(app_id, NEWER, "Say times, not runs", "It reads better")
    assert (proposal.kind, proposal.title, proposal.summary, proposal.status) == ("other", "Say times, not runs?", "It reads better", "waiting")
    assert [d.label for d in proposal.details] == ["App", "Reads", "Code", "Runs"] and "become" in proposal.details[2].value
    view = ok(home.get(f"/v1/apps/{app_id}"), contract.APP_VIEW)
    assert (view["status"], view["why"], view["proposal_id"]) == ("ready", "It reads better", proposal.id)  # it's yours: it still works
    ok(home.post(f"/v1/apps/{app_id}/actions/tap"), contract.ACTION_RESULT)
    assert state_of(home).apps.code(app_id) == ECHO  # nothing changed yet
    (card,) = [c for c in today_cards(home) if c.get("proposal_id") == proposal.id]
    assert (card["tag"], card["title"]) == ("Change", "Say times, not runs?")
    assert [(a["kind"], a["target"]) for a in card["actions"]] == [("link", f"june://apps/{app_id}"), ("approve", proposal.id), ("server", "")]

    done = decide(home, proposal.id, "approve")
    assert (done["status"], done["result"]) == ("done", "Changed Echo.")
    assert state_of(home).apps.code(app_id) == NEWER
    after = ok(home.get(f"/v1/apps/{app_id}"), contract.APP_VIEW)
    assert "why" not in after and "proposal_id" not in after and after["blocks"][0]["text"].startswith("times:")
    assert not any(c.get("proposal_id") == proposal.id for c in today_cards(home))


def test_a_change_you_deny_changes_nothing(home):
    app_id = kept_app(home)
    proposal = state_of(home).suggestions.propose_change(app_id, NEWER, "Say times", "x")
    assert decide(home, proposal.id, "deny")["status"] == "denied"
    assert state_of(home).apps.code(app_id) == ECHO
    view = ok(home.get(f"/v1/apps/{app_id}"), contract.APP_VIEW)
    assert view["status"] == "ready" and "proposal_id" not in view and "why" not in view  # and the app is still yours
    assert not any(c.get("proposal_id") == proposal.id for c in today_cards(home))


def test_a_change_that_does_not_run_leaves_the_app_as_it_was(home):
    app_id = kept_app(home)
    proposal = state_of(home).suggestions.propose_change(app_id, "raise KeyError('77.31')\n", "Break it", "x")
    done = decide(home, proposal.id, "approve")
    assert (done["status"], done["result"]) == ("failed", "Kept the old version: the new one didn't run (KeyError on line 1).")
    assert state_of(home).apps.code(app_id) == ECHO
    assert "proposal_id" not in ok(home.get(f"/v1/apps/{app_id}"), contract.APP_VIEW)


def test_she_only_proposes_a_change_when_it_is_hers_to_ask(home):
    state = state_of(home)
    app_id = kept_app(home)
    assert state.suggestions.propose_change(app_id, ECHO, "Nothing", "x") is None  # the code it already has
    first = state.suggestions.propose_change(app_id, NEWER, "Say times", "x")
    assert state.suggestions.propose_change(app_id, ECHO.replace("runs:", "ran:"), "Say ran", "x") is None  # one at a time
    decide(home, first.id, "deny")
    with pytest.raises(AppError, match="SyntaxError"):
        state.suggestions.propose_change(app_id, "def broken(:\n", "Break it", "x")
    with pytest.raises(ApiError):
        state.suggestions.propose_change("app_12345678", NEWER, "Say times", "x")
    suggested = offered(home)  # a suggested app isn't yours yet, so no change goes to it
    assert state.suggestions.propose_change(suggested["id"], NEWER, "Say times", "x") is None


def test_the_cards_and_proposals_pass_the_contract_checks(home):
    app = offered(home)
    contract.check(home.get(f"/v1/apps/{app['id']}").json(), contract.APP_VIEW)
    for card in today_cards(home):
        contract.check(card, contract.CARD)


def test_what_runs_before_you_keep_it_is_the_program_that_ships_with_the_server(home):
    # Code a model wrote waits for your OK (make_app). What is offered without it is the shipped file, byte for byte.
    app = offered(home)
    assert state_of(home).apps.code(app["id"]) == budget_code()


def test_a_change_she_proposed_is_not_applied_over_a_newer_edit(home):
    state = state_of(home)
    app_id = kept_app(home)
    proposal = state.suggestions.propose_change(app_id, NEWER, "Say times", "It reads better")
    edited = ECHO.replace("runs:", "edited:")
    assert state.apps.change(app_id, edited).ok  # the app was edited (in chat, say) while the proposal waited
    done = decide(home, proposal.id, "approve")
    assert done["status"] == "failed" and done["result"].startswith("Not changed: the app was changed after this was asked")
    assert state.apps.code(app_id) == edited


def test_the_program_she_offers_is_marked_as_shipping_with_the_server(home):
    app = offered(home)
    assert state_of(home).apps.meta(app["id"]).origin == "shipped"  # a cloud model may see it, because it's public


# --- What June Did, and the push --------------------------------------------------------------------------


def activity(client):
    return ok(client.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"]


def test_an_app_she_offers_is_written_down_as_made_on_her_own_with_an_undo(home):
    app = offered(home)
    (item,) = [i for i in activity(home) if i["kind"] == "made"]
    assert (item["title"], item["on_her_own"], item["why"], item["link"]) == ("Made the Budget app", True, WHY, f"june://apps/{app['id']}")
    assert item["detail"] == "Spending by category, against limits you set" and item["undo"]["label"] == "Remove"
    assert not any(word in json.dumps(item) for word in PRIVATE)  # a line about the app, not about the numbers
    done = ok(home.post(f"/v1/activity/{item['id']}/undo", json={}), contract.ACTIVITY)
    assert "undone_at" in done
    fails(home.get(f"/v1/apps/{app['id']}"), 404, "not_found")  # taking it back removes the app
    assert home.get(f"/v1/proposals/{app['proposal_id']}").json()["status"] == "expired"  # and withdraws the offer
    assert not any(app["proposal_id"] in json.dumps(card) for card in today_cards(home))


def test_her_offer_is_one_of_her_suggestions_for_the_push(home):
    app = offered(home)
    assert app["proposal_id"] in state_of(home).notifier._suggested  # the push says "suggestion", not "needs you"


def test_a_change_she_proposes_is_a_suggestion_too_and_is_written_down_when_it_is_made(home):
    state = state_of(home)
    app_id = kept_app(home)
    proposal = state.suggestions.propose_change(app_id, NEWER, "Say times", "It reads better")
    assert proposal.id in state.notifier._suggested
    assert not [i for i in activity(home) if i["kind"] == "changed"]  # only once it is done
    decide(home, proposal.id, "approve")
