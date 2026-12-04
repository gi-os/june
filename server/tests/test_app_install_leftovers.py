"""What an install that is cut off, or a card that runs out, leaves behind (issue 583): nothing. At start every staged
copy goes (a restart ends the cards), and so does an app folder that never became an app or whose first runs never
finished. A card that runs out loses its copy on the next round. On the fake workroom."""

from __future__ import annotations

import datetime as dt

import pytest

from app_rig import make_rig, play, write_app
from june_server import clock
from june_server.errors import ApiError


def pending(rig) -> list[str]:
    folder = rig.packages.store.root / ".pending"
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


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


def test_a_folder_whose_app_json_cannot_be_read_stays(tmp_path):
    rig = make_rig(tmp_path)
    install_id = play(lambda: rig.install(write_app(tmp_path / "library")))
    (rig.packages.store.root / install_id / "app.json").write_text("{not json")
    make_rig(tmp_path)
    assert (rig.packages.store.root / install_id / "package").is_dir()  # it may hold an app's keys: never removed on a guess


def _other_manifest() -> str:
    from app_rig import MANIFEST

    return MANIFEST.replace('id = "example.library"', 'id = "example.other"').replace('name = "Library"', 'name = "Other"')
