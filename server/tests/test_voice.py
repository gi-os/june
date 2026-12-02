"""June's voice: SOUL.md, and the check that keeps bot habits out of what is sent."""

import asyncio
import datetime as dt
import os
import re
from pathlib import Path

import pytest

import contract
from helpers import ok
from june_server import sample, voice
from june_server.cli import main
from june_server.voice import Hit, Voice

# Lines a person would send, and ordinary card text. None may be flagged.
FINE = [
    "done",
    "no",
    "found it. it's you, the sleep setting you turned on the 24th. it naps and takes the wifi with it",
    "you didn't fix it, you made it fail quieter. it still races the write",
    "7:30 at the place you liked in october. $40 deposit, needs your ok",
    "yeah that one's on me",
    "that one's hers to hand me",
    "it's not on the shelf anymore",
    "didn't check the router logs",
    "The home server is 81% full",
    "I can clear about 6 GB of old container images. It needs your OK first.",
    "nice \U0001f44d",
]

BOT = {
    "Certainly! I'd be happy to help with that.": "filler",
    "Great question. Let me know if you need anything else?": "filler",
    "Of course, feel free to ask.": "filler",
    "I hope this helps!": "filler",
    "As an AI, I can't do that.": "filler",
    "Sorry for any confusion.": "filler",
    "Let me look into that for you.": "filler",
    "Let's delve into the vibrant landscape of home servers.": "brochure word",
    "This seamlessly leverages your robust setup.": "brochure word",
    "A crucial, pivotal moment.": "brochure word",
    "It unlocks and empowers everything.": "brochure word",
    "It's not a bug, it's a feature.": "it's not x, it's y",
    "This is not only fast but also cheap.": "not only, but also",
    "It might potentially be the cable.": "stacked hedges",
    "The cable — the long one — arrives Thursday.": "em dash",
    "**Summary**\nthe cable arrives thursday": "bold header",
    "## Plan\nbuy the cable": "bold header",
    "✅ ordered\n✅ paid": "emoji bullet",
    "done! ✅": "done with a tick",
    "nice \U0001f44d\U0001f389": "more than one emoji",
}


@pytest.mark.parametrize("line", FINE)
def test_lines_a_person_would_send_pass(line):
    assert voice.check(line) == []


@pytest.mark.parametrize(("line", "rule"), BOT.items())
def test_bot_habits_are_caught(line, rule):
    assert rule in {hit.rule for hit in voice.check(line)}


def test_every_word_on_the_lists_is_caught_and_only_as_a_whole_word():
    for phrase in voice.FILLER:
        assert voice.check(f"well, {phrase} then"), phrase
    for word in voice.BROCHURE:
        assert voice.check(f"a {word} thing"), word
    # A listed word with a common ending is still that word...
    assert [hit.found for hit in voice.check("it seamlessly unlocked the door")] == ["seamlessly", "unlocked"]
    # ...but a different word that merely contains one is fine.
    assert voice.check("a journeyman") == []
    assert voice.check("landscapers came by") == []
    assert voice.check("an underscored_name") == []
    assert voice.check("uncertainly") == [] and voice.check("off course") == []


def test_the_hits_are_named_for_the_rewrite():
    said = voice.explain(voice.check("Certainly — let's delve in."))
    assert said == (
        'This sounds like a bot: filler ("Certainly"), brochure word ("delve"), em dash ("—"). '
        "Say the same thing the way June would."
    )


# --- the one-rewrite rule ---------------------------------------------------


def say(june, text, rewrite=None):
    return asyncio.run(june.say(text, rewrite))


def test_a_clean_line_goes_out_untouched():
    june, asked = Voice(None), []

    async def rewrite(text, hits):
        asked.append(text)
        return "should not be used"

    assert say(june, "done", rewrite) == "done"
    assert asked == [] and dict(june.counts) == {"checked": 1}


