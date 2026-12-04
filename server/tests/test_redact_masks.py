"""A mask is what a value was turned into, not a value: no rule reads it again, in square or round brackets, whichever way the value was introduced.

Every value here is invented.
"""

from __future__ import annotations

import pytest

from june_server.importer import clean
from june_server.redact import contains_secret, ends_with_mask, is_mask

INTRODUCED = [
    "Wifi password: {v}",
    "The portal login is sam and the password = {v} until Friday",
    "Router admin page is on the hall shelf note, password: {v}, change it every year",
    "Password: {v}",
    "Your password is {v}",
    "The password was {v}",
    "The password was changed to {v}",
    "Password:\n{v}",
    "{v} is your new password",
    "Use {v} as your password",
    "Mot de passe : {v}",
    "Ihr Passwort lautet {v}",
    "password {v}",
    "Login: sam / pass: {v}",
    "api_key = {v}",
    "Authorization: {v}",
]
VALUES = ["sunflower42", "Xk9#mPq2", "hunter2-Tiger", "tango-61-lemon-zebra"]
MASKS = [
    "(password removed)",
    "[password removed]",
    "(sign-in code removed)",
    "[key removed]",
    "(code removed)",
    "[card number removed]",
    "[message withheld: too long to check]",
]


def settled(text: str) -> str:
    """What the cleaner makes of the text, cleaned again until it stops changing (it must within three looks)."""
    for _ in range(3):
        again = clean(text, 300)
        if again == text:
            return text
        text = again
    pytest.fail(f"still changing after three looks: {text!r}")


@pytest.mark.parametrize("sentence", INTRODUCED)
@pytest.mark.parametrize("value", VALUES)
def test_a_value_is_masked_and_what_is_left_is_not_a_secret_and_does_not_change(sentence, value):
    cleaned = settled(sentence.format(v=value))
    assert value not in cleaned
    assert not contains_secret(cleaned)
    assert clean(cleaned, 300) == cleaned


@pytest.mark.parametrize("sentence", INTRODUCED)
@pytest.mark.parametrize("mask", MASKS)
def test_a_mask_in_the_place_of_a_value_is_left_alone_by_every_rule(sentence, mask):
    text = sentence.format(v=mask)
    cleaned = settled(text)
    assert not contains_secret(cleaned)
    assert clean(cleaned, 300) == cleaned


def test_the_words_around_a_mask_stay_readable():
    for text in ("Wifi password: (password removed)", "Router note, password: (password removed), change it every year"):
        assert clean(text, 300) == text


def test_the_helpers_know_a_mask_in_either_brackets():
    assert is_mask("a [password removed] b", 2) and is_mask("a (password removed) b", 2) and is_mask("(message withheld: too long to check)", 0)
    assert not is_mask("a (password) b", 2) and not is_mask("a [removed] b", 2)
    assert ends_with_mask("x (code removed)", 16) and ends_with_mask("x [key removed] y", 15) and not ends_with_mask("x (code removed) y", 17)
