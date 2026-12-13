import subprocess
import textwrap
import unittest
from pathlib import Path

import runtime
from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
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


if __name__ == "__main__":
    unittest.main()