def test_a_line_that_fails_is_rewritten_once_with_the_hit_named():
    june, asked = Voice(None), []

    async def rewrite(text, hits):
        asked.append((text, hits))
        return "the cable lands thursday"

    assert say(june, "Certainly! The cable arrives Thursday.", rewrite) == "the cable lands thursday"
    assert asked == [("Certainly! The cable arrives Thursday.", [Hit("filler", "Certainly")])]
    assert dict(june.counts) == {"checked": 1, "hits": 1, "rewritten": 1}


def test_a_rewrite_that_still_fails_is_sent_anyway_and_logged(caplog):
    june, asked = Voice(None), []

    async def rewrite(text, hits):
        asked.append(text)
        return "Absolutely, it arrives Thursday."

    with caplog.at_level("WARNING", logger="june.voice"):
        assert say(june, "Certainly! The cable arrives Thursday.", rewrite) == "Absolutely, it arrives Thursday."
    assert len(asked) == 1  # once, never a second time
    assert dict(june.counts) == {"checked": 1, "hits": 1, "rewritten": 1, "sent_anyway": 1}
    assert "still sounds like a bot after one rewrite" in caplog.text and "Absolutely" in caplog.text


def test_with_nothing_to_rewrite_it_a_hit_is_counted_and_logged(caplog):
    june = Voice(None)
    with caplog.at_level("WARNING", logger="june.voice"):
        assert say(june, "I hope this helps!") == "I hope this helps!"
        assert june.review("Feel free to ask.", "card") != []
        assert june.review("The home server is 81% full", "card") == []
    assert dict(june.counts) == {"checked": 3, "hits": 2, "sent_anyway": 2}
    assert june.hit_rate() == pytest.approx(2 / 3)
    assert "nothing could rewrite it" in caplog.text and "A card sounds like a bot" in caplog.text


# --- SOUL.md ----------------------------------------------------------------


def test_the_repository_has_a_soul_and_the_server_finds_it(client):
    june = client.app.state.june.voice
    prompt = june.system_prompt()
    assert prompt.startswith("# SOUL.md") and "Never like a bot" in prompt


REPO_SOUL = Path(__file__).resolve().parents[2] / "SOUL.md"


def test_soul_is_the_short_core_and_its_examples_pass_the_check():
    # The fixed core and the plain day-one voice. What grows with each owner lives
    # in their data folder, not here (docs/personality.md), so this stays short.
    soul = REPO_SOUL.read_text(encoding="utf-8")
    assert len(soul) <= 3500
    said = re.findall(r"(?m)^> \*\*me:\*\* (.+)$", soul)
    assert len(said) >= 5
    for line in said:
        assert voice.check(line) == [], line
        assert not line.endswith(".")  # no full stop at the end of a text


def test_soul_is_read_again_when_the_file_changes(tmp_path):
    soul = tmp_path / "SOUL.md"
    soul.write_text("I'm June.")
    june = Voice(voice.find_soul(str(soul)))
    assert june.system_prompt() == "I'm June."
    soul.write_text("I'm June, and I changed.")
    stamp = soul.stat().st_mtime + 5
    os.utime(soul, (stamp, stamp))
    assert june.system_prompt() == "I'm June, and I changed."
    soul.unlink()
    assert june.system_prompt() == "I'm June, and I changed."  # gone for a moment: keep what we had


def test_where_soul_is_looked_for(tmp_path, monkeypatch):
    monkeypatch.delenv(voice.SOUL_ENV, raising=False)
    (tmp_path / "repo" / "server").mkdir(parents=True)
    assert voice.find_soul(start=tmp_path / "repo" / "server") is None
    assert Voice(None).system_prompt() == ""
    (tmp_path / "repo" / "SOUL.md").write_text("above")
    assert voice.find_soul(start=tmp_path / "repo" / "server") == tmp_path / "repo" / "SOUL.md"
    monkeypatch.setenv(voice.SOUL_ENV, str(tmp_path / "from-env.md"))
    assert voice.find_soul(start=tmp_path / "repo" / "server") == tmp_path / "from-env.md"
    assert voice.find_soul("named-in-config.md", start=tmp_path).name == "named-in-config.md"


