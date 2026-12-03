"""Account-takeover material, taken out of text that is handed on: mail and Messages, what the model reads of them,
what a card says, and the quotes in meeting notes.

``redact_all`` is the one function for that. The inbox (``inbox/``), the Messages reader (``june_reader``), what chat
reads give the model, the learner and the meeting notes all call it, so what one of them masks the others do too.
(``inbox/redact.py`` is the old place of this module and gives the same names.)

One small function, ``redact``. It masks, with its own three markers:

- one-time codes (2FA, verification, security codes, recovery codes) with ``[sign-in code removed]``;
- password-reset, magic sign-in and account-recovery links, and any link with a long opaque token,
  with ``[sign-in link removed]``;
- a password someone's message spells out ("temporary password: ...") with ``[password removed]``: after the word
  and whatever joins it to the secret ("is", ":", "has been set to", an opening quote) the rest of the line goes, not
  one word of it, and so does the next line when the word ends a line or stands alone on one.

Codes and passwords are read in the languages the owner's mail comes in (English, German, French, Spanish, Italian,
Portuguese, Chinese, Japanese). When in doubt it masks: a word masked by mistake costs the owner one tap to open the
mail, a secret that got through can't be taken back.

Then the full redactor (``june_server/redact.py``) goes over the rest, so card numbers, IBANs, API keys,
tokens and private keys go too, each with that module's own marker.

It is applied where text first comes in (``InboxStore.add``, so none is ever kept), again on what is
given to the model, on what the model answers (a fact that changes under it is dropped), and on the
words of a Today card. It would rather mask too much than too little: a date or an order number is
left alone, a "zip code 94110" is not.
"""

from __future__ import annotations

import re

from .redact import redact as _full
from .redact import scan as _scan

CODE = "[sign-in code removed]"
LINK = "[sign-in link removed]"
PASSWORD = "[password removed]"

_MARKERS = re.compile("(" + "|".join(re.escape(marker) for marker in (CODE, LINK, PASSWORD)) + ")")

_DIGITS = r"\d(?:[ -]?\d){3,9}(?!\d)"  # 4 to 10 digits, in groups ("482 913", "482-913")
_NOT_A_DATE = r"(?!\d{4}-\d{2}-\d{2}\b)"

# "Postal code", "ZIP code" and the like name a number that is no credential.
_NOT_A_LABEL = "".join(f"(?<!{label} )" for label in ("postal", "zip", "post", "area", "country", "dialing", "promo", "discount", "coupon", "tracking", "source", "product", "item", "colour", "color"))
# What follows a code in the same sentence ("... 4 8 2 9 1 3 (also written 482 913)"): more digit groups are the same code.
_SAME_SENTENCE = r"((?:[^\n.!?。！？]|\.(?!\s|$)){0,80})"
_MORE_DIGITS = re.compile(r"(?<![\w-])" + _NOT_A_DATE + _DIGITS)
# Words that join a label to its value: "code is", "Passwort lautet", "mot de passe est", "密码是", "has been set to".
_IS = r"(?:is|are|was|ist|sind|lautet|est|sont|es|è|é)"
# Codes with letters: "code is A7K2-9QXM"
_CODE_WORDS = re.compile(
    r"(?i)\b(" + _NOT_A_LABEL + r"code|passcode|otp|pin|recovery key|backup code)((?:\s*(?:" + _IS + r"|:|=)(?!\w)\s*){1,3})([A-Z0-9]{3,10}(?:-[A-Z0-9]{3,10})*)\b" + _SAME_SENTENCE
)

# More names for a code: German compounds, Italian and Spanish, and the Chinese and Japanese ones (no word edge there).
_GERMAN_CODE = (
    r"(?:bestätigungs|bestaetigungs|verifizierungs|verifikations|sicherheits|einmal|zugangs|anmelde|login|aktivierungs|freischalt"
    r"|authentifizierungs|wiederherstellungs|sicherungs|entsperr|registrierungs|sms-?)(?:code|kode)"
)
_OTHER_CODE = r"(?:codice|c[oó]digo|codigo)"
_CJK_CODE = (
    "验证码|驗證碼|校验码|校驗碼|动态码|動態碼|安全码|安全碼|确认码|確認碼|认证码|認證碼|验证代码|驗證代碼|短信码|短信验证码|"
    "認証コード|認証番号|確認コード|確認番号|暗証番号|セキュリティコード|ワンタイムパスワード|ワンタイムコード"
)
_CJK_AFTER = re.compile(r"(" + _CJK_CODE + r")([^\d。！？\n]{0,20}?)(?<![\d-])(" + _DIGITS + r")")
_CJK_BEFORE = re.compile(r"(?<![\w-])" + _DIGITS + r"(?=[^\n。]{0,15}?(?:" + _CJK_CODE + r"))")

