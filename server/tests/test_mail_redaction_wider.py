"""Spelled-out passwords and codes in mail and texts: the wider rules, in more than one language.

Every value here is invented. Each case is checked on both paths a mail's words take: the small mail redactor and the
full one a chat read and the learn path use.
"""

from __future__ import annotations

import pytest

from fake_imap import make_mail
from inbox_rig import rig as shared_rig
from inbox_rig import when
from june_server import importer
from june_server.inbox import learn
from june_server.inbox.redact import CODE, PASSWORD, redact, redact_all
from june_server.inbox.store import InboxStore
from june_server.memory import review
from june_server.memory.held import HeldFacts, held_path
from test_mail import add_account

# (text, the values that must be gone)
MASKED = [
    ("Your temporary password is: tango-61-lemon-zebra", ["tango-61-lemon-zebra"]),
    ('Your temporary password is: "tango-61-lemon-zebra"', ["tango-61-lemon-zebra"]),
    ("Your temporary password is “tango-61-lemon-zebra”", ["tango-61-lemon-zebra"]),
    ("Keep these backup codes safe: ABCD-EFGH-IJKL, 1234-5678-9012, QWER-TYUI-OPAS", ["ABCD-EFGH-IJKL", "1234-5678-9012", "QWER-TYUI-OPAS"]),
    ("您的验证码是 582913，10分钟内有效。", ["582913"]),
    ("Your code is 4 8 2 9 1 3 (also written 482 913).", ["4 8 2 9 1 3", "482 913"]),
    ("Ihr Passwort lautet Sonnenblume42", ["Sonnenblume42"]),
    ("Votre mot de passe est tournesol-42", ["tournesol-42"]),
    ("your new password is correct horse battery staple", ["correct", "horse", "battery", "staple"]),
    ("Ihr Bestätigungscode lautet 482913.", ["482913"]),
    ("Your password has been set to Sunflower-42 by the admin", ["Sunflower-42"]),
    ("Your password was changed to Sunflower-42", ["Sunflower-42"]),
    ("Su contraseña es girasol-42", ["girasol-42"]),
    ("La password è girasole-42", ["girasole-42"]),
    ("Sua senha é girassol-42", ["girassol-42"]),
    ("Ihr Kennwort ist Sonnenblume42", ["Sonnenblume42"]),
    ("Ihr Einmalpasswort lautet Sonnenblume42", ["Sonnenblume42"]),
    ("您的密码是：Sunflower42", ["Sunflower42"]),
    ("パスワードは Sunflower42 です", ["Sunflower42"]),
    ("パスワード：Sunflower42", ["Sunflower42"]),
    ("Your password - Sunflower-42", ["Sunflower-42"]),
    # the word on one line and the value on the next, or after a blank one
    ("Password\ntango-61-lemon-zebra\nThanks, Robin", ["tango-61-lemon-zebra"]),
    ("Your temporary password:\n\ntango-61-lemon-zebra\nThanks, Robin", ["tango-61-lemon-zebra"]),
    ("Username: robin\nPassword\nSunflower-42", ["Sunflower-42"]),
    # lists of codes: every one
    ("Recovery codes:\n\nA1B2-C3D4\nE5F6-G7H8\n1a2b3c4d5e 6f7g8h9i0j\n\nKeep them safe.", ["A1B2-C3D4", "E5F6-G7H8", "1a2b3c4d5e", "6f7g8h9i0j"]),
    ("Your recovery key is listed below:\n\nQWER-TYUI-OPAS-DFGH\n\nBye", ["QWER-TYUI-OPAS-DFGH"]),
    ("Backup codes: 12345678 87654321 11223344 55667788 99001122 33445566 77889900 12121212 34343434 56565656", ["12345678", "56565656", "99001122"]),
    ("Ihre Sicherungscodes: ABCD-EFGH-IJKL, 1234-5678-9012", ["ABCD-EFGH-IJKL", "1234-5678-9012"]),
    ("Vos codes de secours : ABCD-EFGH-IJKL 1234-5678-9012", ["ABCD-EFGH-IJKL", "1234-5678-9012"]),
    ("您的备份码：A1B2-C3D4 E5F6-G7H8", ["A1B2-C3D4", "E5F6-G7H8"]),
    # more codes, in more languages
    ("Dein Sicherheitscode: 482913", ["482913"]),
    ("Tu código de verificación es 482913", ["482913"]),
    ("Il tuo codice è 482913", ["482913"]),
    ("認証コードは 582913 です", ["582913"]),
    ("582913 是您的验证码", ["582913"]),
]

