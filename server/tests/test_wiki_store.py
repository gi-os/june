"""The wiki store: page files in a git repository, one commit per change."""

import subprocess

import pytest

from june_server.memory import pagefile
from june_server.memory.pagefile import Image, Source
from june_server.memory.store import (
    JOURNAL,
    NoSuchFact,
    NoSuchPage,
    OwnersWord,
    TitleTaken,
    UndoConflict,
    WikiError,
    WikiStore,
)

NOTE = Source("note", "src_notes", "Home lab notes")


@pytest.fixture
def wiki(tmp_path):
    return WikiStore(tmp_path / "wiki")


def git(wiki, *args):
    return subprocess.run(["git", "-C", str(wiki.root), *args], capture_output=True, text=True, check=True).stdout


def log(wiki):
    """(author, subject) for each commit, newest first."""
    return [tuple(line.split("|", 1)) for line in git(wiki, "log", "--format=%an|%s").splitlines()]


def on_disk(wiki, page_id):
    return pagefile.parse(wiki.path_of(page_id).read_text())


def test_a_new_wiki_is_an_empty_git_repository(wiki):
    assert (wiki.root / ".git").is_dir()
    assert log(wiki) == [("June", "Start the wiki")]
    assert wiki.pages() == [] and wiki.hand_edits() == [] and wiki.broken == {}


def test_a_page_is_a_file_in_the_folder_for_its_kind(wiki):
    mini = wiki.create("device", "Mac mini", summary="Sits on the shelf.", aliases=["the Mac"])
    sam = wiki.create("person", "Sam", by="you")
    assert wiki.path_of(mini.id).relative_to(wiki.root).as_posix() == "devices/mac-mini.md"
    assert wiki.path_of(sam.id).relative_to(wiki.root).as_posix() == "people/sam.md"
    assert on_disk(wiki, mini.id) == wiki.get(mini.id) == mini
    assert (mini.summary_by, sam.summary_by) == ("june", "you")
    assert mini.id.startswith("pg_") and mini.id != sam.id
    # One commit each, signed by whoever made the change.
    assert log(wiki)[:2] == [("You", "Add Sam"), ("June", "Add Mac mini")]
    assert wiki.hand_edits() == []


def test_titles_and_aliases_are_unique_whatever_their_case(wiki):
    wiki.create("device", "Mac mini", aliases=["the Mac"])
    for taken in ("mac MINI", "The mac"):
        with pytest.raises(TitleTaken):
            wiki.create("device", taken)
    with pytest.raises(TitleTaken):
        wiki.create("person", "Sam", aliases=["THE MAC"])
    assert len(wiki.pages()) == 1 and len(log(wiki)) == 2  # nothing half made, nothing committed
    assert wiki.find("the mac").title == "Mac mini" and wiki.find("MAC MINI").title == "Mac mini"
    assert wiki.find("nobody") is None


def test_two_titles_with_the_same_file_name_get_two_files(wiki):
    one, two = wiki.create("place", "Café"), wiki.create("place", "Cafe!")
    assert {wiki.path_of(one.id).name, wiki.path_of(two.id).name} == {"cafe.md", "cafe-2.md"}


def test_facts_are_added_with_a_source(wiki):
    mini = wiki.create("device", "Mac mini")
    fact = wiki.add_fact(mini.id, "Needs Ethernet.", source=NOTE, image=Image("img_back", "The back"))
    yours = wiki.add_fact(mini.id, "Sleep is off.", by="you")
    read = wiki.get(mini.id)
    assert [entry.id for entry in read.facts] == [fact.id, yours.id]
    assert (read.facts[0].set_by, read.facts[0].source, read.facts[0].image.id) == ("june", NOTE, "img_back")
    assert (read.facts[1].set_by, read.facts[1].source) == ("you", None)
    assert on_disk(wiki, mini.id) == read
    # June never adds a fact it cannot show a source for.
    with pytest.raises(WikiError, match="source"):
        wiki.add_fact(mini.id, "Probably grey.")
    with pytest.raises(NoSuchPage):
        wiki.add_fact("pg_nope", "Anything.", by="you")


