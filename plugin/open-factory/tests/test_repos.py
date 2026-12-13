import subprocess
import unittest

from helpers import TmpDirMixin
from repos import RepoError, add_worktree, ensure_repo


def git(*args):
    return subprocess.run(["git", *map(str, args)], capture_output=True, text=True, check=True).stdout.strip()


class Repos(TmpDirMixin, unittest.TestCase):
    def test_ensure_repo_creates_main_with_one_commit(self):
        repo = self.tmp / "scratch" / "app"
        self.assertTrue(ensure_repo(repo))
        self.assertFalse(ensure_repo(repo))
        self.assertEqual(git("-C", repo, "rev-list", "--count", "main"), "1")

    def test_add_worktree_creates_branch_and_is_repeatable(self):
        repo, dest = self.tmp / "app", self.tmp / "wt" / "r1"
        ensure_repo(repo)
        add_worktree(repo, dest, "of/r1")
        add_worktree(repo, dest, "of/r1")
        self.assertEqual(git("-C", dest, "branch", "--show-current"), "of/r1")

    def test_add_worktree_reuses_existing_branch(self):
        repo, first, second = self.tmp / "app", self.tmp / "wt1", self.tmp / "wt2"
        ensure_repo(repo)
        add_worktree(repo, first, "of/r1")
        git("-C", repo, "worktree", "remove", first)
        add_worktree(repo, second, "of/r1")
        self.assertEqual(git("-C", second, "branch", "--show-current"), "of/r1")

    def test_failure_raises_repo_error(self):
        with self.assertRaises(RepoError):
            add_worktree(self.tmp / "missing", self.tmp / "wt", "b")


if __name__ == "__main__":
    unittest.main()