# Masked before, and still: what keeps working.
STILL_MASKED = [
    ("Your verification code is 482913", ["482913"]),
    ("Use code 729104 to sign in", ["729104"]),
    ("G-558213 is your Example verification code", ["558213"]),
    ("votre code de vérification est 391827", ["391827"]),
    ("password: Sunflower-42", ["Sunflower-42"]),
    ("Your password is tango-61", ["tango-61"]),
    ("The password is hunter2,", ["hunter2"]),
    ("Reset it at https://accounts.example.test/reset?token=Zq81mXc4TbR7vLp2Nw9HsKd3Fy6JgA5e", ["Zq81mXc4TbR7vLp2Nw9HsKd3Fy6JgA5e"]),
    ("Sign in: https://app.example.test/auth/magic/Xk3jY9Qw2LmN8pR5tV7zB1cD4fG", ["Xk3jY9Qw2LmN8pR5tV7zB1cD4fG"]),
    ("Token ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", ["A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"]),
    ("Key AKIA" + "IOSFODNN7EXAMPLE", ["IOSFODNN7EXAMPLE"]),
    ("Key sk-live-" + "A1b2C3d4E5f6G7h8I9j0K1l2", ["A1b2C3d4E5f6G7h8I9j0K1l2"]),
    ("Card 4242 4242 4242 4242, thanks", ["4242 4242 4242 4242"]),
]

# Words about secrets, and ordinary numbers: left as they are.
LEFT_ALONE = [
    "Reset your password from the settings page.",
    "Your password manager can fill this in.",
    "Use the password reset page if you forgot it.",
    "Your room is 1204. Use the side door.",
    "The door code is with reception on floor 2, room 1204.",
    "Keep these backup codes in a safe place, they are well-known to us.",
    "Dinner on 2026-12-05 at 19:30 with Robin",
    "Postal code: 94107 and ZIP code 94107",
    "Recovery of the old files starts Monday. The key point is that nothing is lost.",
]


@pytest.mark.parametrize("text, gone", MASKED + STILL_MASKED)
def test_secrets_are_masked_on_both_paths_and_masking_twice_changes_nothing(text, gone):
    for mask in (redact, redact_all, lambda t: importer.clean(t, 2000)):
        out = mask(text)
        for value in gone:
            assert value not in out, (mask, text, out)
    once = redact(text)
    assert redact(once) == once
    assert PASSWORD in once or CODE in once or "removed]" in once


@pytest.mark.parametrize("text", LEFT_ALONE)
def test_ordinary_words_are_left_alone(text):
    assert redact(text) == text


def test_every_code_in_a_list_is_a_mask_of_its_own():
    out = redact("Backup codes: " + " ".join(f"{n}{n}{n}{n}-{n}{n}{n}{n}" for n in range(10)))
    assert out.count(CODE) == 10


def test_the_rest_of_the_line_goes_and_the_next_line_stays():
    assert redact("Your password is: tango lemon zebra, change it\nSee you soon") == f"Your password is: {PASSWORD}\nSee you soon"
    assert redact("Password:\nOne two three\nSee you soon") == f"Password:\n{PASSWORD}\nSee you soon"


def test_a_code_written_twice_in_a_sentence_is_masked_twice_and_a_later_sentence_is_left():
    assert redact("Use code 482913. Your room is 1204.") == f"Use code {CODE}. Your room is 1204."
    assert redact("Your code is 482913 (or 482 913). Order 123456 shipped.") == f"Your code is {CODE} (or {CODE}). Order 123456 shipped."


