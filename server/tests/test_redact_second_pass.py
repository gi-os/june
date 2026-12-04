"""Second pass over the mail and text redactor: what an ordinary sentence keeps, and more wordings masked.

Every value is invented. The ordinary sentences and security notices come first: unchanged is right.
"""

from __future__ import annotations

import pytest

from june_server.inbox.redact import redact, redact_all

# Ordinary sentences that hold a word a rule looks for. Unchanged on every path.
ORDINARY = [
    "Boarding pass: gate 12, seat 14C",
    "Day pass: valid until 6 pm",
    "Ski pass: 3 days, valid Monday to Wednesday",
    "Parking pass: level 3",
    "Your boarding pass is attached.",
    "Please enter 2500 in the budget field.",
    "Type 4000 here if you want the large size.",
    "Enter 2025 into the calendar.",
    "Use 5000 as the limit for the form.",
    "Your credentials are attached.",
    "The login details are in the shared sheet.",
    "Les identifiants sont dans le dossier partagé.",
    "Your account number is on the invoice page.",
    "Passwords must be unique for each site.",
    "Your login details are correct.",
    "Our policy: passwords are case-sensitive and should be kept private.",
    "The password is the same as last year, so please change it.",
    "Itinerary\nPass: 3 days\nValid Monday to Wednesday",
    "The pass: gate B12, seat 14C, boards at nine.",
    "Type 4000 to confirm the large size.",
    "Enter 2026 in the code review calendar.",
    "Please enter 5000 to verify the donation amount.",
    "Enter 2025 to continue.",
    "Watch the video: https://video.example.test/watch?t=1234",
    "Order details: https://shop.example.test/order?id=482913",
    "Calendar: https://example.test/events?c=20261204",
    "Cache: https://cdn.example.test/app.js?v=20261204",
]

# What a security notice says: the warning has to stay readable.
NOTICES = [
    "Your password was changed yesterday. If this wasn't you, contact support at once.",
    "Your password was reset. If this wasn't you, call us.",
    "Your password has expired. Choose a new one in the app.",
    "The password was updated on 3 December.",
    "Your password has been changed.",
    "Your password is about to expire. Change it in the settings.",
    "Your password is too short. Pick a longer one.",
    "Your password is not strong enough, so we kept the old one.",
    "Your temporary password was emailed to your manager.",
    "Your password was last changed 90 days ago. If this wasn't you, call us.",
]


@pytest.mark.parametrize("text", ORDINARY + NOTICES)
def test_ordinary_sentences_and_security_notices_are_left_as_they_are(text):
    assert redact(text) == text and redact_all(text) == text


# More wordings, each with the invented value that must be gone.
MORE = [
    ("Your password will be tango-61-lemon", ["tango-61-lemon"]),
    ("Das Passwort wird sein Sonnenblume42", ["Sonnenblume42"]),
    ("Your password, as you asked, is tango-61-lemon", ["tango-61-lemon"]),
    ("Your password for the portal your whole team signs in to is tango-61-lemon", ["tango-61-lemon"]),
    ("Your password is: Updated-Tiger-91", ["Updated-Tiger-91"]),
    ("Login: sam.example / pass: Sunflower-42", ["Sunflower-42"]),
    ("pass: Sunflower-42", ["Sunflower-42"]),
    ("Use 482913 to confirm your sign-in.", ["482913"]),
    ("Utilisez 482913 pour vous connecter à votre compte", ["482913"]),
    ("Ingresa 482913 para verificar tu cuenta", ["482913"]),
    ("Nutze 482913 zum Anmelden", ["482913"]),
    ("Gebruik 482913 om in te loggen", ["482913"]),
    ("Your code: 4 | 8 | 2 | 9 | 1 | 3", ["4 | 8"]),
    ("Your code is 4, 8, 2, 9, 1, 3", ["4, 8"]),
    ("Your code:\n\n4,\n\n8,\n\n2,\n\n9,\n\n1,\n\n3", ["4,\n\n8"]),
    ("Code: [ 482913 ]", ["482913"]),
    ("Code: [[482913]]", ["482913"]),
    ("Your code is 482_913", ["482_913"]),
    ("Your verification code is ABCDEF1234567890XY", ["ABCDEF1234567890XY"]),
    ("Open https://example.test/go?c=482913 to sign in", ["482913"]),
    ("Open https://example.test/verify/482913 now", ["482913"]),
    ("Backup phrase: apple river stone window candle forest mirror ocean bridge pencil lemon garden", ["river stone"]),
    ("mnemonic: apple river stone window candle forest mirror ocean bridge pencil lemon garden", ["river stone"]),
    ("Password [Xk29-ppLm] is valid for one day", ["Xk29-ppLm"]),
]


@pytest.mark.parametrize("text, gone", MORE)
def test_more_wordings_are_masked_on_both_paths(text, gone):
    for mask in (redact, redact_all):
        out = mask(text)
        for value in gone:
            assert value not in out, (text, out)
    once = redact_all(text)
    assert redact_all(once) == once


