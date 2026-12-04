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
    # a qualifier between the word and its value, in several languages
    ("Mot de passe temporaire : tournesol-42", ["tournesol-42"]),
    ("Contraseña temporal: girasol-42", ["girasol-42"]),
    ("Passwort (temporär): Sonnenblume42", ["Sonnenblume42"]),
    ("La password temporanea è girasole-42", ["girasole-42"]),
    ("Senha temporária: girassol-42", ["girassol-42"]),
    ("Uw wachtwoord is zonnebloem-42", ["zonnebloem-42"]),
    ("Twoje hasło jest slonecznik42", ["slonecznik42"]),
    # other scripts
    ("Ваш пароль: Подсолнух-42", ["Подсолнух-42"]),
    ("Ваш код подтверждения: 582913", ["582913"]),
    ("Резервные коды: ABCD-EFGH-IJKL, 1234-5678-9012", ["ABCD-EFGH-IJKL", "1234-5678-9012"]),
    ("비밀번호는 Sunflower42 입니다", ["Sunflower42"]),
    ("인증번호는 582913 입니다", ["582913"]),
    ("كلمة المرور هي Sunflower42", ["Sunflower42"]),
    ("رمز التحقق: 582913", ["582913"]),
    ("Uw verificatiecode is 482913", ["482913"]),
    # the value before the word
    ("tango-61-lemon is your new password", ["tango-61-lemon"]),
    ("Use Sunflower-42 as your password.", ["Sunflower-42"]),
    ("pw: hunter2x", ["hunter2x"]),
    # words between the word and its value; credentials and the like; a pass with a colon
    ("Your password for the portal is tango-61-lemon", ["tango-61-lemon"]),
    ("Login: sam.example / pass: Sunflower-42", ["Sunflower-42"]),
    ("Your credentials are sam.example / Sunflower-42", ["Sunflower-42"]),
    ("Das Passwort für Ihr Konto lautet Sonnenblume42", ["Sonnenblume42"]),
    ("The password to the Wi-Fi is Sunflower-42", ["Sunflower-42"]),
    ("Here is the password you asked for: Sunflower-42", ["Sunflower-42"]),
    ("Your login details: robin / Sunflower-42", ["Sunflower-42"]),
    ("Password for the portal: Sunflower-42", ["Sunflower-42"]),
    ("Şifreniz: Sunflower42", ["Sunflower42"]),
    ("كلمة المرور المؤقتة: Sunflower42", ["Sunflower42"]),
    ("Doğrulama kodunuz: 482913", ["482913"]),
    ("Din verifieringskod är 482913", ["482913"]),
    ("Engångskod: 482913", ["482913"]),
    # a code given with a verb, and a link that carries one
    ("Enter 482913 to verify your account.", ["482913"]),
    ("Use 482913 to confirm your sign-in.", ["482913"]),
    ("Click https://example.test/v?c=482913 or enter 482913 manually", ["482913"]),
    ("Gebruik 482913 als bevestigingscode", ["482913"]),
    # a recovery phrase with a label word
    ("Your recovery phrase is: apple river stone cloud mango table violin water pepper ocean bridge candle", ["river stone", "pepper ocean"]),
    # a value in brackets is a value
    ("Your password is: [Sunflower-42]", ["Sunflower-42"]),
    ("Your password:\n[Sunflower-42]", ["Sunflower-42"]),
    ("[Sunflower-42] is your new password", ["Sunflower-42"]),
    ("Code: [482913]", ["482913"]),
    # a value that wraps over two lines is one value
    ("Your password is correct horse battery\nstaple orchard sunrise\n\nSee you soon", ["staple", "sunrise", "horse"]),
    ("Password:\ncorrect horse battery\nstaple orchard sunrise\n\nSee you soon", ["staple", "sunrise", "horse"]),
    # lists and tables of codes: blank lines between items, cells, numbering, pipes
    ("Backup codes\n\nA1B2-C3D4\n\nE5F6-G7H8\n\n1234-5678\n\nKeep them safe.", ["A1B2-C3D4", "E5F6-G7H8", "1234-5678"]),
    ("Recovery codes\n\n1.\n\nA1B2-C3D4\n\n2.\n\nE5F6-G7H8\n\nBye", ["A1B2-C3D4", "E5F6-G7H8"]),
    ("Backup codes | A1B2-C3D4 | E5F6-G7H8 | 1234-5678", ["A1B2-C3D4", "E5F6-G7H8", "1234-5678"]),
    ("Recovery key\n\nQWER-TYUI-OPAS-DFGH\n\nBye", ["QWER-TYUI-OPAS-DFGH"]),
    ("Your backup codes are listed below:\n\n- A1B2-C3D4\n- E5F6-G7H8\n\n- 1234-5678\n\nStore them well.", ["A1B2-C3D4", "E5F6-G7H8", "1234-5678"]),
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
    "How to change your password to something stronger",
    "The password manager is great",
    "A boarding pass is attached, and you may pass the test.",
    "That is your password manager's job.",
    "It is the password policy that changed.",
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


