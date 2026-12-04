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
        }
        for name in ("uv", "launchctl"):
            fake = root / "bin" / name
            fake.write_text(
                f'#!/bin/sh\necho "{name} $*" >> "$FAKE_LOG"\n'
                '[ "$1" = run ] && [ -n "${FAKE_UV_FAIL:-}" ] && exit 1\nexit 0\n'
            )
            fake.chmod(0o755)

        self.good = self.make_key("good")
        self.stranger = self.make_key("stranger")
        pub = Path(f"{self.good}.pub").read_text().strip()
        (root / "allowed_signers").write_text(f'june-releases namespaces="git" {pub}\n')

        self.origin = root / "origin.git"
        self.dev = root / "dev"
        self.checkout = root / "checkout"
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
