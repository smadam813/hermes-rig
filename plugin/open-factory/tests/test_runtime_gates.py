import textwrap
import time
import unittest

from helpers import EXAMPLES, MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
from runtime import GATE_BLOCK_GRACE, MAX_REQUEUES, NO_ANSWER, RunError, Runtime
from store import one, rows

F = "of-demo-foreman"
A = "of-demo-a"
WORKER = "---\nworkerRole: custom\n---\nYou help.\n"

GATED = """
    worker: foreman
    start: {to: one}
    stages:
      one:
        worker: foreman
        prompt: p
        outputs: a result
        gates:
          g: {prompt: 'Who is it for?', outputs: an audience}
        to:
          - {stage: two, when: g says customers}
          - {stage: end, when: g cancels}
      two: {worker: foreman, prompt: p, to: end}
"""
CONDITIONAL = """
    worker: foreman
    start: {to: one}
    stages:
      one:
        worker: foreman
        prompt: p
        gates:
          risky: {when: the change touches production, prompt: 'Approve?', outputs: yes or no}
        to: two
      two: {worker: foreman, prompt: p, to: end}
"""
ORDERED = """
    worker: foreman
    start: {to: one}
    stages:
      one:
        worker: foreman
        prompt: p
        gates:
          first: {prompt: 'First?', outputs: yes or no}
          second: {when: it is risky, prompt: 'Second?', outputs: yes or no}
        to: two
      two: {worker: foreman, prompt: p, to: end}
"""
CHILD = """
    worker: foreman
    start: {to: x}
    stages:
      x:
        worker: a
        prompt: build x
        gates:
          g: {prompt: 'Which colour?', outputs: a colour}
        to:
          - {stage: y, when: it went well}
          - {stage: z, when: it went badly}
      y: {worker: foreman, prompt: p, to: end}
      z: {worker: foreman, prompt: p, to: end}
"""


def tree(test, blueprint: str):
    files = {"workers/a/worker.md": WORKER,
             "factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ")}
    return make_tree(test.tmp, files)


