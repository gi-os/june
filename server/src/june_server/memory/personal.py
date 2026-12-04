"""What stays personal: June keeps anything sexual or deeply personal out of her memory (issue 457).

From the owner: "avoid adding anything sexual or deeply personal to the wiki, stuff that stays personal". Anyone's, the
owner's or other people's: sex and intimacy; health beyond logistics (diagnoses, conditions, mental health, medication,
test results, pregnancy); relationships from the inside (how one is going, breakups, affairs, fights, feelings); identity
and beliefs (sexual orientation, gender identity, religion, politics); private trouble (grief, addiction, abuse, legal
or debt trouble, confidences). Kept on purpose: plans and appointments (not what a visit is for), who's who, birthdays,
likes, food and allergies, bills and orders.

June tries not to keep it. It is best effort, decided when something is about to be written, and when unsure it stays
out:

- ``RULE`` is the paragraph added to the prompts of the models that already read the input: the night reader, the mail
  and Messages reader, chat's ``remember`` and profile tools, the summary and day-line writers, and Claude's tools over
  MCP. It adds no model call, and each prompt goes only where it went before.
- ``stays_personal`` is the floor under every write: a short list of clinical words, run in code at home. ``WikiStore``
  refuses a fact or summary June writes that trips it, and June's other notes ask it too (the held list, day lines,
  profile suggestions, the notes kept with a mail thread). A prompt rule and a word list will miss things.
- ``plain_title`` is the wider floor for what is filed without any model reading it first, calendar event and reminder
  titles: clinics, specialties and treatments too. A title that trips it is filed as a plain word ("Appointment").

It governs memory, never the record of what June does: a card, a gate or audit line, or What June Did about an action
shows every word. What is left out is counted, one number a day (``left_out``), and nothing else is kept of it: no page,
person, source, kind or words, in no card and in no log line but the number.
"""

from __future__ import annotations

import logging
import re
import threading

from .. import clock

log = logging.getLogger("june.memory")

RULE = (
    "Leave out anything sexual and anything deeply personal, about anyone: sex and intimacy; health beyond logistics "
    "(diagnoses, conditions, mental health, medication, test results, pregnancy); how a relationship is going (breakups, "
    "affairs, fights, feelings); sexual orientation, gender identity, religion and politics; and private trouble (grief, "
    "addiction, abuse, legal or debt trouble, anything told in confidence). Plans and appointments are fine without what "
    'they are for ("an appointment on Tuesday at 3"), and so are who\'s who, birthdays, likes, food and allergies, bills and '
    "orders. When unsure, leave it out."
)

# Clinical words only, one line per kind above; the model's rule does the rest. Which line matched is never kept or shown.
# A few match only in lower case, so a name or a title that happens to hold one ("Gay" as a first name, a charity's
# name) is not refused.
FLOOR = (
    r"sex|sexual\w*|sex life|intercourse|erotic\w*|porn\w*|nudes|nude (?:photo|picture|video)s?|"
    r"(?:intimate|explicit|naked) (?:photo|picture|video)s?|fetish\w*|orgasm\w*|sexting|flirt\w*|condoms?|contracepti\w+",
    r"diagnosed with|tested positive|(?:blood|lab|biopsy|scan|medical|pregnancy) (?:test|tests|results?)|biops\w+|"
    r"tumou?rs?|(?-i:cancer)|chemo\w*|hiv|sexually transmitted|miscarr\w+|pregnan\w+|fertility|ivf|abortion|antidepressants?|"
    r"depression|depressed|anxiety|panic attacks?|bipolar|adhd|eating disorder|self[- ]harm|suicid\w*|overdos\w+|"
    r"psychiatr\w+",
    r"(?:having|had) an affair|an affair with|cheat(?:s|ed|ing)? on|divorc\w+|(?:broke|break|breaking) up with",
    r"sexual orientation|gender identity|(?:came|coming) out as|(?-i:gay|lesbian|bisexual|transgender|non-?binary|queer)|"
    r"religio\w+|atheis\w+|vot(?:es|ed|ing) for|political views?",
    r"grief|griev\w+|bereave\w+|addiction|addicts?|(?:in|to|from|out of) rehab|relaps\w+|alcoholi\w+|sobriety|"
    r"abus(?:e|ed|ive)|domestic violence|assault\w*|arrested|convicted|probation|lawsuit|sued|bankrupt\w*|"
    r"debt collect\w+|foreclos\w+|evict\w+|in confidence|don'?t tell anyone|between you and me",
)
# What a visit is for, on top of the floor, for titles no model reads first.
WIDER = (
    r"clinics?|therap(?:y|ies|ist|ists)|counsel+(?:ing|or|ors)|psycholog\w+|oncolog\w+|urolog\w+|gyn(?:a)?ecolog\w+|"
    r"ob-?gyn|obstetric\w*|sexual health|methadone|dialysis|mammogra\w+|colonoscop\w+|aa meeting|sober\w*",
)

_FLOOR = re.compile(r"\b(?:" + "|".join(FLOOR) + r")\b", re.IGNORECASE)
_WIDER = re.compile(r"\b(?:" + "|".join(FLOOR + WIDER) + r")\b", re.IGNORECASE)

PLAIN_EVENT = "Appointment"
PLAIN_REMINDER = "Reminder"
REFUSED = "That stays personal, so June doesn't keep it."


def stays_personal(*texts: str | None) -> bool:
    """Whether any of these words trips the floor: then nothing of them is written down."""
    return any(text and _FLOOR.search(text) for text in texts)


def plain_title(title: str, plain: str) -> str:
    """A calendar event or reminder title as it may be filed: as written, or ``plain`` when it trips the wider floor."""
    return plain if title and _WIDER.search(title) else title


_lock = threading.Lock()
_today: list = [None, 0]  # the day, and how many were left out on it


def left_out(n: int = 1) -> int:
    """Count ``n`` more left out today and return today's number. One number a day is all that is kept, and the log line
    says how many, never what, whose or from where."""
    with _lock:
        day = clock.today()
        if _today[0] != day:
            _today[:] = [day, 0]
        _today[1] += n
        number = _today[1]
    log.info("Notes left out today because they stay personal: %d", number)
    return number


def left_out_today() -> int:
    with _lock:
        return _today[1] if _today[0] == clock.today() else 0
