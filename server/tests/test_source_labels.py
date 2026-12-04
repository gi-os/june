"""A fact's source label is written with codes, card numbers and passwords taken out, by the one writer of pages.

Every code and number here is invented.
"""

from __future__ import annotations

import re
import subprocess
from types import SimpleNamespace

import pytest

from june_server import clock
from june_server.memory import pagefile, sourcelabels
from june_server.memory.pagefile import SOURCE_KINDS, Source, source_title
from june_server.memory.store import WikiStore
from test_local_model import fake_model  # noqa: F401 (the fixture)
from test_mcp import model_client, pair, pages, said  # noqa: F401 (the fixtures)

SAID = "My bank sign-in code is 482913 and my card is 4111 1111 1111 1111 and the key is tango-61-lemon"
PRIVATE = ("482913", "4111", "1111 1111", "tango-61-lemon")


def nothing_private(text: str) -> bool:
    return not any(value in text for value in PRIVATE)


def page_text(state, page_id: str) -> str:
    return state.mine.store.path_of(page_id).read_text(encoding="utf-8")


# --- the audit's case, from chat and from a Desk task, and the route ----------------------------------------------------


def test_a_fact_remembered_from_what_the_owner_said_keeps_no_code_in_its_source_label(client):
    state = client.app.state.june
    state.remember("Bank", "place", "The bank sends a sign-in code by text.", SAID)
    page = state.mine.store.find("Bank")
    text = page_text(state, page.id)
    assert nothing_private(text) and "(src:" in text  # the fact has its source, the label is the clean one
    shown = client.get(f"/v1/wiki/pages/{page.id}").json()
    titles = [fact["source"]["title"] for fact in shown["facts"] if fact.get("source")]
    assert titles and all(nothing_private(title) for title in titles)
    index_titles = [row[0] for row in state.mine.index._db.execute("SELECT title FROM sources")]
    assert all(nothing_private(title) for title in index_titles)


def test_the_same_from_a_desk_task_and_from_a_tool_call(client):
    state = client.app.state.june
    state.remember("Bank", "place", "The bank texts a code.", SAID, asked_for=True)
    state.remember("Card", "project", "A card is on file.", SAID, cloud=True)
    for title in ("Bank", "Card"):
        assert nothing_private(page_text(state, state.mine.store.find(title).id))


def test_a_secret_that_straddles_the_cut_is_taken_out_before_it_is_cut():
    long = "Please keep this safe " + "x" * 38 + " my card is 4111 1111 1111 1111 thanks"
    assert len(long) > 80
    cut = source_title(long, "chat")
    assert not re.search(r"\d{4}", cut) and len(cut) <= 80  # not a half of the number
    assert source_title(cut, "chat") == cut  # and it is the same words in, same words out
    assert source_title("", "chat") == "Chat" and source_title("   ", "message") == "Message"


@pytest.mark.parametrize("kind", SOURCE_KINDS)
def test_every_kind_of_source_is_written_clean_by_the_one_writer(kind, tmp_path):
    store = WikiStore(tmp_path / "wiki")
    page = store.create("project", "Account")
    store.add_fact(page.id, "A fact about the account.", source=Source(kind, "src_" + kind, SAID))
    store.add_facts(page.id, [{"text": "Another fact.", "source": Source(kind, "src_two_" + kind, "Subject: code 482913, card 4111 1111 1111 1111")}])
    text = store.path_of(page.id).read_text(encoding="utf-8")
    assert nothing_private(text)
    assert all(nothing_private(fact.source.title) for fact in store.get(page.id).facts)


# --- what is read: an MCP page, and the "From:" line of a card thread -------------------------------------------------------


def old_way(state, page_id: str, raw: str) -> None:
    """Put a label on the page as an older version wrote it, and commit it, as a fact written then would be."""
    store = state.mine.store
    path = store.path_of(page_id)
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"(\[chat: )[^\]]*(\]\(src:)", lambda m: m.group(1) + raw + m.group(2), text), encoding="utf-8")
    store._git("add", "-A")
    store._git("commit", "-q", "-m", "an older version wrote this")


