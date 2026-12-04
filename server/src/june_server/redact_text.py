"""Account-takeover material, taken out of text that is handed on: mail and Messages, what the model reads of them,
what a card says, what memory recalls to the model and the notes of a meeting.

``redact_all`` is the one function for that. The inbox (``inbox/``), the Messages reader (``june_reader``), what chat
reads give the model, the learner, memory recall and the meeting notes all call it, so what one of them masks the others
do too. (``inbox/redact.py`` is the old place of this module and gives the same names.)

It masks, with its own three markers:

- one-time codes (2FA, verification, security codes) with ``[sign-in code removed]``;
- backup and recovery codes, every one of a list, also a list that is a table or has blank lines between its items;
- password-reset, magic sign-in and account-recovery links, and any link with a long opaque token,
  with ``[sign-in link removed]``;
- a password someone's message spells out ("temporary password: ...") with ``[password removed]``: after the word
  and whatever joins it to the secret ("is", ":", "has been set to", an opening quote) the rest of the paragraph goes,
  not one word of it, and so does the next paragraph's first lines when the word ends a line or stands alone on one.

What it looks for is in the tables at the top (``PASSWORDS``, ``CODES``, ``BACKUPS``, ``JOINERS``): one row per language,
so the next wording is a row, not a new pattern. It would rather mask too much than too little: a word masked by mistake
costs the owner one tap to open the mail, a secret that got through can't be taken back. What it can't decide from the
shape of the text it leaves (a code with no word around it that says it is one).

Then the full redactor (``june_server/redact.py``) goes over the rest, so card numbers, IBANs, API keys,
tokens and private keys go too, each with that module's own marker.

It is applied where text first comes in (``InboxStore.add``, so none is ever kept), again on what is
given to the model, on what the model answers (a fact that changes under it is dropped), and on the
words of a Today card.

**What one text may cost.** Every pattern here is written so that no part of it can match the same characters two ways,
and runs of spaces are folded to one first. As a second line, a text longer than ``INLINE`` characters is masked in a
small helper process with a time budget (``BUDGET``). A text it can't check in time is withheld whole
(``WITHHELD``), never passed on and never left to stall the server: the helper is killed, not waited for. Nothing
here needs more than the standard library (the Messages reader runs with nothing else).
"""

from __future__ import annotations

import logging
import os
import re
import select
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from .redact import NOTICE_VALUES
from .redact import redact as _full
from .redact import scan as _scan

log = logging.getLogger("june.redact")

CODE = "[sign-in code removed]"
LINK = "[sign-in link removed]"
PASSWORD = "[password removed]"
WITHHELD = "[message withheld: too long to check]"

_OWN_MARKERS = ("[sign-in code removed]", "[sign-in link removed]", "[password removed]")
_MARKERS = re.compile("(" + "|".join(re.escape(marker) for marker in (CODE, LINK, PASSWORD)) + ")")

INLINE = 1500  # characters: a text this short is masked right here, its worst case is small whatever the patterns do
BUDGET = 2.0  # seconds a longer text may take in the helper before it is withheld
MOST_TEXT = 100_000  # characters looked at; what is past that is dropped, as the full redactor does
_BIG_FALLBACK = 20_000  # without a helper process, a text longer than this is withheld rather than masked here

# --- what it looks for: one row per language ---------------------------------------------------------------------------
#
# Words in scripts that keep spaces between words are matched as whole words. Chinese, Japanese and Korean have no
# spaces, so theirs are matched anywhere (and a Korean particle may sit right behind the word).

