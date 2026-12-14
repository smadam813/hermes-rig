import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import prompts
import repos
import runtime
from helpers import (FIRE_SETTINGS, MINIMAL_FACTORY, FakeGitHub, TmpDirMixin, apply_tree, commit_file, fire_files,
                     make_remote, make_tree, remote_seed)
from runtime import RunError, Runtime
from store import insert, one, rows

WORKER = "---\nworkerRole: custom\n---\nYou help.\n"
LINEAR = """
    worker: foreman
    start: {to: one}
    stages:
      one: {worker: foreman, prompt: do the first thing, inputs: some input, outputs: a result, to: two}
      two: {worker: foreman, prompt: do the second thing, to: end}
"""
CONDITIONAL = """
    worker: foreman
    start:
      to:
        - {stage: one, when: small job}
        - {stage: two, when: large job}
    stages:
      one: {worker: foreman, prompt: p, to: end}
      two: {worker: a, prompt: p, to: end}
"""
ANOTHER = """
    worker: foreman
    start: {to: one}
    stages:
      one: {worker: a, prompt: p, to: end}
"""


def tree(test, blueprint: str | None, factory: str = MINIMAL_FACTORY):
    files = {"workers/a/worker.md": WORKER, "workers/b/worker.md": WORKER, "factory.yaml": factory}
    if blueprint is not None:
        files["factory.yaml"] = factory + "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ")
    return make_tree(test.tmp, files)


