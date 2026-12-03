"""``june app import-truffle`` (app_packages/truffle.py): Truffle remote connectors as June packages.

The fixtures are invented, in the shape Deepshard's public docs show; nothing is copied from a real Truffle app."""

from __future__ import annotations

from pathlib import Path

import pytest

from june_server.app_packages.kit import run
from june_server.app_packages.manifest import parse
from june_server.app_packages.truffle import REFUSED, TruffleError, YamlError, import_truffle, load_yaml

FIXTURES = Path(__file__).with_name("fixtures") / "truffle"


def test_a_remote_connector_becomes_a_june_connector_package():
    done = import_truffle(FIXTURES / "remote")
    manifest = parse(done.manifest)
    assert (manifest.id, manifest.name, manifest.version, manifest.publisher) == ("truffle.notes", "Example Notes", "0.1.0", "Imported from Truffle")
    assert manifest.does == "Search and add notes: through the notes service's remote MCP server."
    assert manifest.tools_url == "https://mcp.notes.example.org/mcp" and manifest.parts == ["tools"]
    account = manifest.accounts[0]
    assert (account.id, account.sign_in, account.many, account.issuer) == ("main", "oauth", True, "https://auth.notes.example.org")
    assert account.scopes_read == () and account.scopes_write == ("notes:read", "notes:write")
    assert account.token_can_write  # Truffle doesn't split read from write: the card says so
    assert "not-a-real-client-secret" not in done.manifest and "18791" not in done.manifest
    for name in ("metadata.icon_file", "metadata.foreground.connector.transport", "metadata.foreground.connector.identity",
                 "steps[0].client_secret", "steps[0].client_id_env", "steps[0].redirect_uri", "steps[1] (welcome)", "alias_from"):  # fmt: skip
        assert name in done.dropped


def test_only_remote_connectors_are_imported(tmp_path):
    base = (FIXTURES / "remote" / "truffile.yaml").read_text()
    cases = {
        "process": base.replace("    connector:\n", "    process:\n      cmd: python app.py\n    connector:\n"),
        "background": base.replace("  foreground:\n", "  background:\n    process:\n      cmd: python poll.py\n  foreground:\n"),
        "version": base.replace("truffile_version: 5", "truffile_version: 4"),
    }
    for name, text in cases.items():
        (tmp_path / f"{name}.yaml").write_text(text)
        with pytest.raises(TruffleError) as caught:
            import_truffle(tmp_path / f"{name}.yaml")
        assert str(caught.value) == REFUSED, name
    (tmp_path / "plain.yaml").write_text(base.replace("https://mcp.notes.example.org/mcp", "http://mcp.notes.example.org/mcp"))
    with pytest.raises(TruffleError, match="https"):
        import_truffle(tmp_path / "plain.yaml")


def test_the_yaml_reader_refuses_what_it_doesnt_read():
    assert load_yaml("a:\n- b: 1\n  c: [x, 'y']\n- d\n") == {"a": [{"b": 1, "c": ["x", "y"]}, "d"]}
    for text, said in (("a: &anchor 1\n", "anchors"), ("a: |\n  text\n", "block text"), ("a: {b: 1}\n", "flow mappings"),
                       ("a: 1\na: 2\n", "twice"), ("a:\n\tb: 1\n", "tabs")):  # fmt: skip
        with pytest.raises(YamlError, match=said):
            load_yaml(text)


def test_the_command_writes_the_package_and_lists_what_it_dropped_by_name_only(tmp_path):
    said: list[str] = []
    out = tmp_path / "notes"
    assert run(["import-truffle", str(FIXTURES / "remote"), "--out", str(out)], say=said.append) == 0
    assert parse((out / "app.toml").read_text()).id == "truffle.notes"
    text = "\n".join(said)
    assert "steps[0].client_secret" in text and "not-a-real-client-secret" not in text
    assert "its token can write even when the account is read only" in text
    assert run(["check", str(out), "--no-run"], say=said.append) == 0