# "verification code: 482913", "your code is G-482913", "PIN 4829", and a code on the next line. Between the word
# and the digits there are at most 40 characters of one phrase: no sentence end (a full stop inside "example.test"
# is not one), nothing from a marker, and numbers only as part of how long the code lasts ("valid for 10 minutes")
# or of a name ("app2.example.test", "1Password"): not an option number, a floor or an order number.
_GAP = (
    r"(?:(?>"  # atomic: the first way an element matches is the only one tried, so a bad text can't make the match backtrack
    r"\d{1,3}\s?(?:minutes?|mins?|seconds?|secs?|hours?|hrs?|days?)\b"  # how long it lasts
    r"|(?<=[A-Za-z.-])\d{1,3}(?!\d)"  # a number inside a name: app2, x1.example
    r"|(?<![A-Za-z.-])\d{1,3}(?=[A-Za-z])"  # a name that starts with one: 1Password
    r"|\.(?!\s|$)"  # a full stop that is not a sentence end
    r"|[^\d.!?\[\]]"  # anything else but a number, a sentence end or a marker
    r")){0,40}?"
)
_CODE_AFTER = re.compile(
    r"(?i)(\b(?:" + _NOT_A_LABEL + r"code|passcode|pin|otp|verification|one[- ]time|" + _GERMAN_CODE + "|" + _OTHER_CODE + r")\b" + _GAP + r")(?:[A-Z]-)?" + _NOT_A_DATE + r"(" + _DIGITS + r")" + _SAME_SENTENCE
)
# "482913 is your verification code", "G-482913 is your Google code"
_CODE_BEFORE = re.compile(
    r"(?i)(?:\b[A-Z]-)?" + _NOT_A_DATE + r"\b" + _DIGITS + r"(?=[^\n]{0,30}\b(?:is|as)\b[^\n]{0,25}\b(?:code|passcode|pin|otp|verification)\b)"
)
# A password: the word (English, German compounds, French, Spanish, Portuguese, Dutch, Chinese, Japanese), then what joins it to
# the value, then the rest of the line. "password-protected" and "Reset your password from the settings" join nothing.
_PASSWORD_WORD = (
    r"(?:(?<!\w)(?:[\wäöüß]*(?:passwort|kennwort)|passwords?|passphrases?|mots? de passe|contrase[ñn]as?|senhas?|wachtwoord(?:en)?)(?!\w)"
    r"|密码|密碼|口令|パスワード)"
)
_JOIN = (
    r"(?:[ \t]*(?:(?<!\w)(?:" + _IS + r"|set to|(?:has |have )?been (?:set|changed|reset|updated) to|(?:changed|reset|updated) to|now)(?!\w)"
    r"|[:：=]|(?<=\s)[-–—]+|是|为|為|は|を)[ \t]*)+"
)
_PASSWORD = re.compile(r"(?i)(" + _PASSWORD_WORD + _JOIN + r")([^\r\n。！？]*)")
# The value on the next line: the word ends a line after something that joins it ("Your password:"), or stands alone on one.
_LABEL_WORDS = r"(?:(?:your|the|new|temporary|temp|initial|one[- ]time|wi-?fi|account|login|ihr|ihre|votre|su|tu)\s+)*"
_PASSWORD_NEXT = re.compile(
    r"(?im)^(?P<head>(?:[^\r\n]*?" + _PASSWORD_WORD + _JOIN + r"|[ \t>*•·-]*" + _LABEL_WORDS + _PASSWORD_WORD + r"[ \t:：]*)[ \t]*)$"
    r"(?P<gap>(?:[ \t]*\r?\n)+)(?P<next>[ \t]*[^\r\n]*\S[^\r\n]*)"
)

# Backup and recovery codes: every code-shaped token up to the next blank line is one, so a list of ten is ten masks.
_BACKUP_WORD = re.compile(
    r"(?i)(?<!\w)(?:(?:backup|back-up|recovery|rescue|emergency|reserve)[- ]?(?:codes?|keys?)"
    r"|(?:sicherungs|wiederherstellungs|notfall|backup-?)(?:codes?|kodes?|schlüssel)"
    r"|codes? de (?:récupération|recuperation|secours|sauvegarde)|clés? de récupération|clé de récupération"
    r"|c[oó]digos? de (?:recuperaci[oó]n|respaldo|recupera[cç][aã]o|seguridad)|clave de recuperaci[oó]n"
    r"|codici di (?:ripristino|backup|recupero))(?!\w)"
    r"|备份码|備份碼|备份代码|恢复码|恢復碼|恢复密钥|バックアップコード|リカバリーコード|リカバリーキー|回復コード|復旧コード"
)
_BACKUP_TOKEN = re.compile(r"(?<![\w.@/-])(?:[A-Za-z0-9]{3,}(?:-[A-Za-z0-9]{2,})+|(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{3,})(?![\w@-])")
_BLANK_LINE = re.compile(r"\n[ \t\r]*\n")
_MOST_BACKUP = 3000  # how far past the word a list of codes is looked for
_TOTP = re.compile(r"(?i)otpauth://\S+")

_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"'\])]+")
_LINK_WORDS = re.compile(
    r"reset|recover|forgot|magic|passwordless|sign-?in|log-?in|login|verif|confirm|activate|unlock|auth|token|otp|2fa|"
    r"one-?time|session|sso|invite|claim|secure|password|credential|key=|sig=|code=",
    re.IGNORECASE,
)
_OPAQUE = re.compile(r"[A-Za-z0-9_~-]{24,}")  # a long token in a path or query


