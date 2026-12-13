import fcntl
import os
import shutil
import unittest
from unittest import mock

import compile as compiler
import judge
import paths
import scorers
from helpers import MINIMAL_FACTORY, SCORED_FOREMAN as F, SCORED_WRITER as W, ScoredRun, make_tree, scorer
from runtime import Runtime
from store import insert, one

BASE_URL = "http://h:8000/v1"
CHECKER = "---\nworkerRole: custom\n---\nYou check.\n"
NESTED = """
    worker: foreman
    start: {to: build}
    stages:
      build:
        worker: writer
        start: {to: code}
        stages:
          code: {worker: writer, prompt: write the code, to: check}
          check: {worker: checker, prompt: check the code, to: end}
        to: end
"""


def good(*_a):
    return '{"label": "good", "reason": "It did the job."}'


class Recorder:
    """A fake judge.complete: records each call's arguments and answers with `reply`."""

    def __init__(self, reply=good):
        self.calls, self.reply = [], reply

    def __call__(self, *args):
        self.calls.append(args)
        return self.reply(*args)

    def user(self, n):
        return self.calls[n][3][1]["content"]


class Pass(ScoredRun, unittest.TestCase):
    def start(self, *args, **kwargs):
        super().start(*args, **kwargs)
        config = paths.hermes_root() / "config.yaml"
        text = config.read_text(encoding="utf-8")
        config.write_text(text.replace("model:\n", f"model:\n  base_url: {BASE_URL}\n", 1), encoding="utf-8")

    def talk(self, task_id, text, session=None):
        self.fake.add_session(task_id, session or f"s-{task_id}",
                              [{"role": "user", "content": f"do the work of {task_id}"},
                               {"role": "assistant", "content": text}])

    def finished(self):
        """A finished run with three pending rows (By Stage, By Worker, Whole Run) and a conversation per task."""
        self.start()
        self.drive()
        self.talk("t1", "DRAFT-TEXT")
        self.talk("t2", "POLISH-TEXT")
        self.assertEqual([(r["scorer"], r["state"]) for r in self.scores()],
                         [("By Stage", "pending"), ("By Worker", "pending"), ("Whole Run", "pending")])

    def run_pass(self, complete=good, at=1000.0, settings=None, **kw):
        return scorers.run_pass(self.store, self.fake, self.settings if settings is None else settings,
                                complete=complete, now=lambda: at, **kw)

    def test_a_pass_scores_every_pending_row(self):
        self.finished()
        self.assertEqual(self.run_pass(), {"scored": 3, "failed": 0, "retry": 0})
        for r in self.scores():
            self.assertEqual((r["state"], r["label"], r["score"], r["passed"], r["reason"], r["scored_at"]),
                             ("scored", "good", 1.0, 1, "It did the job.", 1000.0))

    def test_a_failing_label_is_recorded_as_not_passed(self):
        self.finished()
        self.run_pass(lambda *_a: '{"label": "bad", "reason": "Not done."}')
        for r in self.scores():
            self.assertEqual((r["state"], r["label"], r["score"], r["passed"], r["reason"]),
                             ("scored", "bad", 0.0, 0, "Not done."))

    def test_the_judge_gets_the_mapped_model_the_endpoint_and_the_timeout(self):
        self.finished()
        judge_call = Recorder()
        self.run_pass(judge_call, settings={**self.settings, "scorers": {"timeout_seconds": 42}})
        self.assertEqual(len(judge_call.calls), 3)
        base_url, api_key, model, messages, timeout = judge_call.calls[0]
        self.assertEqual((base_url, api_key, model, timeout), (BASE_URL, "none", "local-model", 42))
        self.assertEqual([m["role"] for m in messages], ["system", "user"])

    def test_default_timeout_and_bad_settings_fall_back(self):
        self.finished()
        judge_call = Recorder()
        self.run_pass(judge_call, settings={**self.settings, "scorers": {"timeout_seconds": -1,
                                                                         "max_transcript_chars": "x"}})
        self.assertEqual(judge_call.calls[0][4], scorers.DEFAULT_TIMEOUT)

    def test_stage_subject_prompt_has_rubric_stage_outputs_and_transcript(self):
        self.finished()
        judge_call = Recorder()
        self.run_pass(judge_call)
        text = judge_call.user(0)   # By Stage
        for wanted in ("Grade the work. This is the rubric.", "draft", "write a draft", "a draft", "the draft",
                       "DRAFT-TEXT", "## Task t1, worker foreman, session 1", "Factory: demo", "write it", "polish"):
            self.assertIn(wanted, text)
        self.assertNotIn("POLISH-TEXT", text)

    def test_stage_subject_lists_the_visits_gates(self):
        self.finished()
        visit = int(self.scores()[0]["subject_id"])
        with self.store.tx() as c:
            insert(c, "gates", run_id=self.run_id, visit_id=visit, name="review", state="answered", holds=1,
                   holds_reason="it touches the API", question="Ship it?", answer="Yes, ship it.")
        judge_call = Recorder()
        self.run_pass(judge_call)
        self.assertIn("Gate review: the worker said it holds (it touches the API); question: Ship it?; "
                      "answer: Yes, ship it.", judge_call.user(0))

    def test_task_subject_prompt_has_the_workers_instructions(self):
        self.finished()
        judge_call = Recorder()
        self.run_pass(judge_call)
        text = judge_call.user(1)   # By Worker
        for wanted in ("You write.", "writer", "POLISH-TEXT", "## Task t2, worker writer, session 1", "polish"):
            self.assertIn(wanted, text)
        self.assertNotIn("DRAFT-TEXT", text)

    def test_task_subject_has_a_spawn_note(self):
        self.finished()
        assignment = int(self.scores()[1]["subject_id"])
        with self.store.tx() as c:
            c.execute("UPDATE assignments SET kind='spawn', note='CHECK-THE-LINKS' WHERE id=?", (assignment,))
        judge_call = Recorder()
        self.run_pass(judge_call)
        self.assertIn("CHECK-THE-LINKS", judge_call.user(1))

    def test_run_subject_prompt_has_every_task_and_visit(self):
        self.finished()
        judge_call = Recorder()
        self.run_pass(judge_call)
        text = judge_call.user(2)   # Whole Run
        for wanted in ("DRAFT-TEXT", "POLISH-TEXT", "the draft", "stage polish, worker writer: recorded outputs: done"):
            self.assertIn(wanted, text)
        self.assertLess(text.index("DRAFT-TEXT"), text.index("POLISH-TEXT"))

    def test_nested_scope_stage_reads_the_tasks_that_worked_inside_it(self):
        self.start(blueprint=NESTED, extra_files={"scorers/by-stage/scorer.md": scorer("By Stage", "stages: [build]"),
                                                  "scorers/by-worker/scorer.md": None,
                                                  "scorers/whole-run/scorer.md": None,
                                                  "workers/checker/worker.md": CHECKER})
        self.rt.advance("t1", W, to="check", outputs="the code")
        self.complete("t1")
        self.rt.materialize(self.run_id)
        self.rt.advance("t2", "of-demo-checker", outputs="checked")
        self.complete("t2")
        (row,) = self.scores()
        self.assertEqual((row["scorer"], row["stage"]), ("By Stage", "build"))
        self.talk("t1", "CODE-TEXT")
        self.talk("t2", "CHECK-TEXT")
        judge_call = Recorder()
        self.assertEqual(self.run_pass(judge_call)["scored"], 1)
        text = judge_call.user(0)
        for wanted in ("nested scope 'build'", "CODE-TEXT", "CHECK-TEXT", "Recorded outputs: checked"):
            self.assertIn(wanted, text)
        self.assertLess(text.index("CODE-TEXT"), text.index("CHECK-TEXT"))

    def test_a_task_unblocked_once_contributes_both_sessions_in_order(self):
        self.finished()
        self.talk("t1", "SECOND-SESSION", session="s-t1-again")
        judge_call = Recorder()
        self.run_pass(judge_call)
        text = judge_call.user(0)
        self.assertLess(text.index("## Task t1, worker foreman, session 1"),
                        text.index("## Task t1, worker foreman, session 2"))
        self.assertLess(text.index("DRAFT-TEXT"), text.index("SECOND-SESSION"))

    def test_a_session_hermes_cannot_export_is_skipped(self):
        self.finished()
        self.fake.tasks["t1"]["sessions"].insert(0, "gone")
        judge_call = Recorder()
        self.run_pass(judge_call)
        self.assertNotIn("session 1\n", judge_call.user(0))
        self.assertIn("## Task t1, worker foreman, session 2", judge_call.user(0))

    def test_a_long_conversation_is_cut_to_the_configured_limit(self):
        self.finished()
        self.talk("t1", "x" * 5000, session="s-long")
        judge_call = Recorder()
        self.run_pass(judge_call, settings={**self.settings, "scorers": {"max_transcript_chars": 500}})
        self.assertIn("characters of the conversation left out", judge_call.user(0))
        self.assertLess(len(judge_call.user(0)), 2000)

    def test_unusable_reply_is_retried_then_failed(self):                      # Review Focus 1
        self.finished()
        clock = [1000.0]

        def bad(*_a):
            return "I think it was fine."

        def once():
            return scorers.run_pass(self.store, self.fake, self.settings, complete=bad, now=lambda: clock[0])

        self.assertEqual(once()["retry"], 3)
        row = self.scores()[0]
        self.assertEqual((row["state"], row["attempts"], row["tried_at"]), ("pending", 1, 1000.0))
        clock[0] += 10                                                          # not due yet
        self.assertEqual(once(), {"scored": 0, "failed": 0, "retry": 0})
        for _ in range(2):
            clock[0] += 300
            last = once()
        self.assertEqual(last, {"scored": 0, "failed": 3, "retry": 0})
        row = self.scores()[0]
        self.assertEqual((row["state"], row["attempts"]), ("failed", 3))
        self.assertIn("I think it was fine.", row["error"])
        self.assertIsNone(row["label"])

    def test_model_server_down_leaves_rows_pending_and_one_row_does_not_stop_the_rest(self):   # Review Focus 2
        self.finished()
        calls = []

        def flaky(*args):
            calls.append(args)
            if len(calls) == 1:
                raise judge.JudgeError("connection refused")
            return good()

        self.assertEqual(self.run_pass(flaky), {"scored": 2, "failed": 0, "retry": 1})
        first = self.scores()[0]
        self.assertEqual((first["state"], first["attempts"], first["error"]), ("pending", 1, "connection refused"))
        self.assertEqual(paths.home().joinpath("plugin.log").exists(), False)

    def test_no_endpoint_counts_as_an_attempt(self):
        self.finished()
        (paths.hermes_root() / "config.yaml").write_text("model:\n  default: root-model\n", encoding="utf-8")
        self.assertEqual(self.run_pass(), {"scored": 0, "failed": 0, "retry": 3})
        self.assertIn("model.base_url", self.scores()[0]["error"])

    def test_an_unexpected_error_is_logged_and_counted(self):
        self.finished()

        def broken(*_a):
            raise RuntimeError("judge exploded")

        self.assertEqual(self.run_pass(broken), {"scored": 0, "failed": 0, "retry": 3})
        self.assertEqual(self.scores()[0]["error"], "judge exploded")
        self.assertIn("RuntimeError: judge exploded", (paths.home() / "plugin.log").read_text(encoding="utf-8"))

    def test_removed_factory_fails_its_rows_and_the_pass_goes_on(self):         # Review Focus 5
        self.finished()
        other = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY.replace("name: demo", "name: other"),
                                     "scorers/whole-run/scorer.md": scorer("Whole Run", "scopeMode: task")})
        validation, _ = compiler.apply(other, settings=self.settings, board=self.fake, store=self.store)
        self.assertTrue(validation.ok)
        other_run = Runtime(self.store, self.fake, self.settings).start_run("other", "do it")
        self.complete("t3")
        self.talk("t3", "OTHER-TEXT")
        compiler.remove("demo", board=self.fake, store=self.store, force=True)
        self.assertEqual(self.run_pass(), {"scored": 1, "failed": 3, "retry": 0})
        for r in self.scores():
            if r["run_id"] == other_run:
                self.assertEqual((r["state"], r["label"]), ("scored", "good"))
            else:
                self.assertEqual((r["state"], r["attempts"], r["error"]),
                                 ("failed", 0, "factory 'demo' is no longer applied"))

    def test_scorer_dropped_by_a_reapply_fails_its_rows(self):
        self.finished()
        shutil.rmtree(self.root / "scorers" / "by-worker")
        validation, _ = compiler.apply(self.root, settings=self.settings, board=self.fake, store=self.store, force=True)
        self.assertTrue(validation.ok)
        self.assertEqual(self.run_pass(), {"scored": 2, "failed": 1, "retry": 0})
        by_name = {r["scorer"]: r for r in self.scores()}
        self.assertEqual((by_name["By Worker"]["state"], by_name["By Worker"]["error"]),
                         ("failed", "scorer 'By Worker' is no longer in the factory"))
        self.assertEqual({by_name["By Stage"]["state"], by_name["Whole Run"]["state"]}, {"scored"})

    def test_a_scorer_without_a_judge_model_fails_its_rows(self):
        self.finished()
        self.assertEqual(self.run_pass(settings={**self.settings, "model_map": {}}),
                         {"scored": 0, "failed": 3, "retry": 0})
        self.assertEqual(self.scores()[0]["error"], "no model is mapped for scorer 'By Stage'")

    def test_no_conversation_counts_as_an_attempt(self):
        self.start()
        self.drive()
        self.assertEqual(self.run_pass(), {"scored": 0, "failed": 0, "retry": 3})
        for r in self.scores():
            self.assertEqual((r["state"], r["attempts"]), ("pending", 1))
            self.assertIn("no conversation found", r["error"])

    def test_a_row_scored_meanwhile_is_not_overwritten(self):
        self.finished()
        first = self.scores()[0]["id"]

        def meanwhile(*_a):
            with self.store.tx() as c:
                c.execute("UPDATE scores SET state='scored', label='bad' WHERE id=?", (first,))
            return good()

        self.assertEqual(self.run_pass(meanwhile), {"scored": 2, "failed": 0, "retry": 0})
        row = self.scores()[0]
        self.assertEqual((row["state"], row["label"]), ("scored", "bad"))

    def test_run_id_limits_the_pass_and_ignores_the_retry_delay(self):
        self.finished()
        with self.store.tx() as c:
            c.execute("UPDATE scores SET tried_at=999, attempts=1")
        second = self.rt.start_run("demo", "again")
        self.rt.advance("t3", F, to="polish", outputs="another draft")
        self.complete("t3")
        self.talk("t3", "ANOTHER-DRAFT")
        self.assertEqual(self.run_pass(run_id=self.run_id), {"scored": 3, "failed": 0, "retry": 0})
        states = {(r["run_id"], r["state"]) for r in self.scores()}
        self.assertEqual(states, {(self.run_id, "scored"), (second, "pending")})

    def test_a_second_pass_does_not_start_while_one_holds_the_lock(self):
        self.finished()
        judge_call = Recorder()
        with open(paths.home() / "scoring.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIsNone(self.run_pass(judge_call))
        self.assertEqual(judge_call.calls, [])
        self.assertEqual(self.run_pass(judge_call)["scored"], 3)

    def test_a_waiting_pass_says_so_once_then_blocks_until_the_lock_is_free(self):
        self.finished()
        said = []
        held = open(paths.home() / "scoring.lock", "w")
        fcntl.flock(held, fcntl.LOCK_EX)

        def release():
            said.append("waiting")
            held.close()   # the other process finishes

        counts = self.run_pass(wait=True, on_wait=release)
        self.assertEqual((said, counts["scored"]), (["waiting"], 3))
        self.assertEqual(self.run_pass(wait=True, on_wait=release)["scored"], 0)
        self.assertEqual(said, ["waiting"])   # a free lock does not announce a wait

    def test_passed_uses_the_current_passing_score_and_records_it(self):
        self.finished()
        path = self.root / "scorers" / "by-worker" / "scorer.md"
        path.write_text(path.read_text(encoding="utf-8").replace("passingScore: 0.5", "passingScore: 0.3")
                        .replace("  - {value: bad,", "  - {value: meh, score: 0.4, description: so-so}\n  - {value: bad,"),
                        encoding="utf-8")
        validation, _ = compiler.apply(self.root, settings=self.settings, board=self.fake, store=self.store, force=True)
        self.assertTrue(validation.ok)
        self.run_pass(lambda *_a: '{"label": "meh", "reason": "ok"}')
        by_name = {r["scorer"]: r for r in self.scores()}   # 0.4 passes the new 0.3, and fails the queued 0.5
        self.assertEqual((by_name["By Worker"]["passed"], by_name["By Worker"]["passing_score"]), (1, 0.3))

    def test_resume_reaching_done_queues_the_scores(self):
        self.start()
        self.rt.advance("t1", F, to="polish", outputs="the draft")
        self.complete("t1")
        self.rt.materialize(self.run_id)
        self.rt.advance("t2", W, to="end", outputs="done")
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='paused', pause_reason='by hand'")
        self.assertEqual([r["scorer"] for r in self.scores()], ["By Stage"])   # the run is not done yet
        self.rt.resume(self.run_id)
        with self.store.read() as c:
            self.assertEqual(one(c, "SELECT status FROM runs WHERE id=?", self.run_id)["status"], "done")
        self.assertEqual(sorted(r["scorer"] for r in self.scores()), ["By Stage", "By Worker", "Whole Run"])

    def test_the_lock_is_released_when_a_pass_fails(self):
        self.finished()
        with mock.patch.object(scorers, "rows", side_effect=RuntimeError("store exploded")):
            with self.assertRaises(RuntimeError):
                self.run_pass()
        fd = os.open(paths.home() / "scoring.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_has_due(self):
        self.start()
        self.assertFalse(scorers.has_due(self.store, 1000.0))
        self.drive()
        first = self.scores()[0]["id"]
        with self.store.tx() as c:
            c.execute("UPDATE scores SET state='scored' WHERE id!=?", (first,))
        self.assertTrue(scorers.has_due(self.store, 1000.0))
        with self.store.tx() as c:
            c.execute("UPDATE scores SET tried_at=990 WHERE id=?", (first,))
        self.assertFalse(scorers.has_due(self.store, 1000.0))
        self.assertTrue(scorers.has_due(self.store, 990.0 + 301))
        for state in ("skipped", "failed", "scored"):
            with self.store.tx() as c:
                c.execute("UPDATE scores SET state=?, tried_at=NULL WHERE id=?", (state, first))
            self.assertFalse(scorers.has_due(self.store, 1000.0))



class Results(ScoredRun, unittest.TestCase):
    def finished(self):
        self.start()
        self.drive()
        for task in ("t1", "t2"):
            self.fake.add_session(task, f"s-{task}", [{"role": "user", "content": "go"},
                                                      {"role": "assistant", "content": f"text {task}"}])
        config = paths.hermes_root() / "config.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("model:\n", "model:\n  base_url: " + BASE_URL + "\n", 1),
                          encoding="utf-8")
        scorers.run_pass(self.store, self.fake, self.settings, complete=good, now=lambda: 1000.0)

    def test_results_describe_each_row(self):
        self.finished()
        with self.store.read() as c:
            found = scorers.results(c, run_id=self.run_id)
        self.assertEqual([d["scorer"] for d in found], ["By Stage", "By Worker", "Whole Run"])
        by_worker = found[1]
        self.assertEqual((by_worker["subject"], by_worker["state"], by_worker["passed"], by_worker["score"]),
                         ("task t2 (writer)", "scored", True, 1.0))
        self.assertEqual((found[0]["subject"], found[2]["subject"]), ("stage draft (foreman)", "run"))
        self.assertEqual((by_worker["run"], by_worker["factory"], by_worker["label"], by_worker["passing_score"],
                          by_worker["reason"], by_worker["attempts"], by_worker["scored_at"]),
                         (self.run_id, "demo", "good", 0.5, "It did the job.", 0, 1000.0))

    def test_results_by_factory_accepts_slug_or_name(self):
        self.finished()
        with self.store.read() as c:
            self.assertEqual(len(scorers.results(c, factory="demo")), 3)
            self.assertEqual(len(scorers.results(c, factory="Demo")), 3)
            self.assertEqual(scorers.results(c, factory="other"), [])
            self.assertEqual(len(scorers.results(c)), 3)

    def test_unscored_rows_have_no_pass_verdict(self):
        self.start()
        self.drive()
        with self.store.read() as c:
            self.assertEqual({d["passed"] for d in scorers.results(c)}, {None})


class Summarize(unittest.TestCase):
    def test_summarize_counts_and_means(self):
        rows = [{"scorer": "A", "state": "scored", "score": 1.0, "passed": True},
                {"scorer": "A", "state": "scored", "score": 0.2, "passed": False},
                {"scorer": "A", "state": "skipped", "score": None, "passed": None},
                {"scorer": "B", "state": "pending", "score": None, "passed": None}]
        self.assertEqual(scorers.summarize(rows), [
            {"scorer": "A", "scored": 2, "passed": 1, "mean": 0.6, "pending": 0, "skipped": 1, "failed": 0},
            {"scorer": "B", "scored": 0, "passed": 0, "mean": None, "pending": 1, "skipped": 0, "failed": 0}])


if __name__ == "__main__":
    unittest.main()
