"""Reading and checking app packages (app_packages/manifest.py): fields, files, the digest, install ids and classes."""

from __future__ import annotations

import os

import pytest
from app_rig import MANIFEST, write_app

from june_server.app_packages import manifest as m
from june_server.app_packages.manifest import ManifestError, classify, more_reach, parse, reach, read


def problems(text: str, **options) -> list[str]:
    with pytest.raises(ManifestError) as caught:
        parse(text, **options)
    return caught.value.problems


def test_the_library_reads_with_every_part(tmp_path):
    package = read(write_app(tmp_path / "library"))
    manifest = package.manifest
    assert manifest.id == "example.library" and manifest.parts == ["view", "tools", "background"]
    assert manifest.reaches_internet and manifest.needs_workroom
    assert manifest.account("card").header == ("Authorization", "Bearer {token}")
    assert manifest.schedule.words() == "Every 6 hours"
    assert package.digest.startswith("sha256:") and len(package.digest) == 71
    assert [file.path for file in package.files] == ["app.toml", "background.py", "tools/server.py", "view.py"]


def test_a_field_the_reader_doesnt_know_fails_the_check():
    said = problems(MANIFEST.replace('pebble = "sage"', 'pebble = "sage"\nicon = "x.png"'))
    assert said == ["app.icon isn't a field this server knows"]
    assert "surprise isn't a field this server knows" in problems(MANIFEST + "\n[surprise]\nx = 1\n")[0]


def test_june_names_are_only_for_june_and_the_catalog():
    text = MANIFEST.replace('id = "example.library"', 'id = "june.library"').replace('publisher = "Example Labs"', 'publisher = "June"')
    said = problems(text)
    assert "june. ids are only for June's own apps and the catalog" in said
    assert "The publisher June is only for June's own apps and the catalog" in said
    assert parse(text, trusted=True).id == "june.library"


def test_hosts_are_exact_names_and_writes_are_listed():
    said = problems(MANIFEST.replace('host = "api.library.example.org"', 'host = "*.library.example.org"'))
    assert said == ["hosts[0].host is an exact name in lower case: no wildcard, address or port"]
    address = ".".join(["192", "0", "2", "7"])  # a documentation address, built from parts
    assert problems(MANIFEST.replace('host = "api.library.example.org"', f'host = "{address}"'))[0].startswith("hosts[0].host")
    said = problems(MANIFEST.replace('requests = ["POST /v2/loans/*/renewals"]', 'requests = ["GET /v2/loans"]'))
    assert "tools.tool[2].requests are writes: POST, PUT, PATCH or DELETE and a /path" in said
    said = problems(MANIFEST.replace('queries = ["POST /v2/search"]', 'queries = ["DELETE /v2/holds"]'))
    assert said == ["hosts[0].queries are POST /path requests that only read"]


def test_a_catalog_app_needs_a_license_and_a_source():
    assert "A catalog app needs app.license and app.source" in problems(MANIFEST, catalog=True)


def test_the_background_schedule_is_checked():
    assert "background.every is 15m or more" in problems(MANIFEST.replace('every = "6h"', 'every = "5m"'))
    text = MANIFEST.replace('every = "6h"', 'every = "6h"\nlinks = ["fly_away"]')
    assert "background.links: fly_away isn't one of its tools" in problems(text)


def test_links_and_odd_files_are_refused(tmp_path):
    folder = write_app(tmp_path / "library")
    os.symlink("/etc/hosts", folder / "hosts")
    with pytest.raises(ManifestError) as caught:
        read(folder)
    assert caught.value.problems == ["hosts is a link; a package holds plain files only"]


def test_the_digest_names_every_file_and_its_mode(tmp_path):
    folder = write_app(tmp_path / "library")
    first = read(folder).digest
    (folder / "AGENTS.md").write_text("notes for a coding agent: left out of the digest")
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    assert read(folder).digest == first
    (folder / "view.py").chmod(0o755)
    second = read(folder).digest
    assert second != first
    (folder / "view.py").chmod(0o644)
    (folder / "view.py").write_text((folder / "view.py").read_text() + "\n")
    assert read(folder).digest not in (first, second)


def test_install_ids():
    manifest = parse(MANIFEST)
    made = m.install_id(manifest, set())
    assert made.startswith("app_") and len(made) == 12
    remote = parse('format = 1\n[app]\nid = "example.notes-app"\nname = "Notes"\nversion = "1.0.0"\npublisher = "Example"\ndoes = "Notes"\n'
                   '[tools]\nurl = "https://mcp.notes.example.org/mcp"\n')  # fmt: skip
    assert m.install_id(remote) == "con_notesapp"


def test_tool_classes_can_only_ask_more():
    manifest = parse(MANIFEST)
    assert classify(manifest.tool("list_loans"), "list_loans") == "read"
    assert classify(manifest.tool("renew_loan"), "renew_loan") == "change"
    assert classify(manifest.tool("pay_fine"), "pay_fine") == "spend"
    assert classify(manifest.tool("list_loans"), "list_loans", {"readOnlyHint": False}) == "change"
    assert classify(m.Tool("send_reminder", "read"), "send_reminder") == "send"  # the word check
    assert classify(m.Tool("deleteHold", "read"), "deleteHold") == "change"


def test_more_reach_says_what_an_update_adds():
    old = parse(MANIFEST)
    new = parse(MANIFEST.replace('[[accounts]]', '[[hosts]]\nhost = "images.library.example.org"\nwhy = "Covers"\n\n[[accounts]]', 1))
    assert more_reach(reach(old), reach(old)) == []
    assert more_reach(reach(old), reach(new)) == ["reach images.library.example.org"]
    assert more_reach(reach(old), reach(old, "a new skill")) == ["change what its skill tells June"]
    renamed = parse(MANIFEST.replace('name = "Library"', 'name = "Your Bank"'))
    assert more_reach(reach(old), reach(renamed)) == ["be called Your Bank instead of Library"]
    assert more_reach({k: v for k, v in reach(old).items() if k != "name"}, reach(renamed)) == []  # the caller fills an old one in


def test_the_card_holds_the_digest_and_every_file(tmp_path):
    package = read(write_app(tmp_path / "library"))
    text = m.card(package, "outside")
    assert "Not from the catalog. Says it's from Example Labs" in text
    assert f"Digest: {package.digest}" in text
    assert "Reaches: api.library.example.org (Your loans)" in text
    assert "Tool: pay_fine: spends money (pays City Library)" in text
    assert all(f"File: {file.path} {file.sha256}" in text for file in package.files)
