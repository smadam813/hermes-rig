import textwrap
import unittest

from board import BoardError
from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
from runtime import MAX_REQUEUES, NO_ANSWER, RunError, Runtime
from store import one, rows

F = "of-demo-foreman"
A = "of-demo-a"
B = "of-demo-b"
WORKER = "---\nworkerRole: custom\n---\nYou help.\n"

LINEAR = """
    worker: foreman
    start: {to: one}
    stages:
      one: {worker: foreman, prompt: do the first thing, outputs: a result, to: two}
      two: {worker: foreman, prompt: do the second thing, to: end}
"""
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
NESTED = """
    worker: foreman
    start: {to: n}
    stages:
      n:
        worker: a
        start: {to: n1}
        stages:
          n1: {worker: a, prompt: do n1, to: n2}
          n2: {worker: b, prompt: do n2, to: end}
        to: last
      last: {worker: foreman, prompt: do last, to: end}
"""
RETRY_NOTE = "This stage is being retried after the run was paused."


class Control(TmpDirMixin, unittest.TestCase):
    def start(self, blueprint, request="build it"):
        files = {"workers/a/worker.md": WORKER, "workers/b/worker.md": WORKER,
                 "factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ")}
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, files))
        self.now = 1000.0
        self.rt = Runtime(self.store, self.fake, settings, now=self.tick)
        self.run_id = self.rt.start_run("demo", request)
        return self.run_id

    def tick(self):
        self.now += 1
        return self.now

    def run_row(self, run_id=None):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", run_id or self.run_id)

    def assignments(self):
        with self.store.tx() as c:
            return [(a["task_id"], a["state"]) for a in rows(c, "SELECT * FROM assignments ORDER BY id")]

    def complete(self, task_id, summary=""):
        self.fake.finish(task_id, summary)
        self.rt.task_completed(task_id, summary)

    # --- describe ---------------------------------------------------------------------------

    def test_describe_lists_runs_newest_first_with_stage_and_waiter(self):
        first = self.start(GATED, "first request")
        second = self.rt.start_run("demo", "second request")
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["result"], "gate_opened")
        listed = self.rt.describe()
        self.assertEqual([d["run"] for d in listed], [second, first])
        newest, older = listed
        self.assertEqual((newest["status"], newest["stage"], newest["waiting_on"], newest["task"]),
                         ("running", "one", "worker foreman", "t2"))
        self.assertEqual((older["status"], older["stage"], older["waiting_on"], older["request"]),
                         ("waiting", "one", "a person: gate g", "first request"))
        self.assertEqual((newest["factory"], newest["pause_reason"], newest["visits"]), ("demo", None, []))
        self.assertEqual([d["run"] for d in self.rt.describe(factory="demo")], [second, first])
        self.assertEqual(self.rt.describe(factory="other"), [])

    def test_describe_one_run_fills_visits_and_gates(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        self.rt.answer(self.run_id, "customers")
        self.rt.advance("t1", F, to="end", outputs="the result\nmore")
        (d,) = self.rt.describe(self.run_id)
        self.assertEqual(d["visits"], [{"stage": "one", "worker": "foreman", "outputs": "the result\nmore",
                                        "gates": [{"name": "g", "state": "answered", "question": "Who is it for?",
                                                   "answer": "customers"}]}])
        self.complete("t1")
        (d,) = self.rt.describe(self.run_id)
        self.assertEqual((d["status"], d["stage"], d["waiting_on"]), ("done", "", ""))
        with self.assertRaises(RunError) as cm:
            self.rt.describe("rnothing")
        self.assertEqual(cm.exception.code, "unknown_run")

    def test_describe_nested_stage_is_prefixed_with_its_scope(self):
        self.start(NESTED)
        (d,) = self.rt.describe(self.run_id)
        self.assertEqual((d["stage"], d["waiting_on"]), ("n/n1", "worker a"))
        self.rt.advance("t1", A, to="n2", outputs="first")
        self.complete("t1")
        (d,) = self.rt.describe(self.run_id)
        self.assertEqual((d["stage"], d["waiting_on"], d["task"]), ("n/n2", "worker b", "t2"))

    # --- resume -----------------------------------------------------------------------------

    def test_resume_after_requeues_ran_out_queues_the_stage_again(self):
        self.start(LINEAR)
        for n in range(1, MAX_REQUEUES + 2):
            self.complete(f"t{n}")
        self.assertEqual(self.run_row()["status"], "paused")
        self.assertEqual(len(self.fake.tasks), MAX_REQUEUES + 1)
        self.rt.resume(self.run_id)
        self.assertEqual(len(self.fake.tasks), MAX_REQUEUES + 2)
        new = self.fake.tasks[f"t{MAX_REQUEUES + 2}"]
        self.assertIn(RETRY_NOTE, new["body"])
        self.assertEqual((new["parent"], new["status"]), (None, "ready"))
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("running", None))
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments ORDER BY id DESC LIMIT 1")
        self.assertEqual((a["attempt"], a["state"], a["stage"], a["note"]), (1, "active", "one", RETRY_NOTE))
        self.assertEqual(self.rt.advance(a["task_id"], F, to="two", outputs="x")["result"], "continue")

    def test_resume_unblocks_a_blocked_task(self):
        self.start(LINEAR)
        self.fake.block("of-demo", "t1", "model crashed")
        self.rt.task_blocked("t1", "model crashed")
        self.assertEqual(self.run_row()["status"], "paused")
        self.rt.resume(self.run_id)
        self.assertEqual(self.fake.calls[-2:], [("comment", "of-demo", "t1", "Run resumed."),
                                                ("unblock", "of-demo", "t1")])
        self.assertEqual(list(self.fake.tasks), ["t1"])
        self.assertEqual(self.assignments(), [("t1", "active")])
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="x")["result"], "continue")

    def test_resume_at_a_gate_still_blocked_leaves_the_gate_open(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        with self.store.tx() as c:   # paused while the gate was open: the gated task is blocked on the board
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        calls = len(self.fake.calls)
        self.rt.resume(self.run_id)
        self.assertEqual(self.fake.calls[calls:], [])
        self.assertEqual(self.assignments(), [("t1", "gated")])
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("waiting", None))
        with self.store.tx() as c:
            self.assertEqual([(g["state"], g["answer"]) for g in rows(c, "SELECT * FROM gates")], [("open", None)])
        self.assertEqual(self.rt.answer(self.run_id, "customers"), "g")
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["result"], "run_complete")

    def test_resume_settles_a_gate_a_person_unblocked_from_their_comments(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
            opened_at = one(c, "SELECT opened_at FROM gates")["opened_at"]
        self.fake.human_comment("t1", "customers", at=opened_at + 1)
        self.fake.unblock("of-demo", "t1")
        self.rt.resume(self.run_id)
        with self.store.tx() as c:
            self.assertEqual([(g["state"], g["answer"]) for g in rows(c, "SELECT * FROM gates")],
                             [("answered", "customers")])
        self.assertEqual(self.run_row()["status"], "running")

    def test_resume_does_not_answer_a_gate_answered_meanwhile(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
            opened_at = one(c, "SELECT opened_at FROM gates")["opened_at"]
        self.fake.human_comment("t1", "teal", at=opened_at + 1)
        self.fake.unblock("of-demo", "t1")
        real_show = self.fake.show

        def show(board, task_id):   # `hermes factory answer` lands while resume talks to the board
            self.fake.show = real_show
            self.rt.answer(self.run_id, "customers")
            return real_show(board, task_id)

        self.fake.show = show
        self.rt.resume(self.run_id)
        with self.store.tx() as c:
            self.assertEqual([(g["state"], g["answer"]) for g in rows(c, "SELECT * FROM gates")],
                             [("answered", "customers")])
            self.assertEqual(len(rows(c, "SELECT * FROM events WHERE kind='gate_answered'")), 1)

    def test_resume_of_a_run_whose_final_task_handed_off_ends_it(self):
        self.start(LINEAR)
        self.rt.advance("t1", F, to="two", outputs="x")
        self.assertEqual(self.rt.advance("t1", F, to="end")["result"], "run_complete")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        self.rt.resume(self.run_id)
        self.assertEqual(self.run_row()["status"], "done")
        self.assertEqual(self.assignments(), [("t1", "finished")])
        self.assertEqual(list(self.fake.tasks), ["t1"])
        with self.store.tx() as c:
            self.assertIsNotNone(one(c, "SELECT * FROM events WHERE kind='run_done'"))

    def test_resume_unblocks_the_predecessor_a_pending_hand_off_waits_for(self):
        self.start(HANDOFF)
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="x")["result"], "handoff")
        self.fake.block("of-demo", "t1", "stuck")
        self.rt.task_blocked("t1", "stuck")
        self.assertEqual(self.run_row()["status"], "paused")
        self.rt.resume(self.run_id)
        self.assertEqual(self.fake.calls[-2:], [("comment", "of-demo", "t1", "Run resumed."),
                                                ("unblock", "of-demo", "t1")])
        self.assertEqual(self.assignments(), [("t1", "handed_off"), (None, "pending")])
        self.complete("t1")
        self.assertEqual(self.assignments(), [("t1", "finished"), ("t2", "active")])
        self.assertEqual(self.fake.tasks["t2"]["assignee"], A)

    def test_resume_after_an_archived_predecessor_queues_the_next_task_without_a_parent(self):
        self.start(HANDOFF)
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="x")["result"], "handoff")
        self.fake.archive("of-demo", ["t1"])
        self.rt.reconcile()
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was archived"))
        self.rt.resume(self.run_id)
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        self.assertEqual((self.fake.tasks["t2"]["parent"], self.fake.tasks["t2"]["status"]), (None, "ready"))
        self.assertEqual(self.fake.tasks["t2"]["assignee"], A)
        self.assertEqual(self.assignments(), [("t1", "finished"), ("t2", "active")])
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("running", None))
        self.rt.reconcile()   # the archived predecessor does not pause the run again
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.rt.advance("t2", A)["result"], "run_complete")

    def strict_unblock(self):
        """Like `hermes kanban unblock`: unblocking a task that is not blocked fails."""
        real_unblock = self.fake.unblock

        def unblock(board, task_id):
            if self.fake.tasks[task_id]["status"] != "blocked":
                raise BoardError(f"task {task_id} is not blocked")
            real_unblock(board, task_id)

        self.fake.unblock = unblock

    def test_resume_leaves_the_unblock_to_an_answer_that_landed_meanwhile(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        self.strict_unblock()
        real_show = self.fake.show

        def show(board, task_id):   # resume reads the task blocked, then `hermes factory answer` lands
            self.fake.show = real_show
            info = real_show(board, task_id)
            self.rt.answer(self.run_id, "customers")
            return info

        self.fake.show = show
        self.rt.resume(self.run_id)
        self.assertEqual([c for c in self.fake.calls if c[0] == "unblock"], [("unblock", "of-demo", "t1")])
        self.assertNotIn(("comment", "of-demo", "t1", "Run resumed."), self.fake.calls)
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.assertEqual(self.assignments(), [("t1", "active")])
        self.assertEqual(self.run_row()["status"], "running")
        with self.store.tx() as c:
            self.assertEqual([(g["state"], g["answer"]) for g in rows(c, "SELECT * FROM gates")],
                             [("answered", "customers")])
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["result"], "run_complete")

    def test_answer_succeeds_when_resume_unblocked_its_task_first(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        self.strict_unblock()
        real_comment = self.fake.comment

        def comment(board, task_id, text):   # the answer is stored; resume runs before its board steps
            self.fake.comment = real_comment
            self.rt.resume(self.run_id)
            real_comment(board, task_id, text)

        self.fake.comment = comment
        self.assertEqual(self.rt.answer(self.run_id, "customers"), "g")
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.assertEqual(self.assignments(), [("t1", "active")])
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="o")["result"], "run_complete")

    def test_resume_succeeds_when_its_task_was_unblocked_meanwhile(self):
        self.start(LINEAR)
        self.fake.block("of-demo", "t1", "model crashed")
        self.rt.task_blocked("t1", "model crashed")
        self.strict_unblock()
        real_show = self.fake.show

        def show(board, task_id):   # resume reads the task blocked, then someone else unblocks it
            self.fake.show = real_show
            info = real_show(board, task_id)
            self.fake.tasks[task_id]["status"] = "ready"
            return info

        self.fake.show = show
        self.rt.resume(self.run_id)
        self.assertEqual(self.assignments(), [("t1", "active")])
        self.assertEqual(self.run_row()["status"], "running")

    def test_answer_still_fails_when_its_unblock_fails_and_the_task_stays_blocked(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")

        def unreachable(board, task_id):
            raise BoardError("board unreachable")

        self.fake.unblock = unreachable
        with self.assertRaises(BoardError):
            self.rt.answer(self.run_id, "customers")

    def test_resume_requires_a_paused_run(self):
        self.start(LINEAR)
        with self.assertRaises(RunError) as cm:
            self.rt.resume(self.run_id)
        self.assertEqual(cm.exception.code, "not_paused")
        self.assertIn("running", str(cm.exception))
        with self.assertRaises(RunError) as cm:
            self.rt.resume("rnothing")
        self.assertEqual(cm.exception.code, "unknown_run")
        self.assertEqual(list(self.fake.tasks), ["t1"])

    # --- completion while paused (ruling 1) ----------------------------------------------------

    def test_final_handed_off_task_completing_ends_a_paused_run(self):
        self.start(LINEAR)
        self.rt.advance("t1", F, to="two", outputs="x")
        self.assertEqual(self.rt.advance("t1", F, to="end")["result"], "run_complete")
        self.fake.block("of-demo", "t1", "stuck")
        self.rt.task_blocked("t1", "stuck")
        self.assertEqual(self.run_row()["status"], "paused")
        self.complete("t1")
        self.assertEqual(self.run_row()["status"], "done")

    # --- cancel -----------------------------------------------------------------------------

    def test_cancel_archives_open_tasks_and_rejects_later_tool_calls(self):
        self.start(HANDOFF)
        self.rt.advance("t1", F, to="two", outputs="x")
        self.complete("t1")
        self.rt.cancel(self.run_id)
        self.assertEqual(self.run_row()["status"], "cancelled")
        self.assertEqual(self.assignments(), [("t1", "finished"), ("t2", "abandoned")])
        self.assertEqual([c for c in self.fake.calls if c[0] in ("comment", "archive")],
                         [("comment", "of-demo", "t2", "Run cancelled."), ("archive", "of-demo", ["t2"])])
        self.assertEqual(self.fake.tasks["t1"]["status"], "done")
        r = self.rt.advance("t2", A, outputs="y")
        self.assertEqual(r["error"], "run_not_active")
        self.assertIn("cancelled", r["message"])
        self.assertEqual(self.rt.status("t2", A)["error"], "run_not_active")
        with self.store.tx() as c:
            self.assertIsNotNone(one(c, "SELECT * FROM events WHERE kind='run_cancelled'"))
        self.rt.reconcile()
        self.assertEqual(len(self.fake.tasks), 2)

    def test_cancel_skips_the_open_gate(self):
        self.start(GATED)
        self.rt.advance("t1", F, to="end", outputs="o")
        self.rt.cancel(self.run_id)
        with self.store.tx() as c:
            self.assertEqual([g["state"] for g in rows(c, "SELECT * FROM gates")], ["skipped"])
        with self.assertRaises(RunError) as cm:
            self.rt.answer(self.run_id, "too late")
        self.assertEqual(cm.exception.code, "no_open_gate")
        self.assertEqual(self.fake.tasks["t1"]["status"], "archived")

    def test_cancel_a_finished_run_is_refused(self):
        self.start(LINEAR)
        self.rt.advance("t1", F, to="two", outputs="x")
        self.rt.advance("t1", F, to="end")
        self.complete("t1")
        with self.assertRaises(RunError) as cm:
            self.rt.cancel(self.run_id)
        self.assertEqual(cm.exception.code, "finished")
        other = self.rt.start_run("demo", "another")
        self.rt.cancel(other)
        with self.assertRaises(RunError) as cm:
            self.rt.cancel(other)
        self.assertEqual(cm.exception.code, "finished")
        with self.assertRaises(RunError) as cm:
            self.rt.cancel("rnothing")
        self.assertEqual(cm.exception.code, "unknown_run")
        self.assertEqual(self.run_row()["status"], "done")


if __name__ == "__main__":
    unittest.main()


class DescribePullRequests(TmpDirMixin, unittest.TestCase):
    def test_describe_lists_pull_requests(self):
        _, fake, store, settings = apply_tree(self, make_tree(self.tmp))
        rt = Runtime(store, fake, settings)
        run_id = rt.start_run("demo", "go")
        self.assertEqual(rt.describe(run_id)[0]["pull_requests"], [])
        with store.tx() as c:
            for row in (("o/b", "failed", None, "push refused", 0), ("o/a", "opened", "https://x/1", None, 1)):
                c.execute("INSERT INTO publishes (run_id, repo, state, url, error, dirty) VALUES (?, ?, ?, ?, ?, ?)",
                          (run_id, *row))
        expected = [{"repo": "o/a", "state": "opened", "url": "https://x/1", "error": "", "dirty": True},
                    {"repo": "o/b", "state": "failed", "url": "", "error": "push refused", "dirty": False}]
        self.assertEqual(rt.describe(run_id)[0]["pull_requests"], expected)
        self.assertEqual(rt.describe()[0]["pull_requests"], expected)