# What a password is called.
PASSWORDS = (
    r"passwords?|passphrases?|passwd|pwd|pw|credentials?|login details|login information|log-in details|sign-in details",  # English
    r"[\wäöüß]*(?:passwort|kennwort)(?:e|er|s)?|zugangsdaten|anmeldedaten",  # German, and its compounds (Einmalpasswort)
    r"mots? de passe|identifiants?",  # French
    r"contrase[ñn]as?|clave de acceso",  # Spanish
    r"senhas?",  # Portuguese
    r"parola d'ordine",  # Italian (it also says "password")
    r"wachtwoord(?:en)?",  # Dutch
    r"hasł[oa]",  # Polish
    r"пароль|пароли|пароля|парол[ьяю]",  # Russian
    r"lösenord(?:et)?",  # Swedish
    r"şifre\w{0,8}|parola\w{0,6}",  # Turkish (it adds the owner: Şifreniz)
    r"كلمة (?:المرور|السر)|كلمة مرور",  # Arabic
)
PASSWORDS_NO_SPACES = ("密码", "密碼", "口令", "パスワード", "비밀번호", "암호")  # Chinese, Japanese, Korean

# What may sit between the word and its value: "Passwort (temporär):", "mot de passe temporaire est", "tijdelijk".
QUALIFIERS = (
    r"temporary|temp|initial|new|one[- ]time|current|default|wifi|wi-fi",
    r"temporaire|provisoire|nouveau|initial",
    r"temporal|inicial|nuevo|provisional",
    r"tempor[áa]ria|inicial|novo|tempor[áa]rio",
    r"temporanea|iniziale|nuova|provvisoria",
    r"tempor[äa]r|vorl[äa]ufig|neu|einmalig|initial",
    r"tijdelijk|nieuw|eenmalig",
    r"tymczasowe|nowe|jednorazowe",
    r"временный|начальный|новый|одноразовый",
    r"tillfälligt|nytt|engångs",
    r"geçici|yeni",
    r"المؤقتة|المؤقت|الجديدة|مؤقتة|مؤقت|جديدة|الخاصة بك|الخاص بك",
)

# What a one-time code is called, when digits follow it ("verification code is 482913", "Ihr Bestätigungscode lautet 482913").
CODES = (
    r"code|passcode|pin|otp|verification|one[- ]time|2fa|mfa",  # English (a postal code, an error code... are not, see _OTHER_CODES)
    r"(?:bestätigungs|bestaetigungs|verifizierungs|verifikations|sicherheits|einmal|zugangs|anmelde|login|aktivierungs|freischalt"
    r"|authentifizierungs|wiederherstellungs|sicherungs|entsperr|registrierungs|sms-?)(?:code|kode)",  # German compounds
    r"codice|c[oó]digo|codigo|kod\w{0,5}|kode|код",  # Italian, Spanish, Portuguese, Polish, Turkish, Scandinavian, Russian
    r"(?:verifierings|engångs|säkerhets|bekräftelse|inloggnings)kod\w{0,3}",  # Swedish
    r"(?:verificatie|bevestigings|beveiligings|eenmalige)code",  # Dutch
    r"رمز(?: التحقق| الأمان| التأكيد)?",  # Arabic
)
CODES_NO_SPACES = (
    "验证码|驗證碼|校验码|校驗碼|动态码|動態碼|安全码|安全碼|确认码|確認碼|认证码|認證碼|验证代码|驗證代碼|短信码|短信验证码|"
    "認証コード|認証番号|確認コード|確認番号|暗証番号|セキュリティコード|ワンタイムパスワード|ワンタイムコード|"
    "인증번호|인증 ?코드|확인 ?코드|보안 ?코드|인증 ?번호|일회용 ?비밀번호"
)

