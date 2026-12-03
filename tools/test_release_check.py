import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent
NOREPLY = "sample@users.noreply.github.com"
GITHUB = "github.com"  # the domain of the addresses GitHub commits with

LOCK = '''version = 1

[[package]]
name = "june-server"
version = "{version}"
source = {{ editable = "." }}
'''

# A uv that answers like the real one for the three things release-check asks of it.
FAKE_UV = """#!/bin/sh
case "$1" in
  lock) exit "${FAKE_UV_LOCK:-0}" ;;
  run)
    for word in "$@"; do
      case "$word" in
        python) shift_to_python=1 ;;
      esac
    done
    case " $* " in
      *" pytest "*) echo "fake pytest output"; exit "${FAKE_UV_PYTEST:-0}" ;;
      *" python "*)
        while [ "$1" != python ]; do shift; done
        shift
        exec "$FAKE_PYTHON" "$@" ;;
    esac ;;
esac
exit 9
"""

FAKE_GH = """#!/bin/sh
no_jobs='{"jobs": []}'
case " $* " in
  *"/jobs"*) printf '%s' "${FAKE_GH_JOBS:-$no_jobs}" ;;
  *) printf '%s' "${FAKE_GH_OUT:-[]}" ;;
esac
exit "${FAKE_GH_CODE:-0}"
"""

STUB_FIXTURES = """#!/usr/bin/env python3
import os, sys
print("fake fixtures output")
sys.exit(int(os.environ.get("FAKE_FIXTURES", "0")))
"""

STUB_PRIVACY = """#!/usr/bin/env python3
import os, sys
sys.stdout.write(os.environ.get("FAKE_PRIVACY_OUT", ""))
sys.exit(int(os.environ.get("FAKE_PRIVACY", "0")))
"""