def test_the_rest_of_the_paragraph_goes_and_the_next_paragraph_stays():
    assert redact("Your password is: tango lemon zebra, change it\nSee you soon") == f"Your password is: {PASSWORD}"
    assert redact("Your password is: tango lemon zebra\n\nSee you soon") == f"Your password is: {PASSWORD}\n\nSee you soon"
    assert redact("Password:\nOne two three\n\nSee you soon") == f"Password:\n{PASSWORD}\n\nSee you soon"


def test_a_list_of_codes_ends_at_the_first_paragraph_that_is_something_else():
    out = redact("Backup codes:\n\nA1B2-C3D4\n\nE5F6-G7H8\n\nKeep these safe, and 1234 is a number.")
    assert out == f"Backup codes:\n\n{CODE}\n\n{CODE}\n\nKeep these safe, and 1234 is a number."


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


# --- what one text may cost ---------------------------------------------------------------------------------------------

TRIGGERS = [
    "password", "password is", "password:", "password\n", "Password is:", "your temporary password is ", "Passwort lautet", "密码是", "パスワードは",
    "비밀번호는", "пароль:", "code", "code is", "code is 1234", "the code ", "code 7731", "7731 is", "7731 is the", "482913 is your", "4 8 2 9",
    "verification code is", "Use code", "pin", "otp:", "backup codes:", "recovery key", "backup codes:\n", "backup codes\n\n", "Backup codes: A1B2-C3D4",
    "验证码", "验证码是", "582913 是", "Ihr Bestätigungscode lautet", "인증번호는", "https://example.test/reset?token=", "key=", "password hunter2 ",
    "password ", "set to ", "has been set to ", "Recovery codes\n\n", "Backup codes\n\nA1B2-C3D4\n\n", "tango-61 is your",
    "pass:", "your pass:", "Use ", "Use 482913 to confirm ", "Your code is ", "Code: [ ", "password will be ", "password for the portal, as you asked, is ",
    "Your code:\n\n4,\n", "https://example.test/v?id=", "mnemonic: ", "Your password is below:\n\n", "Your password was reset. Use ", "Netflix pass: ",
    "Set the password to ", "Enter 482913 to ",
]
FILLERS = [
    " ", "\t", ".", "a", "1 ", "-", "\n", " \n", "\n ", "\r\n", "\u00a0", "\n\n", "A1B2-C3D4\n\n",
    "su\n", "the\n", "new\n", "your\n", "password\n", "Password:\n", "code\n", "4\n\n",  # lines that are only one of the words a rule knows
]