# What a list of backup or recovery codes is called.
BACKUPS = (
    r"(?:backup|back-up|recovery|rescue|emergency|reserve|reset)[- ]?(?:codes?|keys?)",  # English
    r"(?:sicherungs|wiederherstellungs|notfall|backup-?|ersatz)(?:codes?|kodes?|schlüssel)",  # German
    r"codes? de (?:récupération|recuperation|secours|sauvegarde)|clés? de récupération",  # French
    r"c[oó]digos? de (?:recuperaci[oó]n|respaldo|recupera[cç][aã]o|seguridad|emergencia)|clave de recuperaci[oó]n",  # Spanish, Portuguese
    r"codici di (?:ripristino|backup|recupero)",  # Italian
    r"herstelcodes?|back-?upcodes?|noodcodes?",  # Dutch
    r"резервные коды|коды восстановления|резервный код|код восстановления",  # Russian
    r"رموز (?:الاسترداد|الاستعادة|النسخ الاحتياطي)|رمز الاسترداد",  # Arabic
    r"kody (?:zapasowe|odzyskiwania)|kod odzyskiwania",  # Polish
)
BACKUPS_NO_SPACES = (
    "备份码|備份碼|备份代码|恢复码|恢復碼|恢复密钥|バックアップコード|リカバリーコード|リカバリーキー|回復コード|復旧コード|"
    "백업 ?코드|복구 ?코드|복구 ?키"
)

# Words that join a label to its value: "code is", "Passwort lautet", "mot de passe est", "密码是", "has been set to".
JOINERS = (
    r"is|are|was|were|ist|sind|war|lautet|lauten|est|sont|était|es|son|era|é|são|eram|è|sono|zijn|jest|są|är|это|является|هو|هي",
    r"(?:has |have )?been (?:set|changed|reset|updated) to|(?:set|changed|reset|updated) to|equals?",
    r"now|jetzt|maintenant|ahora|agora|ora|nu|teraz|сейчас",
    r"(?:will|shall|should|would|must|can|could|may|might)(?: always| then| also)? be|is going to be|(?:will|can|may) become|becomes",  # future and modal forms
    r"wird sein|sera|será|sarà|zal zijn",
)
JOINERS_NO_SPACES = "是|为|為|は|を|이|가|은|는|입니다"

# --- shared pieces ----------------------------------------------------------------------------------------------------

_DIGITS = r"\d(?:[ _-]?\d){3,9}(?!\d)"  # 4 to 10 digits, in groups ("482 913", "482-913", "482_913")
_NOT_A_DATE = r"(?!\d{4}-\d{2}-\d{2}\b)"

# "Postal code", "ZIP code" and the like name a number that is no credential.
_NOT_A_LABEL = "".join(
    f"(?<!{label} )"
    for label in ("postal", "zip", "post", "area", "country", "dialing", "promo", "discount", "coupon", "tracking", "source", "product", "item", "colour", "color")
)
# What follows a code in the same sentence ("... 4 8 2 9 1 3 (also written 482 913)"): more digit groups are the same code.
_SAME_SENTENCE = r"((?:[^\n.!?。！？]|\.(?!\s|$)){0,80})"
_MORE_DIGITS = re.compile(r"(?<![\w-])" + _NOT_A_DATE + _DIGITS)

_WORDS = "|".join(PASSWORDS)
_SPACED = r"(?<!\w)(?:" + _WORDS + r")(?!\w)"
_PASSWORD_WORD = r"(?:" + _SPACED + "|" + "|".join(PASSWORDS_NO_SPACES) + r")"
_PREPS = r"for|to|of|on|at|with|von|für|fur|zu|zum|zur|pour|de|du|para|per|di|voor|van|dla|do|för|для|от"
_PHRASE = (  # "password for the portal is", "Passwort für Ihr Konto lautet", "the password you asked for:"
    r"(?:[ \t]+(?:" + _PREPS + r")(?:[ \t]+[^\s:=]{1,40}){1,8}?|[ \t]+(?:you|i|we)[ \t]+(?:asked|requested|wanted|needed|need)[ \t]+for)?"
    r"(?:[ \t]*,[^,:=\n]{1,40},)?"  # a short aside between commas
)
_QUALIFIER = r"(?:[ \t]+(?:" + "|".join(QUALIFIERS) + r")(?!\w)|[ \t]*\([^)\n]{1,40}\))?"  # "temporary", "(temporary)"
_IS = r"(?:" + "|".join(JOINERS[:1]) + r")"
# The joiners, each one a non-space token with the spaces after it, so no space can be matched two ways (the run of spaces
# in front belongs to the first alternative only).
_JOIN = (
    r"[ \t]*(?:(?:(?<!\w)(?:" + "|".join(JOINERS) + r")(?!\w)|[:：=→]|(?<=\s)[-–—]+|" + JOINERS_NO_SPACES + r")[ \t]*)+"
)

