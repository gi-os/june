"""``june app install`` and ``june app check`` on a server or machine with no workroom (#473).

``install`` says what the running June made of the package: the card to approve, or plainly why not. ``check`` says first
that nothing was run, and doesn't count that as a problem with the package."""

from __future__ import annotations

import asyncio
import threading
import time

from app_rig import make_rig, write_app
from june_server.app_packages import kit
from test_app_kit import said_by


def serve_after(rig, seconds: float) -> threading.Thread:
    """The running server, which looks at its inbox every few seconds."""

    def look() -> None:
        time.sleep(seconds)
        asyncio.run(rig.packages.take_inbox())

    thread = threading.Thread(target=look)
    thread.start()
    return thread


def test_install_on_a_server_with_no_workroom_says_so_and_asks_for_nothing(tmp_path):
    rig = make_rig(tmp_path, backend=False)  # a server with no workroom
    folder = write_app(tmp_path / "library")  # a view, tools and a background part: all of them need one
    said: list[str] = []
    server = serve_after(rig, 0.4)
    code = kit.install(folder, rig.packages.store.root.parent, say=said.append, wait=20)
    server.join()
    assert code == 1
    assert said[0].startswith("Sent Library 1.0.0 to June (sha256:")
    assert said[-1] == "Library needs the workroom, and this server has none. It was not installed."
    assert "Approve it on your phone" not in " ".join(said) and len(said) == 2
    assert rig.proposals.all("waiting") == []  # no card was made
    refused = next((rig.packages.inbox() / ".refused").iterdir()) / "refused.txt"
    assert "needs the workroom" in refused.read_text()  # and it is still there, as before


def test_a_view_that_reaches_nothing_is_refused_the_same_way_on_a_server_with_no_workroom(tmp_path):
    rig = make_rig(tmp_path, backend=False)
    kit.run(["new", str(tmp_path / "tip-jar"), "--view"], say=lambda line: None)  # a view, no tools and no network
    said: list[str] = []
    server = serve_after(rig, 0.4)
    code = kit.install(tmp_path / "tip-jar", rig.packages.store.root.parent, say=said.append, wait=20)
    server.join()
    assert code == 1 and said[-1].endswith("needs the workroom, and this server has none. It was not installed.")


def test_install_on_a_server_that_can_run_it_says_to_approve_it_on_the_phone(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "library")
    said: list[str] = []
    server = serve_after(rig, 0.4)
    code = kit.install(folder, rig.packages.store.root.parent, say=said.append, wait=20)
    server.join()
    assert code == 0 and said[-1] == "Approve it on your phone."
    assert [proposal.intent.kind for proposal in rig.proposals.all("waiting")] == ["app.install"]


def test_install_with_nobody_listening_says_the_server_hasnt_picked_it_up(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "library")
    said: list[str] = []
    code = kit.install(folder, rig.packages.store.root.parent, say=said.append, wait=0.3)
    assert code == 0 and said[-1].startswith("June hasn't picked it up yet. Is the server running?")
    assert "Approve it on your phone" not in " ".join(said)
    assert any(path for path in rig.packages.inbox().iterdir() if not path.name.startswith("."))  # it waits there for her


def test_check_with_no_workroom_says_so_first_and_it_is_not_a_problem_with_the_package(tmp_path):
    kit.run(["new", str(tmp_path / "tip-jar")], say=lambda line: None)
    code, text = said_by(["check", str(tmp_path / "tip-jar")])
    lines = text.splitlines()
    assert code == 0, text
    assert lines[0] == "No workroom on this machine, so the sample run was skipped. To run it as a plain program here, add --run-here (only for code you trust)."
    assert "✗" not in text and "to fix" not in text and "didn't run on the samples" not in text
    assert any(line.startswith("Clean, but not run here. Digest sha256:") for line in lines)


def test_check_with_no_workroom_still_reports_what_is_wrong_with_the_package(tmp_path):
    folder = write_app(tmp_path / "library")
    (folder / "view.py").write_text((folder / "view.py").read_text() + "\n# card 4111 1111 1111 1111 for testing\n")
    code, text = said_by(["check", str(folder)])
    problems = [line for line in text.splitlines() if line.startswith("✗ ")]
    assert code == 1 and text.splitlines()[0].startswith("No workroom on this machine")
    assert any(line.startswith("✗ view.py holds what looks like a secret") for line in problems) and "4111" not in text
    assert f"{len(problems)} to fix." in text  # what is counted is what is shown ...
    assert not any("workroom" in line or "didn't run on the samples" in line for line in problems)  # ... and the missing workroom is not one of them