def test_a_fact_is_replaced_not_edited(wiki):
    mini = wiki.create("device", "Mac mini")
    old = wiki.add_fact(mini.id, "On Wi-Fi in the study.", source=NOTE)
    new = wiki.replace_fact(mini.id, old.id, "On Ethernet, on the shelf.", source=NOTE)
    read = wiki.get(mini.id)
    assert [entry.text for entry in read.facts] == ["On Ethernet, on the shelf."] and new.id != old.id
    assert [(past.text, past.replaced_by) for past in read.history] == [("On Wi-Fi in the study.", new.id)]

    wiki.remove_fact(mini.id, new.id)
    read = wiki.get(mini.id)
    assert read.facts == [] and [past.text for past in read.history][-1] == "On Ethernet, on the shelf."
    assert read.history[-1].replaced_by is None
    with pytest.raises(NoSuchFact):
        wiki.remove_fact(mini.id, new.id)


def test_june_never_changes_what_you_wrote(wiki):
    sam = wiki.create("person", "Sam", summary="A close friend.", by="you")
    yours = wiki.add_fact(sam.id, "Birthday is in March.", by="you")
    before = (wiki.get(sam.id), wiki.head())

    with pytest.raises(OwnersWord):
        wiki.replace_fact(sam.id, yours.id, "Birthday is in May.", source=NOTE)
    with pytest.raises(OwnersWord):
        wiki.remove_fact(sam.id, yours.id)
    with pytest.raises(OwnersWord):
        wiki.set_summary(sam.id, "Someone you know.")
    assert (wiki.get(sam.id), wiki.head()) == before

    # You can.
    wiki.replace_fact(sam.id, yours.id, "Birthday is on the 3rd of March.", by="you")
    wiki.set_summary(sam.id, "My oldest friend.", by="you")
    assert wiki.get(sam.id).summary == "My oldest friend."