# A paragraph's rest: up to a blank line (so a value wrapped over two lines is one), or a full stop of the Chinese or Japanese kind.
_TO_PARAGRAPH_END = r"(?:[^\r\n。！？]|\r?\n(?![ \t]*(?:\r?\n|$)))*"

# --- codes ------------------------------------------------------------------------------------------------------------

# Codes with letters: "code is A7K2-9QXM"
_CODE_WORDS = re.compile(
    r"(?i)\b(" + _NOT_A_LABEL + r"code|passcode|otp|pin|recovery key|backup code)(\s*(?:(?:" + _IS + r"|:|=)(?!\w)\s*){1,3})"
    r"([A-Z0-9]{3,24}(?:-[A-Z0-9]{3,24})*)\b" + _SAME_SENTENCE
)

_CODE_NAMES = "|".join(CODES)
_CJK_AFTER = re.compile(r"(" + CODES_NO_SPACES + r")([^\d。！？\n]{0,20}?)(?<![\d-])(" + _DIGITS + r")")
_CJK_BEFORE = re.compile(r"(?<![\w-])" + _DIGITS + r"(?=[^\n。]{0,15}?(?:" + CODES_NO_SPACES + r"))")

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
    r")){0,90}?"
)
_CODE_AFTER = re.compile(
    r"(?i)(\b(?:" + _NOT_A_LABEL + r"(?:" + _CODE_NAMES + r"))(?!\w)" + _GAP + r")(?:[\[(<{][ \t]*){0,2}(?:[A-Z]-)?" + _NOT_A_DATE + r"(" + _DIGITS + r")(?:[ \t]*[\])>}]){0,2}" + _SAME_SENTENCE
)
# "482913 is your verification code", "G-482913 is your Google code"
_CODE_BEFORE = re.compile(
    r"(?i)(?:\b[A-Z]-)?" + _NOT_A_DATE + r"\b" + _DIGITS + r"(?=[^\n]{0,30}\b(?:is|as)\b[^\n]{0,25}\b(?:code|passcode|pin|otp|verification)\b)"
)

# "Use 482913 to confirm your sign-in", "Gebruik 482913 als bevestigingscode", "Utilisez 482913 pour vous connecter": a verb for giving a
# code and the digits, in a sentence that is about signing in or a code. A plain number after "enter" in a sentence about a budget
# or a calendar is left alone.
_GIVE = (
    r"use|enter|type|input|submit|paste|key in|"  # English
    r"utilisez|saisissez|entrez|tapez|utilise|saisis|entre|"  # French
    r"usa|utiliza|introduce|ingresa|escribe|"  # Spanish (usa is also Italian)
    r"nutze|nutzen sie|benutze|benutzen sie|verwende|verwenden sie|gib|geben sie|tippe|"  # German
    r"utilizza|inserisci|digita|"  # Italian
    r"gebruik|voer|typ"  # Dutch
)
_USE_CODE = re.compile(r"(?i)(?<!\w)(?:" + _GIVE + r")[ \t]+(?:the[ \t]+|el[ \t]+|le[ \t]+|den[ \t]+)?(?:[A-Z]-)?(" + _DIGITS + r")(?!\w)")
_SIGNIN = re.compile(
    r"(?i)sign|log[- ]?in|login|verif|confirm|authenti|activat|unlock|account|\bcode\b|\botp\b|\bpin\b|2fa|"
    r"connect|connexion|identif|valid|"  # French
    r"c[oó]digo|acceso|iniciar|"  # Spanish
    r"anmeld|einlogg|bestätig|freischalt|"  # German
    r"codice|accesso|accedi|conferm|"  # Italian
    r"inlog|loggen|bevestig|aanmeld"  # Dutch
)