def write(path, text, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


class ReleaseCheckTest(unittest.TestCase):
    version = "0.6.0"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        self.bin = self.root / "bin"
        subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", self.origin], check=True)
        self.repo.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Sample Author")
        self.git("config", "user.email", NOREPLY)
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")
        self.git("remote", "add", "origin", str(self.origin))

        v = self.version
        write(self.repo / "server" / "pyproject.toml", f'[project]\nname = "june-server"\nversion = "{v}"\n')
        write(self.repo / "server" / "src" / "june_server" / "__init__.py",
              f'__version__ = "{v}"\nCONTRACT_VERSION = "0.8"\n')
        write(self.repo / "server" / "uv.lock", LOCK.format(version=v))
        write(self.repo / "docs" / "api.md", "# June API contract\n\n**Version 0.8** · sample\n")
        write(self.repo / "ios" / "Config" / "June.xcconfig", "MARKETING_VERSION = 1.0\n")
        write(self.repo / "CHANGELOG.md", f"# Changelog\n\n## {v} (2026-12-10)\n\n- Sample.\n")
        write(self.repo / "tools" / "fixtures-requirements.txt", "jsonschema\n")
        shutil.copy2(TOOLS / "release-check", self.repo / "tools" / "release-check")
        write(self.repo / "tools" / "check-fixtures", STUB_FIXTURES, executable=True)
        write(self.repo / "tools" / "privacy-check", STUB_PRIVACY, executable=True)
        write(self.bin / "uv", FAKE_UV, executable=True)
        write(self.bin / "gh", FAKE_GH, executable=True)
        self.git("add", "-A")
        self.git("commit", "-qm", "baseline")
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, check=True
        ).stdout.strip()

    def check(self, *args, **env):
        environment = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_PYTHON": sys.executable,
            "FAKE_GH_OUT": '[{"workflowName": "CI", "status": "completed", "conclusion": "success"}]',
            "GIT_CONFIG_GLOBAL": os.devnull,
            **env,
        }
        return subprocess.run(
            [sys.executable, str(self.repo / "tools" / "release-check"), *args],
            cwd=self.repo, capture_output=True, text=True, env=environment,
        )

    def edit(self, path, old, new):
        target = self.repo / path
        target.write_text(target.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    def commit_and_push(self, path, text="x\n"):
        write(self.repo / path, text)
        self.git("add", "-A")
        self.git("commit", "-qm", "change")
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")

    def assertFails(self, result, *words):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Ready. To release", result.stdout)
        for word in words:
            self.assertIn(word, result.stdout)

    def test_ready_prints_the_commands_and_changes_nothing(self):
        before = self.git("for-each-ref")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("v0.6.0 is free (first release)", result.stdout)
        self.assertIn('tag -s v0.6.0 -m "June 0.6.0"', result.stdout)
        self.assertIn("verify-tag v0.6.0", result.stdout)
        self.assertIn("git push origin v0.6.0", result.stdout)
        self.assertIn("did not tag or push anything", result.stdout)
        self.assertEqual(self.git("tag", "--list"), "")
        self.assertEqual(subprocess.run(
            ["git", "tag", "--list"], cwd=self.origin, capture_output=True, text=True).stdout, "")
        self.assertEqual(self.git("for-each-ref"), before)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_accepts_a_version_with_or_without_v(self):
        for argument in ("0.6.0", "v0.6.0"):
            self.assertEqual(self.check(argument).returncode, 0)

    def test_refuses_versions_the_updater_cannot_order(self):
        for argument in ("0.6.0-rc1", "0.6", "v0.6.0+build5", "one"):
            result = self.check(argument)
            self.assertFails(result, "not a plain version")

    def test_dirty_tree_fails(self):
        write(self.repo / "stray.txt", "hello\n")
        self.assertFails(self.check(), "stray.txt")

    def test_other_branch_fails(self):
        self.git("switch", "-q", "-c", "docs/other")
        self.assertFails(self.check(), "docs/other, not main")

    def test_behind_origin_fails(self):
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True)
        write(other / "new.txt", "x\n")
        for args in (["add", "-A"], ["-c", f"user.email={NOREPLY}", "-c", "user.name=S", "commit", "-qm", "later"],
                     ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *args], cwd=other, check=True, capture_output=True)
        self.assertFails(self.check(), "not where origin's main is", "git pull")

    def test_ahead_of_origin_fails(self):
        write(self.repo / "local.txt", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "local only")
        self.assertFails(self.check(), "not where origin's main is")

    def test_offline_uses_the_last_fetch_and_says_so(self):
        result = self.check("--offline")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("last fetch", result.stdout)

    def test_unreachable_origin_fails_unless_offline(self):
        self.git("remote", "set-url", "origin", str(self.root / "nowhere.git"))
        self.assertFails(self.check(), "could not ask GitHub")

    def test_existing_tag_fails(self):
        self.git("tag", "-a", "v0.6.0", "-m", "June 0.6.0")
        self.assertFails(self.check(), "already exists", "never moved")

    def test_tag_on_origin_only_fails(self):
        self.git("tag", "-a", "v0.6.0", "-m", "June 0.6.0")
        self.git("push", "-q", "origin", "v0.6.0")
        self.git("tag", "-d", "v0.6.0")
        self.assertFails(self.check(), "already exists")

    def test_version_must_be_higher_than_the_newest_tag(self):
        self.git("tag", "-a", "v0.10.0", "-m", "June 0.10.0")
        self.assertFails(self.check(), "isn't higher than v0.10.0")

    def test_numbers_compare_as_numbers_not_text(self):
        self.git("tag", "-a", "v0.9.0", "-m", "June 0.9.0")
        self.edit("server/pyproject.toml", "0.6.0", "0.10.0")
        self.edit("server/src/june_server/__init__.py", "0.6.0", "0.10.0")
        self.edit("server/uv.lock", "0.6.0", "0.10.0")
        self.edit("CHANGELOG.md", "0.6.0", "0.10.0")
        self.git("add", "-A")
        self.git("commit", "-qm", "bump")
        self.git("push", "-q", "origin", "main")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("higher than v0.9.0", result.stdout)

    def test_an_odd_tag_is_a_warning(self):
        self.git("tag", "-a", "v0.1.0-rc1", "-m", "odd")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("v0.1.0-rc1 isn't plain", result.stdout)

    def test_each_version_place_must_agree(self):
        cases = {
            "server/pyproject.toml": ('version = "0.6.0"', 'version = "0.5.0"'),
            "server/src/june_server/__init__.py": ('__version__ = "0.6.0"', '__version__ = "0.7.0"'),
            "server/uv.lock": ('version = "0.6.0"', 'version = "0.5.0"'),
        }
        for path, (old, new) in cases.items():
            with self.subTest(path=path):
                self.edit(path, old, new)
                self.git("add", "-A")
                self.git("commit", "-qm", "drift")
                self.git("push", "-q", "origin", "main")
                self.assertFails(self.check("0.6.0"), f"{path} says")
                self.git("reset", "-q", "--hard", "HEAD~1")
                self.git("push", "-q", "-f", "origin", "main")

    def test_contract_must_agree_between_doc_and_code(self):
        self.edit("docs/api.md", "**Version 0.8**", "**Version 0.9**")
        self.git("add", "-A")
        self.git("commit", "-qm", "doc only")
        self.git("push", "-q", "origin", "main")
        self.assertFails(self.check(), "contract is 0.9 in docs/api.md and 0.8 in the server")

    def test_app_version_is_reported_not_enforced(self):
        result = self.check()
        self.assertIn("the app is 1.0", result.stdout)

    def test_changelog_needs_a_section_for_the_version(self):
        self.edit("CHANGELOG.md", "## 0.6.0", "## Unreleased")
        self.git("add", "-A")
        self.git("commit", "-qm", "changelog")
        self.git("push", "-q", "origin", "main")
        self.assertFails(self.check(), "no '## 0.6.0' section")

    def test_lock_that_does_not_match_fails(self):
        self.assertFails(self.check(FAKE_UV_LOCK="1"), "uv lock --check failed")

    def test_fixture_check_failure_fails(self):
        self.assertFails(self.check(FAKE_FIXTURES="1"), "check-fixtures failed", "fake fixtures output")

    def test_privacy_finding_fails(self):
        out = "commit " + "a" * 40 + ":0: author-email\nserver/x.py:3: private-ipv4\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", "private-ipv4")

    def test_privacy_scanner_that_cannot_run_fails(self):
        self.assertFails(self.check(FAKE_PRIVACY="2"), "could not scan")

    def test_identity_findings_on_github_merge_commits_only_warn(self):
        self.git("switch", "-q", "-c", "side")
        write(self.repo / "side.txt", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "side")
        self.git("switch", "-q", "main")
        write(self.repo / "main.txt", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "main work")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        self.git("push", "-q", "origin", "main")
        merge = self.git("rev-parse", "HEAD")
        plain = self.git("rev-parse", "HEAD^")
        out = f"commit {merge}:0: committer-email\n"
        result = self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 merge commits", result.stdout)
        out += f"commit {plain}:0: committer-email\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", plain)

    def commit_as(self, subject, committer_email, name="squash.txt"):
        """A one-parent commit authored with an invented personal address, pushed to main."""
        write(self.repo / name, f"{subject}\n")
        self.git("add", "-A")
        environment = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_COMMITTER_NAME": "Sample Committer",
            "GIT_COMMITTER_EMAIL": committer_email,
        }
        subprocess.run(
            ["git", "commit", "-q", "--author=Sample Person <sample.person@example.com>", "-m", subject],
            cwd=self.repo, check=True, env=environment, capture_output=True,
        )
        self.git("push", "-q", "origin", "main")
        return self.git("rev-parse", "HEAD")

    def test_identity_finding_on_a_squash_committed_by_github_only_warns(self):
        squash = self.commit_as("Add the thing (#7)", f"noreply@{GITHUB}")
        out = f"commit {squash}:0: author-email\n"
        result = self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 other commits that GitHub wrote", result.stdout)
        self.assertIn(squash[:7], result.stdout)
        self.assertNotIn("sample.person", result.stdout)

    def test_identity_finding_on_a_commit_github_did_not_commit_still_fails(self):
        pushed = self.commit_as("Add the thing (#7)", NOREPLY)
        out = f"commit {pushed}:0: author-email\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", pushed)
        personal = self.commit_as("Another", "sample.person@example.com", name="other.txt")
        out = f"commit {personal}:0: committer-email\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", personal)

    def test_a_subject_that_looks_like_a_github_merge_does_not_make_it_one(self):
        faked = self.commit_as("Merge pull request #7 from someone/branch", NOREPLY)
        out = f"commit {faked}:0: author-email\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", faked)

    def test_a_squash_committed_by_github_with_a_content_finding_still_fails(self):
        squash = self.commit_as("Add the thing (#7)", f"web-flow@{GITHUB}")
        out = f"commit {squash}:0: author-email\nserver/x.py:3: private-ipv4\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", "private-ipv4")
        out = f"commit {squash}:0: author-email\ncommit {squash}:message:1: email\n"
        self.assertFails(self.check(FAKE_PRIVACY="1", FAKE_PRIVACY_OUT=out), "privacy-check found", "message:1: email")

    def test_privacy_scope_is_since_the_last_release(self):
        self.git("tag", "-a", "v0.5.0", "-m", "June 0.5.0")
        probe = self.repo / "tools" / "privacy-check"
        write(probe, "#!/usr/bin/env python3\nimport sys\nprint('scope ' + sys.argv[1])\nsys.exit(1)\n", executable=True)
        self.git("add", "-A")
        self.git("commit", "-qm", "probe")
        self.git("push", "-q", "origin", "main")
        result = self.check()
        self.assertIn("since v0.5.0", result.stdout)
        self.assertIn("scope v0.5.0..HEAD", result.stdout)

    def probe_privacy(self):
        probe = self.repo / "tools" / "privacy-check"
        write(probe, "#!/usr/bin/env python3\nimport sys\nprint('scope ' + sys.argv[1])\nsys.exit(1)\n", executable=True)

    def test_first_release_scans_from_the_cutoff_in_the_repository(self):
        self.commit_and_push("one.txt")
        cutoff = self.git("rev-parse", "HEAD")
        self.commit_and_push("two.txt")
        self.probe_privacy()
        write(self.repo / "tools" / "release-privacy-since", f"# the owner accepted what is before this\n{cutoff}\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "cutoff")
        self.git("push", "-q", "origin", "main")
        result = self.check()
        self.assertIn(f"scope {cutoff}..HEAD", result.stdout)
        self.assertIn("tools/release-privacy-since", result.stdout)
        # an argument still wins
        self.assertIn("scope HEAD~1..HEAD", self.check("--privacy-since", "HEAD~1").stdout)

    def test_the_cutoff_also_applies_to_the_check_after_the_push(self):
        self.commit_and_push("one.txt")
        cutoff = self.git("rev-parse", "HEAD")
        write(self.repo / "tools" / "release-privacy-since", cutoff + "\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "cutoff")
        self.git("push", "-q", "origin", "main")
        self.probe_privacy()
        self.git("add", "-A")
        self.git("commit", "-qm", "probe")
        self.git("push", "-q", "origin", "main")
        self.git("tag", "-a", "v0.6.0", "-m", "June 0.6.0")
        self.git("switch", "-q", "--detach", "v0.6.0")
        self.assertIn(f"scope {cutoff}..HEAD", self.check("--after-push").stdout)

    def test_the_cutoff_is_ignored_once_there_is_a_release(self):
        self.commit_and_push("one.txt")
        write(self.repo / "tools" / "release-privacy-since", self.git("rev-parse", "HEAD") + "\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "cutoff")
        self.git("tag", "-a", "v0.5.0", "-m", "June 0.5.0")
        self.probe_privacy()
        self.git("add", "-A")
        self.git("commit", "-qm", "probe")
        self.git("push", "-q", "origin", "main")
        self.assertIn("scope v0.5.0..HEAD", self.check().stdout)

    def test_a_cutoff_that_is_not_in_the_history_fails(self):
        write(self.repo / "tools" / "release-privacy-since", "0" * 40 + "\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "bad cutoff")
        self.git("push", "-q", "origin", "main")
        self.assertFails(self.check(), "release-privacy-since doesn't name a commit")

    def test_injection_suite_is_skipped_until_it_exists_then_has_to_pass(self):
        self.assertIn("no injection suite", self.check().stdout)
        self.commit_and_push("server/tests/injection/README.md")
        self.assertIn("the injection suite passes", self.check().stdout)
        self.assertFails(self.check(FAKE_UV_PYTEST="1"), "injection suite failed")

    def test_ci_must_be_green(self):
        red = '[{"workflowName": "CI", "status": "completed", "conclusion": "failure"}]'
        self.assertFails(self.check(FAKE_GH_OUT=red), "CI failed on this commit: CI")
        queued = '[{"workflowName": "CI", "status": "queued", "conclusion": ""}]'
        self.assertFails(self.check(FAKE_GH_OUT=queued), "still running")

    def test_iphone_jobs_only_warn(self):
        def ci(status, conclusion, *jobs):
            run_ = [{"databaseId": 7, "workflowName": "CI", "status": status, "conclusion": conclusion}]
            listed = {"jobs": [{"name": n, "status": s, "conclusion": c} for n, s, c in jobs]}
            return {"FAKE_GH_OUT": json.dumps(run_), "FAKE_GH_JOBS": json.dumps(listed)}

        server_done = ("detect", "completed", "success"), ("server", "completed", "success")
        # the iPhone jobs are still waiting for a macOS runner: the release can go, with a warning
        result = self.check(**ci("in_progress", "", *server_done, ("ios", "queued", ""), ("ios-ui", "queued", "")))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("the server's CI is green", result.stdout)
        self.assertIn("iPhone jobs (ios, ios-ui)", result.stdout)
        # an iPhone job failed: still only a warning
        result = self.check(**ci("completed", "failure", *server_done, ("ios", "completed", "success"),
                                 ("ios-ui", "completed", "failure")))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("iPhone jobs (ios-ui)", result.stdout)
        # the server job failed or hasn't finished: that still stops it
        self.assertFails(self.check(**ci("completed", "failure", ("detect", "completed", "success"),
                                         ("server", "completed", "failure"))), "CI failed on this commit: CI / server")
        self.assertFails(self.check(**ci("in_progress", "", ("detect", "completed", "success"),
                                         ("server", "in_progress", ""))), "still running on this commit: CI / server")
        # GitHub has listed only detect so far: the server job hasn't started, so it isn't green
        self.assertFails(self.check(**ci("in_progress", "", ("detect", "completed", "success"))),
                         "still running on this commit: CI / server")
        # a cancelled server job isn't green either
        self.assertFails(self.check(**ci("completed", "cancelled", ("detect", "completed", "success"),
                                         ("server", "completed", "cancelled"))), "CI failed on this commit: CI / server")

    def test_a_rerun_of_the_iphone_jobs_keeps_the_server_job_that_passed(self):
        run_ = [{"databaseId": 9, "workflowName": "CI", "status": "completed", "conclusion": "failure"}]
        jobs = {"jobs": [
            {"name": "detect", "status": "completed", "conclusion": "success", "run_attempt": 1},
            {"name": "server", "status": "completed", "conclusion": "success", "run_attempt": 1},
            {"name": "ios-ui", "status": "completed", "conclusion": "failure", "run_attempt": 1},
            {"name": "ios-ui", "status": "completed", "conclusion": "failure", "run_attempt": 2},
        ]}
        result = self.check(FAKE_GH_OUT=json.dumps(run_), FAKE_GH_JOBS=json.dumps(jobs))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("iPhone jobs (ios-ui)", result.stdout)
        # and a server job rerun on a later attempt counts at that attempt
        jobs["jobs"].append({"name": "server", "status": "completed", "conclusion": "failure", "run_attempt": 2})
        self.assertFails(self.check(FAKE_GH_OUT=json.dumps(run_), FAKE_GH_JOBS=json.dumps(jobs)),
                         "CI failed on this commit: CI / server")

    def test_a_queued_rerun_doesnt_count_the_last_attempt(self):
        run_ = [{"databaseId": 10, "attempt": 2, "workflowName": "CI", "status": "queued", "conclusion": ""}]
        jobs = {"jobs": [
            {"name": "detect", "status": "completed", "conclusion": "success", "run_attempt": 1},
            {"name": "server", "status": "completed", "conclusion": "success", "run_attempt": 1},
        ]}
        self.assertFails(self.check(FAKE_GH_OUT=json.dumps(run_), FAKE_GH_JOBS=json.dumps(jobs)),
                         "still running on this commit: CI")

    def test_other_workflows_are_judged_whole(self):
        runs = [{"databaseId": 8, "workflowName": "Privacy check", "status": "completed", "conclusion": "failure"}]
        self.assertFails(self.check(FAKE_GH_OUT=json.dumps(runs)), "CI failed on this commit: Privacy check")

    def test_ci_that_cannot_be_read_only_warns(self):
        result = self.check(FAKE_GH_CODE="1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("could not read CI results", result.stdout)

    def test_after_push_accepts_an_annotated_tag_on_this_commit(self):
        self.git("tag", "-a", "v0.6.0", "-m", "June 0.6.0")
        self.git("switch", "-q", "--detach", "v0.6.0")
        result = self.check("--after-push")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("annotated tag on this commit", result.stdout)
        self.assertNotIn("run these on your own computer", result.stdout)

    def test_after_push_rejects_a_plain_tag(self):
        self.git("tag", "v0.6.0")
        self.assertFails(self.check("--after-push"), "not an annotated tag")

    def test_after_push_rejects_a_commit_that_is_not_on_main(self):
        self.git("switch", "-q", "-c", "side")
        write(self.repo / "side.txt", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "side only")
        self.git("tag", "-a", "v0.6.0", "-m", "June 0.6.0")
        self.assertFails(self.check("--after-push"), "isn't on main")


if __name__ == "__main__":
    unittest.main()
