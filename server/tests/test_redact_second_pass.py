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
]

# What a security notice says: the warning has to stay readable.
NOTICES = [
    "Your password was changed yesterday. If this wasn't you, contact support at once.",
    "Your password was reset. If this wasn't you, call us.",
    "Your password has expired. Choose a new one in the app.",
    "The password was updated on 3 December.",
    "Your password has been changed.",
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
    ("Open https://example.test/v?id=482913 now", ["482913"]),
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
