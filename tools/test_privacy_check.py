import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent
NOREPLY = "sample@users.noreply.github.com"


class PrivacyCheckTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.checker = self.root / "privacy-check"
        shutil.copy2(TOOLS / self.checker.name, self.checker)
        self.allowlist = self.root / "privacy-allow.txt"
        self.allowlist.touch()
        self.commit("baseline\n")

    def git(self, *args, **kwargs):
        return subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, check=True, **kwargs
        ).stdout.strip()

    def commit(self, text, author=NOREPLY, committer=NOREPLY, *, message="sample"):
        (self.repo / "sample file.txt").write_text(text, encoding="utf-8")
        self.git("add", "sample file.txt")
        self.commit_staged(message, author, committer)

    def commit_staged(self, message, author=NOREPLY, committer=NOREPLY):
        self.git(
            "commit", "-qm", message, env={
                **os.environ,
                "GIT_AUTHOR_NAME": "Sample Author",
                "GIT_AUTHOR_EMAIL": author,
                "GIT_COMMITTER_NAME": "Sample Committer",
                "GIT_COMMITTER_EMAIL": committer,
                "GIT_CONFIG_COUNT": "0",
            },
        )

    def scan(self, revision, *args):
        return subprocess.run(
            [self.checker, revision, *args], cwd=self.repo, capture_output=True, text=True
        )

    def test_rejects_non_noreply_author_and_committer_without_printing_addresses(self):
        author = "someone@example.org"
        committer = "other@example.net"
        self.commit("changed\n", author, committer)
        result = self.scan("HEAD^..HEAD")
        commit = self.git("rev-parse", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"commit {commit}:0: author-email", f"commit {commit}:0: committer-email"],
        )
        self.assertEqual(result.stderr, "")

    def test_flags_sensitive_additions_even_if_removed_by_a_later_commit(self):
        payloads = [
            ("email", "sample" + "@mail.invalid"),
            *[("private-ipv4", ".".join(parts)) for parts in [
                ("10", "0", "0", "3"), ("172", "31", "0", "3"),
                ("192", "168", "0", "3"), ("100", "127", "0", "3"),
            ]],
            ("home-path", "/Users/" + "example"), ("home-path", "/home/" + "example"),
            *[("token", prefix + "EXAMPLE" * 2) for prefix in ("ghp_", "gho_", "github_pat_", "sk-ant-")],
            ("token", "AKIA" + "EXAMPLE012345678"),
            ("private-key", "-----BEGIN OPENSSH " + "PRIVATE KEY-----"),
        ]
        self.commit("baseline\n" + "\n".join(value for _, value in payloads) + "\n")
        self.commit("baseline\n")
        result = self.scan("HEAD~2..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"sample file.txt:{number}: {kind}" for number, (kind, _) in enumerate(payloads, 2)],
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.scan("HEAD^..HEAD").returncode, 0)

    def test_accepts_intentional_examples_and_known_bot(self):
        address = ".".join(("100", "64", "0", "1"))
        self.allowlist.write_text(
            f"private-ipv4\t{hashlib.sha256(address.encode()).hexdigest()}\tsample file.txt\n",
            encoding="utf-8",
        )
        self.commit(
            f"{address} 100.63.0.1 172.32.0.1 203.0.113.7 {NOREPLY}\n"
            "person@example.com person@EXAMPLE.ORG person@example.net\n",
            committer="noreply" + "@github.com",
        )
        self.assertEqual(self.scan("HEAD^..HEAD").returncode, 0)
        self.commit("person@sub." + "example.org\n")
        self.assertEqual(self.scan("HEAD^..HEAD").stdout, "sample file.txt:1: email\n")

    def test_malformed_allowlist_fails_even_for_an_empty_commit_range(self):
        self.allowlist.write_text("malformed entry\n", encoding="utf-8")
        result = self.scan("HEAD..HEAD")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr, "privacy-check: could not read the allowlist or inspect the Git range\n"
        )

    def test_checks_commit_messages_and_new_or_renamed_paths_without_printing_values(self):
        filename = "ghp_" + "FAKECREDENTIAL"
        (self.repo / filename).touch()
        self.git("add", filename)
        self.commit_staged("sample message\n\ncontact " + "sample" + "@mail.invalid")
        commit = self.git("rev-parse", "HEAD")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"commit {commit}:message:3: email", f"commit {commit}:path: token"],
        )
        self.assertEqual(result.stderr, "")

        self.git("mv", filename, filename + "-renamed")
        self.commit_staged("rename sample file")
        commit = self.git("rev-parse", "HEAD")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout), (1, f"commit {commit}:path: token\n"))

    def test_allows_only_claude_coauthor_trailers_in_commit_messages(self):
        email = "noreply" + "@anthropic.com"
        trailer = f"Co-authored-by: Claude <{email}>"
        for index, line in enumerate((
            trailer,
            f"Co-Authored-By: Claude Opus 5.5 <{email}>",
            f"Co-Authored-By: Claude Sonnet 5.5 <{email}>",
        )):
            with self.subTest(line=line):
                self.commit(f"sample trailer {index}\n", message=f"sample\n\n{line}")
                result = self.scan("HEAD^..HEAD")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

        for index, line in enumerate((
            trailer.replace("Claude", "Sample"),
            trailer.replace("Claude", "Sample Opus 5.5"),
            trailer.replace("Claude", "claude"),
            trailer.replace("Claude", "Claude Opus"),
            trailer.replace("Claude", "Claude Opus 5..5"),
            trailer.replace("noreply", "sample"),
            trailer.replace("anthropic", "Anthropic"),
            f"Details: {trailer}",
            f"{trailer} (sample)",
            f"Contact {email}",
        )):
            with self.subTest(line=line):
                self.commit(f"sample {index}\n", message=f"sample\n\n{line}")
                commit = self.git("rev-parse", "HEAD")
                result = self.scan("HEAD^..HEAD")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (
                    1, f"commit {commit}:message:3: email\n", "",
                ))

        self.commit(f"{trailer}\n", message=f"sample\n\n{trailer}")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (
            1, "sample file.txt:1: email\n", "",
        ))

    def test_rejects_private_ipv4_in_claude_trailer_version(self):
        address = ".".join(("10", "0", "0", "5"))
        email = "noreply" + "@anthropic.com"
        self.commit("sample trailer\n", message=f"sample\n\nCo-Authored-By: Claude Opus {address} <{email}>")
        commit = self.git("rev-parse", "HEAD")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (
            1, f"commit {commit}:message:3: email\ncommit {commit}:message:3: private-ipv4\n", "",
        ))

    def test_does_not_print_escaped_sensitive_filenames(self):
        filename = "sámple" + "@mail.invalid"
        (self.repo / filename).write_text("ghp_" + "FAKECREDENTIAL\n", encoding="utf-8")
        self.git("add", filename)
        self.commit_staged("add sample file")
        commit = self.git("rev-parse", "HEAD")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout), (
            1, f"commit {commit}:path: email\n[redacted path]:1: token\n",
        ))

    def test_scans_added_lines_in_files_git_treats_as_binary(self):
        (self.repo / ".gitattributes").write_text("*.txt -diff\n", encoding="utf-8")
        self.git("add", ".gitattributes")
        self.commit("ghp_" + "FAKECREDENTIAL\n")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout), (1, "sample file.txt:1: token\n"))

    def test_checks_binary_paths_without_scanning_binary_content(self):
        filename = "ghp_" + "FAKECREDENTIAL"
        (self.repo / filename).write_bytes(b"\0" + b"gho_" + b"FAKECREDENTIAL\n")
        self.git("add", filename)
        self.commit_staged("add sample binary")
        commit = self.git("rev-parse", "HEAD")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout), (1, f"commit {commit}:path: token\n"))

    def test_detects_tailscale_hostnames_but_not_documentation_placeholders(self):
        host = "sample-device.sample-tailnet" + ".ts.net"
        self.commit(
            f"{host}\nhttps://{host}:8787/june\nhttps%3A%2F%2F{host}%3A8787\n"
            "https://<host>.<tailnet>.ts.net\n"
            f"https://{host}.example.org\n"
        )
        result = self.scan("HEAD^..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"sample file.txt:{number}: tailscale-hostname" for number in (1, 2, 3)],
        )
        self.assertEqual(result.stderr, "")

    def test_private_ipv4_before_a_period_is_not_a_dotted_version(self):
        address = ".".join(("10", "0", "0", "5"))
        self.commit(f"Printed address {address}.\nVersion 1.{address}\nVersion {address}.1\n")
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout), (1, "sample file.txt:1: private-ipv4\n"))

    @unittest.skipUnless(shutil.which("ssh-keygen"), "SSH signing needs ssh-keygen")
    def test_checks_signed_commits_when_git_displays_signatures(self):
        signing_key = self.root / "signing-key"
        signers = self.root / "allowed-signers"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", signing_key],
            check=True, capture_output=True,
        )
        signers.write_text(
            f"{NOREPLY} {signing_key.with_suffix('.pub').read_text(encoding='utf-8')}",
            encoding="utf-8",
        )
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(signing_key))
        self.git("config", "gpg.ssh.allowedSignersFile", str(signers))
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "log.showSignature", "true")
        self.commit("signed\n")
        self.assertIn('Good "git" signature', self.git("show", "-s", "--format=%ae", "HEAD"))
        result = self.scan("HEAD^..HEAD")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_new_ref_checks_only_commits_not_tracked_on_the_remote(self):
        self.commit("already published\n", author="someone@example.org")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("safe\n")
        self.assertEqual(self.scan("HEAD", "--remote", "origin").returncode, 0)
        self.commit("ghp_" + "FAKECREDENTIAL\n")
        self.git("update-ref", "refs/remotes/other/topic", "HEAD")
        result = self.scan("HEAD", "--remote", "origin")
        self.assertEqual((result.returncode, result.stdout), (1, "sample file.txt:1: token\n"))

    def test_installed_hook_blocks_a_push_to_a_new_branch(self):
        remote = self.root / "remote"
        self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.commit("already published\n", author="someone@example.org")
        published = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "main")
        shutil.copytree(TOOLS, self.repo / "tools")
        subprocess.run(["tools/install-hooks"], cwd=self.repo, capture_output=True, check=True)
        self.git("switch", "-qc", "topic")
        self.commit("safe\n")
        self.git("push", "-q", "origin", "topic")
        direct = subprocess.run(
            ["git", "push", "-q", str(remote), "HEAD:direct-topic"],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertEqual((direct.returncode, direct.stdout), (
            1, f"commit {published}:0: author-email\n",
        ))
        self.commit("ghp_" + "FAKECREDENTIAL\n")
        self.git("update-ref", "refs/remotes/other/topic", "HEAD")
        result = subprocess.run(
            ["git", "push", "-q", "origin", "HEAD:new-topic"],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "sample file.txt:1: token\n")
        self.assertNotIn("FAKECREDENTIAL", result.stderr)

    def test_installed_hook_survives_checkout_without_tools(self):
        remote = self.root / "remote"
        self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main")
        self.git("switch", "-qc", "introduce-tools")
        shutil.copytree(TOOLS, self.repo / "tools")
        self.git("add", "tools")
        self.commit_staged("introduce tools")
        subprocess.run(["tools/install-hooks"], cwd=self.repo, capture_output=True, check=True)
        self.git("switch", "-qc", "older-topic", "main")
        self.assertFalse((self.repo / "tools").exists())
        self.commit("safe\n")
        self.git("push", "-q", "origin", "older-topic")
        self.commit("ghp_" + "FAKECREDENTIAL\n")
        result = subprocess.run(
            ["git", "push", "-q", "origin", "older-topic"], cwd=self.repo,
            capture_output=True, text=True,
        )
        self.assertEqual((result.returncode, result.stdout), (1, "sample file.txt:1: token\n"))

    def test_installer_does_not_write_to_a_shared_hook_path(self):
        shared_hooks = self.root / "shared-hooks"
        self.git("config", "core.hooksPath", str(shared_hooks))
        shutil.copytree(TOOLS, self.repo / "tools")
        result = subprocess.run(
            ["tools/install-hooks"], cwd=self.repo, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("shared hooks path left untouched", result.stderr)
        self.assertFalse(shared_hooks.exists())

    def test_installed_hook_uses_the_shared_checker_from_a_linked_worktree(self):
        remote = self.root / "remote"
        self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main")
        shutil.copytree(TOOLS, self.repo / "tools")
        subprocess.run(["tools/install-hooks"], cwd=self.repo, capture_output=True, check=True)
        linked = self.root / "linked"
        self.git("worktree", "add", "-qb", "linked", str(linked))
        self.repo = linked
        self.assertFalse((linked / "tools").exists())
        self.commit("safe\n")
        self.git("push", "-q", "origin", "linked")
        self.commit("ghp_" + "FAKECREDENTIAL\n")
        result = subprocess.run(
            ["git", "push", "-q", "origin", "linked"], cwd=linked,
            capture_output=True, text=True,
        )
        self.assertEqual((result.returncode, result.stdout), (1, "sample file.txt:1: token\n"))


if __name__ == "__main__":
    unittest.main()
