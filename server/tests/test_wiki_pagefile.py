"""The wiki page file format: a page read into parts and written back."""

import datetime as dt

import pytest

from june_server.memory import pagefile
from june_server.memory.pagefile import Fact, Image, Page, PageFormatError, Past, Source

EXAMPLE = """---
id: pg_3f9k2c7a
kind: device
title: Mac mini
aliases: ["the Mac", "mini"]
created: 2026-11-20
updated: 2026-11-30T04:05:00-05:00
summary_by: june
images: ["img_shelf"]
---

# Mac mini

The Mac that reads Messages, Notes and Mail for June. It sits on the shelf
next to the [[Home server]].

## Facts

- **2026-11-24** Needs Ethernet. Wi-Fi drops overnight. ![Back of the Mac mini](img:img_back) [note: Home lab notes](src:src_a1b2c3) ^fact_8c1d
- **2026-11-28** Sleep is turned off in Energy settings. (you) ^fact_2e77
- **2026-11-29** Full Disk Access is granted to the import tool, as on the [[GPU box]]. [file: Import setup log](src:src_d4e5f6) ^fact_91ab

## History

- **2026-11-24** On Wi-Fi in the study. → ^fact_8c1d
- **2026-11-29** Merged with "Mini on the shelf".

## Links

- [[June]]
"""


def page(**changes) -> Page:
    base = dict(
        id="pg_1",
        kind="person",
        title="Sam",
        created=dt.date(2026, 11, 1),
        updated=dt.datetime(2026, 11, 30, 8, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5))),
    )
    return Page(**{**base, **changes})


def fact(text, **more) -> Fact:
    return Fact(id=more.pop("id", "fact_1"), date=dt.date(2026, 11, 2), text=text, **more)


def test_the_example_reads_into_its_parts():
    read = pagefile.parse(EXAMPLE)
    assert (read.id, read.kind, read.title, read.summary_by) == ("pg_3f9k2c7a", "device", "Mac mini", "june")
    assert read.aliases == ["the Mac", "mini"] and read.images == ["img_shelf"] and read.merged_from == []
    assert read.created == dt.date(2026, 11, 20)
    assert read.updated.isoformat() == "2026-11-30T04:05:00-05:00"
    assert read.summary.startswith("The Mac that reads") and read.summary.endswith("[[Home server]].")

    first, second, third = read.facts
    assert first == Fact(
        id="fact_8c1d",
        date=dt.date(2026, 11, 24),
        text="Needs Ethernet. Wi-Fi drops overnight.",
        set_by="june",
        source=Source(kind="note", id="src_a1b2c3", title="Home lab notes"),
        image=Image(id="img_back", alt="Back of the Mac mini"),
    )
    assert (second.set_by, second.source, second.image) == ("you", None, None)
    assert third.text.endswith("as on the [[GPU box]].") and third.source.kind == "file"
    assert read.history == [
        Past(date=dt.date(2026, 11, 24), text="On Wi-Fi in the study.", replaced_by="fact_8c1d"),
        Past(date=dt.date(2026, 11, 29), text='Merged with "Mini on the shelf".'),
    ]
    assert read.links == ["June"]
    # Links in the text come first, then the ones listed under Links.
    assert read.linked_titles() == ["Home server", "GPU box", "June"]


def test_reading_and_writing_back_changes_nothing():
    assert pagefile.render(pagefile.parse(EXAMPLE)) == EXAMPLE


def test_an_empty_page_round_trips():
    empty = page()
    text = pagefile.render(empty)
    assert text.endswith("## Facts\n\n## History\n\n## Links\n")
    assert pagefile.parse(text) == empty
    assert pagefile.render(pagefile.parse(text)) == text


TRICKY = [
    "He said (maybe) he would call.",
    "Uses the [old] router (the grey one).",
    "Costs 3 → 4 a month now.",
    "Likes the café on Ünter Straße, 東京 too.",
    "See [the notes](https://example.com/a) for more.",
    "Ends with a caret ^ and a colon:",
    'Said "call me" twice.',
    "A fact mentioning (you) in the middle of it.",
    r"A backslash \ in the middle.",
]


