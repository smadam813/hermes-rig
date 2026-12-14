import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import paths
from helpers import MINIMAL_FACTORY, FakeGitHub, TmpDirMixin, apply_tree, commit_file, make_remote, make_tree, remote_seed
import publish
from publish import TITLE_LIMIT, pr_body, pr_title
from runtime import Runtime
from store import one, rows

TOKEN_ENV = {"GH_TOKEN": "github_pat_x"}
DIRTY = "Uncommitted changes were left in the run's worktree and are not part of this pull request."
TWO_REPOS = MINIMAL_FACTORY.replace("workerDefaults:", "  - owner: acme\n    name: api\nworkerDefaults:")


def git(*args) -> str:
    return subprocess.run(["git", *map(str, args)], capture_output=True, text=True, check=True).stdout.strip()


class PrText(unittest.TestCase):
    def test_title_rules(self):
        self.assertEqual(pr_title("Fix the login page\nmore", "r1"), "Fix the login page")
        self.assertEqual(pr_title("\n\n  Fix it  \n", "r1"), "Fix it")
        self.assertEqual(pr_title("", "r1"), "Open Factory run r1")
        self.assertEqual(pr_title(" \n\t\n", "r1"), "Open Factory run r1")
        long = "x" * 100
        self.assertEqual(TITLE_LIMIT, 72)
        self.assertEqual(len(pr_title(long, "r1")), 72)
        self.assertTrue(pr_title(long, "r1").endswith("…"))
        self.assertEqual(pr_title("y" * 72, "r1"), "y" * 72)

    def test_body_shapes(self):
        full = pr_body(request="Fix it", run_id="r1", factory="demo", summary="Fixed it.", dirty=True)
        self.assertEqual(full, "Fix it\n\n## Summary\n\nFixed it.\n\n---\n"
                               "Opened by open-factory. Factory: demo. Run: r1.\n\n" + DIRTY)
        plain = pr_body(request="Fix it", run_id="r1", factory="demo", summary=None, dirty=False)
        self.assertEqual(plain, "Fix it\n\n---\nOpened by open-factory. Factory: demo. Run: r1.")
        self.assertEqual(pr_body(request="Fix it", run_id="r1", factory="demo", summary="", dirty=False), plain)
        for body in (full, plain):
            self.assertIn("Factory: demo", body)
            self.assertIn("Run: r1", body)
        self.assertNotIn("## Summary", plain)
        self.assertNotIn(DIRTY, plain)

    def test_body_with_final_stage_outputs(self):
        tail = "\n\n---\nOpened by open-factory. Factory: demo. Run: r1."
        both = pr_body(request="Fix it", run_id="r1", factory="demo", summary="Done.", outputs="Left out: e2e.", dirty=False)
        self.assertEqual(both, "Fix it\n\n## Summary\n\nDone.\n\n## Final stage\n\nLeft out: e2e." + tail)
        only = pr_body(request="Fix it", run_id="r1", factory="demo", summary=None, outputs="Left out: e2e.", dirty=False)
        self.assertEqual(only, "Fix it\n\n## Final stage\n\nLeft out: e2e." + tail)
        # the outputs are a whole paragraph of the summary (different spacing and case): shown once, as the summary
        same = pr_body(request="Fix it", run_id="r1", factory="demo", summary="All good.\n\n  LEFT OUT:\ne2e.",
                       outputs="Left out: e2e.", dirty=False)
        self.assertEqual(same.count("e2e"), 1)
        self.assertIn("## Summary", same)
        self.assertNotIn("## Final stage", same)
        # the summary is a whole paragraph of the outputs: shown once, as the final stage
        para = pr_body(request="Fix it", run_id="r1", factory="demo", summary="left out: e2e.",
                       outputs="Changed x.\n\nLeft out: e2e.", dirty=False)
        self.assertNotIn("## Summary", para)
        self.assertIn("## Final stage\n\nChanged x.\n\nLeft out: e2e.", para)
        # equal texts: shown once, as the final stage
        eq = pr_body(request="Fix it", run_id="r1", factory="demo", summary="Done.", outputs=" DONE. ", dirty=False)
        self.assertNotIn("## Summary", eq)
        self.assertIn("## Final stage\n\nDONE.", eq)
        # a fragment inside a paragraph is not a repeat: both are shown
        for summary, outputs in (("left out: e2e.", "Changed x. Left out: e2e."), ("The password check passed.", "pass")):
            both = pr_body(request="Fix it", run_id="r1", factory="demo", summary=summary, outputs=outputs, dirty=False)
            self.assertIn("## Summary\n\n" + summary, both)
            self.assertIn("## Final stage\n\n" + outputs, both)
        for blank in (None, "", "  \n"):
            self.assertEqual(pr_body(request="Fix it", run_id="r1", factory="demo", summary="Done.", outputs=blank,
                                     dirty=False),
                             pr_body(request="Fix it", run_id="r1", factory="demo", summary="Done.", dirty=False))

    def test_body_stays_under_githubs_limit(self):
        huge = "word " * 40000
        body = pr_body(request=huge, run_id="r1", factory="demo", summary=huge + "s", outputs=huge + "o", dirty=True)
        self.assertLess(len(body), publish.BODY_LIMIT)
        self.assertEqual(publish.BODY_LIMIT, 65536)
        self.assertEqual(body.count(publish.CUT_NOTE), 3)
        self.assertIn("## Summary", body)
        self.assertIn("## Final stage", body)
        self.assertTrue(body.endswith(DIRTY))
        short = pr_body(request="Fix it", run_id="r1", factory="demo", summary="Done.", outputs="Out.", dirty=False)
        self.assertNotIn(publish.CUT_NOTE, short)


