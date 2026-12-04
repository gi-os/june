"""A wallet recovery phrase (12, 15, 18, 21 or 24 words of the BIP-39 list in a row) is masked whole, label or no label.

The word list is data in the repository (``wordlists/``): its checksum and size are checked here.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

import pytest

from june_server import redact_text
from june_server.redact_text import PHRASE, redact, redact_all

SERVER = Path(__file__).resolve().parent.parent
LIST = SERVER / "src" / "june_server" / "wordlists" / "bip39_english.txt"
WORDS = LIST.read_text(encoding="ascii").split()


def phrase(count: int, step: int = 37, start: int = 100) -> str:
    return " ".join(WORDS[(start + i * step) % len(WORDS)] for i in range(count))


# --- the file ----------------------------------------------------------------------------------------------------------


def test_the_word_list_is_the_one_that_was_added():
    data = LIST.read_bytes()
    assert len(data) == 13116
    assert hashlib.sha256(data).hexdigest() == "2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda"
    assert hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest().startswith("942040ed50f7")  # the git blob id
    assert len(WORDS) == 2048 and len(set(WORDS)) == 2048 and WORDS == sorted(WORDS)
    assert all(re.fullmatch("[a-z]{3,8}", word) for word in WORDS) and (WORDS[0], WORDS[-1]) == ("abandon", "zoo")
    assert data.endswith(b"\n") and b"\r" not in data
    readme = (LIST.parent / "README.md").read_text(encoding="utf-8")
    assert "2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda" in readme and "MIT License" in readme and "1c7f8c0385d6" in readme


# --- the rule ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("count", [12, 15, 18, 21, 24])
def test_a_phrase_of_each_length_is_masked_whole_with_or_without_a_label(count):
    words = phrase(count)
    for text in (words, f"Your recovery phrase is: {words}.", f"Robin wrote:\n{words}\nThanks"):
        out = redact_all(text)
        assert PHRASE in out and not any(word in out.split() for word in words.split()[:3]), (count, text, out)
    assert redact_all(f"Robin wrote {words} thanks") == f"Robin wrote {PHRASE} thanks"  # (words next to it that are on the list join it)


def test_any_letter_case_and_any_line_breaks_between_the_words():
    words = phrase(12).split()
    assert redact_all(" ".join(w.upper() for w in words)) == PHRASE
    assert redact_all(" ".join(w.title() if i % 2 else w for i, w in enumerate(words))) == PHRASE
    assert redact_all("\n".join(" ".join(words[i : i + 3]) for i in range(0, 12, 3))) == PHRASE
    assert redact_all("\r\n".join(words)) == PHRASE and redact_all("  ".join(words)) == PHRASE


def test_a_longer_run_is_masked_whole():
    assert redact_all(phrase(30)) == PHRASE  # when unsure, mask: more than a phrase is no less one


@pytest.mark.parametrize(
    "text",
    [
        phrase(11),  # one word short
        phrase(11) + ". Then something else entirely. " + phrase(11),  # two runs, each short, split by a sentence
        phrase(6) + " zzzz " + phrase(6),  # a word that is not on the list in the middle
        "I would like to see the best of all of the about above across the account",
        "Read the manual about the ability to access the account before you accept the offer, then act.",
        "",
    ],
)
def test_ordinary_words_and_short_runs_are_left_alone(text):
    assert redact_all(text) == text


def test_the_repositorys_own_prose_has_no_run_like_a_phrase():
    """How often twelve ordinary words in a row all happen to be on the list: not once in all the markdown of this repository
    (about 190,000 words), where the longest run is seven."""
    root = SERVER.parent
    found = 0
    for path in root.rglob("*.md"):
        if any(part in (".venv", "node_modules", ".git") for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        found += redact_text._recovery_phrases(text).count(PHRASE)
    assert found == 0


def test_masking_twice_changes_nothing_and_a_long_text_of_words_is_quick():
    once = redact(f"words: {phrase(24)}")
    assert redact(once) == once
    text = " ".join(WORDS * 40)  # 80,000 words, every one on the list: one run, one pass
    started = time.perf_counter()
    assert redact_text._recovery_phrases(text) == PHRASE
    assert time.perf_counter() - started < 5


def test_without_the_file_the_rule_does_nothing(monkeypatch):
    monkeypatch.setattr(redact_text, "_wallet_words", None)
    monkeypatch.setattr(redact_text, "_WORDS_FILE", Path("/nonexistent/words.txt"))
    assert redact_text._recovery_phrases(phrase(12)) == phrase(12)


@pytest.mark.parametrize(
    "text",
    [
        "1. {w}",  # a wallet's numbered list
        "{n}) {w}",
        "{w}, ",
        "{w}; ",
        "- {w}\n",
        "• {w}\n",
        "{n}: {w} / ",
    ],
)
def test_a_phrase_as_a_numbered_list_or_with_commas_or_dashes_is_masked(text):
    words = phrase(12).split()
    written = "".join(text.replace("{n}", str(i)).replace("{w}", w) for i, w in enumerate(words, 1))
    if "/" in text:
        written = written.rstrip(" /")
    out = redact_all(f"Robin wrote: {written}")
    assert PHRASE in out and not any(w in out.split() for w in words[2:5]), (text, out)


def test_the_known_cost_a_list_of_foods_all_on_the_list_is_masked():
    foods = "\n".join(["apple", "banana", "bread", "butter", "cabbage", "cake", "cheese", "cherry", "chicken", "coconut", "corn", "garlic", "ginger", "lemon", "mango"])
    assert redact_all(foods) == PHRASE  # fifteen foods in a row that are all on the list read as a phrase: the price of the rule


def test_the_doctor_says_when_the_word_list_is_gone(monkeypatch):
    from june_server import doctor

    assert doctor.Doctor.word_list()[0].state == "ok"
    monkeypatch.setattr(redact_text, "_wallet_words", None)
    monkeypatch.setattr(redact_text, "_WORDS_FILE", Path("/nonexistent/words.txt"))
    line = doctor.Doctor.word_list()[0]
    assert line.state == "warn" and "recovery phrases" in line.text