@pytest.mark.parametrize("words", TRICKY)
def test_awkward_words_survive(words):
    written = page(
        title="Sam, the neighbour: part 2",
        aliases=["Sam, next door", 'the "other" Sam'],
        summary="Two lines\nof summary, with [[A link]].\n\nAnd a second paragraph.",
        facts=[
            fact(words, id="fact_a"),
            fact(words, id="fact_b", set_by="you"),
            fact(words, id="fact_c", source=Source("mail", "src_1", "Re: [urgent] the \\ plan (v2)")),
            fact(words, id="fact_d", image=Image("img_1", "A [bracketed] description"), source=Source("web", "src_2", "A page")),
            fact(words, id="fact_e", image=Image("img_2")),
        ],
        history=[Past(dt.date(2026, 11, 3), words), Past(dt.date(2026, 11, 4), words, replaced_by="fact_a")],
        links=["A link", "Another page"],
    )
    text = pagefile.render(written)
    assert pagefile.parse(text) == written
    assert pagefile.render(pagefile.parse(text)) == text


@pytest.mark.parametrize(
    "words",
    [
        "Ends like a label (you)",
        "Ends like a source [note: Notes](src:src_1)",
        "Ends like an image ![x](img:img_1)",
        "Ends like an id ^fact_abc",
        "Two\nlines",
        " leading space",
        "",
    ],
)
def test_words_that_would_be_misread_are_refused(words):
    with pytest.raises(PageFormatError):
        pagefile.render(page(facts=[fact(words)]))


def test_other_things_that_cannot_be_written():
    bad = [
        page(kind="animal"),
        page(title="Sam [the first]"),
        page(title=""),
        page(aliases=["two\nlines"]),
        page(summary="## A heading in the summary"),
        page(summary="trailing space "),
        page(summary_by="someone"),
        page(updated=dt.datetime(2026, 11, 30, 8, 0)),  # no time zone
        page(facts=[fact("One.", id="fact_x"), fact("Two.", id="fact_x")]),
        page(facts=[fact("One.", set_by="robot")]),
        page(facts=[fact("One.", source=Source("fax", "src_1", "A fax"))]),
        page(history=[Past(dt.date(2026, 11, 3), "Old words → ^fact_1")]),
    ]
    for wrong in bad:
        with pytest.raises(PageFormatError):
            pagefile.render(wrong)


def broken(old, new):
    assert old in EXAMPLE
    return EXAMPLE.replace(old, new)


@pytest.mark.parametrize(
    ("text", "line", "says"),
    [
        (broken("---\nid:", "id:"), 1, "starts with"),
        (broken("kind: device\n", "kind: device\ncolour: grey\n"), 4, "unexpected header"),
        (broken('aliases: ["the Mac", "mini"]', "aliases: [the Mac, mini]"), 5, "double quotes"),
        (broken("created: 2026-11-20", "created: last week"), 10, "not a date"),
        (broken("summary_by: june\n", ""), 9, "no summary_by"),
        (broken("# Mac mini", "# Another title"), 12, "heading must be the title"),
        (broken(" ^fact_2e77", ""), 20, "a fact line looks like"),
        (broken("- **2026-11-28** Sleep", "- 2026-11-28 Sleep"), 20, "a fact line looks like"),
        (broken("**2026-11-24** Needs", "**2026-13-45** Needs"), 19, "not a date"),
        (broken("## History", "## Gossip"), 23, "unknown section"),
        (broken("- [[June]]", "- June"), 30, "a link line looks like"),
        (broken("## Links\n\n- [[June]]\n", ""), 28, "sections Facts, History and Links"),  # the end of the file
        (broken("kind: device", "kind: animal"), 10, "kind must be one of"),
    ],
)
def test_a_broken_file_says_where_and_why(text, line, says):
    with pytest.raises(PageFormatError) as problem:
        pagefile.parse(text)
    assert problem.value.line == line and says in str(problem.value)


def test_extra_blank_lines_from_an_editor_are_fine():
    loose = EXAMPLE.replace("## Facts\n\n", "## Facts\n\n\n").replace("## Links\n\n", "## Links\n") + "\n\n"
    assert pagefile.parse(loose) == pagefile.parse(EXAMPLE)
    assert pagefile.render(pagefile.parse(loose)) == EXAMPLE


def test_file_names():
    assert pagefile.slug("Mac mini") == "mac-mini"
    assert pagefile.slug("Sam, the neighbour: part 2") == "sam-the-neighbour-part-2"
    assert pagefile.slug("Café Ünter") == "cafe-unter"
    assert pagefile.slug("東京") == "page"