def _given_code(match: re.Match) -> str:
    """The digits of "use 482913 ..." when the sentence it is in is about signing in or a code."""
    text = match.string
    start = max(text.rfind(c, 0, match.start()) for c in ".!?\n") + 1
    ends = [i for i in (text.find(c, match.end()) for c in ".!?\n") if i >= 0]
    end = min(ends) if ends else len(text)
    if not _SIGNIN.search(text[start:end]):
        return match.group(0)
    return match.group(0).replace(match.group(1), CODE, 1)


# One digit to a line, a code split over table cells or list items: "Your code:" then 4, 8, 2... each by itself.
_SPREAD = re.compile(
    r"(?i)(\b(?:" + _NOT_A_LABEL + r"(?:" + _CODE_NAMES + r"))(?!\w)(?:\s*" + _IS + r"(?!\w))?(?:\s*[:：=-])?\s*)((?:\d[\s,;|•·*]+){3,9}\d)(?!\d)"
)
# A link that carries a short code of its own: ?c=482913
_CODE_PARAM = re.compile(
    r"(?i)[?&](?:(?:c|cd|code|otp|pin|passcode|v|vc|vcode|k|t|n|ver|verify|verification|confirm|auth|key|nonce)=\d{4,10}"  # named like a code
    r"|[\w.-]{1,30}=\d{6})(?![\w])"  # or any name, with the six digits a code is
    r"|/(?:verify|verification|confirm|code|otp|login|signin|sign-in|activate|auth)[\w-]*/\d{4,10}(?![\w])"  # or a number after a sign-in word in the path
)

# --- passwords --------------------------------------------------------------------------------------------------------

# The word, what joins it to the value, then the rest of the paragraph. "password-protected" and "Reset your password from the
# settings" join nothing.
_PASSWORD = re.compile(r"(?i)(" + _PASSWORD_WORD + _QUALIFIER + _PHRASE + _JOIN + r")(" + _TO_PARAGRAPH_END + r")")
# "pass: x" (and only with a colon: "pass" alone is a boarding pass, a mountain pass...)
# It is a password at the start of a line, after a slash or a bar ("login: name / pass: x"), or right after a word that makes it a
# sign-in one; a boarding pass, a ski pass or a parking pass is not.
_PASS_COLON = re.compile(
    r"(?im)((?:^[ \t>*•·-]*|(?<![\w-])(?:login|log-in|log in|user|username|wi-?fi|account|temp|temporary|your|my|the|work|email)[ \t]+|[/|,;][ \t]*)"
    r"pass[ \t]*[:=][ \t]*)(" + _TO_PARAGRAPH_END + r")"
)
# A value that is only a notice about the password ("changed yesterday", "expired", "attached"), or where it is kept ("in the
# shared sheet"), is not a password: "Your password was changed yesterday. If this wasn't you, call us." keeps its warning. The
# first word is looked at whole, so "Updated-Tiger-91" is a value.
_STATUS = NOTICE_VALUES


def _status(rest: str) -> bool:
    first = rest.split(None, 1)[0].strip(".,;:!?\"'()[]").casefold() if rest.split() else ""
    return first in _STATUS
# The value on the next line: the word ends a line after something that joins it ("Your password:"), or stands alone on one.
_LABEL_WORDS = r"(?:(?:your|the|new|temporary|temp|initial|one[- ]time|wi-?fi|account|login|ihr|ihre|votre|su|tu)[ \t]+)*"
_PASSWORD_NEXT = re.compile(
    r"(?im)^(?P<head>(?:[^\r\n]*?" + _PASSWORD_WORD + _QUALIFIER + _PHRASE + _JOIN + r"|[ \t>*•·-]*" + _LABEL_WORDS + _PASSWORD_WORD + _QUALIFIER + r"[ \t:：]*))$"
    r"(?P<gap>(?:[ \t]*\r?\n)+)(?P<next>[ \t]*[^\s](?:[^\r\n]|\r?\n(?![ \t]*(?:\r?\n|$)))*)"
)

