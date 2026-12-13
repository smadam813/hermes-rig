import textwrap
import unittest

import paths
from board import BoardError
from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
from runtime import GATE_BLOCK_GRACE, Runtime
from store import one, rows

F = "of-demo-foreman"
A = "of-demo-a"
WORKER = "---\nworkerRole: custom\n---\nYou help.\n"
HANDOFF = """
    worker: foreman
    start: {to: one}
    stages:
      one: {worker: foreman, prompt: p, outputs: a result, to: two}
      two: {worker: a, prompt: p, to: end}
"""
GATED = """
    worker: foreman
    start: {to: one}
    stages:
      one:
        worker: foreman
        prompt: p
        gates:
          g: {prompt: 'Who is it for?', outputs: an audience}
        to: end
"""


class Reconcile(TmpDirMixin, unittest.TestCase):
    def start(self, blueprint=HANDOFF):
        files = {"workers/a/worker.md": WORKER,
                 "factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ")}
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, files))
        self.clock = 1000.0
        self.rt = Runtime(self.store, self.fake, settings, now=lambda: self.clock)
        self.run_id = self.rt.start_run("demo", "build it")
        return self.run_id

    def run_row(self, run_id=None):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", run_id or self.run_id)

    def test_reconcile_recovers_a_missed_completion(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="x")
        self.fake.finish("t1", "done one")
        self.rt.reconcile()
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        self.assertEqual(self.fake.tasks["t2"]["assignee"], A)
        self.rt.reconcile()   # a second pass, or the late hook, changes nothing
        self.rt.task_completed("t1", "done one")
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        with self.store.tx() as c:
            states = [(a["task_id"], a["state"]) for a in rows(c, "SELECT * FROM assignments ORDER BY id")]
        self.assertEqual(states, [("t1", "finished"), ("t2", "active")])

    def test_reconcile_finishes_the_run(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="x")
        self.fake.finish("t1")
        self.rt.reconcile()
        self.rt.advance("t2", A, outputs="y")
        self.fake.finish("t2", "all done")
        self.rt.reconcile()
        self.assertEqual(self.run_row()["status"], "done")

    def test_reconcile_pauses_on_a_blocked_task_outside_a_gate(self):
        self.start()
        self.fake.block("of-demo", "t1", "something broke")
        self.rt.reconcile()
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was blocked: found blocked"))

    def test_reconcile_leaves_a_gated_task_alone(self):
        self.start(GATED)
        r = self.rt.advance("t1", F, to="end", outputs="o")
        self.assertEqual(r["result"], "gate_opened", r)
        self.rt.reconcile()
        self.assertEqual(self.run_row()["status"], "waiting")
        with self.store.tx() as c:
            self.assertEqual(one(c, "SELECT state FROM gates")["state"], "open")
            self.assertEqual(one(c, "SELECT state FROM assignments WHERE task_id='t1'")["state"], "gated")

    def test_reconcile_finishes_an_unblock_the_answer_did_not_reach(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")

        def unreachable(board, task_id):
            raise BoardError("board unreachable")

        self.fake.unblock = unreachable
        with self.assertRaises(BoardError):
            self.rt.answer(self.run_id, "customers")
        del self.fake.unblock   # the board is reachable again
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.rt.reconcile()
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("running", None))
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.assertEqual([c for c in self.fake.calls if c[0] == "unblock"], [("unblock", "of-demo", "t1")])
        with self.store.tx() as c:
            self.assertEqual(one(c, "SELECT state FROM gates")["state"], "answered")

    def test_reconcile_logs_a_failed_unblock_and_does_not_pause(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")

        def unreachable(board, task_id):
            raise BoardError("board unreachable")

        self.fake.unblock = unreachable
        with self.assertRaises(BoardError):
            self.rt.answer(self.run_id, "customers")
        self.rt.reconcile()
        self.assertEqual(self.run_row()["status"], "running")
        self.assertIn("board unreachable", (paths.home() / "plugin.log").read_text(encoding="utf-8"))

    def test_reconcile_does_not_log_an_unblock_that_lost_a_race_as_a_failure(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        real_unblock = self.fake.unblock

        def unreachable(board, task_id):
            raise BoardError("board unreachable")

        self.fake.unblock = unreachable
        with self.assertRaises(BoardError):
            self.rt.answer(self.run_id, "customers")

        def strict(board, task_id):   # like `hermes kanban unblock` on a task that is not blocked
            if self.fake.tasks[task_id]["status"] != "blocked":
                raise BoardError(f"task {task_id} is not blocked")
            real_unblock(board, task_id)

        self.fake.unblock = strict
        real_show = self.fake.show

        def show(board, task_id):   # reconcile reads t1 blocked, then someone else unblocks it
            self.fake.show = real_show
            info = real_show(board, task_id)
            self.fake.tasks[task_id]["status"] = "ready"
            return info

        self.fake.show = show
        self.rt.reconcile()
        log = (paths.home() / "plugin.log").read_text(encoding="utf-8")
        self.assertNotIn(f"reconcile {self.run_id}\n", log)
        self.assertIn("no longer blocked", log)
        self.assertEqual(self.run_row()["status"], "running")

    def test_reconcile_blocks_a_gate_the_board_never_blocked(self):
        self.start(GATED)
        real_block = self.fake.block

        def unreachable(board, task_id, reason):
            raise BoardError("board unreachable")

        self.fake.block = unreachable
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["error"], "internal")
        self.fake.block = real_block
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.rt.reconcile()   # within the grace period its own block may still be on the way
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.clock += GATE_BLOCK_GRACE + 1
        self.rt.reconcile()
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual(self.run_row()["status"], "waiting")
        with self.store.tx() as c:
            self.assertEqual([(g["state"], g["answer"]) for g in rows(c, "SELECT * FROM gates")], [("open", None)])
            self.assertIsNotNone(one(c, "SELECT * FROM events WHERE kind='gate_blocked'"))
        self.rt.reconcile()   # blocked now: nothing more to do
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "block"]), 1)

    def test_reconcile_leaves_a_gate_whose_block_is_on_the_way_alone(self):
        self.start(GATED)
        real_comment = self.fake.comment

        def comment(board, task_id, text):   # reconcile lands between the gate's commit and its block
            self.fake.comment = real_comment
            self.clock += GATE_BLOCK_GRACE - 1
            self.rt.reconcile()
            real_comment(board, task_id, text)

        self.fake.comment = comment
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["result"], "gate_opened")
        self.assertEqual([c[0] for c in self.fake.calls if c[0] in ("comment", "block")], ["comment", "block"])
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual(self.run_row()["status"], "waiting")
        with self.store.tx() as c:
            self.assertEqual(len(rows(c, "SELECT * FROM events WHERE kind='gate_blocked'")), 1)

    def test_reconcile_pauses_on_an_archived_task(self):
        self.start()
        self.fake.archive("of-demo", ["t1"])
        self.rt.reconcile()
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was archived"))
        with self.store.tx() as c:
            self.assertIsNotNone(one(c, "SELECT * FROM events WHERE kind='run_paused' AND run_id=?", self.run_id))

    def test_reconcile_ignores_runs_that_are_not_active(self):
        self.start()
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='cancelled'")
        self.fake.finish("t1")
        self.fake.calls.clear()
        self.rt.reconcile()
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.run_row()["status"], "cancelled")

    def test_reconcile_survives_a_board_error_for_one_run(self):
        broken = self.start()
        self.rt.advance("t1", F, to="two", outputs="x")
        del self.fake.tasks["t1"]   # the board no longer knows this run's task: show raises BoardError
        healthy = self.rt.start_run("demo", "build another")
        self.assertEqual(self.fake.tasks["t2"]["key"].split(":")[1], healthy)
        self.rt.advance("t2", F, to="two", outputs="x")
        self.fake.finish("t2")
        self.rt.reconcile()
        self.assertEqual(sorted(self.fake.tasks), ["t2", "t3"])
        self.assertEqual(self.fake.tasks["t3"]["assignee"], A)
        self.assertEqual(self.run_row(broken)["status"], "running")
        log = (paths.home() / "plugin.log").read_text(encoding="utf-8")
        self.assertIn(f"reconcile {broken}", log)
        self.assertIn("BoardError", log)


if __name__ == "__main__":
    unittest.main()
