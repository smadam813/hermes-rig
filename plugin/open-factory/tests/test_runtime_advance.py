import json
import textwrap
import unittest

from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
from runtime import MAX_REQUEUES, Runtime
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
      one: {worker: foreman, prompt: do the first thing, outputs: a result, to: two}
      two: {worker: a, prompt: do the second thing, to: end}
"""
BRANCH = """
    worker: foreman
    start: {to: one}
    stages:
      one:
        worker: foreman
        prompt: p
        outputs: a result
        to:
          - {stage: two, when: needs a}
          - {stage: three, when: simple}
      two: {worker: a, prompt: p, to: end}
      three: {worker: foreman, prompt: p, to: end}
"""
CHILD_ROUTE = """
    worker: foreman
    start: {to: x}
    stages:
      x:
        worker: a
        prompt: build x
        to:
          - {stage: y, when: it went well}
          - {stage: z, when: it went badly}
      y: {worker: foreman, prompt: p, to: end}
      z: {worker: foreman, prompt: p, to: end}
"""
CHILD_AUTO = """
    worker: foreman
    start: {to: x}
    stages:
      x: {worker: a, prompt: p, to: y}
      y: {worker: b, prompt: p, to: end}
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
LOOP = """
    worker: foreman
    start: {to: one}
    stages:
      one: {worker: foreman, prompt: p, to: two}
      two:
        worker: foreman
        prompt: p
        to:
          - {stage: one, when: again}
          - {stage: end, when: finished}
"""


def tree(test, blueprint: str):
    files = {"workers/a/worker.md": WORKER, "workers/b/worker.md": WORKER,
             "factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ")}
    return make_tree(test.tmp, files)