def test_a_masked_code_in_brackets_leaves_no_bracket_behind():
    assert redact_all("Code: [482913]") == "Code: [sign-in code removed]"
    assert redact_all("Your code is (482913).") == "Your code is [sign-in code removed]."


# A notice lets ordinary words stand, never a value: a value in the notice or after it is masked, in several shapes.
AFTER_A_NOTICE = [
    ("Your password was reset by an administrator. Use Xk9#mPq2 to sign in.", "Xk9#mPq2"),
    ("Your password was changed yesterday. New one: hunter2-Tiger", "hunter2-Tiger"),
    ("Your password was changed. If this wasn't you, call us. The new one is sunflower42, for now.", "sunflower42"),
    ("The wifi password is on the fridge: sunflower42", "sunflower42"),
    ("The wifi password is on the fridge: correct horse battery staple", "horse battery"),
    ("Your password is below:\nXk9#mPq2", "Xk9#mPq2"),
    ("Your password is below:\n\nXk9#mPq2", "Xk9#mPq2"),
    ("Your password is below:\n\ncorrect horse battery staple", "horse battery"),
    ("Your temporary password is listed here: Xk9#mPq2", "Xk9#mPq2"),
    ("The password was sent separately. It is Xk9#mPq2 for now.", "Xk9#mPq2"),
    ("Das Passwort wurde geändert. Neues Passwort: Sonnenblume42", "Sonnenblume42"),
    ("Your password is stored as hunter2-Tiger in the vault.", "hunter2-Tiger"),
]


@pytest.mark.parametrize("text, value", AFTER_A_NOTICE)
def test_a_notice_never_lets_a_value_through(text, value):
    for mask in (redact, redact_all):
        assert value not in mask(text), (text, mask(text))


def test_the_warning_stays_when_the_value_is_masked():
    out = redact_all("Your password was changed yesterday. If this wasn't you, call us. New one: hunter2-Tiger")
    assert "If this wasn't you, call us." in out and "hunter2-Tiger" not in out


# "pass:" after a word that makes it a sign-in one, or beside a login line, is a password; after another word only a value is masked.
PASS_VALUES = [
    "Netflix pass: Sunflower42",
    "admin pass: hunter2-Tiger",
    "new pass: Xk9#mPq2",
    "Login: sam.example / pass: Sunflower42",
    "Username: robin\nPass: Sunflower42",
    "the pass: Sunflower42",
    "psw: sunflower42",
    "mdp: Xk9#mPq2",
]


@pytest.mark.parametrize("text", PASS_VALUES)
def test_pass_with_a_value_is_masked(text):
    out = redact_all(text)
    assert not any(v in out for v in ("Sunflower42", "hunter2-Tiger", "Xk9#mPq2", "sunflower42")), out


# "Use 482913 ...": six digits and a weak or strong reason, four digits only with a plain sign-in word.
GIVEN = [
    ("Use 482913 to confirm your sign-in.", "482913"),
    ("Enter 482913 to continue.", "482913"),
    ("Enter 482913 to continue. This code expires in 10 minutes.", "482913"),
    ("Type 482913 in the app to proceed", "482913"),
    ("Enter 482913 below.", "482913"),
    ("Type 482913 here.", "482913"),
    ("Use 482913 manually.", "482913"),
    ("Saisissez 482913 pour continuer.", "482913"),
    ("Geben Sie 482913 ein, um fortzufahren.", "482913"),
    ("Voer 482913 in om door te gaan.", "482913"),
    ("Use 4821 to sign in.", "4821"),
]


@pytest.mark.parametrize("text, value", GIVEN)
def test_a_number_given_for_a_sign_in_is_masked(text, value):
    assert value not in redact_all(text)


# Links: a name that says code, a sign-in path word, or a plain name next to a sign-in word is a code; a cache-buster is not.
def test_links_are_masked_only_when_they_carry_a_code():
    assert redact_all("Open https://example.test/verify?code=482913 now") == "Open [sign-in link removed] now"
    assert redact_all("Open https://example.test/verify/482913 now") == "Open [sign-in link removed] now"
    assert "482913" not in redact_all("To sign in, open https://example.test/go?c=482913 within ten minutes.")
    assert "482913" not in redact_all("Your sign-in link: https://example.test/go?id=482913")
    for kept in ("https://cdn.example.test/app.js?v=20261204", "https://example.test/events?c=2026", "https://shop.example.test/shop?cd=1234",
                 "https://video.example.test/watch?t=1234", "https://example.test/post?p=123456"):
        assert redact_all(f"See {kept} for more.") == f"See {kept} for more."


def test_a_long_text_of_use_and_numbers_costs_time_in_proportion():
    import time

    from june_server.redact_text import _redact_all

    text = "use 1234 " * 5000  # 45,000 characters, no sentence end
    started = time.perf_counter()
    _redact_all(text)
    assert time.perf_counter() - started < 3