# The value first: "tango-61 is your new password", "Use tango-61 as your password". A word that is only a word ("it", "that") is
# not a value, a token with a digit or a symbol, or any other word, is.
_PASSWORD_BEFORE = re.compile(
    r"(?i)(?<!\S)(\S{3,})(\s+(?:is|as|was)\s+(?:your|the|my|his|her|their|our)\s+(?:(?:new|temporary|temp|initial|one[- ]time|wi-?fi|login|account)\s+)*" + _SPACED + ")"
)
_NOT_A_VALUE = frozenset("it that this there here what which who something one nothing everything the a an".split())

# --- backup and recovery codes ---------------------------------------------------------------------------------------

_BACKUP_WORD = re.compile(r"(?i)(?<!\w)(?:" + "|".join(BACKUPS) + r")(?!\w)|" + BACKUPS_NO_SPACES)
_BACKUP_TOKEN = re.compile(r"(?<![\w.@/-])(?:[A-Za-z0-9]{3,}(?:-[A-Za-z0-9]{2,})+|(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{3,})(?![\w@-])")
_CODE_SHAPED = re.compile(r"(?<![\w-])(?:[A-Za-z0-9]{2,}(?:-[A-Za-z0-9]+)+|(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{2,}|[A-Z0-9]{4,})")
_ITEM_LABEL = re.compile(r"(?i)(?:codes?|keys?|no\.?|nr\.?|n°|#|\d{1,2}[.):]?)")
_BLANK_LINE = re.compile(r"\n[ \t\r]*\n")
_MOST_BACKUP = 6000  # how far past the word a list of codes is looked for
_MOST_ITEMS = 80  # paragraphs: the items of a list that is a table or has blank lines between them

_TOTP = re.compile(r"(?i)otpauth://\S+")

_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"'\])]+")
_LINK_WORDS = re.compile(
    r"reset|recover|forgot|magic|passwordless|sign-?in|log-?in|login|verif|confirm|activate|unlock|auth|token|otp|2fa|"
    r"one-?time|session|sso|invite|claim|secure|password|credential|key=|sig=|code=",
    re.IGNORECASE,
)
_OPAQUE = re.compile(r"[A-Za-z0-9_~-]{24,}")  # a long token in a path or query
_SPACE_RUN = re.compile(r"[ \t 　]{16,}")  # no wording needs more than a few spaces: a run is folded to one


def _link(match: re.Match) -> str:
    url = match.group(0)
    trail = ""
    while url and url[-1] in ".,;:!?":
        url, trail = url[:-1], url[-1] + trail
    rest = url.split("://", 1)[1]
    return (LINK if _LINK_WORDS.search(rest) or _OPAQUE.search(rest) or _CODE_PARAM.search(rest) else url) + trail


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
    if not rest or rest.startswith(_OWN_MARKERS) or _status(rest):
        return match.group(0)  # nothing there, already masked, or only a notice
    lead = match.group(2)[: len(match.group(2)) - len(match.group(2).lstrip("\r\n"))]  # a value that starts on the next line
    return match.group(1) + lead + PASSWORD


def _password_next(match: re.Match) -> str:
    following = match.group("next").lstrip()
    return match.group(0) if following.startswith(_OWN_MARKERS) or _status(following) else match.group("head") + match.group("gap") + PASSWORD


def _password_before(match: re.Match) -> str:
    token = match.group(1)
    word = token.strip(".,;:!?()\"'").casefold()
    if not word or token in ("[password", "[sign-in", "removed]") or word in _NOT_A_VALUE:
        return match.group(0)
    return PASSWORD + match.group(2)


def _backup_token(match: re.Match) -> str:
    token = match.group(0)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
        return token  # a date
    if any(c.isdigit() for c in token) or token.isupper() or token.count("-") >= 2:
        return CODE  # "ABCD-EFGH-IJKL", "a1b2c-3d4e5", "482913". Not "well-known" or "safe".
    return token


