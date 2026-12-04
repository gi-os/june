"""deploy/update.sh and deploy/install.sh trust signed release tags, not main.

Everything here runs in a throwaway folder: a made-up repository, made-up SSH keys,
fake `uv` and `launchctl` programs. Nothing touches the network or a real key.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None or shutil.which("git") is None,
    reason="needs git and ssh-keygen",
)


def run(cmd, cwd, env, check=True):
    done = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and done.returncode != 0:
        raise AssertionError(f"{cmd} failed:\n{done.stdout}\n{done.stderr}")
    return done


# A stand-in for uv. `pytest` fails (naming a test) when FAKE_UV_FAIL is set; the new version's `june-server
# config-check` refuses (exit 78) with FAKE_CONFIG_REFUSE, or fails to run (exit 1) with FAKE_CONFIG_BROKEN;
# `start-stamp` prints the checkout's commit when FAKE_STAMP_NEW is set (the new version has started) and nothing
# otherwise; `wait-ready` fails with FAKE_NOT_READY, or only the first
# time with FAKE_NOT_READY_ONCE. Where it ran, and which commit the real checkout was on while the tests
# ran, are written next to the call log.
FAKE_UV = r'''echo "uv $*" >> "$FAKE_LOG"
case "$*" in
  *config-check*)
    if [ -n "${FAKE_CONFIG_REFUSE:-}" ]; then
      echo "june-server: [privacy] work_accounts accepts only true or false, without quotes. Found 'false'." >&2
      exit 78
    fi
    if [ -n "${FAKE_CONFIG_BROKEN:-}" ]; then
      echo "error: uv could not run" >&2
      exit 1
    fi ;;
  *start-stamp*)
    [ -n "${FAKE_STAMP_NEW:-}" ] && git -C "$FAKE_CHECKOUT" rev-parse HEAD
    exit 0 ;;
  *wait-ready*)
    if [ -n "${FAKE_NOT_READY:-}" ]; then
      echo "june-server: June did not answer at http://127.0.0.1:8787 within 90 seconds" >&2
      exit 1
    fi
    if [ -n "${FAKE_NOT_READY_ONCE:-}" ] && [ ! -e "$FAKE_LOG.notready" ]; then
      : > "$FAKE_LOG.notready"
      echo "june-server: June did not answer at http://127.0.0.1:8787 within 90 seconds" >&2
      exit 1
    fi ;;
  *" pytest "*)
    echo "$PWD" >> "$FAKE_LOG.pytest-cwd"
    git -C "$FAKE_CHECKOUT" rev-parse HEAD > "$FAKE_LOG.head-during-tests" 2>/dev/null
    if [ -n "${FAKE_UV_FAIL:-}" ]; then
      echo "FAILED tests/test_demo.py::test_it - AssertionError: nope"
      echo "1 failed, 3 passed in 0.1s"
      exit 1
    fi ;;
esac
exit 0
'''


# A stand-in for launchctl: `print` shows a pid when FAKE_PID is set (a June that is alive).
FAKE_LAUNCHCTL = r'''echo "launchctl $*" >> "$FAKE_LOG"
if [ "$1" = print ]; then
  [ -n "${FAKE_PID:-}" ] && printf '\tpid = %s\n' "$FAKE_PID"
fi
exit 0
'''


class Rig:
    """An origin repository, a checkout that follows it, and two SSH keys (one allowed)."""

    def __init__(self, root: Path):
        self.root = root
        (root / "home").mkdir()
        (root / "bin").mkdir()
        self.log = root / "calls.log"
        self.env = {
            "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(root / "home"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@localhost",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@localhost",
            "FAKE_LOG": str(self.log),
            "JUNE_ALLOWED_SIGNERS": str(root / "allowed_signers"),
            "JUNE_UPDATE_STATE": str(root / "update-state"),
            "JUNE_SERVER_PLIST": str(root / "june-server.plist"),
            "JUNE_UPDATE_READY_SECONDS": "1",
            "JUNE_UPDATE_READY_MAX_SECONDS": "3",
        }
        for name, body in (("uv", FAKE_UV), ("launchctl", FAKE_LAUNCHCTL)):
            fake = root / "bin" / name
            fake.write_text("#!/bin/sh\n" + body)
            fake.chmod(0o755)

        self.good = self.make_key("good")
        self.stranger = self.make_key("stranger")
        pub = Path(f"{self.good}.pub").read_text().strip()
        (root / "allowed_signers").write_text(f'june-releases namespaces="git" {pub}\n')

        self.origin = root / "origin.git"
        self.dev = root / "dev"
        self.checkout = root / "checkout"
        self.env["FAKE_CHECKOUT"] = str(self.checkout)
        run(["git", "init", "--quiet", "--bare", "-b", "main", str(self.origin)], root, self.env)
        run(["git", "init", "--quiet", "-b", "main", str(self.dev)], root, self.env)
        run(["git", "remote", "add", "origin", str(self.origin)], self.dev, self.env)
        (self.dev / "server" / "deploy").mkdir(parents=True)
        shutil.copy(DEPLOY / "update.sh", self.dev / "server" / "deploy" / "update.sh")
        self.commit("first")
        self.tag("v1", self.good)
        self.push()
        run(["git", "clone", "--quiet", str(self.origin), str(self.checkout)], root, self.env)

    def make_key(self, name: str) -> Path:
        path = self.root / name
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)],
            self.root, self.env)
        return path

    def git(self, *args, cwd=None):
        return run(["git", *args], cwd or self.dev, self.env).stdout.strip()

    def commit(self, text: str) -> str:
        (self.dev / "notes.txt").write_text(text)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", text)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str, key: Path | None, *, at: str = "HEAD", inner: str | None = None):
        """key=None makes an unsigned annotated tag."""
        if key is None:
            self.git("tag", "-a", name, "-m", name, at)
            return
        self.git("-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "tag", "-s",
                 inner or name, "-m", inner or name, at)
        if inner:
            self.git("tag", "-f", name, inner)
            self.git("tag", "-d", inner)

    def push(self):
        self.git("push", "--quiet", "origin", "main", "--tags", "--force")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD", cwd=self.checkout)

    def update(self, **extra):
        env = {**self.env, **extra}
        script = self.checkout / "server" / "deploy" / "update.sh"
        return run(["sh", str(script)], self.checkout, env, check=False)

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def running(self) -> str:
        """The commit the updater wrote down as the one June was last restarted on."""
        path = Path(f"{self.env['JUNE_UPDATE_STATE']}.running")
        return path.read_text().strip() if path.exists() else ""

    def state(self) -> str:
        path = Path(self.env["JUNE_UPDATE_STATE"])
        return path.read_text().strip() if path.exists() else ""


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_unsigned_tag_is_refused(rig):
    rig.commit("second")
    rig.tag("v2", None)
    rig.push()
    before = rig.head()
    done = rig.update()
    assert done.returncode == 0
    assert rig.head() == before
    assert "ignored v2" in done.stdout
    assert rig.calls() == ""


def test_lightweight_tag_is_refused(rig):
    rig.commit("second")
    rig.git("tag", "v2")
    rig.push()
    before = rig.head()
    rig.update()
    assert rig.head() == before
    assert rig.calls() == ""


def test_tag_signed_by_an_unknown_key_is_refused(rig):
    rig.commit("second")
    rig.tag("v2", rig.stranger)
    rig.push()
    before = rig.head()
    done = rig.update()
    assert rig.head() == before
    assert "ignored v2" in done.stdout
    assert rig.calls() == ""


def test_signed_tag_name_must_match_the_published_name(rig):
    # An old signed tag re-published under a new version number is not a new release.
    rig.commit("second")
    rig.tag("v2", rig.good, inner="v1.5")
    rig.push()
    before = rig.head()
    rig.update()
    assert rig.head() == before


def test_good_tag_is_taken(rig):
    new = rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update()
    assert done.returncode == 0
    assert rig.head() == new
    assert "new release v2" in done.stdout
    calls = rig.calls()
    assert "uv sync --quiet --locked" in calls
    assert "--locked pytest" in calls
    assert "launchctl kickstart" in calls


def test_commits_on_main_without_a_tag_are_not_taken(rig):
    rig.commit("second")
    rig.push()
    before = rig.head()
    done = rig.update()
    assert rig.head() == before
    assert "no newer signed release" in done.stdout
    assert rig.calls() == ""


def test_newest_signed_tag_wins_over_a_newer_refused_one(rig):
    good = rig.commit("second")
    rig.tag("v2", rig.good)
    rig.commit("third")
    rig.tag("v3", rig.stranger)
    rig.push()
    rig.update()
    assert rig.head() == good


def test_older_tag_is_ignored(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    rig.update()
    at_v2 = rig.head()
    rig.log.unlink()
    # A signed tag on the first commit, with a newer-looking name, is still older.
    rig.tag("v2.1", rig.good, at="v1")
    rig.push()
    done = rig.update()
    assert rig.head() == at_v2
    assert "no newer signed release" in done.stdout
    assert rig.calls() == ""


def test_says_nothing_new_only_once(rig):
    first = rig.update()
    second = rig.update()
    assert "no newer signed release" in first.stdout
    assert second.stdout == ""


def test_no_allowed_signers_file_means_no_update(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    before = rig.head()
    done = rig.update(JUNE_ALLOWED_SIGNERS=str(rig.root / "missing"))
    assert rig.head() == before
    assert "no allowed-signers file" in done.stdout
    assert rig.calls() == ""


def test_failed_tests_go_back_and_are_not_retried(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_UV_FAIL="1")
    assert done.returncode == 1
    assert rig.head() == before
    assert "tests failed on v2" in done.stdout
    assert "launchctl" not in rig.calls()
    rig.log.unlink()
    again = rig.update()
    assert again.returncode == 0
    assert rig.calls() == ""


def test_a_failed_run_logs_what_failed(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_UV_FAIL="1")
    assert "tests failed on v2" in done.stdout
    assert "FAILED tests/test_demo.py::test_it" in done.stdout
    assert "1 failed, 3 passed" in done.stdout


def test_the_tests_run_in_a_copy_while_the_checkout_stays_where_it_was(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    rig.update()
    work = Path(f"{rig.log}.pytest-cwd").read_text().strip()
    assert "update-work/release" in work and not work.startswith(str(rig.checkout))  # not the folder June runs from
    assert Path(f"{rig.log}.head-during-tests").read_text().strip() == before  # the checkout hadn't moved yet
    assert not (rig.root / "home" / ".june" / "update-work" / "release").exists()  # and the copy is gone afterwards


def test_a_config_the_new_version_refuses_keeps_the_old_version_and_says_why(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_CONFIG_REFUSE="1")
    assert done.returncode == 0
    assert rig.head() == before
    assert "v2 can't start on this machine's config" in done.stdout
    assert "[privacy] work_accounts accepts only true or false" in done.stdout
    assert "--service-plist" in rig.calls() and str(rig.root / "june-server.plist") in rig.calls()  # as the service finds it
    assert "--locked pytest" not in rig.calls() and "launchctl" not in rig.calls()  # no test run, no restart
    assert "traceback" not in done.stdout.lower()
    again = rig.update(FAKE_CONFIG_REFUSE="1")
    assert again.stdout == ""  # said once
    fixed = rig.update()  # the config was fixed: the update goes through
    assert rig.head() != before and "restarted on v2" in fixed.stdout


def test_after_a_restart_it_waits_for_june_to_answer(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update()
    calls = rig.calls()
    assert calls.index("launchctl kickstart") < calls.index("wait-ready")
    assert "restarted on v2" in done.stdout
    assert rig.running() == rig.head()


def test_a_server_that_does_not_come_up_goes_back_to_the_version_that_ran(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY_ONCE="1")
    assert done.returncode == 1
    assert rig.head() == before
    assert "June did not answer after the restart on v2" in done.stdout
    assert "v2 didn't come up; going back to" in done.stdout
    assert "back on" in done.stdout
    assert rig.calls().count("launchctl kickstart") == 2  # once into v2, once back
    assert rig.running() == before
    rig.log.unlink()
    assert rig.update().returncode == 0
    assert "kickstart" not in rig.calls()  # a release that didn't come up is not tried every 10 minutes


def test_a_server_that_does_not_answer_on_the_old_version_either_is_said_plainly(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY="1")
    assert "June is not answering on" in done.stdout and "look at its log" in done.stdout


def test_a_refused_newer_tag_is_logged_even_when_an_older_good_one_installs(rig):
    good = rig.commit("second")
    rig.tag("v2", rig.good)
    rig.commit("third")
    rig.tag("v3", rig.stranger)
    rig.push()
    done = rig.update()
    assert rig.head() == good
    assert "ignored v3: no good signature from an allowed key" in done.stdout
    assert "restarted on v2" in done.stdout


def test_changes_that_are_not_committed_are_never_updated_over_or_wiped(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    (rig.checkout / "notes.txt").write_text("")  # not in the first commit: an untracked file doesn't count
    (rig.checkout / "server" / "deploy" / "update.sh").write_text((rig.checkout / "server" / "deploy" / "update.sh").read_text() + "\n# mine\n")
    done = rig.update()
    assert done.returncode == 0
    assert rig.head() == before
    assert "changes that aren't committed" in done.stdout
    assert "# mine" in (rig.checkout / "server" / "deploy" / "update.sh").read_text()  # still there
    assert rig.calls() == ""
    assert rig.update().stdout == ""  # said once


def test_the_first_run_writes_down_the_commit_june_is_on(rig):
    assert rig.running() == ""
    done = rig.update()
    assert rig.running() == rig.head() and "no newer signed release" in done.stdout


def cut_off_after_the_move(rig):
    """v2 installed and restarted; then v3 is checked out (as the updater does) and the run is cut off before the restart."""
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    rig.update()
    at_v2 = rig.head()
    rig.commit("third")
    rig.tag("v3", rig.good)
    rig.push()
    rig.git("fetch", "--quiet", "--tags", "origin", cwd=rig.checkout)
    rig.git("merge", "--quiet", "--ff-only", "v3", cwd=rig.checkout)
    rig.log.unlink()
    return at_v2


def test_an_update_cut_off_after_the_move_is_finished_by_the_next_run(rig):
    at_v2 = cut_off_after_the_move(rig)
    assert rig.running() == at_v2 != rig.head()
    done = rig.update()
    assert done.returncode == 0
    assert "an update didn't finish; finishing it" in done.stdout
    assert "no newer signed release" not in done.stdout  # the old, untrue line
    calls = rig.calls()
    assert "--locked pytest" in calls and calls.index("--locked pytest") < calls.index("launchctl kickstart")
    assert rig.running() == rig.head()
    assert "restarted on" in done.stdout
    assert "no newer signed release" in rig.update().stdout  # and then it is quiet, as after any update
    assert rig.update().stdout == ""


def test_an_update_cut_off_after_the_move_goes_back_if_it_fails(rig):
    at_v2 = cut_off_after_the_move(rig)
    done = rig.update(FAKE_UV_FAIL="1")
    assert done.returncode == 1
    assert "tests failed on" in done.stdout and "FAILED tests/test_demo.py::test_it" in done.stdout
    assert rig.head() == at_v2
    assert rig.running() == at_v2
    assert "back on" in done.stdout


def test_an_update_cut_off_after_the_move_goes_back_if_the_config_is_refused(rig):
    at_v2 = cut_off_after_the_move(rig)
    done = rig.update(FAKE_CONFIG_REFUSE="1")
    assert rig.head() == at_v2
    assert "can't start on this machine's config" in done.stdout


# --- only a signed release is ever finished -------------------------------------------------------


def moved_by_hand(rig, *, tag=None):
    """June runs v2. Then someone moves the checkout to a newer commit of their own, with no (or a bad) release tag."""
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    rig.update()
    at_v2 = rig.head()
    mine = rig.commit("somebody's own commit")
    if tag == "stranger":
        rig.tag("v3", rig.stranger)
    elif tag == "lightweight":
        rig.git("tag", "v3")
    rig.push()
    rig.git("fetch", "--quiet", "--tags", "origin", cwd=rig.checkout)
    rig.git("merge", "--quiet", "--ff-only", mine, cwd=rig.checkout)
    rig.log.unlink()
    return at_v2, mine


@pytest.mark.parametrize("tag", [None, "stranger", "lightweight"])
def test_a_copy_moved_to_a_commit_that_is_not_a_signed_release_is_neither_run_nor_restarted(rig, tag):
    at_v2, mine = moved_by_hand(rig, tag=tag)
    done = rig.update()
    assert done.returncode == 0
    assert "this copy is on a commit that isn't a signed release; leaving it, look at it by hand" in done.stdout
    assert rig.head() == mine  # not touched
    assert rig.calls() == ""  # nothing installed, tested or restarted
    assert not (rig.root / "home" / ".june" / "update-work" / "release").exists()
    assert rig.update().stdout == ""  # said once
    assert rig.running() == at_v2


# --- going back only when the new version never started --------------------------------------------


def test_a_server_that_started_and_then_stopped_answering_is_left_in_place(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    before = rig.head()
    done = rig.update(FAKE_NOT_READY="1", FAKE_STAMP_NEW="1")
    assert done.returncode == 1
    assert rig.head() != before  # not gone back
    assert "June v2 started and then stopped answering; not going back by myself because it may have changed its data; look at its log" in done.stdout
    assert "going back" not in done.stdout.replace("not going back", "")
    assert rig.calls().count("launchctl kickstart") == 1
    assert rig.running() == rig.head()
    rig.log.unlink()
    again = rig.update()
    assert again.returncode == 0 and again.stdout == "" and "kickstart" not in rig.calls()  # and it doesn't claim to be "staying"


def test_a_server_that_never_started_is_safe_to_go_back_from(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY_ONCE="1")  # no start stamp for the new commit
    assert rig.head() == before and "going back to" in done.stdout


def test_a_june_that_is_alive_and_still_starting_is_waited_for(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY_ONCE="1", FAKE_PID=str(os.getpid()))
    assert done.returncode == 0 and "restarted on v2" in done.stdout
    assert "did not answer" not in done.stdout and "going back" not in done.stdout
    assert rig.calls().count("wait-ready") == 2 and rig.calls().count("launchctl kickstart") == 1


def test_a_june_that_stays_alive_but_never_answers_is_given_up_on_after_the_most(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY="1", FAKE_PID=str(os.getpid()))
    assert rig.calls().count("wait-ready") >= 3  # three one-second rounds (JUNE_UPDATE_READY_MAX_SECONDS=3), then it gives up
    assert "June did not answer after the restart on v2" in done.stdout
    assert rig.head() == before  # never started, so back


def test_a_june_that_launchd_keeps_restarting_is_not_waited_for(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_NOT_READY="1")  # no pid at all: nothing alive to wait for
    assert rig.calls().count("wait-ready") == 2  # once for v2, once after going back
    assert "did not answer" in done.stdout


# --- the folder a release is tried in --------------------------------------------------------------


def test_a_folder_the_owner_already_has_is_never_emptied(rig):
    mine = rig.root / "my-folder"
    (mine / "keep").mkdir(parents=True)
    (mine / "keep" / "notes.txt").write_text("mine")
    (mine / "top.txt").write_text("mine too")
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(JUNE_UPDATE_WORK=str(mine))
    assert "restarted on v2" in done.stdout
    assert (mine / "keep" / "notes.txt").read_text() == "mine" and (mine / "top.txt").read_text() == "mine too"
    assert not (mine / "release").exists()  # only its own sub-folder was made, and it is gone


@pytest.mark.parametrize("where", ["home", "repository", "root"])
def test_a_work_folder_that_is_the_home_folder_the_repository_or_root_is_refused(rig, where):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    folder = {"home": rig.root / "home", "repository": rig.checkout, "root": Path("/")}[where]
    (rig.root / "home" / "precious.txt").write_text("keep")
    done = rig.update(JUNE_UPDATE_WORK=str(folder))
    assert done.returncode == 0
    assert "JUNE_UPDATE_WORK is" in done.stdout and "not updating" in done.stdout
    assert done.stdout.count("\n") == 1  # one line
    assert rig.head() == before and rig.calls() == ""
    assert (rig.root / "home" / "precious.txt").read_text() == "keep"
    assert (rig.checkout / "server" / "deploy" / "update.sh").exists()


def test_a_release_folder_that_is_not_the_updaters_is_left_alone(rig):
    before = rig.head()
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    folder = rig.root / "home" / ".june" / "update-work" / "release"
    folder.mkdir(parents=True)
    (folder / "mine.txt").write_text("keep")
    done = rig.update()
    assert done.returncode == 0 and rig.head() == before
    assert "wasn't made by the updater, so I'm not touching it" in done.stdout
    assert (folder / "mine.txt").read_text() == "keep"
    assert rig.calls() == ""
    assert rig.update().stdout == ""  # said once


# --- a refused config is not the same as a check that could not run --------------------------------


def test_a_config_check_that_could_not_run_is_not_called_a_refusal_and_does_not_stop_the_update(rig):
    rig.commit("second")
    rig.tag("v2", rig.good)
    rig.push()
    done = rig.update(FAKE_CONFIG_BROKEN="1")
    assert "couldn't run the new version's config check (exit 1" in done.stdout
    assert "can't start on this machine's config" not in done.stdout
    assert "restarted on v2" in done.stdout


def test_scripts_parse():
    for name in ("update.sh", "install.sh"):
        assert subprocess.run(["sh", "-n", str(DEPLOY / name)]).returncode == 0


class InstallRig(Rig):
    def install(self, **extra):
        env = {**self.env, "JUNE_REPO": str(self.origin), "JUNE_SKIP_SETUP": "1", **extra}
        return run(["sh", str(DEPLOY / "install.sh")], self.root, env, check=False)


@pytest.fixture
def install_rig(tmp_path):
    rig = InstallRig(tmp_path)
    # install.sh needs a lock file to pin from, and `uv`/`june` faked.
    (rig.dev / "server" / "uv.lock").write_text("version = 1\n")
    rig.git("add", "-A")
    rig.git("commit", "--quiet", "-m", "lock")
    rig.git("tag", "-d", "v1")
    rig.push()
    rig.git("push", "--quiet", "origin", ":refs/tags/v1")
    for name, body in {
        "uv": 'echo "uv $*" >> "$FAKE_LOG"\n'
              'for last; do :; done\n[ "$1" = export ] && : > "$last"\nexit 0\n',
        "june": 'exit 0\n',
    }.items():
        path = rig.root / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}")
        path.chmod(0o755)
    return rig


def test_install_without_a_release_falls_back_to_main_and_says_so(install_rig):
    done = install_rig.install()
    assert done.returncode == 0, done.stderr
    assert "No release exists yet" in done.stdout
    assert "--constraints" in install_rig.calls()


def test_install_takes_the_newest_signed_release(install_rig):
    rig = install_rig
    rig.tag("v1.9", rig.good)
    rig.commit("ten")
    rig.tag("v1.10", rig.good)
    rig.commit("after the release")
    rig.push()
    release = rig.git("rev-parse", "v1.10^{commit}")
    done = rig.install()
    assert done.returncode == 0, done.stderr
    assert "No release exists yet" not in done.stdout
    assert f"@{release}#subdirectory=server" in rig.calls()
    assert "--constraints" in rig.calls()


def fail_when_called(rig, *names):
    """Programs that log themselves and fail: if the installer reaches for the network, the log shows it."""
    for name in names:
        fake = rig.root / "bin" / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "$FAKE_LOG"\nexit 1\n')
        fake.chmod(0o755)


def release_with_soul(rig, text="You are June, as the release has her.\n"):
    (rig.dev / "SOUL.md").write_text(text)
    rig.commit("a release with its SOUL.md")
    rig.push()


def test_install_copies_the_releases_personality_file_and_uses_no_network(install_rig):
    rig = install_rig
    release_with_soul(rig)
    fail_when_called(rig, "curl", "wget")  # the installer has the checkout, so it has no reason to download SOUL.md
    done = rig.install()
    assert done.returncode == 0, done.stderr
    soul = rig.root / "home" / ".june" / "SOUL.md"
    assert soul.read_text() == "You are June, as the release has her.\n"
    assert f"Saved June's personality file to {soul}." in done.stdout
    assert "curl" not in rig.calls() and "wget" not in rig.calls()


def test_install_keeps_a_personality_file_that_is_already_there(install_rig):
    rig = install_rig
    release_with_soul(rig)
    soul = rig.root / "home" / ".june" / "SOUL.md"
    soul.parent.mkdir()
    soul.write_text("Edited by the owner.\n")
    done = rig.install()
    assert done.returncode == 0, done.stderr
    assert soul.read_text() == "Edited by the owner.\n"
    assert "Keeping the SOUL.md" in done.stdout


def test_install_puts_the_personality_file_in_june_home(install_rig):
    rig = install_rig
    release_with_soul(rig)
    elsewhere = rig.root / "elsewhere"
    done = rig.install(JUNE_HOME=str(elsewhere))
    assert done.returncode == 0, done.stderr
    assert (elsewhere / "SOUL.md").read_text() == "You are June, as the release has her.\n"
    assert not (rig.root / "home" / ".june" / "SOUL.md").exists()


def test_install_of_a_version_without_a_personality_file_still_installs(install_rig):
    rig = install_rig
    done = rig.install()
    assert done.returncode == 0, done.stderr
    assert "This version has no SOUL.md" in done.stdout
    assert not (rig.root / "home" / ".june" / "SOUL.md").exists()


def test_install_refuses_a_release_with_a_bad_signature(install_rig):
    rig = install_rig
    rig.commit("release")
    rig.tag("v1.0", rig.stranger)
    rig.push()
    done = rig.install()
    assert done.returncode != 0
    assert "no good signature" in done.stderr
    assert "tool install" not in rig.calls()


def test_install_uses_the_tag_when_a_branch_has_the_same_name(install_rig):
    rig = install_rig
    release = rig.commit("release")
    rig.tag("v1.0", rig.good)
    rig.git("checkout", "--quiet", "-b", "v1.0")
    rig.commit("planted on a branch")
    rig.git("checkout", "--quiet", "main")
    rig.git("push", "--quiet", "origin", "refs/heads/v1.0", "refs/heads/main", "refs/tags/v1.0")
    done = rig.install(JUNE_REF="v1.0")
    assert done.returncode == 0, done.stderr
    assert f"@{release}#subdirectory=server" in rig.calls()