def grows_with_the_square(mask, trigger: str, filler: str) -> bool:
    """Whether ``mask`` takes about four times as long on a run twice as long (a square), judged on the shorter of two tries each
    so a busy machine doesn't decide it. A rule that is linear takes twice as long, and never more than a few seconds."""
    import time

    def took(size: int) -> float:
        text = trigger + filler * (size // len(filler))
        best = 99.0
        for _ in range(2):
            started = time.perf_counter()
            mask(text)
            best = min(best, time.perf_counter() - started)
        return best

    half, whole = took(10_000), took(20_000)
    return whole > 5 or whole > 3.2 * half + 0.3


@pytest.mark.timeout(600)
def test_no_rule_takes_long_on_a_long_run_of_spaces_dots_or_one_letter():
    """Each rule, after each of its trigger words, with 20,000 characters of the same few things: no rule's time grows with
    the square of such a run."""
    from june_server import redact as base
    from june_server import redact_text as rt

    slow = [
        (name, trigger, filler)
        for trigger in TRIGGERS
        for filler in FILLERS
        for name, mask in (("redact_all", rt._redact_all), ("full", base.redact))
        if grows_with_the_square(mask, trigger, filler)
    ]
    assert not slow, slow


@pytest.mark.timeout(300)
def test_no_pattern_in_the_module_takes_long_on_a_long_run_by_itself():
    import re

    from june_server import redact_text as rt

    slow = [
        (name, filler)
        for name, pattern in vars(rt).items()
        if isinstance(pattern, re.Pattern)
        for filler in FILLERS
        if grows_with_the_square(lambda text, pattern=pattern: pattern.sub("x", text), "", filler)
    ]
    assert not slow, slow


def test_a_text_that_cannot_be_checked_in_time_is_withheld_whole_and_the_next_one_is_checked(monkeypatch):
    from june_server import redact_text as rt

    text = "Hello. Your password is hunter2 today. " * 200  # past INLINE
    assert len(text) > rt.INLINE
    assert rt.redact_all(text).count(PASSWORD) >= 1  # checked in the helper: masked
    monkeypatch.setattr(rt, "BUDGET", 0.0001)
    assert rt.redact_all(text) == rt.WITHHELD  # no time: not passed on
    assert rt.redact(text) == rt.WITHHELD
    monkeypatch.undo()
    assert "hunter2" not in rt.redact_all(text)  # a new helper takes the next one


def test_without_a_helper_a_long_text_is_withheld_and_a_short_one_still_masked(monkeypatch):
    from june_server import redact_text as rt

    def no_helper(self):
        raise OSError("no helper")

    monkeypatch.setattr(rt._Helper, "_start", no_helper)
    monkeypatch.setattr(rt._helper, "_proc", None)
    long_text = "Your password is hunter2. " * 1000  # past what is masked without a helper
    assert len(long_text) > rt._BIG_FALLBACK
    assert rt.redact_all(long_text) == rt.WITHHELD
    middle = "Your password is hunter2. " * 100  # past INLINE, under the limit
    assert "hunter2" not in rt.redact_all(middle)


def test_the_server_keeps_running_while_a_long_text_is_checked():
    import asyncio
    import time

    from june_server import redact_text as rt

    big = "Your code is 1234 and your password is hunter2. " * 2000  # about 100,000 characters

    async def go():
        gaps, running = [], True

        async def tick():
            last = time.perf_counter()
            while running:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        ticker = asyncio.create_task(tick())
        masked = await asyncio.to_thread(rt.redact_all, big)
        running = False
        await ticker
        return masked, max(gaps)

    masked, longest = asyncio.run(go())
    assert masked == rt.WITHHELD or "hunter2" not in masked
    assert longest < 0.4, longest  # the loop was never held up for long: the checking was elsewhere


def test_the_cells_of_a_table_are_not_one_word_and_a_code_split_over_cells_is_masked():
    from june_server.inbox.mailparse import html_text

    table = "<table><tr><td>Password</td><td>tango-61-lemon</td></tr><tr><td>Code</td><td>482913</td></tr></table><p>Thanks</p>"
    text = html_text(table)
    assert "Password tango-61-lemon" in " ".join(text.split())  # the cells are not glued into "Passwordtango-61-lemon"
    masked = redact(text)
    assert "tango-61-lemon" not in masked and "482913" not in masked
    digits = redact("Your code:\n\n4\n\n8\n\n2\n\n9\n\n1\n\n3\n\nThanks")
    assert not any(c.isdigit() for c in digits) and "Thanks" in digits


def test_a_mask_is_not_read_as_a_password_by_the_next_redactor():
    from june_server.redact import fence

    said = f"Password is: {PASSWORD}"
    assert PASSWORD in fence(said, "memory") and "[password [password" not in fence(said, "memory")