def test_check_says_whether_soul_was_found(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config = tmp_path / "june.local.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\nsoul_file = "{tmp_path / "nope.md"}"\n')
    with pytest.raises(SystemExit):
        main(["check", "--config", str(config)])
    assert "!!  SOUL.md" in capsys.readouterr().out


# --- what the server itself sends -------------------------------------------


def words(value):
    """Every piece of prose in a response: the values of the keys people read."""
    read = {"title", "body", "text", "summary", "note", "greeting", "label", "result", "reason", "detail", "name"}
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in read and isinstance(inner, str):
                yield inner
            else:
                yield from words(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from words(inner)


def test_nothing_the_server_sends_sounds_like_a_bot(client):
    today = dt.date.today()
    paths = ["/v1/today", "/v1/chat/messages", "/v1/proposals", "/v1/learned/nights", "/v1/setup", "/v1/setup/questions"]
    paths += ["/v1/setup/profile", "/v1/tasks", "/v1/drafts/drf_cabin_photos", "/v1/drafts/drf_landlord_reply", "/v1/map"]
    paths += [f"/v1/days/{(today + dt.timedelta(days=offset)).isoformat()}" for offset in range(-20, 3)]
    paths += [f"/v1/meetings?date={(today + dt.timedelta(days=offset)).isoformat()}" for offset in range(-10, 5)]
    paths += [f"/v1/wiki/pages/{page['id']}" for page in client.get("/v1/wiki/pages", params={"limit": 100}).json()]
    seen = 0
    for path in paths:
        for line in words(client.get(path).json()):
            seen += 1
            assert voice.check(line) == [], f"{path}: {line!r}"
    assert seen > 300
    # The canned chat replies and the scripted agent's messages too.
    for text, *_ in sample.REPLIES:
        assert voice.check(text) == []
        # A chat text has no full stop at the end (SOUL.md). Case is not a rule:
        # it grows with each owner (docs/personality.md).
        assert not text.endswith(".")


def test_chat_replies_go_through_the_check(client, monkeypatch):
    june = client.app.state.june.voice
    before = june.counts["checked"]
    monkeypatch.setattr(sample, "REPLIES", [("Certainly! I hope this helps.", [], [], [], [])])
    response = client.post("/v1/chat/messages", json={"text": "hello"})
    done = contract.parse_events(response.text)[-1][1]
    # No model to rewrite it, so it goes out as it is, and is counted.
    assert done["text"] == "Certainly! I hope this helps."
    assert june.counts["checked"] == before + 1 and june.counts["hits"] >= 1 and june.counts["sent_anyway"] >= 1


def test_nights_report_how_often_june_sounded_like_a_bot(client):
    nights = ok(client.get("/v1/learned/nights", params={"limit": 60}), [contract.NIGHT])
    assert {"voice" in night for night in nights} == {True, False}
    for night in nights:
        if "voice" in night:
            count = night["voice"]
            assert count["rewritten"] <= count["flagged"] <= count["checked"]
            # The test-set numbers come together or not at all.
            assert ("test_flagged" in count) == ("test_questions" in count)
            if "test_questions" in count:
                assert count["test_flagged"] <= count["test_questions"]


def test_cards_and_drafts_are_looked_over_when_they_are_made(client):
    counts = client.app.state.june.voice.counts
    cards = ok(client.get("/v1/today"), contract.TODAY)["cards"]
    assert counts["checked"] >= len(cards) and counts["hits"] == 0



def test_chat_tidy_fixes_the_two_common_slips():
    from june_server.voice import chat_tidy

    assert chat_tidy("got it — saved.") == "got it, saved"
    assert chat_tidy("on it...") == "on it..."
    assert chat_tidy("is it the router?") == "is it the router?"
    assert chat_tidy("done. it's on today's page.") == "done. it's on today's page"
    assert chat_tidy("  ok  ") == "ok"