def _link(match: re.Match) -> str:
    url = match.group(0)
    trail = ""
    while url and url[-1] in ".,;:!?":
        url, trail = url[:-1], url[-1] + trail
    rest = url.split("://", 1)[1]
    return (LINK if _LINK_WORDS.search(rest) or _OPAQUE.search(rest) else url) + trail


def _code_words(match: re.Match) -> str:
    # "code is Monday" is not a code: it has to hold a digit
    if not any(c.isdigit() for c in match.group(3)):
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}{CODE}" + _MORE_DIGITS.sub(CODE, match.group(4))


def _after(match: re.Match) -> str:
    """A code after its word, and any more digit groups in the same sentence ("also written 482 913")."""
    return match.group(1) + CODE + _MORE_DIGITS.sub(CODE, match.group(3))


def _password(match: re.Match) -> str:
    rest = match.group(2).strip()
    return match.group(0) if not rest or rest.startswith("[") else match.group(1) + PASSWORD  # nothing there, or already masked


def _password_next(match: re.Match) -> str:
    return match.group(0) if match.group("next").lstrip().startswith("[") else match.group("head") + match.group("gap") + PASSWORD


def _backup_token(match: re.Match) -> str:
    token = match.group(0)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
        return token  # a date
    if any(c.isdigit() for c in token) or token.isupper() or token.count("-") >= 2:
        return CODE  # "ABCD-EFGH-IJKL", "a1b2c-3d4e5", "482913". Not "well-known" or "safe".
    return token


def _backup_codes(text: str) -> str:
    """Every code-shaped token after "backup codes", "recovery key" and the like, up to the next blank line. A word that
    only heads a list ("Backup codes:") reaches on to the paragraph under it."""
    out, done = [], 0
    for word in _BACKUP_WORD.finditer(text):
        if word.start() < done:
            continue
        start = word.end()
        line = text[start : text.find("\n", start) if "\n" in text[start:] else len(text)]
        end = _paragraph_end(text, start)
        if not re.search(r"\w", line):
            end = _paragraph_end(text, _skip_blank(text, start))  # the word is all there is on its line
        for _ in range(2):  # "...listed below:", a blank line, and then the codes
            if not text[start:end].rstrip().endswith((":", "：")) or end >= len(text):
                break
            end = _paragraph_end(text, _skip_blank(text, end))
        end = min(end, start + _MOST_BACKUP)
        out.append(text[done:start])
        out.append(_apart(text[start:end], lambda piece: _BACKUP_TOKEN.sub(_backup_token, piece)))
        done = end
    out.append(text[done:])
    return "".join(out)


def _skip_blank(text: str, at: int) -> int:
    """The start of the next line that has something on it."""
    match = re.compile(r"\s*").match(text, text.find("\n", at) if "\n" in text[at:] else len(text))
    return match.end() if match else at


def _paragraph_end(text: str, at: int) -> int:
    blank = _BLANK_LINE.search(text, at)
    return blank.start() if blank else len(text)


def redact(text: str) -> str:
    """The text with codes, sign-in and recovery links, and spelled-out passwords masked, and then everything
    else the full redactor knows (card numbers, keys, tokens)."""
    if not text:
        return text
    text = _TOTP.sub(LINK, text)
    text = _URL.sub(_link, text)
    text = _PASSWORD.sub(_password, text)
    text = _PASSWORD_NEXT.sub(_password_next, text)
    text = _backup_codes(text)
    text = _CODE_WORDS.sub(_code_words, text)
    text = _CODE_AFTER.sub(_after, text)
    text = _CJK_AFTER.sub(lambda m: m.group(1) + m.group(2) + CODE, text)
    text = _CODE_BEFORE.sub(CODE, text)
    text = _CJK_BEFORE.sub(CODE, text)
    return _apart(text, _rest)


def redact_all(text: str) -> str:
    """``redact``, and then the full redactor's one-time code rule over the rest too. For text that goes into the wiki,
    where a masked "room 1204" costs less than a code that got through."""
    return _apart(redact(text), _full)


def _apart(text: str, mask) -> str:
    """``mask`` applied to what lies between this module's own markers, never to a marker: the full redactor would read
    "password: [password removed]" as a password again."""
    return "".join(piece if n % 2 else mask(piece) for n, piece in enumerate(_MARKERS.split(text)))


_LONG_RUN = re.compile(r"\S{1500,}")  # no word, address or key is this long: it is a blob (an inline image, a pasted dump)


def _rest(piece: str) -> str:
    """The full redactor's work on a piece, except its one-time code rule: codes in mail are this module's call (its
    rules are tuned to mail and texts, and leave "the door code is with reception, room 1204" alone)."""
    # A long run with no space in it is taken out first: the full redactor's time grows with the square of such a run.
    piece = _LONG_RUN.sub("[long text removed]", piece)
    found = _scan(piece)
    return piece if set(found.kinds) <= {"otp"} else found.text