class Gates(TmpDirMixin, unittest.TestCase):
    def start(self, blueprint=GATED, root=None, factory="demo"):
        _, self.fake, self.store, settings = apply_tree(self, root or tree(self, blueprint))
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run(factory, "build it")
        return self.run_id

    def run_row(self):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", self.run_id)

    def gate_rows(self):
        with self.store.tx() as c:
            return rows(c, "SELECT * FROM gates WHERE run_id=? ORDER BY id", self.run_id)

    def visits(self):
        with self.store.tx() as c:
            return rows(c, "SELECT * FROM visits WHERE run_id=? ORDER BY id", self.run_id)

    def assignment(self, task_id):
        with self.store.tx() as c:
            return one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)

    def board_calls(self, *kinds):
        return [c for c in self.fake.calls if c[0] in kinds]

    def resume_worker(self, task_id):
        """What the board does after a person unblocks a task: the worker runs it again."""
        self.fake.tasks[task_id]["status"] = "running"

    def test_unconditional_gate_blocks_before_advancing(self):
        self.start()
        frames = self.run_row()["frames"]
        seen = []
        real_comment = self.fake.comment

        def comment(board, task_id, text):
            seen.append((self.gate_rows()[0]["state"], self.run_row()["status"], self.assignment(task_id)["state"]))
            real_comment(board, task_id, text)

        self.fake.comment = comment
        r = self.rt.advance("t1", F, to="two", outputs="o", reason="because")
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"), r)
        self.assertIn("stop now", r["instructions"].lower())
        self.assertEqual(seen, [("open", "waiting", "gated")])
        self.assertEqual(self.board_calls("comment", "block"),
                         [("comment", "of-demo", "t1", "Gate g: Who is it for?"),
                          ("block", "of-demo", "t1", "Gate g: Who is it for?")])
        self.assertEqual(self.run_row()["status"], "waiting")
        self.assertEqual(self.run_row()["frames"], frames)
        v = self.visits()[0]
        self.assertEqual((v["state"], v["draft_outputs"], v["draft_to"], v["draft_reason"]),
                         ("active", "o", "two", "because"))
        g = self.gate_rows()[0]
        self.assertEqual((g["name"], g["state"], g["question"], g["visit_id"]), ("g", "open", "Who is it for?", v["id"]))
        self.assertIsNotNone(g["opened_at"])
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")

    def test_block_reason_is_cut_to_200_characters(self):
        self.start()
        self.rt.open_gate("t1", F, "g", "x" * 300)
        self.assertEqual(self.board_calls("block")[0][3], "Gate g: " + "x" * 200)
        self.assertEqual(self.board_calls("comment")[0][3], "Gate g: " + "x" * 300)

    def test_answer_unblocks_and_advance_then_succeeds(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual(self.rt.answer(self.run_id, "customers"), "g")
        self.assertEqual(self.fake.calls[-2:], [("comment", "of-demo", "t1", "Gate g answer: customers"),
                                                ("unblock", "of-demo", "t1")])
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.assignment("t1")["state"], "active")
        self.resume_worker("t1")
        s = self.rt.status("t1", F)
        self.assertEqual(s["mode"], "work")
        self.assertEqual((s["gates"][0]["state"], s["gates"][0]["answer"]), ("answered", "customers"))
        self.assertEqual(s["draft"], {"outputs": "o", "to": "two", "reason": None})
        self.assertIn("factory_gate", s["instructions"])
        self.assertEqual(len(self.board_calls("comment")), 2)   # reading status adds no answer
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual((r["result"], r["status"]["stage"]["name"]), ("continue", "two"))
        self.assertEqual(r["status"]["history"][0]["gates"], {"g": "customers"})
        self.assertEqual(self.rt.advance("t1", F, to="end", outputs="done")["result"], "run_complete")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        self.assertEqual(self.run_row()["status"], "done")
        with self.store.tx() as c:
            kinds = [e["kind"] for e in rows(c, "SELECT kind FROM events WHERE run_id=? ORDER BY id", self.run_id)]
        self.assertIn("gate_opened", kinds)
        self.assertIn("gate_answered", kinds)

    def test_next_task_body_carries_the_gate_answer(self):
        self.start(CHILD)
        self.rt.advance("t1", A, outputs="built")
        self.rt.answer(self.run_id, "teal")
        self.resume_worker("t1")
        self.assertEqual(self.rt.advance("t1", A, outputs="built")["result"], "handoff")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        self.assertIn("Gate g: teal", self.fake.tasks["t2"]["body"])

    def test_conditional_gate_needs_a_decision(self):
        self.start(CONDITIONAL)
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual((r["result"], r["error"]), ("rejected", "gate_decision_required"))
        self.assertIn("risky", r["message"])
        self.assertIn("the change touches production", r["message"])
        for bad in ({"risky": {"holds": "yes", "reason": "x"}}, {"risky": {"holds": True}}, {"other": {}}, "x"):
            self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o", gates=bad)["error"],
                             "gate_decision_required", bad)
        self.assertEqual(self.gate_rows(), [])
        r = self.rt.advance("t1", F, to="two", outputs="o", gates={"risky": {"holds": False, "reason": "docs only"}})
        self.assertEqual(r["result"], "continue")
        g = self.gate_rows()[0]
        self.assertEqual((g["name"], g["state"], g["holds"], g["holds_reason"]), ("risky", "skipped", 0, "docs only"))

    def test_conditional_gate_that_holds_opens(self):
        self.start(CONDITIONAL)
        r = self.rt.advance("t1", F, to="two", outputs="o", gates={"risky": {"holds": True, "reason": "prod db"}})
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "risky"))
        g = self.gate_rows()[0]
        self.assertEqual((g["state"], g["holds"], g["holds_reason"], g["question"]), ("open", 1, "prod db", "Approve?"))

    def test_gates_are_checked_in_declared_order(self):
        self.start(ORDERED)
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "first"))
        self.assertEqual([g["name"] for g in self.gate_rows()], ["first"])
        self.rt.answer(self.run_id, "yes")
        self.resume_worker("t1")
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual(r["error"], "gate_decision_required")
        self.assertIn("second", r["message"])
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o",
                                         gates={"second": {"holds": False, "reason": "safe"}})["result"], "continue")

    def test_second_gate_question_defaults_to_its_prompt(self):
        self.start(ORDERED)
        self.rt.advance("t1", F, to="two", outputs="o")
        self.rt.answer(self.run_id, "yes")
        self.resume_worker("t1")
        r = self.rt.advance("t1", F, to="two", outputs="o", gates={"second": {"holds": True, "reason": "r"}})
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "second"))
        self.assertEqual(self.gate_rows()[-1]["question"], "Second?")

    def test_factory_gate_opens_early_and_reopens_after_an_answer(self):
        self.start()
        r = self.rt.open_gate("t1", F, "g", "Which one?")
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"))
        self.assertEqual(self.board_calls("comment", "block"),
                         [("comment", "of-demo", "t1", "Gate g: Which one?"),
                          ("block", "of-demo", "t1", "Gate g: Which one?")])
        self.assertEqual(self.rt.open_gate("t1", F, "g", "again?")["error"], "gate_open")
        self.rt.answer(self.run_id, "maybe")
        self.resume_worker("t1")
        r = self.rt.open_gate("t1", F, "g", "Customers or internal?")
        self.assertEqual(r["result"], "gate_opened")
        self.assertEqual([(g["state"], g["question"]) for g in self.gate_rows()],
                         [("answered", "Which one?"), ("open", "Customers or internal?")])
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual(r["error"], "gate_open")
        self.rt.answer(self.run_id, "customers")
        self.resume_worker("t1")
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["result"], "continue")

    def test_second_gate_cannot_open_while_one_is_open(self):
        self.start(ORDERED)
        self.assertEqual(self.rt.open_gate("t1", F, "second", "Is it risky?")["result"], "gate_opened")
        # the worker ignores "stop" and asks about another gate while its task is still blocked
        r = self.rt.open_gate("t1", F, "first", "First?")
        self.assertEqual((r["result"], r["error"]), ("rejected", "gate_open"))
        self.assertIn("second", r["message"])
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual(r["error"], "gate_open")
        self.assertEqual([(g["name"], g["state"]) for g in self.gate_rows()], [("second", "open")])
        self.assertEqual(len(self.board_calls("block")), 1)
        self.assertEqual(self.rt.answer(self.run_id, "no"), "second")
        self.resume_worker("t1")
        r = self.rt.advance("t1", F, to="two", outputs="o")
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "first"))

    def test_gated_assignment_rejects_a_new_gate_even_without_an_open_row_on_the_visit(self):
        self.start(ORDERED)
        self.rt.open_gate("t1", F, "first", "q")
        with self.store.tx() as c:   # the open row belongs to an older visit of the run
            c.execute("UPDATE gates SET visit_id=-1")
        self.assertEqual(self.rt.open_gate("t1", F, "second", "q")["error"], "gate_open")
        self.assertEqual(len(self.gate_rows()), 1)

    def test_factory_gate_unknown_name_lists_declared_gates(self):
        self.start(ORDERED)
        r = self.rt.open_gate("t1", F, "nope", "q")
        self.assertEqual((r["result"], r["error"]), ("rejected", "unknown_gate"))
        self.assertIn("first", r["message"])
        self.assertIn("second", r["message"])
        self.assertEqual(self.gate_rows(), [])

    def test_factory_gate_outside_a_stage(self):
        self.start(CHILD)
        self.rt.advance("t1", A, outputs="o")   # opens g
        self.rt.answer(self.run_id, "teal")
        self.resume_worker("t1")
        self.rt.advance("t1", A, outputs="o")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        self.assertEqual(self.rt.open_gate("t2", F, "g", "q")["error"], "no_stage")
        self.assertEqual(self.rt.open_gate("t1", A, "g", "q")["error"], "not_current")
        self.assertEqual(self.rt.open_gate("t2", A, "g", "q")["error"], "wrong_worker")

    def test_gate_on_a_child_workers_stage(self):
        self.start(CHILD)
        r = self.rt.advance("t1", A, outputs="built")
        self.assertEqual(r["result"], "gate_opened")
        self.assertIsNone(self.visits()[0]["draft_to"])
        self.rt.answer(self.run_id, "teal")
        self.resume_worker("t1")
        self.assertEqual(self.rt.advance("t1", A, outputs="built")["result"], "handoff")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        s = self.rt.status("t2", F)
        self.assertEqual(s["mode"], "route")
        self.assertEqual(s["history"][0]["gates"], {"g": "teal"})

    def test_web_ui_answer_is_read_from_comments(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        opened_at = self.gate_rows()[0]["opened_at"]
        self.fake.human_comment("t1", "too early", at=opened_at - 100)
        self.fake.human_comment("t1", "internal channel", at=opened_at + 5)
        self.fake.human_comment("t1", "please", at=opened_at + 6)
        self.resume_worker("t1")
        s = self.rt.status("t1", F)
        self.assertEqual((s["gates"][0]["state"], s["gates"][0]["answer"]), ("answered", "internal channel\n\nplease"))
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.assignment("t1")["state"], "active")
        self.assertEqual(self.board_calls("unblock"), [])
        self.assertEqual(len(self.board_calls("comment")), 1)
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["result"], "continue")

    def test_web_ui_answer_seen_by_advance_and_factory_gate(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.resume_worker("t1")
        self.assertEqual(self.rt.open_gate("t1", F, "g", "follow-up?")["result"], "gate_opened")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()],
                         [("answered", NO_ANSWER), ("open", None)])

    def test_worker_comments_are_not_taken_as_the_answer(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        opened_at = self.gate_rows()[0]["opened_at"]
        self.fake.tasks["t1"]["comments"].append((F, "I am waiting for an answer", opened_at + 1))
        self.resume_worker("t1")
        self.assertEqual(self.rt.status("t1", F)["gates"][0]["answer"], NO_ANSWER)
        self.rt.open_gate("t1", F, "g", "Again: who is it for?")
        opened_at = self.gate_rows()[-1]["opened_at"]
        self.fake.tasks["t1"]["comments"].append((A, "worker a chimes in", opened_at + 1))
        self.fake.human_comment("t1", "customers", at=opened_at + 2)
        self.resume_worker("t1")
        self.assertEqual(self.rt.status("t1", F)["gates"][0]["answer"], "customers")

    def test_unblocked_without_a_comment_records_no_answer(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.resume_worker("t1")
        s = self.rt.status("t1", F)
        self.assertEqual((s["gates"][0]["state"], s["gates"][0]["answer"]), ("answered", NO_ANSWER))
        self.assertEqual(NO_ANSWER, "(unblocked without an answer)")

    def test_blocked_hook_for_a_gate_does_not_pause(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.rt.task_blocked("t1", "Gate g: Who is it for?")
        self.assertEqual(self.run_row()["status"], "waiting")

    def test_answer_without_open_gate(self):
        self.start()
        with self.assertRaises(RunError) as cm:
            self.rt.answer(self.run_id, "x")
        self.assertEqual(cm.exception.code, "no_open_gate")
        with self.assertRaises(RunError) as cm:
            self.rt.answer("rnothing", "x")
        self.assertEqual(cm.exception.code, "unknown_run")
        self.assertEqual(self.board_calls("comment", "unblock"), [])

    def test_gated_task_completed_settles_the_gate_then_requeues(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="o")
        opened_at = self.gate_rows()[0]["opened_at"]
        self.fake.human_comment("t1", "customers", at=opened_at + 1)
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        g = self.gate_rows()[0]
        self.assertEqual((g["state"], g["answer"]), ("answered", "customers"))
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.assignment("t1")["state"], "abandoned")
        self.assertIn("The previous attempt ended without calling factory_advance.", self.fake.tasks["t2"]["body"])
        self.assertEqual(self.rt.advance("t2", F, to="two", outputs="o")["result"], "continue")

    def test_gated_task_completed_too_often_pauses(self):
        self.start()
        for attempt in range(1, MAX_REQUEUES + 2):
            task = f"t{attempt}"
            self.assertEqual(self.rt.open_gate(task, F, "g", "q")["result"], "gate_opened")
            self.fake.finish(task)
            self.rt.task_completed(task)
        self.assertEqual([g["answer"] for g in self.gate_rows()], [NO_ANSWER] * (MAX_REQUEUES + 1))
        self.assertEqual(self.run_row()["status"], "paused")
        self.assertEqual(len(self.fake.tasks), MAX_REQUEUES + 1)

    def fail_next_block(self):
        from board import BoardError
        real_block = self.fake.block

        def block(board, task_id, reason):
            self.fake.block = real_block
            raise BoardError("board unreachable")

        self.fake.block = block

    def later(self):
        """The grace period after a gate opens has passed: a gate the board never blocked is blocked again."""
        self.rt.now = lambda: time.time() + GATE_BLOCK_GRACE + 1

    def test_a_failed_block_does_not_let_the_gate_pass(self):
        self.start()
        self.fail_next_block()
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["error"], "internal")
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")   # the board never blocked it
        self.assertEqual(self.rt.status("t1", F)["result"], "ok")   # within the grace period: not yet asked again
        self.assertEqual(self.fake.tasks["t1"]["status"], "ready")
        self.later()
        r = self.rt.status("t1", F)
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"))
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])
        self.assertEqual(self.assignment("t1")["state"], "gated")
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["error"], "gate_open")
        self.assertEqual(len(self.board_calls("block")), 1)   # the retry; the failed call was not recorded
        self.rt.answer(self.run_id, "customers")
        self.resume_worker("t1")
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["result"], "continue")
        self.assertEqual(self.gate_rows()[0]["answer"], "customers")

    def test_a_gated_task_completed_after_a_failed_block_keeps_its_gate_open(self):
        self.start()
        self.fail_next_block()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])
        self.assertEqual(self.assignment("t1")["state"], "abandoned")
        self.assertEqual(self.assignment("t2")["state"], "active")
        self.later()
        r = self.rt.status("t2", F)   # the next task asks the open gate's question again
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"))
        self.assertEqual(self.fake.tasks["t2"]["status"], "blocked")
        self.assertEqual(self.assignment("t2")["state"], "gated")
        self.assertEqual(self.run_row()["status"], "waiting")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])

    def test_resume_leaves_a_gate_the_board_never_blocked_open(self):
        self.start()
        self.fail_next_block()
        self.rt.advance("t1", F, to="two", outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        self.rt.resume(self.run_id)
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])
        self.later()
        r = self.rt.status("t2", F)
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"))
        self.assertEqual(self.fake.tasks["t2"]["status"], "blocked")

    def test_a_parallel_tool_call_does_not_block_a_gate_whose_block_is_on_the_way(self):
        self.start()
        real_comment = self.fake.comment
        seen = []

        def comment(board, task_id, text):   # the same agent's next tool call lands before the block
            self.fake.comment = real_comment
            seen.append(self.rt.status("t1", F))
            real_comment(board, task_id, text)

        self.fake.comment = comment
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["result"], "gate_opened")
        self.assertEqual(seen[0]["result"], "ok", seen)
        self.assertEqual(len(self.board_calls("comment")), 1)
        self.assertEqual(len(self.board_calls("block")), 1)
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")

    def test_resume_unblocks_a_task_blocked_for_its_own_reason_at_a_gate_the_board_never_blocked(self):
        self.start()
        self.fail_next_block()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.fake.block("of-demo", "t1", "the worker is stuck")   # not the gate's block
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        calls = len(self.fake.calls)
        self.later()   # a younger gate's own block may not be recorded yet: resume would keep it waiting
        self.rt.resume(self.run_id)
        self.assertEqual(self.fake.calls[calls:], [("comment", "of-demo", "t1", "Run resumed."),
                                                   ("unblock", "of-demo", "t1")])
        self.assertEqual(self.run_row()["status"], "running")
        self.assertEqual(self.assignment("t1")["state"], "active")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])
        r = self.rt.status("t1", F)   # the next tool call asks the gate again
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "g"))
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual(self.run_row()["status"], "waiting")

    def test_resume_before_the_gate_blocked_event_keeps_a_young_gate_waiting(self):
        self.start()
        real_block = self.fake.block
        calls = []

        def block(board, task_id, reason):   # the block lands, the run is paused, resume runs: no event yet
            self.fake.block = real_block
            real_block(board, task_id, reason)
            with self.store.tx() as c:
                c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
            calls.append(len(self.fake.calls))
            self.rt.resume(self.run_id)
            calls.append(len(self.fake.calls))

        self.fake.block = block
        self.assertEqual(self.rt.advance("t1", F, to="two", outputs="o")["result"], "gate_opened")
        self.assertEqual(calls[0], calls[1])   # resume made no board calls
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual(self.assignment("t1")["state"], "gated")
        self.assertEqual(self.run_row()["status"], "waiting")
        self.assertEqual([(g["state"], g["answer"]) for g in self.gate_rows()], [("open", None)])

    def test_resume_unblocks_a_requeued_task_when_an_answer_lands_that_cannot_unblock_it(self):
        self.start()
        self.fail_next_block()
        self.rt.advance("t1", F, to="two", outputs="o")
        self.fake.finish("t1")
        self.rt.task_completed("t1")   # requeued as t2, the gate still open
        self.fake.block("of-demo", "t2", "the worker is stuck")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        real_show = self.fake.show

        def show(board, task_id):   # resume reads t2 blocked, then `hermes factory answer` lands
            self.fake.show = real_show
            info = real_show(board, task_id)
            self.rt.answer(self.run_id, "customers")
            return info

        self.fake.show = show
        self.rt.resume(self.run_id)
        self.assertEqual(self.board_calls("unblock"), [("unblock", "of-demo", "t2")])
        self.assertEqual(self.fake.tasks["t2"]["status"], "ready")
        self.assertEqual(self.assignment("t2")["state"], "active")
        self.assertEqual(self.run_row()["status"], "running")

    def test_paused_run_materializes_nothing(self):
        self.start(CHILD)
        self.rt.advance("t1", A, outputs="o")
        self.rt.answer(self.run_id, "teal")
        self.resume_worker("t1")
        self.rt.advance("t1", A, outputs="o")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused'")
        self.fake.finish("t1")
        self.rt.task_completed("t1")
        self.assertEqual(self.rt.materialize(self.run_id), [])
        self.assertEqual(list(self.fake.tasks), ["t1"])
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='running'")
        self.assertEqual(self.rt.materialize(self.run_id), ["t2"])

    def test_human_gate_example_end_to_end_with_fake_board(self):
        root = EXAMPLES / "blueprint-human-gate"
        self.start(root=root, factory="blueprint-human-gate")
        foreman = "of-blueprint-human-gate-foreman"
        s = self.rt.status("t1", foreman)
        self.assertEqual((s["stage"]["name"], [g["name"] for g in s["gates"]]), ("prepare", ["audience-choice"]))
        r = self.rt.advance("t1", foreman, to="write", outputs="the facts", reason="ready")
        self.assertEqual((r["result"], r["gate"]), ("gate_opened", "audience-choice"))
        self.assertEqual(self.fake.tasks["t1"]["status"], "blocked")
        self.assertEqual(self.rt.answer(self.run_id, "customers"), "audience-choice")
        self.resume_worker("t1")
        s = self.rt.status("t1", foreman)
        self.assertEqual(s["gates"][0]["answer"], "customers")
        r = self.rt.advance("t1", foreman, to="write", outputs="the facts; audience: customers")
        self.assertEqual((r["result"], r["status"]["stage"]["name"]), ("continue", "write"))
        r = self.rt.advance("t1", foreman, to="end", outputs="The update, for customers.")
        self.assertEqual(r["result"], "run_complete")
        self.fake.finish("t1", "The update, for customers.")
        self.rt.task_completed("t1", "The update, for customers.")
        self.assertEqual(self.run_row()["status"], "done")
        self.assertEqual(len(self.fake.tasks), 1)


if __name__ == "__main__":
    unittest.main()
