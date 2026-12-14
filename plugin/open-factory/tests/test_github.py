import json
import tempfile
import unittest
from pathlib import Path

from github import GitHub, GitHubError, RepoInfo, redact, same_repo, token
from helpers import FakeGitHub


def runner(canned):
    """A recording runner: canned maps an argv prefix (tuple) to (exit, stdout, stderr); the longest prefix wins."""
    calls = []

    def run(argv, stdin):
        calls.append((list(argv), stdin))
        best = None
        for prefix, result in canned.items():
            if tuple(argv[:len(prefix)]) == prefix and (best is None or len(prefix) > len(best)):
                best = prefix
        if best is None:
            return 1, "", f"unexpected {argv}"
        return canned[best]
    run.calls = calls
    return run


def info_runner(flag="false", rules="[]", branch_rc=0, rules_rc=0, repo_rc=0):
    return runner({
        ("gh", "api", "repos/acme/api"): (repo_rc, json.dumps({"default_branch": "trunk"}), "boom"),
        ("gh", "api", "repos/acme/api/branches/trunk"): (branch_rc, json.dumps({"protected": flag == "true"}), "no"),
        ("gh", "api", "repos/acme/api/rules/branches/trunk"): (rules_rc, rules, "no"),
    })


class GitHubTest(unittest.TestCase):
    def test_token_kind(self):
        self.assertEqual(GitHub(environ={"GH_TOKEN": "github_pat_abc"}).token_kind(), "fine-grained")
        self.assertEqual(GitHub(environ={"GH_TOKEN": "ghp_abc"}).token_kind(), "classic")
        self.assertEqual(GitHub(environ={}).token_kind(), "none")
        self.assertEqual(GitHub(environ={"GH_TOKEN": ""}).token_kind(), "none")

    def test_clone_url_has_no_token(self):
        self.assertEqual(GitHub(environ={"GH_TOKEN": "github_pat_abc"}).clone_url("acme/api"),
                         "https://github.com/acme/api.git")

    def test_same_repo_forms(self):
        for url in ("https://github.com/acme/api.git", "https://github.com/acme/api", "https://github.com/Acme/API.git",
                    "git@github.com:acme/api.git", "ssh://git@github.com/acme/api", "https://github.com/acme/api/"):
            self.assertTrue(same_repo(url, "acme/api"), url)
        for url in ("https://github.com/acme/api-two.git", "https://example.com/acme/api.git", "/tmp/acme/api", ""):
            self.assertFalse(same_repo(url, "acme/api"), url)

    def test_repo_info_three_protection_results(self):
        gh = lambda run: GitHub(run=run, environ={})
        self.assertEqual(gh(info_runner(flag="true")).repo_info("acme/api"), RepoInfo("trunk", "protected"))
        self.assertEqual(gh(info_runner()).repo_info("acme/api"), RepoInfo("trunk", "unprotected"))
        self.assertEqual(gh(info_runner(rules='[{"type":"x"}]')).repo_info("acme/api"), RepoInfo("trunk", "protected"))
        self.assertEqual(gh(info_runner(branch_rc=1)).repo_info("acme/api"), RepoInfo("trunk", "unknown"))
        self.assertEqual(gh(info_runner(rules_rc=1)).repo_info("acme/api"), RepoInfo("trunk", "unknown"))
        self.assertEqual(gh(info_runner(rules="not json")).repo_info("acme/api"), RepoInfo("trunk", "unknown"))
        self.assertEqual(gh(info_runner(rules='{"a":1}')).repo_info("acme/api"), RepoInfo("trunk", "unknown"))
        with self.assertRaises(GitHubError):
            gh(info_runner(repo_rc=1)).repo_info("acme/api")

    def test_repo_info_without_default_branch_raises(self):
        run = runner({("gh", "api", "repos/acme/api"): (0, "{}", "")})
        with self.assertRaises(GitHubError):
            GitHub(run=run, environ={}).repo_info("acme/api")

    def test_find_pr(self):
        run = runner({("gh", "pr", "list"): (0, '[{"url":"https://github.com/acme/api/pull/7"}]', "")})
        self.assertEqual(GitHub(run=run, environ={}).find_pr("acme/api", "factory/r1"),
                         "https://github.com/acme/api/pull/7")
        self.assertEqual(run.calls[0][0], ["gh", "pr", "list", "--repo", "acme/api", "--head", "factory/r1",
                                           "--state", "all", "--json", "url", "--limit", "1"])
        run = runner({("gh", "pr", "list"): (0, "[]", "")})
        self.assertIsNone(GitHub(run=run, environ={}).find_pr("acme/api", "factory/r1"))

    def test_create_pr_passes_body_on_stdin_and_returns_last_line(self):
        run = runner({("gh", "pr", "create"): (0, "Creating...\n\nhttps://github.com/acme/api/pull/9\n", "")})
        url = GitHub(run=run, environ={}).create_pr("acme/api", branch="factory/r1", base="trunk", title="T", body="B\ny")
        self.assertEqual(url, "https://github.com/acme/api/pull/9")
        self.assertEqual(run.calls[0], (["gh", "pr", "create", "--repo", "acme/api", "--head", "factory/r1",
                                        "--base", "trunk", "--title", "T", "--body-file", "-"], "B\ny"))

    def test_error_message_is_redacted(self):
        gh = GitHub(run=lambda argv, stdin: (1, "", "bad token github_pat_SECRET here"),
                    environ={"GH_TOKEN": "github_pat_SECRET"})
        with self.assertRaises(GitHubError) as cm:
            gh.find_pr("acme/api", "factory/r1")
        self.assertNotIn("github_pat_SECRET", str(cm.exception))
        self.assertIn("***", str(cm.exception))

    def test_token_falls_back_to_the_gh_config_file(self):
        # Hermes strips GH_TOKEN from tool subprocesses; the rig writes it to $GH_CONFIG_DIR/hosts.yml.
        with tempfile.TemporaryDirectory() as d:
            Path(d, "hosts.yml").write_text("github.com:\n    oauth_token: github_pat_FILE\n    git_protocol: https\n")
            self.assertEqual(token({"GH_CONFIG_DIR": d}), "github_pat_FILE")
            self.assertEqual(token({"GH_CONFIG_DIR": d, "GH_TOKEN": "github_pat_ENV"}), "github_pat_ENV")
            self.assertEqual(redact("x github_pat_FILE y", {"GH_CONFIG_DIR": d}), "x *** y")
            self.assertEqual(GitHub(environ={"GH_CONFIG_DIR": d}).token_kind(), "fine-grained")
        self.assertEqual(token({"GH_CONFIG_DIR": "/nonexistent"}), "")
        self.assertEqual(token({}), "")

    def test_error_keeps_only_last_300_characters(self):
        gh = GitHub(run=lambda argv, stdin: (1, "", "x" * 1000 + "END"), environ={})
        with self.assertRaises(GitHubError) as cm:
            gh.find_pr("acme/api", "b")
        self.assertTrue(str(cm.exception).endswith("END"))
        self.assertLess(len(str(cm.exception)), 450)

    def test_redact(self):
        self.assertEqual(redact("a tok b", {"GH_TOKEN": "tok"}), "a *** b")
        self.assertEqual(redact("a b", {"GH_TOKEN": ""}), "a b")
        self.assertEqual(redact("a b", {}), "a b")

    def test_unparsable_output_raises(self):
        run = runner({("gh", "pr", "list"): (0, "nope", "")})
        with self.assertRaises(GitHubError):
            GitHub(run=run, environ={}).find_pr("acme/api", "b")


class FakeGitHubTest(unittest.TestCase):
    def test_records_and_fails(self):
        fake = FakeGitHub()
        fake.remotes["acme/api"] = "/tmp/remote.git"
        fake.info["acme/api"] = RepoInfo("main", "unprotected")
        self.assertEqual(fake.clone_url("acme/api"), "/tmp/remote.git")
        self.assertEqual(fake.repo_info("acme/api").default_branch, "main")
        url = fake.create_pr("acme/api", branch="b", base="main", title="t", body="x")
        self.assertEqual(fake.find_pr("acme/api", "b"), url)
        self.assertEqual([c[0] for c in fake.calls], ["clone_url", "repo_info", "create_pr", "find_pr"])
        fake.fail["find_pr"] = "nope"
        with self.assertRaises(GitHubError):
            fake.find_pr("acme/api", "b")

    def test_exists_on_create(self):
        fake = FakeGitHub()
        fake.exists_on_create = True
        with self.assertRaises(GitHubError):
            fake.create_pr("acme/api", branch="b", base="main", title="t", body="x")
        self.assertIsNotNone(fake.find_pr("acme/api", "b"))


if __name__ == "__main__":
    unittest.main()
