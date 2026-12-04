"""``GET /proposals/{id}/files`` and ``GET /proposals/{id}/files/{path}`` (contract 0.11, Actions and App packages): the
files of the package an install or update card pins, so the app can show every line before the owner signs. On the
fake workroom."""

from __future__ import annotations

import hashlib
from urllib.parse import quote

import contract
from app_rig import make_rig, write_app
from helpers import ok
from test_app_packages import bumped


def rigged(client, tmp_path):
    """The sample server with the rig's packages, whose cards land in the server's own proposals."""
    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    rig.packages.proposals = state.proposals
    return state, rig


def files(client, proposal_id: str) -> list[dict]:
    return ok(client.get(f"/v1/proposals/{proposal_id}/files"), [contract.PACKAGE_FILE])


def test_an_install_card_lists_every_file_and_serves_each_text_file_as_the_card_pins_it(client, tmp_path):
    _, rig = rigged(client, tmp_path)
    folder = write_app(tmp_path / "library", more={"docs/read me.md": "# Library\n\nRenews your loans.\n"})
    (folder / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    card = client.portal.call(rig.packages.propose_install, folder)
    listed = files(client, card.id)
    package = rig.packages.check(folder, "outside")
    assert [(f["path"], f["size"], f["sha256"], f["text"]) for f in listed] == [(f.path, f.size, f.sha256, f.text) for f in package.files]
    assert "docs/read me.md" in [f["path"] for f in listed] and all("change" not in f for f in listed)
    for listed_file in (f for f in listed if f["text"]):
        got = client.get(f"/v1/proposals/{card.id}/files/{quote(listed_file['path'])}")  # each part percent-encoded
        assert got.status_code == 200, got.text
        assert got.content == (folder / listed_file["path"]).read_bytes()
        assert got.headers["content-type"] == "text/plain; charset=utf-8"
        assert got.headers["x-content-type-options"] == "nosniff" and "sandbox" in got.headers["content-security-policy"]
    # Not text: listed, never served.
    assert next(f for f in listed if f["path"] == "icon.png")["text"] is False
    assert client.get(f"/v1/proposals/{card.id}/files/icon.png").status_code == 404
    # Only a path on the card's own list is read.
    for path in ("nothing.py", "../app.json", "..%2F..%2Fapp.json", "", "tools"):
        assert client.get(f"/v1/proposals/{card.id}/files/{path}").status_code == 404, path
    # An install has no old version.
    assert client.get(f"/v1/proposals/{card.id}/files/view.py?old=true").status_code == 404


def test_a_file_is_served_from_the_copy_the_card_pins_not_the_folder_it_came_from(client, tmp_path):
    _, rig = rigged(client, tmp_path)
    folder = write_app(tmp_path / "library")
    card = client.portal.call(rig.packages.propose_install, folder)
    pinned = (folder / "view.py").read_bytes()
    (folder / "view.py").write_text("print('something else')\n")  # the folder changed after the card was made
    assert client.get(f"/v1/proposals/{card.id}/files/view.py").content == pinned
    staged = rig.packages._shown[card.id].staged
    (staged / "view.py").write_text("print('changed in the copy')\n")  # never served as if it were what the card pins
    refused = client.get(f"/v1/proposals/{card.id}/files/view.py")
    assert refused.status_code == 409 and "changed in the copy" not in refused.text


def test_an_update_card_marks_what_changed_and_serves_the_old_text(client, tmp_path):
    state, rig = rigged(client, tmp_path)
    rig.packages.proposals = rig.proposals  # the install goes through the rig's own card
    install_id = client.portal.call(rig.install, write_app(tmp_path / "v1", more={"notes.txt": "old notes\n", "gone.txt": "bye\n"}))
    rig.packages.proposals = state.proposals
    v2 = write_app(tmp_path / "v2", manifest=bumped("1.0.1"), view="print('{\"blocks\": []}')\n", more={"notes.txt": "old notes\n", "new.txt": "hello\n"})
    old_view = (tmp_path / "v1" / "view.py").read_bytes()
    asked = client.portal.call(rig.packages.update, install_id, v2, "outside")
    card = asked["proposal"]
    listed = {f["path"]: f for f in files(client, card.id)}
    assert listed["view.py"]["change"] == "changed" and listed["app.toml"]["change"] == "changed"
    assert listed["new.txt"]["change"] == "added" and listed["gone.txt"]["change"] == "removed"
    assert "change" not in listed["notes.txt"] and "change" not in listed["background.py"]
    assert listed["view.py"]["sha256"] == hashlib.sha256((v2 / "view.py").read_bytes()).hexdigest()  # the new file's
    assert listed["gone.txt"]["sha256"] == hashlib.sha256(b"bye\n").hexdigest()  # a removed file's, as it was
    view = f"/v1/proposals/{card.id}/files/view.py"
    assert client.get(view).text == "print('{\"blocks\": []}')\n"
    assert client.get(view + "?old=true").content == old_view
    assert client.get(f"/v1/proposals/{card.id}/files/gone.txt?old=true").text == "bye\n"
    assert client.get(f"/v1/proposals/{card.id}/files/gone.txt").status_code == 404  # removed: only its old text
    assert client.get(f"/v1/proposals/{card.id}/files/new.txt?old=true").status_code == 404  # added: no old text


def test_a_card_that_ended_keeps_no_files_and_other_proposals_have_none(client, tmp_path):
    state, rig = rigged(client, tmp_path)
    card = client.portal.call(rig.packages.propose_install, write_app(tmp_path / "library"))
    assert files(client, card.id)
    denied = client.post(f"/v1/proposals/{card.id}", json={"decision": "deny", "revision": card.revision})
    assert denied.status_code == 200, denied.text
    ended = client.get(f"/v1/proposals/{card.id}/files")
    assert ended.status_code == 404 and ended.json()["error"]["code"] == "not_found"
    assert client.get(f"/v1/proposals/{card.id}/files/view.py").status_code == 404
    other = next((p for p in state.proposals.all() if not p.id.startswith("prop_app")), None)
    if other is not None:
        assert client.get(f"/v1/proposals/{other.id}/files").status_code == 404
    assert client.get("/v1/proposals/prop_nothing_here/files").status_code == 404


def test_the_files_routes_need_a_paired_device(anon, tmp_path):
    state = anon.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    rig.packages.proposals = state.proposals
    card = anon.portal.call(rig.packages.propose_install, write_app(tmp_path / "library"))
    assert anon.get(f"/v1/proposals/{card.id}/files").status_code == 401
    assert anon.get(f"/v1/proposals/{card.id}/files/view.py").status_code == 401
