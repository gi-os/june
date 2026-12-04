"""What an install that is cut off, or a card that runs out, leaves behind (issue 583): nothing. At start every staged
copy goes (a restart ends the cards), and so does an app folder that never became an app or whose first runs never
finished. A card that runs out loses its copy on the next round. On the fake workroom."""

from __future__ import annotations

import datetime as dt
import logging

import pytest

from app_rig import make_rig, play, write_app
from june_server import clock
from june_server.errors import ApiError


def pending(rig) -> list[str]:
    folder = rig.packages.store.root / ".pending"
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


TOKEN = "sample-token-not-real"


def keys_of(rig, install_id: str):
    return rig.packages.store.root / ".keys" / install_id


def test_a_restart_removes_every_staged_copy(tmp_path):
    rig = make_rig(tmp_path)
    card = play(lambda: rig.packages.propose_install(write_app(tmp_path / "library")))
    assert len(pending(rig)) == 1 and rig.proposals.get(card.id).status == "waiting"
    again = make_rig(tmp_path)  # the server starts again on the same data
    assert pending(again) == []


def test_a_card_that_runs_out_loses_its_staged_copy(tmp_path, monkeypatch):
    rig = make_rig(tmp_path)
    card = play(lambda: rig.packages.propose_install(write_app(tmp_path / "library")))
    waiting = play(lambda: rig.packages.propose_install(write_app(tmp_path / "other", manifest=_other_manifest())))
    assert len(pending(rig)) == 2 and rig.packages.tidy_staged() == []  # both still wait
    rig.proposals.get(card.id).expires_at = clock.now() - dt.timedelta(seconds=1)
    assert rig.packages.tidy_staged() == [card.id]
    assert len(pending(rig)) == 1 and rig.proposals.get(waiting.id).status == "waiting"
    said = play(lambda: rig.approve(waiting.id))  # the one still waiting installs from its own copy
    assert said.startswith("done"), said
    assert pending(rig) == []


def test_a_card_that_runs_out_shows_no_files_once_its_copy_goes(tmp_path):
    rig = make_rig(tmp_path)
    card = play(lambda: rig.packages.propose_install(write_app(tmp_path / "library")))
    assert rig.packages.files(card.id)  # the card's files, while it waits
    rig.proposals.get(card.id).expires_at = clock.now() - dt.timedelta(seconds=1)
    assert rig.packages.tidy_staged() == [card.id]
    for read in (lambda: rig.packages.files(card.id), lambda: rig.packages.file(card.id, "view.py")):
        with pytest.raises(ApiError) as ended:
            read()
        assert ended.value.status == 404

def test_an_app_folder_that_never_became_an_app_is_removed_at_start(tmp_path):
    rig = make_rig(tmp_path)
    install_id = play(lambda: rig.install(write_app(tmp_path / "library")))
    half = rig.packages.store.root / "app_0000abcd"
    (half / "package").mkdir(parents=True)
    (half / "package" / "app.toml").write_text("[app]\n")  # cut off before its app.json was written
    again = make_rig(tmp_path)
    assert not half.exists()
    assert again.packages.store.ids() == [install_id]  # an installed app stays, as it was
    assert again.packages.store.get(install_id).installing is False


def test_an_install_cut_off_during_its_first_runs_is_removed_at_start(tmp_path, monkeypatch):
    rig = make_rig(tmp_path)
    seen = {}
    first_runs = rig.packages._first_runs

    async def watched(record, manifest):
        seen["installing"] = rig.packages.store.get(record.install_id).installing  # what a kill now would leave on disk
        seen["install_id"] = record.install_id
        await first_runs(record, manifest)

    monkeypatch.setattr(rig.packages, "_first_runs", watched)
    install_id = play(lambda: rig.install(write_app(tmp_path / "library")))
    assert seen == {"installing": True, "install_id": install_id}
    assert rig.packages.store.get(install_id).installing is False  # finished: an app like any other
    record = rig.packages.store.get(install_id)
    record.installing = True  # as a server killed during the first runs left it
    rig.packages.store.save(record)
    again = make_rig(tmp_path)
    assert again.packages.store.ids() == [] and not (again.packages.store.root / install_id).exists()


