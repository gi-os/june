"""What a Today card hands on is masked with the rules every text handed on uses (``redact_text.redact_all``): the evening
recap's sources, made from What June Did, and the seed of a side thread opened from a card, which goes to the model
with the owner's next message. What June Did itself keeps each entry as it was written, an old one too. The samples are
the redaction tests' own."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from june_server import clock
from june_server.models import Card, SourceRef
from june_server.threads import Chat, ThreadRecord
from test_real_server import real_settings, start  # noqa: F401 (fixtures)
from test_redact import TOKEN, url
from test_threads import Scripted, said, send

LINK = url("/magic?token=" + TOKEN)  # short enough that the 80 characters of a source would hold all of it
TITLES = {  # an entry's title -> what must not be handed on
    "Filed: Your temporary code is K7M2Q9": "K7M2Q9",  # written before this change, straight into the log
    "Filed: Your Google verification code is G-482913": "G-482913",
    f"Saved {LINK}": TOKEN[:16],
    "Remembered: PASSWD=Sup3rS3cret!": "Sup3rS3cret!",
    "Remembered: API_KEY=abcd1234efgh5678": "abcd1234efgh5678",
}
OLD = "Filed: Your temporary code is K7M2Q9"


def at(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, 1, hour, minute).astimezone()


@pytest.fixture
def now(monkeypatch):
    moment = {"now": at(8)}
    monkeypatch.setattr(clock, "now", lambda: moment["now"])
    return moment


@pytest.fixture
def june(real_settings, now):  # noqa: F811
    """A real server whose What June Did has one entry from before (on disk when it starts) and four new ones, all done
    on her own this morning, with the scripted model. It is evening, so the recap card is on Today."""
    log = real_settings.server.data_dir / "activity.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    entry = {"e": "add", "id": "atv_0a1b2c3d4e5f", "at": at(7).isoformat(), "kind": "filed", "title": OLD, "on_her_own": True}
    log.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    log.chmod(0o600)
    client = start(real_settings)
    client.brain = client.app.state.june.brain = Scripted()
    activity = client.app.state.june.activity
    for title in TITLES:
        if title != OLD:
            activity.record("filed" if title.startswith("Filed") else "remembered", title, on_her_own=True)
    now["now"] = at(20, 30)
    yield client
    client.__exit__(None, None, None)


def recap(client) -> dict:
    (card,) = [card for card in client.get("/v1/today").json()["cards"] if card["tag"] == "What June did"]
    return card


def test_the_recap_cards_sources_are_masked_for_old_and_new_entries(june):
    sources = [source["title"] for source in recap(june)["sources"]]
    assert len(sources) == 5
    words = "\n".join(sources)
    for title, secret in TITLES.items():
        assert secret not in words, title
    assert all("removed]" in source for source in sources), sources
    # What June Did itself is left as it was written.
    assert OLD in [item["title"] for item in june.get("/v1/activity").json()["items"]]


def test_a_thread_from_the_recap_card_hands_the_model_none_of_it(june):
    card = recap(june)
    thread = june.post("/v1/chat/threads", json={"from": {"kind": "card", "id": card["id"]}}).json()
    june.brain.then("Those were filed this morning.")
    send(june, "what were these?", thread=thread["id"])
    seen = said(june.brain.prompts[-1])
    assert "From: " in seen and "removed]" in seen  # the card is still in view, masked
    for title, secret in TITLES.items():
        assert secret not in seen, title


async def _put_card(state, card):
    state.today.put(card)


def test_a_cards_seed_is_masked_and_so_is_one_kept_from_before(june):
    state = june.app.state.june
    card = Card(
        id="card_parcel", kind="other", tag="Mail", pebble="sage", title="Your parcel is held at the depot",
        body="Your verification code is 482913", actions=[],
        sources=[SourceRef(kind="mail", id="src_mail_1", title="Parcel notice", at=at(9))], created_at=at(9),
    )  # fmt: skip
    june.portal.call(_put_card, state, card)
    thread = june.post("/v1/chat/threads", json={"from": {"kind": "card", "id": "card_parcel"}}).json()
    june.brain.then("It's at the depot.")
    send(june, "where is it?", thread=thread["id"])
    seen = said(june.brain.prompts[-1])
    assert "Your parcel is held at the depot" in seen and "Parcel notice" in seen
    assert "482913" not in seen and "removed]" in seen

    # A seed kept before this change holds the card's words as they were: it is masked, as one text, when it is handed on.
    record = state.chat.threads[thread["id"]]
    assert record.masked is True and ThreadRecord.from_json({k: v for k, v in record.to_json().items() if k != "masked"}).masked is False
    record.masked = False
    record.seed = [record.seed[0].model_copy(update={"text": f"(The Today card they're asking about.)\nFrom: {LINK}; PASSWD=Sup3rS3cret!"})]
    june.brain.then("Nothing more on it.")
    send(june, "anything else?", thread=thread["id"])
    seen = said(june.brain.prompts[-1])
    assert TOKEN[:16] not in seen and "Sup3rS3cret!" not in seen and "removed]" in seen


def seed_of(body: str | None = None, sources: tuple[str, ...] = ()) -> str:
    card = Card(
        id="card_note", kind="other", tag="Mail", pebble="sage", title="A note", body=body, actions=[],
        sources=[SourceRef(kind="mail", id=f"src_mail_{n}", title=title, at=at(9)) for n, title in enumerate(sources)], created_at=at(9),
    )  # fmt: skip
    return Chat._card_message(card).text


def test_a_cards_body_is_masked_as_one_text_and_each_source_by_itself():
    # A rule that needs two of the body's lines still finds them.
    assert "Rq7$vLm3" not in seed_of(body="Your new password is below:\nRq7$vLm3")
    assert "maple-Otter9" not in seed_of(body="maple-Otter9\nis your new password")
    # A source whose mask runs to its end takes none of the sources after it.
    seed = seed_of(sources=("the guest wifi password is lighthouse77", "Paid the gas bill", "Called the dentist back"))
    assert "lighthouse77" not in seed and "removed]" in seed
    assert "; Paid the gas bill; Called the dentist back" in seed