def _list_like(paragraph: str) -> bool:
    """A paragraph that is only codes and the numbering or labels around them: an item of a list, a cell of a table."""
    seen = False
    for token in re.split(r"[\s|,;•·*]+", paragraph):
        token = token.strip("()[]<>.:-–—")
        if not token:
            continue
        if not _ITEM_LABEL.fullmatch(token) and not _CODE_SHAPED.fullmatch(token):
            return False
        seen = True
    return seen


def _backup_codes(text: str) -> str:
    """Every code-shaped token after "backup codes", "recovery key" and the like: the rest of its paragraph, and the next
    ones for as long as they are only codes (the items of a list or the cells of a table, with blank lines between). A word
    that only heads a list ("Backup codes:", or a table's label cell with no colon) reaches on to the paragraph under it."""
    out, done = [], 0
    for word in _BACKUP_WORD.finditer(text):
        if word.start() < done:
            continue
        start = word.end()
        newline = text.find("\n", start)
        line = text[start : newline if newline >= 0 else len(text)]
        end = _paragraph_end(text, start)
        if not re.search(r"\w", line):
            end = _paragraph_end(text, _skip_blank(text, start))  # the word is all there is on its line
        if text[start:end].rstrip().endswith((":", "：")) and end < len(text):
            end = _paragraph_end(text, _skip_blank(text, end))  # "...listed below:", a blank line, and then the codes
        for _ in range(_MOST_ITEMS):
            if end >= len(text) or end - start > _MOST_BACKUP:
                break
            following = _skip_blank(text, end)
            after = _paragraph_end(text, following)
            if following >= len(text) or not _list_like(text[following:after]):
                break
            end = after
        end = min(end, start + _MOST_BACKUP)
        out.append(text[done:start])
        out.append(_apart(text[start:end], lambda piece: _BACKUP_TOKEN.sub(_backup_token, piece)))
        done = end
    out.append(text[done:])
    return "".join(out)


_WHITESPACE = re.compile(r"\s*")


def _skip_blank(text: str, at: int) -> int:
    """The start of the next line that has something on it, after the line ``at`` is on."""
    newline = text.find("\n", at)
    if newline < 0:
        return len(text)
    return _WHITESPACE.match(text, newline).end()


def _paragraph_end(text: str, at: int) -> int:
    """Where the paragraph that ``at`` is in ends: at a blank line, or at most ``_MOST_BACKUP`` characters on."""
    blank = _BLANK_LINE.search(text, at, at + _MOST_BACKUP)
    return blank.start() if blank else min(len(text), at + _MOST_BACKUP)


def _redact(text: str) -> str:
    """The text with codes, sign-in and recovery links, and spelled-out passwords masked, and then everything
    else the full redactor knows (card numbers, keys, tokens)."""
    if not text:
        return text
    text = _SPACE_RUN.sub(" ", text[:MOST_TEXT]) + ("[long text removed]" if len(text) > MOST_TEXT else "")
    text = _TOTP.sub(LINK, text)
    text = _URL.sub(_link, text)
    text = _PASSWORD.sub(_password, text)
    text = _PASS_COLON.sub(_password, text)
    text = _PASSWORD_NEXT.sub(_password_next, text)
    text = _PASSWORD_BEFORE.sub(_password_before, text)
    text = _backup_codes(text)
    text = _CODE_WORDS.sub(_code_words, text)
    text = _CODE_AFTER.sub(_after, text)
    text = _USE_CODE.sub(_given_code, text)
    text = _SPREAD.sub(lambda m: m.group(1) + CODE, text)
    text = _CJK_AFTER.sub(lambda m: m.group(1) + m.group(2) + CODE, text)
    text = _CODE_BEFORE.sub(CODE, text)
    text = _CJK_BEFORE.sub(CODE, text)
    return _apart(text, _rest)


def _redact_all(text: str) -> str:
    """``redact``, and then the full redactor's one-time code rule over the rest too. For text that goes into the wiki,
    where a masked "room 1204" costs less than a code that got through."""
    return _apart(_redact(text), _full)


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