class StartRun(TmpDirMixin, unittest.TestCase):
    def start(self, blueprint, request="build it", entry=None, factory=MINIMAL_FACTORY):
        compiled, self.fake, self.store, settings = apply_tree(self, tree(self, blueprint, factory))
        self.rt = Runtime(self.store, self.fake, settings)
        return self.rt.start_run("demo", request, entry)

    def run_row(self, run_id):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", run_id)

    def test_linear_run_creates_one_task_for_the_foreman(self):
        run_id = self.start(LINEAR)
        self.assertEqual(list(self.fake.tasks), ["t1"])
        task = self.fake.tasks["t1"]
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE run_id=?", run_id)
        self.assertEqual(task["assignee"], "of-demo-foreman")
        self.assertTrue(task["workdir"].endswith(run_id))
        self.assertEqual(task["key"], f"of:{run_id}:{a['id']}")
        self.assertEqual(task["title"], f"{run_id} · one")
        for text in ("build it", "do the first thing", "factory_status", "some input", "a result"):
            self.assertIn(text, task["body"])
        self.assertEqual((a["kind"], a["state"], a["task_id"], a["final"]), ("work", "active", "t1", 0))
        run = self.run_row(run_id)
        self.assertEqual((run["status"], run["factory"], run["board"]), ("running", "demo", "of-demo"))
        with self.store.tx() as c:
            visit = one(c, "SELECT * FROM visits WHERE run_id=?", run_id)
            kinds = [e["kind"] for e in rows(c, "SELECT kind FROM events WHERE run_id=?", run_id)]
        self.assertEqual((visit["stage"], visit["worker"], visit["assignment_id"]), ("one", "foreman", a["id"]))
        self.assertEqual(kinds, ["run_started"])

    def test_conditional_start_creates_a_route_task(self):
        run_id = self.start(CONDITIONAL)
        task = self.fake.tasks["t1"]
        self.assertEqual(task["title"], f"{run_id} · choose the first stage")
        self.assertIn("## Choose the next stage", task["body"])
        self.assertIn("small job", task["body"])
        self.assertIn("large job", task["body"])
        with self.store.tx() as c:
            self.assertEqual(rows(c, "SELECT * FROM visits WHERE run_id=?", run_id), [])

    def test_first_stage_staffed_by_another_worker_goes_to_that_profile(self):
        self.start(ANOTHER)
        self.assertEqual(self.fake.tasks["t1"]["assignee"], "of-demo-a")

    def test_run_gets_a_worktree_on_its_branch(self):
        run_id = self.start(LINEAR)
        workdir = Path(self.run_row(run_id)["workdir"])
        self.assertTrue((workdir / "app" / ".git").exists())
        branch = subprocess.run(["git", "-C", str(workdir / "app"), "branch", "--show-current"],
                                capture_output=True, text=True).stdout.strip()
        self.assertEqual(branch, f"factory/{run_id}")

    def test_two_repositories_with_one_name_get_owner_prefixed_folders(self):
        factory = MINIMAL_FACTORY.replace("workerDefaults:", "  - owner: other\n    name: app\nworkerDefaults:")
        run_id = self.start(LINEAR, factory=factory)
        workdir = Path(self.run_row(run_id)["workdir"])
        self.assertTrue((workdir / "acme-app" / ".git").exists())
        self.assertTrue((workdir / "other-app" / ".git").exists())
        self.assertFalse((workdir / "app").exists())

    def test_entry_stage_starts_there_and_unknown_stage_is_refused(self):
        run_id = self.start(LINEAR, entry="two")
        self.assertEqual(self.fake.tasks["t1"]["title"], f"{run_id} · two")
        self.assertEqual(self.run_row(run_id)["entry_stage"], "two")
        with self.assertRaises(RunError) as cm:
            self.rt.start_run("demo", "x", "nowhere")
        self.assertEqual(cm.exception.code, "unknown_stage")
        self.assertEqual(len(self.fake.tasks), 1)

    def test_blueprintless_factory_gets_one_single_task(self):
        run_id = self.start(None, request="Please   add a login page, with a long explanation that goes on and on")
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE run_id=?", run_id)
        self.assertEqual((a["kind"], a["final"], a["worker"]), ("single", 1, "foreman"))
        task = self.fake.tasks["t1"]
        self.assertEqual(task["assignee"], "of-demo-foreman")
        self.assertEqual(task["title"], f"{run_id} · Please add a login page, with a long explanation that goes o")
        self.assertIn("factory_status", task["body"])
        self.assertNotIn("## Stage", task["body"])

    def test_materialize_twice_creates_nothing_new(self):
        run_id = self.start(LINEAR)
        self.assertEqual(self.rt.materialize(run_id), [])
        self.assertEqual(len(self.fake.tasks), 1)

    def test_pending_assignment_waits_for_its_predecessor(self):
        run_id = self.start(LINEAR)
        with self.store.tx() as c:
            insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                   state="pending", after_task="t1", created_at=0)
        self.assertEqual(self.rt.materialize(run_id), [])
        self.fake.finish("t1")
        self.assertEqual(self.rt.materialize(run_id), ["t2"])
        self.assertEqual(self.fake.tasks["t2"]["parent"], "t1")

    def test_history_lists_done_visits_with_truncated_outputs_and_gate_answers(self):
        run_id = self.start(LINEAR)
        with self.store.tx() as c:
            vid = insert(c, "visits", run_id=run_id, scope="", stage="one", worker="foreman", state="done",
                         outputs='{"summary": "' + "x" * (runtime.MAX_OUTPUT_CHARS + 5) + '"}', started_at=0)
            insert(c, "gates", run_id=run_id, visit_id=vid, name="review", state="answered", answer="approved")
            insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                   state="pending", created_at=1, note="try again")
        [tid] = self.rt.materialize(run_id)
        body = self.fake.tasks[tid]["body"]
        self.assertIn("## Note\n\ntry again", body)
        self.assertIn("… [truncated]", body)
        self.assertNotIn("x" * (runtime.MAX_OUTPUT_CHARS + 1), body)
        self.assertIn("Gate review: approved", body)

    def test_cancelled_run_materializes_nothing(self):
        run_id = self.start(LINEAR)
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='cancelled'")
            insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                   state="pending", created_at=1)
        self.assertEqual(self.rt.materialize(run_id), [])

    def test_a_cancel_during_task_creation_leaves_the_assignment_abandoned_and_archives_the_task(self):
        run_id = self.start(LINEAR)
        with self.store.tx() as c:
            aid = insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                         state="pending", created_at=1)
        real_create = self.fake.create_task

        def create_task(*args, **kwargs):   # the run is cancelled while the board makes the task
            self.fake.create_task = real_create
            self.rt.cancel(run_id)
            return real_create(*args, **kwargs)

        self.fake.create_task = create_task
        self.assertEqual(self.rt.materialize(run_id), [])
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE id=?", aid)
        self.assertEqual((a["state"], a["task_id"]), ("abandoned", None))
        self.assertEqual(self.fake.tasks["t2"]["status"], "archived")
        self.assertEqual(self.run_row(run_id)["status"], "cancelled")

    def test_a_pending_assignment_after_an_archived_task_pauses_the_run(self):
        run_id = self.start(LINEAR)
        with self.store.tx() as c:
            insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                   state="pending", after_task="t1", created_at=1)
        self.fake.archive("of-demo", ["t1"])
        self.assertEqual(self.rt.materialize(run_id), [])
        run = self.run_row(run_id)
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was archived"))
        self.assertEqual(list(self.fake.tasks), ["t1"])

    def test_a_board_failure_after_the_store_commit_still_returns_the_run(self):
        from board import BoardError
        compiled, self.fake, self.store, settings = apply_tree(self, tree(self, LINEAR))
        self.rt = Runtime(self.store, self.fake, settings)

        def down(*args, **kwargs):
            raise BoardError("board down")

        self.fake.create_task = down
        run_id = self.rt.start_run("demo", "build it")
        self.assertEqual(self.run_row(run_id)["status"], "running")
        self.assertIn("board down", self.rt.last_board_error)
        del self.fake.create_task
        self.rt.reconcile()
        self.assertEqual(list(self.fake.tasks), ["t1"])

    def test_unknown_factory(self):
        self.start(LINEAR)
        with self.assertRaises(RunError) as cm:
            self.rt.start_run("nothing", "x")
        self.assertEqual(cm.exception.code, "unknown_factory")