class Publish(TmpDirMixin, unittest.TestCase):
    """A one-worker factory over GitHub clones (local bare repositories stand in for GitHub)."""

    def start(self, keys=("acme/app",), request="Fix the login page\nwith details", gh=None):
        self.gh = gh or FakeGitHub()
        self.remotes = {}
        for key in keys:
            self.remotes[key] = make_remote(self, key.replace("/", "-"))
            self.gh.remotes[key] = str(self.remotes[key])
        settings = {"repositories": {key: {"github": True} for key in keys}}
        factory = TWO_REPOS if len(keys) > 1 else MINIMAL_FACTORY
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, {"factory.yaml": factory}),
                                                        settings, github=self.gh, environ=TOKEN_ENV)
        self.rt = Runtime(self.store, self.fake, settings, github=self.gh)
        self.run_id = self.rt.start_run("demo", request)
        self.branch = f"factory/{self.run_id}"
        return self.run_id

    def row(self, key="acme/app"):
        with self.store.read() as c:
            return one(c, "SELECT * FROM publishes WHERE run_id=? AND repo=?", self.run_id, key)

    def worktree(self, key="acme/app") -> Path:
        return Path(self.row(key)["worktree"])

    def commit(self, key="acme/app", name="b.txt"):
        commit_file(self.worktree(key), name, "work")

    def finish(self, summary="Fixed the page."):
        self.fake.finish("t1", summary)
        self.rt.task_completed("t1", summary)

    def run_status(self):
        with self.store.read() as c:
            return one(c, "SELECT status FROM runs WHERE id=?", self.run_id)["status"]

    def events(self, kind):
        with self.store.read() as c:
            return [json.loads(r["detail"]) for r in
                    rows(c, "SELECT detail FROM events WHERE run_id=? AND kind=? ORDER BY id", self.run_id, kind)]

    def gh_calls(self, method):
        return [c for c in self.gh.calls if c[0] == method]

    def pr_comments(self):
        return [c[1] for c in self.fake.tasks["t1"]["comments"] if c[1].startswith("Pull request: ")]

    def remote_has_branch(self, key="acme/app") -> bool:
        out = subprocess.run(["git", "-C", str(self.remotes[key]), "rev-parse", "--verify", "-q",
                              f"refs/heads/{self.branch}"], capture_output=True, text=True)
        return out.returncode == 0

    def block_push(self, key="acme/app"):
        """Move the remote's branch to a commit ours does not descend from: a plain push is refused."""
        seed = remote_seed[self.remotes[key]]
        commit_file(seed, f"other-{self.run_id}.txt", "elsewhere")
        git("-C", seed, "push", "origin", f"HEAD:refs/heads/{self.branch}")
        git("-C", seed, "reset", "--hard", "HEAD~1")

    def unblock_push(self, key="acme/app"):
        git("-C", self.remotes[key], "update-ref", "-d", f"refs/heads/{self.branch}")

    def test_done_run_with_commits_opens_a_pull_request(self):
        self.start()
        main_before = git("-C", self.remotes["acme/app"], "rev-parse", "main")
        self.commit()
        self.finish()
        self.assertEqual(self.run_status(), "done")
        row = self.row()
        self.assertEqual(row["state"], "opened")
        url = row["url"]
        self.assertEqual(url, self.gh.prs[("acme/app", self.branch)])
        self.assertIsNone(row["error"])
        self.assertEqual(row["dirty"], 0)
        self.assertTrue(self.remote_has_branch())
        self.assertEqual(git("-C", self.remotes["acme/app"], "rev-parse", self.branch),
                         git("-C", self.worktree(), "rev-parse", "HEAD"))
        self.assertEqual(git("-C", self.remotes["acme/app"], "rev-parse", "main"), main_before)
        self.assertEqual(self.events("pr_opened"), [{"repo": "acme/app", "url": url}])
        self.assertEqual(self.pr_comments(), [f"Pull request: {url}"])
        [create] = self.gh_calls("create_pr")
        _, key, branch, base, title, body = create
        self.assertEqual((key, branch, base, title), ("acme/app", self.branch, "main", "Fix the login page"))
        self.assertIn("## Summary\n\nFixed the page.", body)
        self.assertIn(f"Run: {self.run_id}.", body)
        self.assertNotIn(DIRTY, body)

    def test_done_run_without_changes_is_skipped(self):
        self.start()
        self.finish()
        row = self.row()
        self.assertEqual((row["state"], row["url"], row["error"]), ("skipped", None, None))
        self.assertFalse(self.remote_has_branch())
        self.assertEqual(self.gh_calls("create_pr"), [])
        self.assertEqual(self.gh_calls("find_pr"), [])
        self.assertEqual(self.events("pr_skipped"), [{"repo": "acme/app"}])
        self.assertEqual(self.pr_comments(), [])

    def test_uncommitted_only_fails_and_keeps_the_worktree(self):
        self.start()
        worktree = self.worktree()
        (worktree / "b.txt").write_text("work")
        self.finish()
        row = self.row()
        self.assertEqual(self.run_status(), "done")
        self.assertEqual((row["state"], row["error"], row["dirty"]),
                         ("failed", f"work was left uncommitted in {worktree}", 1))
        self.assertTrue((worktree / "b.txt").exists())
        self.assertFalse(self.remote_has_branch())
        self.assertEqual(self.events("pr_failed"), [{"repo": "acme/app", "error": row["error"]}])
        git("-C", worktree, "add", "b.txt")
        git("-C", worktree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "work")
        [result] = self.rt.publish(self.run_id, retry_failed=True)
        self.assertEqual(result["state"], "opened")
        row = self.row()
        self.assertEqual((row["state"], row["error"], row["dirty"]), ("opened", None, 0))

    def test_commits_off_the_run_branch_fail_instead_of_skipping(self):
        for how in (["checkout", "-b", "fix"], ["checkout", "--detach"]):
            with self.subTest(how=how[-1]):
                self.start()
                worktree = self.worktree()
                git("-C", worktree, *how)
                self.commit()
                self.finish()
                row = self.row()
                self.assertEqual(row["state"], "failed")
                self.assertEqual(row["error"], f"1 commit(s) in {worktree} are not on {self.branch} (the worktree "
                                               f"is on another branch or a detached HEAD); move them onto "
                                               f"{self.branch}")
                self.assertFalse(self.remote_has_branch())
                git("-C", worktree, "checkout", "-B", self.branch)
                [result] = self.rt.publish(self.run_id, retry_failed=True)
                self.assertEqual(result["state"], "opened")

    def test_commits_plus_uncommitted_opens_and_says_so(self):
        self.start()
        self.commit()
        (self.worktree() / "c.txt").write_text("left over")
        self.finish()
        row = self.row()
        self.assertEqual((row["state"], row["dirty"]), ("opened", 1))
        [create] = self.gh_calls("create_pr")
        self.assertTrue(create[5].endswith(DIRTY))

    def test_existing_pull_request_is_recorded_not_duplicated(self):
        self.start()
        self.gh.prs[("acme/app", self.branch)] = "https://github.com/acme/app/pull/41"
        self.commit()
        self.finish()
        row = self.row()
        self.assertEqual((row["state"], row["url"]), ("opened", "https://github.com/acme/app/pull/41"))
        self.assertEqual(self.gh_calls("create_pr"), [])

    def test_create_refused_because_it_exists_is_resolved(self):
        self.start()
        self.gh.exists_on_create = True
        self.commit()
        self.finish()
        row = self.row()
        self.assertEqual((row["state"], row["url"]), ("opened", self.gh.prs[("acme/app", self.branch)]))
        self.assertEqual(len(self.gh_calls("create_pr")), 1)
        self.assertEqual(len(self.gh_calls("find_pr")), 2)

    def test_create_refused_with_nothing_to_find_fails(self):
        self.start()
        self.gh.fail["create_pr"] = "refused for github_pat_x"
        self.commit()
        with mock.patch.dict("os.environ", TOKEN_ENV):
            self.finish()
        row = self.row()
        self.assertEqual(row["state"], "failed")
        self.assertIn("***", row["error"])
        self.assertNotIn("github_pat_x", row["error"])

    def test_push_failure_is_failed_redacted_and_retryable(self):
        self.start()
        self.commit()
        self.block_push()
        with mock.patch.dict("os.environ", TOKEN_ENV):
            self.finish()
        self.assertEqual(self.run_status(), "done")
        row = self.row()
        self.assertEqual(row["state"], "failed")
        self.assertIn("push", row["error"])
        self.assertTrue(self.worktree().exists())
        self.assertEqual(self.gh_calls("find_pr"), [])
        self.unblock_push()
        self.gh.fail["find_pr"] = "denied github_pat_x"
        with mock.patch.dict("os.environ", TOKEN_ENV):
            [result] = self.rt.publish(self.run_id, retry_failed=True)
        self.assertEqual(result["state"], "failed")
        row = self.row()
        self.assertIn("***", row["error"])
        self.assertNotIn("github_pat_x", row["error"])
        with self.store.read() as c:
            stored = " ".join(r["detail"] for r in rows(c, "SELECT detail FROM events"))
        self.assertNotIn("github_pat_x", stored)
        self.gh.fail.clear()
        [result] = self.rt.publish(self.run_id, retry_failed=True)
        self.assertEqual(result["state"], "opened")
        self.assertEqual(self.row()["error"], None)
        self.assertEqual(self.run_status(), "done")

    def test_publish_twice_changes_nothing(self):
        self.start()
        self.commit()
        self.finish()
        before = dict(self.row())
        calls = list(self.gh.calls)
        self.assertEqual(self.rt.publish(self.run_id), [])
        self.rt.task_completed("t1", "Fixed the page.")   # a repeated hook
        self.assertEqual(dict(self.row()), before)
        self.assertEqual(len(self.events("pr_opened")), 1)
        self.assertEqual(len(self.pr_comments()), 1)
        self.assertEqual(self.gh.calls, calls)

    def test_two_writers_record_one_opening(self):
        """Two processes publish at once: both read the row as pending, both push and find or open the pull
        request. One pull request, one event, one comment."""
        import publish
        self.start()
        self.commit()
        real = publish._write
        raced = []

        def write(store, run, row, outcome, now):   # just before this process writes, the other one runs whole
            if not raced:
                raced.append(None)   # the other process's own write goes straight through
                raced[0] = publish.publish_run(self.store, self.fake, self.gh, self.run_id, now=lambda: 0.0)
            return real(store, run, row, outcome, now)

        with mock.patch.object(publish, "_write", write):
            self.finish()
        self.assertEqual([r["state"] for r in raced[0]], ["opened"])
        self.assertEqual(self.row()["state"], "opened")
        self.assertEqual(len(self.gh_calls("create_pr")), 1)
        self.assertEqual(len(self.events("pr_opened")), 1)
        self.assertEqual(len(self.pr_comments()), 1)

    def test_a_late_failure_does_not_overwrite_an_opening(self):
        import publish
        self.start()
        self.commit()
        self.finish()
        url = self.row()["url"]
        with self.store.tx() as c:   # as if this process read the row while it was still pending
            c.execute("UPDATE publishes SET state='opened' WHERE id=?", (self.row()["id"],))
        stale = dict(self.row(), state="pending")
        with self.store.read() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", self.run_id)
        result = publish._write(self.store, run, stale, {"state": "failed", "url": None, "error": "late",
                                                         "dirty": False}, 0.0)
        self.assertEqual((result["state"], result["url"]), ("opened", url))
        self.assertEqual(self.row()["state"], "opened")
        self.assertEqual(self.events("pr_failed"), [])

    def test_publish_without_retry_leaves_failed_rows_alone(self):
        self.start()
        self.commit()
        self.block_push()
        self.finish()
        self.assertEqual(self.row()["state"], "failed")
        self.unblock_push()
        self.assertEqual(self.rt.publish(self.run_id), [])
        self.assertEqual(self.row()["state"], "failed")
        self.assertFalse(self.remote_has_branch())

    def test_resume_to_done_publishes_without_a_summary(self):
        self.start()
        self.commit()
        with self.store.tx() as c:   # the final task handed off, then the run was paused
            c.execute("UPDATE assignments SET state='handed_off', final=1 WHERE run_id=?", (self.run_id,))
            c.execute("UPDATE runs SET status='paused' WHERE id=?", (self.run_id,))
        self.rt.resume(self.run_id)
        self.assertEqual(self.run_status(), "done")
        self.assertEqual(self.row()["state"], "opened")
        [create] = self.gh_calls("create_pr")
        self.assertNotIn("## Summary", create[5])
        self.assertEqual(len(self.pr_comments()), 1)

    def test_cancelled_run_is_never_published(self):
        self.start()
        self.commit()
        self.rt.cancel(self.run_id)
        self.assertEqual(self.rt.publish(self.run_id), [])
        self.assertEqual(self.rt.publish(self.run_id, retry_failed=True), [])
        self.assertEqual(self.row()["state"], "open")
        self.assertFalse(self.remote_has_branch())
        self.assertEqual(self.gh.calls[-1][0], "repo_info")   # nothing since apply

    def test_reconcile_publishes_pending_rows(self):
        self.start()
        self.commit()
        with mock.patch.object(self.rt, "publish", return_value=[]):   # the hook's publish never happened
            self.finish()
        self.assertEqual(self.row()["state"], "pending")
        self.rt.reconcile()
        self.assertEqual(self.row()["state"], "opened")

    def test_publish_never_raises(self):
        class Broken(FakeGitHub):
            def find_pr(self, key, branch):
                raise RuntimeError("boom")

        self.start(gh=Broken())
        self.commit()
        self.finish()   # the hook's publish fails quietly
        self.assertEqual(self.run_status(), "done")
        self.assertEqual(self.rt.publish(self.run_id), [])
        self.assertEqual(self.run_status(), "done")
        log = (paths.home() / "plugin.log").read_text()
        self.assertIn(f"publish {self.run_id}", log)
        self.assertIn("RuntimeError: boom", log)

    def test_missing_worktree_counts_as_clean(self):
        self.start()
        self.commit()
        git("-C", self.row()["path"], "worktree", "remove", "--force", self.worktree())
        self.assertFalse(self.worktree().exists())
        self.finish()
        row = self.row()
        self.assertEqual((row["state"], row["dirty"]), ("opened", 0))

    def test_two_repositories_one_fails_one_opens(self):
        self.start(keys=("acme/app", "acme/api"))
        self.commit("acme/app")
        self.commit("acme/api")
        self.block_push("acme/api")
        self.finish()
        self.assertEqual(self.row("acme/app")["state"], "opened")
        self.assertEqual(self.row("acme/api")["state"], "failed")
        self.assertEqual(self.run_status(), "done")
        self.assertEqual([e["repo"] for e in self.events("pr_opened")], ["acme/app"])
        self.assertEqual([e["repo"] for e in self.events("pr_failed")], ["acme/api"])

    def test_blueprint_run_body_has_final_stage(self):
        self.gh = FakeGitHub()
        self.remotes = {"acme/app": make_remote(self, "acme-app")}
        self.gh.remotes["acme/app"] = str(self.remotes["acme/app"])
        blueprint = ("blueprint:\n  worker: foreman\n  start: {to: a}\n  stages:\n"
                     "    a: {worker: foreman, prompt: do a, outputs: a result, to: b}\n"
                     "    b: {worker: foreman, prompt: do b, outputs: a result, to: end}\n")
        _, self.fake, self.store, settings = apply_tree(
            self, make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + blueprint}),
            {"repositories": {"acme/app": {"github": True}}}, github=self.gh, environ=TOKEN_ENV)
        self.rt = Runtime(self.store, self.fake, settings, github=self.gh)
        self.run_id = self.rt.start_run("demo", "Fix it")
        self.branch = f"factory/{self.run_id}"
        self.commit()
        self.rt.advance("t1", "of-demo-foreman", to="b", outputs="A-OUT")
        self.rt.advance("t1", "of-demo-foreman", to="end", outputs="B-OUT")
        self.finish("Done.")
        [create] = self.gh_calls("create_pr")
        body = create[5]
        self.assertIn("## Summary\n\nDone.", body)
        self.assertIn("## Final stage\n\nB-OUT", body)
        self.assertNotIn("A-OUT", body)

    def test_no_blueprint_body_unchanged(self):
        self.start()
        self.commit()
        self.finish()
        [create] = self.gh_calls("create_pr")
        self.assertEqual(create[5], pr_body(request="Fix the login page\nwith details", run_id=self.run_id,
                                            factory="demo", summary="Fixed the page.", dirty=False))

    NESTED = ("blueprint:\n  worker: foreman\n  start: {to: build}\n  stages:\n"
              "    build:\n      worker: helper\n      start: {to: inner}\n      stages:\n"
              "        inner: {worker: helper, prompt: do inner, outputs: x, to: inner2}\n"
              "        inner2: {worker: helper, prompt: do inner2, outputs: x, to: end}\n"
              "      to: handoff\n"
              "    handoff: {worker: foreman, prompt: do h, outputs: x, to: end}\n")

    def start_nested(self, entry_stage=None):
        """The NESTED blueprint over one GitHub clone, started at its start or at `entry_stage` (rule 10)."""
        self.gh = FakeGitHub()
        self.remotes = {"acme/app": make_remote(self, "acme-app")}
        self.gh.remotes["acme/app"] = str(self.remotes["acme/app"])
        files = {"factory.yaml": MINIMAL_FACTORY + self.NESTED,
                 "workers/helper/worker.md": "---\ndescription: helps\n---\nYou help.\n"}
        _, self.fake, self.store, settings = apply_tree(
            self, make_tree(self.tmp, files), {"repositories": {"acme/app": {"github": True}}}, github=self.gh,
            environ=TOKEN_ENV)
        self.rt = Runtime(self.store, self.fake, settings, github=self.gh)
        self.run_id = self.rt.start_run("demo", "Fix it", entry_stage)
        self.branch = f"factory/{self.run_id}"
        self.commit()

    def newest_task(self):
        with self.store.read() as c:
            return one(c, "SELECT task_id FROM assignments WHERE run_id=? ORDER BY id DESC LIMIT 1",
                       self.run_id)["task_id"]

    def done(self, task, summary):
        self.fake.finish(task, summary)
        self.rt.task_completed(task, summary)

    def body(self):
        [create] = self.gh_calls("create_pr")
        return create[5]

    def test_run_entering_a_nested_scope_first_ends_on_the_root_scope(self):
        # The nested scope's visits are written before the root scope's first one (a nested-scope stage's
        # visit is written when it finishes), so the run's first visit is not in its own scope.
        self.start_nested()
        self.rt.advance("t1", "of-demo-helper", to="inner2", outputs="INNER-OUT")
        self.rt.advance("t1", "of-demo-helper", to="end", outputs="INNER2-OUT")
        self.done("t1", "helped")
        task = self.newest_task()
        self.rt.advance(task, "of-demo-foreman", to="end", outputs="HANDOFF-OUT")
        self.done(task, "Done.")
        self.assertEqual(self.run_status(), "done")
        body = self.body()
        self.assertIn("## Final stage\n\nHANDOFF-OUT", body)
        self.assertNotIn("INNER", body)

    def test_run_started_at_a_nested_scope_stage_ends_on_the_root_scope(self):
        self.start_nested("build")
        self.rt.advance("t1", "of-demo-helper", to="inner2", outputs="INNER-OUT")
        self.rt.advance("t1", "of-demo-helper", to="end", outputs="INNER2-OUT")
        self.done("t1", "helped")
        task = self.newest_task()
        self.rt.advance(task, "of-demo-foreman", to="end", outputs="HANDOFF-OUT")
        self.done(task, "Done.")
        self.assertIn("## Final stage\n\nHANDOFF-OUT", self.body())

    def test_run_started_inside_a_nested_scope_ends_there(self):
        # Rule 10: a run started at `inner` ends at the end of inner's scope, so that scope is its own.
        self.start_nested("inner")
        self.rt.advance("t1", "of-demo-helper", to="inner2", outputs="INNER-OUT")
        self.rt.advance("t1", "of-demo-helper", to="end", outputs="INNER2-OUT")
        self.done("t1", "Done.")
        self.assertEqual(self.run_status(), "done")
        body = self.body()
        self.assertIn("## Final stage\n\nINNER2-OUT", body)
        self.assertNotIn("HANDOFF", body)

    def test_final_outputs_ignore_nested_scope(self):
        self.start()

        def put(run_id, rows_):
            with self.store.tx() as c:
                for scope, stage, out in rows_:
                    c.execute("INSERT INTO visits (run_id, scope, stage, state, outputs) VALUES (?,?,?,?,?)",
                              (run_id, scope, stage, "done", out))

        # the order the runtime writes: a nested scope's visits, then the nested-scope stage's own visit
        put("r-root", [("", "plan", "ROOT-1"), ("build", "inner", "NESTED"), ("", "build", "ROOT-2")])
        put("r-first", [("build", "inner", "NESTED"), ("", "build", "ROOT-1"), ("", "ship", "ROOT-2"),
                        ("build", "inner", "NESTED-AGAIN")])
        put("r-nested", [("build", "inner", "N-1"), ("build", "inner2", "N-2")])
        # the last stage recorded nothing: no final stage, never an earlier stage's text
        put("r-blank", [("", "plan", "PLAN-TEXT"), ("", "handoff", "  ")])
        put("r-null", [("", "plan", "PLAN-TEXT"), ("", "handoff", None)])
        with self.store.read() as c:
            self.assertEqual(publish._final_outputs(c, {"id": "r-root", "entry_stage": None}), "ROOT-2")
            self.assertEqual(publish._final_outputs(c, {"id": "r-first", "entry_stage": None}), "ROOT-2")
            self.assertEqual(publish._final_outputs(c, {"id": "r-first", "entry_stage": "build"}), "ROOT-2")
            self.assertEqual(publish._final_outputs(c, {"id": "r-nested", "entry_stage": "inner"}), "N-2")
            self.assertIsNone(publish._final_outputs(c, {"id": "r-nested", "entry_stage": None}))
            self.assertIsNone(publish._final_outputs(c, {"id": "r-none", "entry_stage": None}))
            self.assertIsNone(publish._final_outputs(c, {"id": "r-blank", "entry_stage": None}))
            self.assertIsNone(publish._final_outputs(c, {"id": "r-null", "entry_stage": None}))
            self.assertIsNone(publish._final_outputs(c, {"id": "r-none", "entry_stage": "inner"}))


if __name__ == "__main__":
    unittest.main()