# --- a time budget for every text -------------------------------------------------------------------------------------

_WORK = {"mail": _redact, "all": _redact_all}
_KIND = {"mail": b"m", "all": b"a"}
_HELPER = (
    "import sys, struct\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from june_server import redact_text as r\n"
    "work = {b'm': r._redact, b'a': r._redact_all}\n"
    "inp, out = sys.stdin.buffer, sys.stdout.buffer\n"
    "out.write(b'ready'); out.flush()\n"
    "while True:\n"
    "    head = inp.read(9)\n"
    "    if len(head) < 9: break\n"
    "    size = struct.unpack('>Q', head[1:])[0]\n"
    "    text = inp.read(size).decode('utf-8', 'surrogatepass')\n"
    "    done = work[head[:1]](text).encode('utf-8', 'surrogatepass')\n"
    "    out.write(struct.pack('>Q', len(done)) + done); out.flush()\n"
)


class _Helper:
    """One small process that masks the longer texts, one at a time. It is killed when a text takes longer than the
    budget, and started again for the next."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _start(self) -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", _HELPER, str(Path(__file__).resolve().parents[1])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        if self._read(proc, 5, time.monotonic() + 30) != b"ready":
            self._kill(proc)
            raise OSError("the helper did not start")
        return proc

    @staticmethod
    def _read(proc: subprocess.Popen, size: int, deadline: float) -> bytes | None:
        """``size`` bytes from the helper, or None when the deadline passes first."""
        fd, got = proc.stdout.fileno(), b""
        while len(got) < size:
            wait = deadline - time.monotonic()
            if wait <= 0 or not select.select([fd], [], [], wait)[0]:
                return None
            chunk = os.read(fd, min(size - len(got), 1 << 16))
            if not chunk:
                return None
            got += chunk
        return got

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        try:
            proc.kill()
            proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    @staticmethod
    def _write(proc: subprocess.Popen, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[proc.stdin.write(view) :]

    def run(self, kind: str, text: str, budget: float) -> str | None:
        """The masked text, or None when it could not be had in time (the helper is gone then). ``OSError`` when no helper
        can be run at all."""
        data = text.encode("utf-8", "surrogatepass")
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._proc is None or self._proc.poll() is not None:
                        self._proc = self._start()
                    proc = self._proc
                    self._write(proc, _KIND[kind] + struct.pack(">Q", len(data)) + data)
                    deadline = time.monotonic() + budget
                    head = self._read(proc, 8, deadline)
                    body = self._read(proc, struct.unpack(">Q", head)[0], deadline) if head else None
                except (OSError, ValueError, struct.error):
                    if self._proc is not None:
                        self._kill(self._proc)
                    self._proc = None
                    if attempt == 1:
                        continue  # it was gone before it was asked: one more start
                    raise OSError("the helper could not be used") from None
                if body is None:
                    self._kill(proc)  # too slow: it is not waited for
                    self._proc = None
                    return None
                return body.decode("utf-8", "surrogatepass")
        return None


_helper = _Helper()


def _guarded(kind: str, text: str) -> str:
    if not text or len(text) <= INLINE:
        return _WORK[kind](text)
    try:
        masked = _helper.run(kind, text, BUDGET)
    except (OSError, subprocess.SubprocessError):
        log.warning("The helper that masks long texts could not run")
        return WITHHELD if len(text) > _BIG_FALLBACK else _WORK[kind](text)
    if masked is None:
        log.warning("A text took longer than %.1f s to check and was withheld (%d characters)", BUDGET, len(text))
        return WITHHELD
    return masked


def redact(text: str) -> str:
    """The text with codes, sign-in and recovery links, and spelled-out passwords masked, and then everything else the full
    redactor knows but its one-time code rule. A text that can't be checked in time comes back as ``WITHHELD``."""
    return _guarded("mail", text)


def redact_all(text: str) -> str:
    """``redact``, and the full redactor's one-time code rule too: for every place that hands text on."""
    return _guarded("all", text)
