import subprocess
import unittest
from unittest import mock

from helpers import TmpDirMixin
from pathlib import Path

from repos import (RepoError, add_worktree, clone, commits_since, default_branch, dirty, ensure_repo, fetch,
                   has_origin_branches, origin_url, push, rev)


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


class RemoteRepos(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "remote.git"
        git("init", "--bare", "-b", "main", self.remote)
        seed = self.tmp / "seed"
        git("clone", self.remote, seed)
        self.commit(seed, "a.txt", "one")
        git("-C", seed, "push", "origin", "HEAD:main")
        self.seed = seed

    def commit(self, repo, name, text):
        Path(repo, name).write_text(text)
        git("-C", repo, "add", name)
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", f"add {name}")

    def clone(self):
        dest = self.tmp / "clone"
        clone(str(self.remote), dest)
        return dest

    def test_clone_allows_longer_than_git_s_usual_limit_and_hides_url_credentials(self):
        with mock.patch("repos.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=128, stdout="", stderr="fatal: https://u:secret@github.com/o/n failed")
            with self.assertRaises(RepoError) as cm:
                clone("https://github.com/o/n.git", self.tmp / "c")
        self.assertEqual(run.call_args.kwargs["timeout"], 900)
        self.assertNotIn("secret", str(cm.exception))
        self.assertIn("://***@github.com", str(cm.exception))

    def test_clone_then_origin_url_and_default_branch(self):
        dest = self.clone()
        self.assertEqual(origin_url(dest), str(self.remote))
        self.assertEqual(default_branch(dest), "main")

    def test_origin_url_none_for_scratch_and_missing(self):
        scratch = self.tmp / "scratch"
        ensure_repo(scratch)
        self.assertIsNone(origin_url(scratch))
        self.assertIsNone(origin_url(self.tmp / "missing"))

    def test_origin_url_none_for_folder_inside_another_repository(self):
        dest = self.clone()
        (dest / "sub").mkdir()
        self.assertIsNone(origin_url(dest / "sub"))

    def test_fetch_follows_a_renamed_default_branch(self):
        dest = self.clone()
        git("-C", self.remote, "branch", "-m", "main", "trunk")
        git("-C", self.remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
        fetch(dest)
        self.assertEqual(default_branch(dest), "trunk")

    def test_fetch_waits_for_another_fetch_of_the_same_clone(self):
        import fcntl
        import os
        import threading
        dest = self.clone()
        held = os.open(dest / ".git" / "open-factory-fetch.lock", os.O_RDWR | os.O_CREAT)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        done = threading.Event()
        t = threading.Thread(target=lambda: (fetch(dest), done.set()))
        t.start()
        self.assertFalse(done.wait(0.5))
        fcntl.flock(held, fcntl.LOCK_UN)
        t.join(30)
        self.assertTrue(done.is_set())

    def test_has_origin_branches(self):
        self.assertTrue(has_origin_branches(self.clone()))
        empty = self.tmp / "empty.git"
        git("init", "--bare", "-b", "main", empty)
        dest = self.tmp / "empty-clone"
        clone(str(empty), dest)
        self.assertFalse(has_origin_branches(dest))

    def test_fetch_of_a_folder_that_is_not_a_clone_raises_repo_error(self):
        with self.assertRaises(RepoError):
            fetch(self.tmp / "missing")

    def test_worktree_starts_from_given_start(self):
        dest = self.clone()
        self.commit(self.seed, "b.txt", "two")
        git("-C", self.seed, "push", "origin", "HEAD:main")
        fetch(dest)
        wt = self.tmp / "wt" / "r1"
        add_worktree(dest, wt, "factory/r1", start="origin/main")
        self.assertEqual(rev(wt, "HEAD"), rev(dest, "origin/main"))
        self.assertNotEqual(rev(dest, "main"), rev(dest, "origin/main"))

    def test_commits_since_and_dirty(self):
        dest = self.clone()
        base = rev(dest, "HEAD")
        self.assertEqual(len(base), 40)
        self.assertEqual(commits_since(dest, base, "main"), 0)
        self.assertFalse(dirty(dest))
        (dest / "new.txt").write_text("x")
        self.assertTrue(dirty(dest))
        git("-C", dest, "add", "new.txt")
        git("-C", dest, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "x")
        self.assertEqual(commits_since(dest, base, "main"), 1)
        self.assertFalse(dirty(dest))

    def test_push_creates_only_that_branch(self):
        dest = self.clone()
        git("-C", dest, "branch", "factory/r1")
        git("-C", dest, "branch", "other")
        before = git("-C", self.remote, "rev-parse", "main")
        push(dest, "factory/r1")
        refs = git("-C", self.remote, "for-each-ref", "--format=%(refname)")
        self.assertIn("refs/heads/factory/r1", refs)
        self.assertNotIn("refs/heads/other", refs)
        self.assertEqual(git("-C", self.remote, "rev-parse", "main"), before)

    def test_push_does_not_force(self):
        dest = self.clone()
        git("-C", dest, "branch", "factory/r1")
        push(dest, "factory/r1")
        other = self.tmp / "other"
        git("clone", self.remote, other)
        git("-C", other, "checkout", "--orphan", "factory/r1-new")
        self.commit(other, "z.txt", "z")
        git("-C", other, "push", "--force", "origin", "factory/r1-new:factory/r1")
        self.commit(dest, "c.txt", "c")
        git("-C", dest, "branch", "-f", "factory/r1", "HEAD")
        with self.assertRaises(RepoError):
            push(dest, "factory/r1")

    def test_clone_failure_raises_repo_error(self):
        with self.assertRaises(RepoError):
            clone(str(self.tmp / "nope.git"), self.tmp / "dest")


if __name__ == "__main__":
    unittest.main()