TOKEN_ENV = {"GH_TOKEN": "github_pat_x"}


def git(*args) -> str:
    return subprocess.run(["git", *map(str, args)], capture_output=True, text=True, check=True).stdout.strip()


class GitHubStart(TmpDirMixin, unittest.TestCase):
    """Runs of a factory whose repositories are GitHub clones (local bare repositories stand in for GitHub)."""

    def apply(self, files=None, keys=("acme/app",), settings=None):
        self.gh = FakeGitHub()
        self.remotes = {}
        for key in keys:
            self.remotes[key] = make_remote(self, key.replace("/", "-"))
            self.gh.remotes[key] = str(self.remotes[key])
        used = dict(settings or {})
        used["repositories"] = {key: {"github": True} for key in keys}
        compiled, self.fake, self.store, settings = apply_tree(
            self, make_tree(self.tmp, files or {"factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(
                textwrap.dedent(LINEAR), "  ")}), used, github=self.gh, environ=TOKEN_ENV)
        self.settings = settings
        self.rt = Runtime(self.store, self.fake, settings)
        return compiled

    def push_commit(self, key="acme/app", name="b.txt") -> str:
        seed = remote_seed[self.remotes[key]]
        commit_file(seed, name, "two")
        git("-C", seed, "push", "origin", "HEAD:main")
        return git("-C", seed, "rev-parse", "HEAD")

    def publishes(self, run_id=None):
        with self.store.read() as c:
            if run_id is None:
                return rows(c, "SELECT * FROM publishes ORDER BY id")
            return rows(c, "SELECT * FROM publishes WHERE run_id=? ORDER BY id", run_id)

    def workdir(self, run_id) -> Path:
        with self.store.read() as c:
            return Path(one(c, "SELECT workdir FROM runs WHERE id=?", run_id)["workdir"])

    def test_github_run_branches_from_origin_default_and_records_base(self):
        compiled = self.apply()
        new = self.push_commit()
        gh_calls = list(self.gh.calls)
        run_id = self.rt.start_run("demo", "build it")
        worktree = self.workdir(run_id) / "app"
        self.assertEqual(git("-C", worktree, "rev-parse", "HEAD"), new)
        self.assertEqual(git("-C", worktree, "branch", "--show-current"), f"factory/{run_id}")
        [row] = self.publishes(run_id)
        self.assertEqual((row["repo"], row["path"], row["worktree"], row["branch"], row["base"], row["base_sha"],
                          row["state"], row["url"], row["error"], row["dirty"]),
                         ("acme/app", compiled.repos["acme/app"], str(worktree), f"factory/{run_id}", "main", new,
                          "open", None, None, 0))
        self.assertIsNotNone(row["created_at"])
        self.assertEqual(self.gh.calls, gh_calls)   # starting a run needs no gh

    def test_worktree_starts_at_the_recorded_base_even_if_origin_moves_meanwhile(self):
        self.apply()
        first = git("-C", self.remotes["acme/app"], "rev-parse", "main")
        real = repos.add_worktree

        def add_after_another_fetch(repo, dest, branch, start=None):
            self.push_commit()   # another run's fetch advances origin/main just before the worktree is made
            repos.fetch(repo)
            return real(repo, dest, branch, start=start)

        with mock.patch.object(repos, "add_worktree", add_after_another_fetch):
            run_id = self.rt.start_run("demo", "build it")
        [row] = self.publishes(run_id)
        self.assertEqual(row["base_sha"], first)
        self.assertEqual(git("-C", self.workdir(run_id) / "app", "rev-parse", "HEAD"), first)

    def test_run_follows_a_renamed_default_branch(self):
        self.apply()
        remote = self.remotes["acme/app"]
        git("-C", remote, "branch", "-m", "main", "trunk")
        git("-C", remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
        run_id = self.rt.start_run("demo", "build it")
        [row] = self.publishes(run_id)
        self.assertEqual(row["base"], "trunk")
        self.assertEqual(row["base_sha"], git("-C", remote, "rev-parse", "trunk"))
        self.assertEqual(git("-C", self.workdir(run_id) / "app", "rev-parse", "HEAD"), row["base_sha"])

    def test_fetch_failure_refuses_the_run_and_stores_nothing(self):
        self.apply()
        shutil.rmtree(self.remotes["acme/app"])
        with mock.patch.dict("os.environ", TOKEN_ENV), mock.patch.object(
                repos, "_git", side_effect=repos.RepoError("git fetch failed: auth github_pat_x refused")):
            with self.assertRaises(RunError) as cm:
                self.rt.start_run("demo", "build it")
        self.assertEqual(cm.exception.code, "fetch_failed")
        self.assertIn("Could not fetch acme/app, so the run was not started: ", str(cm.exception))
        self.assertNotIn("github_pat_x", str(cm.exception))
        with self.assertRaises(RunError) as cm:   # the real git failure, remote gone
            self.rt.start_run("demo", "build it")
        self.assertEqual(cm.exception.code, "fetch_failed")
        with self.store.read() as c:
            self.assertEqual(rows(c, "SELECT id FROM runs"), [])
            self.assertEqual(rows(c, "SELECT id FROM publishes"), [])
        runs_dir = Path(self.settings["workspaces_root"]) / "runs"
        self.assertEqual(list(runs_dir.iterdir()) if runs_dir.exists() else [], [])
        self.assertEqual(self.fake.tasks, {})

    def test_scratch_run_has_no_publish_rows_and_no_fetch(self):
        compiled, self.fake, self.store, settings = apply_tree(self, tree(self, LINEAR), github=FakeGitHub())
        self.assertEqual(compiled.github, {})
        rt = Runtime(self.store, self.fake, settings)
        with mock.patch.object(runtime.repos, "fetch", side_effect=AssertionError("fetched")) as fetch:
            run_id = rt.start_run("demo", "build it")
        fetch.assert_not_called()
        self.assertEqual(self.publishes(), [])
        self.assertTrue((self.workdir(run_id) / "app" / ".git").exists())

    def test_worker_run_and_automation_run_also_get_rows(self):
        self.apply(fire_files(), keys=("acme/api", "acme/docs"), settings=FIRE_SETTINGS)
        worker_run = self.rt.start_run("demo", "look", worker="auditor")
        self.assertEqual([r["repo"] for r in self.publishes(worker_run)], ["acme/api"])
        sweep = self.rt.fire("demo", "sweep")   # a blueprint automation: the factory's own repository
        self.assertEqual([r["repo"] for r in self.publishes(sweep)], ["acme/api"])
        audit = self.rt.fire("demo", "audit")   # a worker automation that also needs the deferred acme/docs
        rows_ = self.publishes(audit)
        self.assertEqual([r["repo"] for r in rows_], ["acme/api", "acme/docs"])
        for r in rows_:
            self.assertEqual((r["state"], r["branch"], r["base"]), ("open", f"factory/{audit}", "main"))
            self.assertEqual(r["base_sha"], git("-C", self.remotes[r["repo"]], "rev-parse", "main"))
            self.assertEqual(git("-C", r["worktree"], "rev-parse", "HEAD"), r["base_sha"])

    def test_task_body_has_the_repository_note_only_for_github_runs(self):
        self.apply()
        run_id = self.rt.start_run("demo", "build it")
        body = self.fake.tasks["t1"]["body"]
        self.assertIn("## Repository\n\n" + prompts.GITHUB_NOTE, body)
        self.assertLess(body.index("build it"), body.index("## Repository"))
        self.assertLess(body.index("## Repository"), body.index("## Stage"))
        with self.store.tx() as c:   # a later task of the same run carries it too
            insert(c, "assignments", run_id=run_id, kind="work", worker="foreman", scope="", stage="two",
                   state="pending", created_at=0)
        [later] = self.rt.materialize(run_id)
        self.assertIn(prompts.GITHUB_NOTE, self.fake.tasks[later]["body"])

        _, fake, store, settings = apply_tree(self, tree(self, LINEAR))
        Runtime(store, fake, settings).start_run("demo", "build it")
        self.assertNotIn("## Repository", fake.tasks["t1"]["body"])
        self.assertNotIn(prompts.GITHUB_NOTE, fake.tasks["t1"]["body"])

    def test_github_note_text(self):
        self.assertEqual(prompts.GITHUB_NOTE,
                         "This run works in a clone of a GitHub repository. Commit your work on the current branch. "
                         "Do not push and do not open a pull request: the factory pushes the branch and opens the "
                         "pull request when the run finishes.")

    def test_runtime_keeps_the_github_it_is_given(self):
        gh = FakeGitHub()
        rt = Runtime(None, None, {}, github=gh)
        self.assertIs(rt.github, gh)
        lazy = Runtime(None, None, {})
        self.assertIsNone(lazy.github)   # nothing is made until something needs gh
        import github
        self.assertIsInstance(lazy.gh(), github.GitHub)
        self.assertIs(lazy.gh(), lazy.github)


if __name__ == "__main__":
    unittest.main()