def test_an_mcp_page_read_shows_a_clean_label_even_for_one_written_the_old_way(model_client):  # noqa: F811
    token = pair(model_client)
    state = model_client.app.state.june
    state.remember("Maya", "person", "Maya plays piano.", "she plays piano", cloud=True)  # said to Claude, so Claude may read it
    page = state.mine.store.find("Maya")
    old_way(state, page.id, SAID)
    assert not nothing_private(page_text(state, page.id))  # it is raw on disk, as an old one is
    shown = said(model_client, token, "read_page", name="Maya")
    assert nothing_private(shown) and "Maya plays piano." in shown


def test_the_from_line_of_a_card_thread_is_clean():
    from june_server.threads import Chat

    card = SimpleNamespace(
        id="card_x", tag="Reminder", title="Call the bank", body="", created_at=clock.now(),
        sources=[SimpleNamespace(kind="chat", title=SAID), SimpleNamespace(kind="mail", title="Your code is 482913")],
    )
    text = Chat._card_message(card).text
    assert nothing_private(text) and "From:" in text


# --- what was written before: the start pass ---------------------------------------------------------------------------------


def test_labels_written_the_old_way_are_rewritten_once_in_one_commit_and_the_owner_is_told(client):
    state = client.app.state.june
    state.remember("Bank", "place", "The bank texts a code.", "a code from the bank")
    page = state.mine.store.find("Bank")
    old_way(state, page.id, SAID)
    state.mine.index.remember_source("src_old", "chat", "x", "2026-12-01T00:00:00Z")
    state.mine.index._db.execute("UPDATE sources SET title = ? WHERE id = 'src_old'", (SAID,))
    commits = len(state.mine.store._git("log", "--format=%H").split())
    state._clean_source_labels()
    assert nothing_private(page_text(state, page.id))
    assert len(state.mine.store._git("log", "--format=%H").split()) == commits + 1  # one commit, with a plain message
    assert state.mine.store._git("log", "-1", "--format=%s").strip() == "Take private details out of source labels"
    assert all(nothing_private(row[0]) for row in state.mine.index._db.execute("SELECT title FROM sources"))
    told = [item for item in state.activity.page().items if "source label" in item.title]
    assert len(told) == 1 and nothing_private(f"{told[0].title} {told[0].detail}")
    state._clean_source_labels()  # the next start: nothing to rewrite, nothing written, nothing said
    assert len(state.mine.store._git("log", "--format=%H").split()) == commits + 1
    assert len([i for i in state.activity.page().items if "source label" in i.title]) == 1


# --- the history: plan and apply -------------------------------------------------------------------------------------------


def make_history(tmp_path):
    store = WikiStore(tmp_path / "data" / "mine" / "wiki")
    page = store.create("project", "Account")
    store.add_fact(page.id, "A fact about the account.", source=Source("chat", "src_one", "plain words"))
    path = store.path_of(page.id)
    path.write_text(re.sub(r"(\[chat: )[^\]]*(\]\(src:)", lambda m: m.group(1) + SAID + m.group(2), path.read_text(encoding="utf-8")), encoding="utf-8")
    store._git("add", "-A")
    store._git("commit", "-q", "-m", "an older version wrote this")
    store.clean_source_titles()  # what the start does: the pages are clean now, the history is not
    return store, tmp_path / "data"


def history(store) -> str:
    return subprocess.run(["git", "-C", str(store.root), "log", "--all", "-p", "--no-color"], capture_output=True, text=True).stdout