def test_a_summary_june_wrote_can_be_rewritten_until_you_write_one(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    assert wiki.set_summary(mini.id, "The Mac on the shelf.").summary_by == "june"
    assert wiki.set_summary(mini.id, "My Mac.", by="you").summary_by == "you"
    with pytest.raises(OwnersWord):
        wiki.set_summary(mini.id, "The Mac on the shelf, again.")


def test_renaming_keeps_the_id_moves_the_file_and_fixes_the_links(wiki):
    server = wiki.create("device", "Home server")
    mini = wiki.create("device", "Mac mini", summary="Next to the [[Home server]].")
    wiki.add_fact(mini.id, "Backs up to the [[Home server]] nightly.", source=NOTE)
    gpu = wiki.create("device", "GPU box")
    wiki.link(gpu.id, "Home server")
    wiki.link(gpu.id, "Home server")  # already linked: nothing to do
    commits = len(log(wiki))

    renamed = wiki.rename(server.id, "Shelf server")
    assert (renamed.id, renamed.title, renamed.aliases) == (server.id, "Shelf server", ["Home server"])
    assert wiki.path_of(server.id).name == "shelf-server.md"
    assert not (wiki.root / "devices" / "home-server.md").exists()
    assert wiki.get(mini.id).summary == "Next to the [[Shelf server]]."
    assert wiki.get(mini.id).facts[0].text == "Backs up to the [[Shelf server]] nightly."
    assert wiki.get(gpu.id).links == ["Shelf server"]
    # All of it is one commit, and the old name still finds the page.
    assert len(log(wiki)) == commits + 1 and log(wiki)[0] == ("June", "Rename Home server to Shelf server")
    assert wiki.find("home server").id == server.id
    with pytest.raises(TitleTaken):
        wiki.rename(mini.id, "GPU box")


def test_a_batch_is_one_commit_and_says_where_it_came_from(wiki):
    with wiki.batch("Import 3 messages", job="import/2026-11-30", change="chg_1", sources=["src_a", "src_b"]):
        sam = wiki.create("person", "Sam")
        wiki.add_fact(sam.id, "Asked for the photos.", source=Source("message", "src_a", "Sam"))
        cabin = wiki.create("place", "The cabin")
        wiki.link(cabin.id, "Sam")
    assert log(wiki)[0] == ("June", "Import 3 messages") and len(log(wiki)) == 2
    message = git(wiki, "log", "-1", "--format=%B")
    assert "June-Job: import/2026-11-30" in message and "June-Change: chg_1" in message
    assert "June-Sources: src_a, src_b" in message
    assert wiki.commits_of("chg_1") == [wiki.head()] and wiki.commits_of("chg_") == []


def test_a_batch_that_fails_leaves_nothing_behind(wiki):
    kept = wiki.create("person", "Sam")
    head = wiki.head()
    with pytest.raises(TitleTaken):
        with wiki.batch("Import"):
            wiki.create("place", "The cabin")
            wiki.add_fact(kept.id, "Likes the lake.", by="you")
            wiki.create("person", "sam")  # taken: the whole batch is undone
    assert wiki.head() == head and wiki.hand_edits() == []
    assert [page.title for page in wiki.pages()] == ["Sam"] and wiki.get(kept.id).facts == []
    assert not (wiki.root / "places").exists() or not list((wiki.root / "places").iterdir())


def test_several_facts_are_added_to_a_page_in_one_write_and_one_commit(wiki, monkeypatch):
    calendar = wiki.create("project", "Calendar")
    commits = len(log(wiki))
    writes = []
    original = wiki._write
    monkeypatch.setattr(wiki, "_write", lambda page, keep_time=False: (writes.append(page.id), original(page, keep_time))[1])
    made = wiki.add_facts(calendar.id, [{"text": f"Meeting {n}.", "source": NOTE, "origin": "your_data"} for n in range(5)])
    assert len(writes) == 1  # the page was rendered and written once
    assert [fact.text for fact in made] == [f"Meeting {n}." for n in range(5)] and len({fact.id for fact in made}) == 5
    read = wiki.get(calendar.id)
    assert [fact.id for fact in read.facts] == [fact.id for fact in made] and on_disk(wiki, calendar.id) == read
    assert len(log(wiki)) == commits + 1  # and one commit


def test_a_fact_you_took_out_stays_out_when_facts_are_added_together(wiki):
    robin = wiki.create("person", "Robin")
    gone = wiki.add_fact(robin.id, "Open the link.", source=NOTE)
    wiki.forget_fact(robin.id, gone.id)
    made = wiki.add_facts(robin.id, [{"text": "Open the link.", "source": NOTE}, {"text": "Bring the notes.", "source": NOTE}])
    assert made[0] is None and made[1].text == "Bring the notes."
    assert [fact.text for fact in wiki.get(robin.id).facts] == ["Bring the notes."]


def test_one_fact_that_cannot_be_stored_stops_the_lot_before_anything_is_written(wiki):
    sam = wiki.create("person", "Sam")
    head = wiki.head()
    with pytest.raises(pagefile.PageFormatError):
        wiki.add_facts(sam.id, [{"text": "Fine.", "source": NOTE}, {"text": "Not fine (you)", "source": NOTE}])
    assert wiki.head() == head and wiki.get(sam.id).facts == [] and wiki.hand_edits() == []


def test_facts_added_together_need_a_source_from_june_and_a_page_that_exists(wiki):
    sam = wiki.create("person", "Sam")
    with pytest.raises(WikiError, match="source"):
        wiki.add_facts(sam.id, [{"text": "Probably grey."}])
    with pytest.raises(NoSuchPage):
        wiki.add_facts("pg_nope", [{"text": "Anything.", "source": NOTE}])


def test_the_readers_that_do_not_copy_give_what_is_kept(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    assert wiki.id_of("  mac MINI ") == mini.id and wiki.id_of("nothing") is None
    assert wiki.peek(mini.id).title == "Mac mini" and wiki.peek(mini.id) is wiki.peek(mini.id)  # shared: no copy is made
    assert wiki.get(mini.id) is not wiki.peek(mini.id)  # ``get`` still gives a copy to change
    wiki.add_fact(mini.id, "Needs Ethernet.", source=NOTE)
    assert [page.id for page in wiki.peek_pages()] == [mini.id] and wiki.peek(mini.id).facts[0].text == "Needs Ethernet."
    with pytest.raises(NoSuchPage):
        wiki.peek("pg_nope")


def test_words_that_cannot_be_stored_are_refused_before_anything_is_written(wiki):
    sam = wiki.create("person", "Sam")
    head = wiki.head()
    with pytest.raises(pagefile.PageFormatError):
        wiki.add_fact(sam.id, "He said it was fine (you)", by="you")
    assert wiki.head() == head and wiki.get(sam.id).facts == [] and wiki.hand_edits() == []


def test_undo_takes_back_a_change_by_its_id(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    with wiki.batch("Tidy the wiki", change="chg_night_1"):
        wiki.set_summary(mini.id, "The Mac on the shelf.")
        extra = wiki.create("device", "Mini on the shelf")
    wiki.add_fact(mini.id, "Needs Ethernet.", source=NOTE)  # later, and unrelated

    touched = wiki.undo("chg_night_1")
    assert sorted(touched) == ["devices/mac-mini.md", "devices/mini-on-the-shelf.md"]
    read = wiki.get(mini.id)
    assert read.summary == "A Mac." and [fact.text for fact in read.facts] == ["Needs Ethernet."]
    with pytest.raises(NoSuchPage):
        wiki.get(extra.id)
    assert log(wiki)[0] == ("You", "Undo chg_night_1")
    assert "June-Undoes: chg_night_1" in git(wiki, "log", "-1", "--format=%B")
    with pytest.raises(WikiError):
        wiki.undo("chg_never_happened")


def test_an_undo_that_would_tear_up_later_work_is_refused(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    wiki.set_summary(mini.id, "The Mac on the shelf.", change="chg_1")
    wiki.set_summary(mini.id, "The Mac on the shelf, by the window.", change="chg_2")
    head = wiki.head()
    with pytest.raises(UndoConflict):
        wiki.undo("chg_1")
    assert wiki.head() == head and wiki.hand_edits() == []
    assert wiki.get(mini.id).summary == "The Mac on the shelf, by the window."


def test_reopening_finds_everything_again(wiki):
    mini = wiki.create("device", "Mac mini", aliases=["the Mac"])
    wiki.add_fact(mini.id, "Needs Ethernet.", source=NOTE)
    again = WikiStore(wiki.root)
    assert again.get(mini.id) == wiki.get(mini.id)
    assert again.find("The Mac").id == mini.id and again.head() == wiki.head()
    assert again.changed_since(git(wiki, "rev-list", "--max-parents=0", "HEAD").strip()) == ["devices/mac-mini.md"]


def test_a_change_cut_short_is_cleaned_up_on_the_next_start(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    # As if the server died half way through a change:
    (wiki.root / ".git" / JOURNAL).write_text("Rewrite summaries")
    wiki.path_of(mini.id).write_text("half a page")
    (wiki.root / "people").mkdir()
    (wiki.root / "people" / "nobody.md").write_text("not finished")

    again = WikiStore(wiki.root)
    assert again.get(mini.id).summary == "A Mac." and again.hand_edits() == [] and again.broken == {}
    assert not (wiki.root / ".git" / JOURNAL).exists()


def test_edits_made_by_hand_are_noticed_and_left_alone(wiki):
    mini = wiki.create("device", "Mac mini", summary="A Mac.")
    path = wiki.path_of(mini.id)
    path.write_text(path.read_text().replace("A Mac.", "My Mac, edited in an editor."))
    (wiki.root / "devices" / "scribble.md").write_text("just some notes, not a page")

    again = WikiStore(wiki.root)  # no journal: these are someone's edits, not a crash
    assert again.get(mini.id).summary == "My Mac, edited in an editor."
    assert sorted(again.hand_edits()) == ["devices/mac-mini.md", "devices/scribble.md"]
    assert list(again.broken) == ["devices/scribble.md"] and "line 1" in again.broken["devices/scribble.md"]


def test_the_wiki_ignores_git_settings_from_outside(wiki, tmp_path, monkeypatch):
    # A hook or a signing rule from the user's own git setup must not run here.
    config = tmp_path / "gitconfig"
    config.write_text("[commit]\n\tgpgsign = true\n[core]\n\thooksPath = /nonexistent\n[user]\n\tname = Someone Else\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    wiki.create("person", "Sam")
    assert log(wiki)[0] == ("June", "Add Sam")
