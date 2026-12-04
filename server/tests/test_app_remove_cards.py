"""Removing an app takes what it has on Today with it (contract 0.11, "Remove"; issue 532): its note cards, a kept one
too, and the cards and waiting proposals that would act on it. Put back brings its note cards again. On the fake
workroom, through the routes."""

from __future__ import annotations

import datetime as dt

from app_rig import make_rig, write_app
from june_server import clock, intents
from june_server.app_packages.hooks import StateHooks
from june_server.app_packages.notes import Item, Note
from june_server.models import Proposal
from test_activity import at, now, real, real_settings  # noqa: F401 (fixtures: a real server, its clock held still)


def with_library(client, tmp_path):
    """The sample server with the rig's packages (a fake workroom), its hooks and proposals the server's own."""
    state = client.app.state.june
    rig = make_rig(tmp_path)
    rig.packages._now = lambda: clock.now()  # the clock the test holds still, as the server's own packages read it
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, write_app(tmp_path / "library"))
    rig.packages.proposals = state.proposals
    rig.packages.hooks = StateHooks(state)
    return state, rig, install_id


def raise_note(state, rig, install_id: str, number: int, title: str, due: str) -> str:
    now = clock.now()
    note = Note(
        id=f"ntf_{install_id[-4:]}{number}", app_id=install_id, key=f"due-{number}", text=f"{title} is due {due}", priority="normal", account="",
        items=[Item(f"book:{number}", title, {"due": "2026-12-05"})], at=now.isoformat(), expires_at=(now + dt.timedelta(days=7)).isoformat(),
    )
    rig.packages.notebook(install_id).add([note], now)
    StateHooks(state).card(rig.packages.store.get(install_id), note.text, note)
    return f"card_{note.id}"


def ask_to_use(state, proposal_id: str, target: str) -> None:
    proposal = Proposal(
        id=proposal_id, kind="other", title="Use renew_loan in Library", summary="June wants to use renew_loan in the Library app.",
        details=[], revision=1, can_undo=False, status="waiting",
    )
    state.proposals.add(proposal, intent=intents.parts("app.change", target, f"{target}\n{{}}\n"))


def on_today(client) -> tuple[set[str], set[str]]:
    """The ids of Today's cards, and the proposals its cards wait on."""
    today = client.get("/v1/today")
    assert today.status_code == 200, today.text
    cards = today.json()["cards"]
    return {card["id"] for card in cards}, {card["proposal_id"] for card in cards if card.get("proposal_id")}


def test_removing_an_app_takes_its_note_cards_and_its_waiting_tool_cards_off_today(real, now, tmp_path):  # noqa: F811
    client = real
    now["now"] = at(10)
    state, rig, install_id = with_library(client, tmp_path)
    kept = raise_note(state, rig, install_id, 1, "Dune", "Dec 5")
    other = raise_note(state, rig, install_id, 2, "Emma", "Dec 5")
    assert client.post(f"/v1/cards/{kept}/actions/act_keep").status_code == 200
    ask_to_use(state, "prop_app_use_1", f"{install_id}/renew_loan@card-1")
    ask_to_use(state, "prop_app_use_2", f"{install_id}/pay_fine")
    ask_to_use(state, "prop_app_else", "app_99999999/renew_loan")  # another app's: it stays
    cards, waiting = on_today(client)
    assert {kept, other} <= cards and {"prop_app_use_1", "prop_app_use_2", "prop_app_else"} <= waiting
    assert client.delete(f"/v1/apps/{install_id}").status_code == 204
    cards, waiting = on_today(client)
    assert kept not in cards and other not in cards
    assert "prop_app_use_1" not in waiting and "prop_app_use_2" not in waiting and "prop_app_else" in waiting
    assert state.proposals.get("prop_app_use_1").status == "expired" and state.proposals.get("prop_app_use_2").status == "expired"
    assert state.proposals.get("prop_app_else").status == "waiting"
    assert kept not in state.stream.items and other not in state.stream.items  # the kept card's seat is free too

    # Put back: the app's notes come back with their cards, the kept one kept. The tool cards don't: June asks again.
    aside = next(path.name for path in (rig.packages.store.root / ".removed").iterdir() if path.name.startswith(f"{install_id}."))
    rig.packages.put_back(install_id, aside)
    cards, waiting = on_today(client)
    assert kept in cards and other in cards and "prop_app_use_1" not in waiting
    assert state.stream.items[kept].get("kept") is True and not state.stream.items[other].get("kept")
    assert state.proposals.get("prop_app_use_1").status == "expired"