def test_plan_counts_and_prints_no_words_and_apply_rewrites_after_a_copy(tmp_path):
    store, data = make_history(tmp_path)
    assert not nothing_private(history(store))  # the old commit still has the raw label
    said_out: list[str] = []
    assert sourcelabels.run(["--data-dir", str(data), "plan"], say=said_out.append) == 0
    shown = "\n".join(said_out)
    assert "ommits of the wiki" in shown and nothing_private(shown)
    assert sourcelabels.plan(store.root)["commits"] >= 1
    # apply says no without --yes, and while June runs
    assert sourcelabels.run(["--data-dir", str(data), "apply"], say=said_out.append) == 1
    assert sourcelabels.run(["--data-dir", str(data), "apply", "--yes"], say=said_out.append, lock=lambda folder: None) == 1
    assert not nothing_private(history(store))
    done: list[str] = []
    assert sourcelabels.run(["--data-dir", str(data), "apply", "--yes"], say=done.append) == 0
    after = sourcelabels.plan(store.root)
    assert nothing_private(history(store)) and (after["commits"], after["labels"], after["now"]) == (0, 0, 0)
    copies = list((data / "mine").glob("wiki.copy-*"))
    assert len(copies) == 1
    assert not nothing_private(history(WikiStore(copies[0])))  # the copy has the old history: the owner decides when it goes
    assert "A fact about the account." in store.path_of(store.find("Account").id).read_text(encoding="utf-8")  # the facts are as they were
    assert nothing_private("\n".join(done))


def test_apply_refuses_a_wiki_with_changes_that_are_not_committed(tmp_path):
    store, data = make_history(tmp_path)
    store.path_of(store.find("Account").id).write_text("changed\n", encoding="utf-8")
    said_out: list[str] = []
    assert sourcelabels.run(["--data-dir", str(data), "apply", "--yes"], say=said_out.append) == 1
    assert not list((data / "mine").glob("wiki.copy-*"))  # it stopped before the copy: nothing was rewritten
    assert not nothing_private(history(store))


def test_cleaning_a_label_twice_gives_the_same_words_whatever_mask_it_holds():
    """A later masking rule that read a mask as a secret would make a commit at every start: pinned here."""
    from june_server.redact_text import CODE, LINK, PASSWORD

    for mask in (CODE, LINK, PASSWORD, "(sign-in code removed)", "[card number removed]", "[key removed]", "[code removed]"):
        label = f"Re: {mask} and your note"
        once = source_title(label, "mail")
        assert source_title(once, "mail") == once, mask


def test_a_failure_after_the_rewrite_says_the_history_was_rewritten(tmp_path, monkeypatch):
    store, data = make_history(tmp_path)
    real = sourcelabels._git

    def fails_on_cleanup(root, *args, **more):
        if args and args[0] == "reflog":
            raise RuntimeError("git reflog failed")
        return real(root, *args, **more)

    monkeypatch.setattr(sourcelabels, "_git", fails_on_cleanup)
    said_out: list[str] = []
    assert sourcelabels.run(["--data-dir", str(data), "apply", "--yes"], say=said_out.append) == 1
    shown = "\n".join(said_out)
    assert "history was rewritten" in shown and "Nothing was changed" not in shown
    assert sourcelabels.plan(store.root)["commits"] == 0  # and so it was


def test_plan_says_how_many_commits_apply_goes_through(tmp_path):
    store, data = make_history(tmp_path)
    said_out: list[str] = []
    assert sourcelabels.run(["--data-dir", str(data), "plan"], say=said_out.append) == 0
    assert f"{sourcelabels.plan(store.root)['all']} commits; apply goes through each of them" in "\n".join(said_out)


def test_a_mask_in_parentheses_stays_and_a_value_in_parentheses_goes():
    from june_server.redact import redact as full
    from june_server.redact_text import redact_all

    for kept in ("(password removed)", "Re: (password removed) and your note", "(sign-in code removed)"):
        assert full(kept) == kept and redact_all(kept) == kept
    for value in ("(password hunter2-Tiger)", "Use the shared login (password hunter2-Tiger) to get in.", "Router admin (passwd Xk9#mPq2)", "(passphrase correct-horse-42)"):
        assert not any(v in full(value) or v in redact_all(value) for v in ("hunter2-Tiger", "Xk9#mPq2", "correct-horse-42")), value