class Advance(TmpDirMixin, unittest.TestCase):
    def start(self, blueprint, request="build it"):
        _, self.fake, self.store, settings = apply_tree(self, tree(self, blueprint))
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run("demo", request)
        return self.run_id

    def run_row(self):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", self.run_id)

    def visits(self):
        with self.store.tx() as c:
            return rows(c, "SELECT * FROM visits WHERE run_id=? ORDER BY id", self.run_id)

    def complete(self, task_id, summary=""):
        self.fake.finish(task_id, summary)
        self.rt.task_completed(task_id, summary)

    def test_status_shows_stage_prompt_and_edges(self):
        self.start(BRANCH)
        s = self.rt.status("t1", F)
        self.assertEqual((s["result"], s["run"], s["factory"], s["request"], s["mode"]),
                         ("ok", self.run_id, "demo", "build it", "work"))
        self.assertEqual(s["stage"], {"name": "one", "prompt": "p", "inputs": None, "outputs": "a result"})
        self.assertEqual(s["next"], [{"to": "two", "when": "needs a"}, {"to": "three", "when": "simple"}])
        self.assertTrue(s["you_choose_next"])
        self.assertEqual((s["gates"], s["draft"], s["history"]), ([], None, []))
        self.assertIn("factory_advance", s["instructions"])

    def test_inline_next_stage_returns_continue(self):
        self.start(LINEAR)
        r = self.rt.advance("t1", F, to="two", outputs="x")
        self.assertEqual(r["result"], "continue")
        self.assertEqual(r["status"]["stage"]["name"], "two")
        self.assertEqual(r["status"]["history"], [{"stage": "one", "worker": "foreman", "outputs": "x", "gates": {}}])
        self.assertEqual(len(self.fake.tasks), 1)
        v = self.visits()
        self.assertEqual([(x["stage"], x["state"]) for x in v], [("one", "done"), ("two", "active")])
        self.assertEqual((v[0]["outputs"], v[0]["chosen_to"]), ("x", "two"))

    def test_reaching_end_completes_the_run_only_after_the_task_is_done(self):
        self.start(LINEAR)
        self.rt.advance("t1", F, to="two", outputs="x")
        r = self.rt.advance("t1", F, to="end", outputs="final")
        self.assertEqual(r["result"], "run_complete")
        self.assertIn("kanban_complete", r["instructions"])
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.rt.status("t1", F)["mode"], "complete")
        self.complete("t1", "final")
        self.assertEqual(self.run_row()["status"], "done")
        with self.store.tx() as c:
            kinds = [e["kind"] for e in rows(c, "SELECT kind FROM events WHERE run_id=?", self.run_id)]
        self.assertIn("run_done", kinds)
        self.assertEqual(len(self.fake.tasks), 1)

    def test_handoff_creates_the_successor_only_after_completion(self):
        self.start(HANDOFF)
        r = self.rt.advance("t1", F, to="two", outputs="the first result")
        self.assertEqual((r["result"], r.get("next_worker")), ("handoff", "a"), r)
        self.assertIn("kanban_complete", r["instructions"])
        self.assertEqual(len(self.fake.tasks), 1)
        self.rt.materialize(self.run_id)
        self.assertEqual(len(self.fake.tasks), 1)
        self.complete("t1")
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        t2 = self.fake.tasks["t2"]
        self.assertEqual((t2["assignee"], t2["parent"]), (A, "t1"))
        history = t2["body"].split("## What has happened so far", 1)[1]
        self.assertIn("the first result", history)
        s = self.rt.status("t2", A)
        self.assertEqual((s["mode"], s["stage"]["name"]), ("work", "two"))

    def test_child_worker_does_not_choose_and_driver_gets_a_route_task(self):
        self.start(CHILD_ROUTE)
        self.assertEqual(self.fake.tasks["t1"]["assignee"], A)
        s = self.rt.status("t1", A)
        self.assertFalse(s["you_choose_next"])
        self.assertEqual(s["next"], [])
        r = self.rt.advance("t1", A, outputs="o", to="anything")
        self.assertEqual((r["result"], r["next_worker"]), ("handoff", "foreman"))
        self.assertEqual(r["note"], "the scope's driving worker chooses the next stage")
        self.assertIsNone(self.visits()[0]["chosen_to"])
        self.complete("t1")
        t2 = self.fake.tasks["t2"]
        self.assertEqual(t2["assignee"], F)
        for text in ("## Choose the next stage", "it went well", "it went badly", "### x (worker: a)\no"):
            self.assertIn(text, t2["body"])
        s = self.rt.status("t2", F)
        self.assertEqual((s["mode"], s["after"]), ("route", "x"))
        self.assertEqual([n["to"] for n in s["next"]], ["y", "z"])
        r = self.rt.advance("t2", F, to="z", reason="it broke")
        self.assertEqual((r["result"], r["status"]["stage"]["name"]), ("continue", "z"))
        x = self.visits()[0]
        self.assertEqual((x["stage"], x["chosen_to"], x["reason"]), ("x", "z", "it broke"))

    def test_child_stage_with_one_unconditional_edge_skips_the_route(self):
        self.start(CHILD_AUTO)
        r = self.rt.advance("t1", A, outputs="o")
        self.assertEqual((r["result"], r["next_worker"]), ("handoff", "b"))
        self.complete("t1")
        self.assertEqual(self.fake.tasks["t2"]["assignee"], B)
        self.assertEqual(self.rt.status("t2", B)["stage"]["name"], "y")

    def test_nested_scope_runs_under_its_own_driver_and_returns(self):
        self.start(NESTED)
        self.assertEqual(self.fake.tasks["t1"]["assignee"], A)
        s = self.rt.status("t1", A)
        self.assertTrue(s["you_choose_next"])
        self.assertEqual(s["next"], [{"to": "n2", "when": None}])
        r = self.rt.advance("t1", A, to="n2", outputs="first")
        self.assertEqual((r["result"], r["next_worker"]), ("handoff", "b"))
        self.complete("t1")
        self.assertEqual(self.fake.tasks["t2"]["assignee"], B)
        r = self.rt.advance("t2", B, outputs="inner result")
        self.assertEqual((r["result"], r["next_worker"]), ("handoff", "foreman"))
        self.complete("t2")
        self.assertEqual(self.fake.tasks["t3"]["assignee"], F)
        self.assertEqual(self.rt.status("t3", F)["stage"]["name"], "last")
        self.assertEqual([(v["stage"], v["state"], v["outputs"]) for v in self.visits()],
                         [("n1", "done", "first"), ("n2", "done", "inner result"), ("n", "done", "inner result"),
                          ("last", "active", None)])
        self.assertEqual(self.rt.advance("t3", F, to="end", outputs="all")["result"], "run_complete")
        self.complete("t3")
        self.assertEqual((self.run_row()["status"], self.run_row()["frames"]), ("done", "[]"))

    def test_loop_creates_a_new_visit_each_time(self):
        self.start(LOOP)
        for to in ("two", "one", "two"):
            self.assertEqual(self.rt.advance("t1", F, to=to, outputs=f"to {to}")["result"], "continue")
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="done")["result"], "run_complete")
        self.assertEqual([(v["stage"], v["state"]) for v in self.visits()],
                         [("one", "done"), ("two", "done"), ("one", "done"), ("two", "done")])

    def test_rejections(self):
        self.start(BRANCH)
        frames = self.run_row()["frames"]

        def rejected(result, code):
            self.assertEqual((result["result"], result["error"]), ("rejected", code), result)
            self.assertTrue(result["message"])
            self.assertEqual(self.run_row()["frames"], frames)
            return result["message"]

        self.assertIn("not part of a factory run", rejected(self.rt.status("nope", F), "not_in_run"))
        rejected(self.rt.status(None, F), "not_in_run")
        rejected(self.rt.advance(None, F, to="two", outputs="x"), "not_in_run")
        self.assertIn("another worker", rejected(self.rt.status("t1", A), "wrong_worker"))
        rejected(self.rt.advance("t1", A, to="two", outputs="x"), "wrong_worker")
        rejected(self.rt.advance("t1", F, to="two"), "outputs_required")
        rejected(self.rt.advance("t1", F, to="two", outputs="  \n"), "outputs_required")
        message = rejected(self.rt.advance("t1", F, outputs="x"), "to_required")
        self.assertIn("two", message)
        self.assertIn("three", message)
        message = rejected(self.rt.advance("t1", F, to="nowhere", outputs="x"), "illegal_to")
        self.assertIn("two", message)
        self.assertIn("three", message)
        self.assertEqual([v["state"] for v in self.visits()], ["active"])

        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="x")["result"], "handoff")
        self.complete("t1")
        frames = self.run_row()["frames"]
        self.assertIn("no longer", rejected(self.rt.status("t1", F), "not_current"))
        rejected(self.rt.advance("t1", F, to="two", outputs="x"), "not_current")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused'")
        self.assertIn("paused", rejected(self.rt.status("t2", A), "run_not_active"))
        rejected(self.rt.advance("t2", A, outputs="x"), "run_not_active")

    def test_single_task_cannot_advance(self):
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp))
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run("demo", "do it all")
        s = self.rt.status("t1", F)
        self.assertEqual((s["mode"], s["request"]), ("single", "do it all"))
        r = self.rt.advance("t1", F, outputs="x")
        self.assertEqual((r["result"], r["error"]), ("rejected", "no_blueprint"))
        self.complete("t1")
        self.assertEqual(self.run_row()["status"], "done")

    def test_completion_delivered_twice_creates_one_successor(self):
        self.start(HANDOFF)
        self.rt.advance("t1", F, to="two", outputs="x")
        self.fake.finish("t1")
        self.rt.materialize(self.run_id)  # reconcile sees the finished task before the hook does
        self.rt.task_completed("t1")
        self.rt.task_completed("t1")
        self.rt.materialize(self.run_id)
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        with self.store.tx() as c:
            states = [(a["task_id"], a["state"]) for a in rows(c, "SELECT * FROM assignments ORDER BY id")]
        self.assertEqual(states, [("t1", "finished"), ("t2", "active")])

    def test_completed_without_advance_is_requeued_twice_then_paused(self):
        self.start(LINEAR)
        self.assertEqual(MAX_REQUEUES, 2)
        self.complete("t1")
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        t2 = self.fake.tasks["t2"]
        self.assertEqual((t2["title"], t2["parent"]), (f"{self.run_id} · one", "t1"))
        self.assertIn("The previous attempt ended without calling factory_advance.", t2["body"])
        self.assertEqual(self.rt.status("t2", F)["stage"]["name"], "one")
        self.complete("t2")
        self.assertEqual(list(self.fake.tasks), ["t1", "t2", "t3"])
        self.complete("t3")
        self.assertEqual(len(self.fake.tasks), 3)
        run = self.run_row()
        self.assertEqual(run["status"], "paused")
        self.assertEqual(run["pause_reason"], "one: finished 3 times without calling factory_advance")
        with self.store.tx() as c:
            self.assertEqual([a["state"] for a in rows(c, "SELECT * FROM assignments ORDER BY id")],
                             ["abandoned"] * 3)
            self.assertIsNotNone(one(c, "SELECT * FROM events WHERE kind='run_paused'"))

    def test_requeued_task_can_advance_on_the_same_visit(self):
        self.start(LINEAR)
        self.complete("t1")
        self.assertEqual(self.rt.advance("t2", F, to="two", outputs="x")["result"], "continue")
        self.assertEqual([(v["stage"], v["state"]) for v in self.visits()], [("one", "done"), ("two", "active")])

    def test_task_blocked_outside_a_gate_pauses_the_run(self):
        self.start(LINEAR)
        self.rt.task_blocked("t1", "model crashed")
        run = self.run_row()
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was blocked: model crashed"))
        self.rt.task_blocked("unknown", "x")
        self.assertEqual(self.rt.status("t1", F)["error"], "run_not_active")

    def test_advance_after_handoff_is_harmless(self):
        self.start(HANDOFF)
        first = self.rt.advance("t1", F, to="two", outputs="x")
        frames, visits = self.run_row()["frames"], [tuple(v) for v in self.visits()]
        again = self.rt.advance("t1", F, to="end", outputs="other")
        self.assertEqual((again["result"], again["next_worker"]), ("handoff", "a"))
        self.assertEqual(again["instructions"], first["instructions"])
        self.assertEqual((self.run_row()["frames"], [tuple(v) for v in self.visits()]), (frames, visits))
        with self.store.tx() as c:
            self.assertEqual(len(rows(c, "SELECT * FROM assignments")), 2)

    def test_cancelled_run_rejects_tools(self):
        self.start(LINEAR)
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='cancelled'")
        self.assertEqual(self.rt.status("t1", F)["error"], "run_not_active")
        r = self.rt.advance("t1", F, to="two", outputs="x")
        self.assertEqual(r["error"], "run_not_active")
        self.assertIn("cancelled", r["message"])
        self.complete("t1")
        self.assertEqual(len(self.fake.tasks), 1)
        self.assertEqual(self.run_row()["status"], "cancelled")

    def test_internal_error_is_a_rejection(self):
        self.start(LINEAR)
        self.rt._compiled = lambda factory: (_ for _ in ()).throw(RuntimeError("boom"))
        r = self.rt.status("t1", F)
        self.assertEqual((r["result"], r["error"]), ("rejected", "internal"))
        self.assertIn("boom", r["message"])


if __name__ == "__main__":
    unittest.main()