def test_every_place_that_hands_text_on_masks_what_the_others_do():
    """The inbox's two redactors, the Messages reader, what chat reads and the learner give the model, a card, and the
    quotes in meeting notes: one set of rules, so one cannot fall behind the others."""
    from june_reader import messages as reader
    from june_server import meeting_notes
    from june_server.models import TranscriptSegment

    def quote(text):
        return meeting_notes._quote(text, TranscriptSegment(at_s=0, until_s=5, who="Robin", text=text))

    places = {
        "the inbox": redact_all,
        "the Messages reader": reader.clean,
        "the learner": learn.scrub,
        "the wiki": importer.take_out_secrets,
        "a meeting note's quote": quote,
    }
    for text, gone in MASKED + STILL_MASKED:
        for name, mask in places.items():
            masked = mask(text)
            for value in gone:
                assert value not in masked, (name, text, masked)


# --- facts that wait for the owner ----------------------------------------------------------------

_first_time = InboxStore.first_time


@pytest.fixture
def rig(shared_rig, monkeypatch):
    monkeypatch.setattr(InboxStore, "first_time", _first_time)
    return shared_rig


def held(rig) -> HeldFacts:
    return HeldFacts(held_path(rig.state.settings.server.data_dir / "mine"))


WORDS = [
    ("Your temporary password is: tango-61-lemon-zebra", "tango-61-lemon-zebra"),
    ("Keep these backup codes safe: ABCD-EFGH-IJKL, 1234-5678-9012", "ABCD-EFGH-IJKL"),
    ("您的验证码是 582913，10分钟内有效。", "582913"),
    ("Ihr Passwort lautet Sonnenblume42", "Sonnenblume42"),
]


def test_a_fact_made_from_a_mail_never_holds_what_the_mail_said_and_the_model_was_never_given_it(rig):
    box = rig.box = rig.mailbox()
    body = "Hello, here is what you asked for.\n" + "\n".join(text for text, _ in WORDS) + "\nAlso: dinner Saturday at Corner Cafe?"
    box.add("INBOX", when(days=2), make_mail("robin", "owner", "Saturday dinner?", body, when(days=2), "w1", name="Robin Vale"))
    rig.brain.when(
        "Saturday dinner",
        facts=[{"about": "Robin Vale", "kind": "person", "fact": f"Robin Vale sent this: {text}"} for text, _ in WORDS]
        + [{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale is a friend who booked Corner Cafe."}],
    )
    add_account(rig)
    rig.cycle()
    seen = " ".join(rig.brain.seen)
    waiting = review.waiting(rig.state.mine.store.pages(), held(rig).all())
    for _, value in WORDS:
        assert value not in seen, "the model"
        assert all(value not in item.fact.text for item in waiting), "the review list"
        assert all(value not in item["text"] for item in held(rig).all()), "the held file"
    assert any("Corner Cafe" in item.fact.text for item in waiting)  # what is not a secret is still there


def test_facts_held_under_the_old_rules_are_dropped_at_start_when_they_now_mask(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=2), make_mail("robin", "owner", "Saturday dinner?", "Free Saturday? I booked Corner Cafe.", when(days=2), "w2", name="Robin Vale"))
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale booked Corner Cafe for Saturday."}])
    add_account(rig)
    rig.cycle()
    kept = held(rig).all()
    assert len(kept) == 1
    old_way = [{**kept[0], "id": f"hld_old{n}", "text": text} for n, (text, _) in enumerate(WORDS)]  # written when these were let through
    rest = {**kept[0]}
    held(rig)._write([rest, *old_way])
    assert len(held(rig).all()) == 1 + len(WORDS)
    assert held(rig).drop_unsafe(lambda text: learn._clean_of_secrets(text) and importer.take_out_secrets(text) == text) == len(WORDS)
    assert [item["text"] for item in held(rig).all()] == [kept[0]["text"]]
    held(rig)._write([rest, *old_way])  # the old facts are there again, as on a server that has not started with the new rules yet
    rig.inbox._drop_unsafe_held()  # what the start does: the owner is told with a count, and nothing of the words
    assert [item["text"] for item in held(rig).all()] == [kept[0]["text"]]
    told = [item for item in rig.state.activity.page().items if "waiting for your review" in item.title]
    assert [item.title for item in told] == [f"Removed {len(WORDS)} facts waiting for your review"]
    assert not any(value in f"{item.title} {item.detail}" for item in told for _, value in WORDS)
    rig.inbox._drop_unsafe_held()  # and again at the next start: nothing more to drop, nothing more said
    assert len([i for i in rig.state.activity.page().items if "waiting for your review" in i.title]) == 1