@pytest.mark.parametrize("text", ["{not json", "[]", "{}", '"app"', '{"accounts": 5}'])
def test_a_folder_whose_app_json_cannot_be_read_stays_with_its_keys(tmp_path, caplog, text):
    rig = make_rig(tmp_path)
    install_id = play(lambda: rig.install(write_app(tmp_path / "library")))
    rig.packages.store.put_key(install_id, "card-1", TOKEN)
    (rig.packages.store.root / install_id / "app.json").write_text(text)
    with caplog.at_level(logging.WARNING, logger="june.app_packages"):
        again = make_rig(tmp_path)  # the server still starts
    assert (rig.packages.store.root / install_id / "package").is_dir()  # it may be an app: never removed on a guess
    assert keys_of(rig, install_id).is_dir() and "can't be read" in caplog.text
    assert again.packages.store.all() == []


def test_an_install_cut_off_goes_with_its_keys_at_start_and_an_installed_apps_keys_stay(tmp_path):
    rig = make_rig(tmp_path)
    cut = play(lambda: rig.install(write_app(tmp_path / "library")))
    kept = play(lambda: rig.install(write_app(tmp_path / "other", manifest=_other_manifest())))
    for install_id in (cut, kept):
        rig.packages.store.put_key(install_id, "card-1", TOKEN)
    record = rig.packages.store.get(cut)
    record.installing = True  # an account was added while its first runs went, then the server was killed
    rig.packages.store.save(record)
    half = rig.packages.store.root / "app_0000abcd"
    (half / "package").mkdir(parents=True)  # cut off before its app.json was written, with a key already
    rig.packages.store.put_key("app_0000abcd", "card-1", TOKEN)
    rig.packages.store.put_key("app_0000beef", "card-1", TOKEN)  # a key no app folder owns
    again = make_rig(tmp_path)
    for install_id in (cut, "app_0000abcd", "app_0000beef"):
        assert not (again.packages.store.root / install_id).exists() and not keys_of(again, install_id).exists(), install_id
    assert again.packages.store.ids() == [kept] and again.packages.store.token(kept, "card-1") == TOKEN


def test_an_install_that_fails_in_its_first_runs_leaves_no_key(tmp_path, monkeypatch):
    rig = make_rig(tmp_path)
    seen = {}

    async def failing(record, manifest):
        rig.packages.store.put_key(record.install_id, "card-1", TOKEN)  # an account added while they went
        seen["install_id"] = record.install_id
        raise RuntimeError("the view stopped")

    monkeypatch.setattr(rig.packages, "_first_runs", failing)
    card = play(lambda: rig.packages.propose_install(write_app(tmp_path / "library")))
    said = play(lambda: rig.approve(card.id))
    assert said.startswith("failed"), said
    assert rig.packages.store.ids() == [] and not (rig.packages.store.root / seen["install_id"]).exists()
    assert not keys_of(rig, seen["install_id"]).exists()


def test_a_file_or_a_link_in_pending_goes_and_what_a_link_points_to_stays(tmp_path):
    rig = make_rig(tmp_path)
    pending = rig.packages.store.root / ".pending"
    pending.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    (outside / "inside").mkdir(parents=True)
    (outside / "note.txt").write_text("kept\n")
    (pending / "stray").write_text("x")
    (pending / "link").symlink_to(outside / "note.txt")
    (pending / "folder_link").symlink_to(outside, target_is_directory=True)
    assert rig.packages.store.clear_leftovers() == [".pending/folder_link", ".pending/link", ".pending/stray"]
    assert list(pending.iterdir()) == []
    assert (outside / "note.txt").read_text() == "kept\n" and (outside / "inside").is_dir()


def test_an_app_removed_before_its_install_finished_cant_be_put_back(tmp_path):
    rig = make_rig(tmp_path)

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "library"))
        record = rig.packages.store.get(install_id)
        record.installing = True  # removed while its first runs went
        rig.packages.store.save(record)
        removed = await rig.packages.remove(install_id)
        return install_id, removed["undo"]["args"]["aside"]

    install_id, aside = play(scenario)
    assert rig.packages.can_put_back(install_id, aside) is False
    with pytest.raises(ApiError) as refused:
        rig.packages.put_back(install_id, aside)
    assert refused.value.status == 409 and rig.packages.store.ids() == []


def _other_manifest() -> str:
    from app_rig import MANIFEST

    return MANIFEST.replace('id = "example.library"', 'id = "example.other"').replace('name = "Library"', 'name = "Other"')
