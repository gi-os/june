"""What a remembered fact is about, for the never-send categories health, money and location.

``brain.shielded`` used to decide by where a fact came from (mail, message, ...). A bank mail and a doctor's
mail are both just "mail", so the settings ``health`` and ``money`` matched nothing. A fact now carries
``categories``: a list of these names, ``[]`` when it was looked at and is about none of them, and ``None``
when nobody has decided yet (a page written before this existed, or a fact the tagger has not reached).

The first pass is plain rules in this file: words and patterns, run when a fact is written. They need no
model, and they lean towards tagging (a false tag only keeps a fact at home). A model at home may refine them
in the background; that is never required, and a cloud model is never asked, since asking it would send
the very words that are meant to stay.

Which facts count as unknown: those from mail or Messages that nobody has tagged. What you wrote
yourself is not affected, and neither are facts from your own calendar, photos or reminders.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .pagefile import CATEGORIES

# Facts from these sources are someone else's words, and may be about anything.
UNKNOWN_SOURCES = ("mail", "message")

_RULES: dict[str, re.Pattern] = {
    "health": re.compile(
        r"\b(?:clinics?|hospital|doctors?|dr|physician|gp|surgeon|surgery|prescri\w+|pharmac\w+|medic(?:al|ation|ine)s?"
        r"|diagnos\w+|symptoms?|dentist|dental|orthodont\w+|optician|physio\w*|therap(?:y|ist)s?|psycholog\w+|psychiatr\w+"
        r"|vaccin\w+|allerg\w+|blood (?:test|pressure|sugar)|lab results?|test results?|mri|x-ray|scan results?"
        r"|cancer|diabet\w+|pregnan\w+|health insurance|sick note|sick leave|checkup|check-up|referral|patients?|nurses?|midwi\w+|radiolog\w+|cardiolog\w+|dermatolog\w+|oncolog\w+|p?ediatric\w*|gyn(?:a)?ecolog\w+|neurolog\w+|mental health|counsel+ing|insulin|dosage|treatments?|illness|injur\w+|surgical|health)\b",
        re.I,
    ),
    "money": re.compile(
        r"\b(?:invoices?|bank statements?|statements? of account|iban|bic|swift|account balance|balance due|payslips?"
        r"|salary|wages?|tax(?:es)? (?:return|bill|refund|code)|mortgage|loans?|overdraft|credit card|debit card|refund(?:s|ed)?"
        r"|wire transfer|direct debit|standing order|amount due|payment (?:due|received|failed|reminder)|bill(?:s)? (?:due|of)"
        r"|sort code|routing number|pension|crypto\w*|dividends?|bank(?:ing)?|billing|receipts?|transactions?|payments?|insurance|invest\w+|brokerage|debts?|owes?|paid)\b"
        r"|(?:\*{2,}|•{2,}|x{2,}|ending in |last 4(?: digits)?:? )\s?\d{4}\b"  # a card mask
        r"|\b(?:\d{4}[ -]){3}\d{4}\b"  # a full card number
        r"|[$€£]\s?\d[\d.,]*|\b\d[\d.,]*\s?(?:eur|usd|gbp|euros|dollars|pounds)\b",
        re.I,
    ),
    "location": re.compile(
        r"\b(?:home address|lives? at|living at|moved to|postal address|postcode|zip code|check(?:ed)?[- ]in at"
        r"|currently (?:in|at)|staying at|located at)\b"
        r"|\b\d{1,5}[a-z]?,? [A-Z][\w.' -]{1,30}? (?:street|st\.?|road|rd\.?|avenue|ave\.?|lane|ln\.?|boulevard|blvd|drive|dr"
        r"|way|square|strasse|straße|rue|via)\b"
        r"|\b-?\d{1,2}\.\d{3,},\s?-?\d{1,3}\.\d{3,}\b",  # a latitude and longitude
        re.I,
    ),
}
# An IBAN, in capitals only (the rule above ignores case).
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")


def tag(*texts: str) -> list[str]:
    """The categories the words are about, by the rules. ``[]`` is a decision too: none of them."""
    found = []
    for name, rule in _RULES.items():
        for text in texts:
            if text and (rule.search(text) if name != "money" else (_IBAN.search(text) or rule.search(text))):
                found.append(name)
                break
    return found


def clean(names: Iterable[str]) -> list[str]:
    """``names`` in the order of ``CATEGORIES``, without repeats. Raises ValueError for a name that isn't one."""
    wanted = set(names)
    unknown = wanted - set(CATEGORIES)
    if unknown:
        raise ValueError(f"unknown categories: {', '.join(sorted(unknown))}; choose from {', '.join(CATEGORIES)}")
    return [name for name in CATEGORIES if name in wanted]


def theirs(fact) -> bool:
    """Whether a fact is someone else's words: not what you wrote yourself, and from a source that can say anything."""
    return fact.set_by != "you" and fact.origin != "yours" and fact.source is not None and fact.source.kind in UNKNOWN_SOURCES


def undecided(fact) -> bool:
    """A fact from mail or Messages that nobody has tagged yet."""
    return fact.categories is None and theirs(fact)


def about(fact) -> set[str]:
    """The categories a fact must be treated as being about: its tags, and all of them while it is undecided."""
    if fact.categories is None:
        return set(CATEGORIES) if undecided(fact) else set()
    return set(fact.categories)


def rules_for(fact) -> list[str]:
    """The rules' decision for a fact already written: its text, and the title of the mail or message it came from."""
    return tag(fact.text, fact.source.title if fact.source else "")


def leaks(page, withheld: Iterable[str]) -> bool:
    """Whether the words left on a page after its facts were taken out read as about a withheld category: the summary
    June wrote (yours is yours) or a line of history. A fact you removed leaves its words in both, and its tag goes with it."""
    wanted = set(withheld) & set(CATEGORIES)
    if not wanted:
        return False
    texts = [past.text for past in page.history]
    if page.summary and page.summary_by != "you":
        texts.append(page.summary)
    return any(wanted & set(tag(text)) for text in texts)
