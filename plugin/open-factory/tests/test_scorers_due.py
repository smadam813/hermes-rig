import unittest
from unittest import mock

import scorers
from helpers import (SCORED_FOREMAN as F, SCORED_WRITER as W, ScoredRun, apply_tree, make_tree, scored_files as files,
                     scorer)
from runtime import Runtime


class Due(ScoredRun, unittest.TestCase):
    def test_definitions_read_targets_labels_and_judge_model(self):
        self.start()
        defs = {d.name: d for d in scorers.definitions(self.compiled, self.settings)}
        self.assertEqual(list(defs), sorted(defs))
        self.assertEqual(defs["By Worker"].workers, ("writer",))
        self.assertEqual(defs["By Stage"].stages, ("draft",))
        self.assertTrue(defs["Whole Run"].whole_run)
        self.assertEqual(defs["By Worker"].sampling_rate, 100)
        self.assertEqual([(l.value, l.score) for l in defs["By Stage"].labels], [("good", 1.0), ("bad", 0.0)])
        self.assertEqual(defs["By Stage"].model, "local-model")
        self.assertIn("rubric", defs["By Stage"].rubric.lower())

    def test_sampling_rate_defaults_to_100_and_scorer_defaults_model_is_mapped(self):
        f = files()
        f["scorers/by-stage/scorer.md"] = scorer("By Stage", "stages: [draft]")
        f["factory.yaml"] = f["factory.yaml"].replace("workerDefaults:", "scorerDefaults:\n  model: judge-x\nworkerDefaults:")
        compiled, _, _, settings = apply_tree(self, make_tree(self.tmp, f),
                                              {"model_map": {"judge-x": "mapped-judge", "default": "local-model"}})
        defs = {d.name: d for d in scorers.definitions(compiled, settings)}
        self.assertEqual(defs["By Stage"].sampling_rate, 100)
        self.assertEqual(defs["By Stage"].model, "mapped-judge")

    def test_stage_score_is_queued_when_its_task_completes_not_before(self):
        self.start()
        self.rt.advance("t1", F, to="polish", outputs="the draft")
        self.assertEqual(self.scores(), [])
        self.complete("t1")
        (row,) = self.scores()
        self.assertEqual((row["scorer"], row["subject_kind"], row["stage"], row["worker"], row["state"]),
                         ("By Stage", "stage", "draft", "foreman", "pending"))
        self.assertEqual((row["passing_score"], row["model"], row["run_id"], row["factory"], row["attempts"]),
                         (0.5, "local-model", self.run_id, "demo", 0))

    def test_worker_and_run_scores_are_queued_when_the_run_finishes(self):
        self.start()
        self.drive()
        got = self.scores()
        self.assertEqual({(r["scorer"], r["subject_kind"]) for r in got},
                         {("By Stage", "stage"), ("By Worker", "task"), ("Whole Run", "run")})
        task = next(r for r in got if r["subject_kind"] == "task")
        self.assertEqual((task["worker"], task["stage"]), ("writer", "polish"))
        run = next(r for r in got if r["subject_kind"] == "run")
        self.assertEqual((run["subject_id"], run["worker"], run["stage"]), (self.run_id, "", ""))

    def test_a_repeat_completion_adds_nothing(self):
        self.start()
        self.drive()
        for t in ("t1", "t2", "t1", "t2"):
            self.rt.task_completed(t)
        self.rt.reconcile()
        self.assertEqual(len(self.scores()), 3)

    def test_sampling_is_rolled_once_and_kept(self):
        self.start(rate=50)
        self.rt.rng = lambda: 0.9
        self.rt.advance("t1", F, to="polish", outputs="x")
        self.complete("t1")
        (row,) = self.scores()
        self.assertEqual((row["state"], row["error"]), ("skipped", "not sampled"))
        self.rt.rng = lambda: 0.0
        self.rt.task_completed("t1")
        self.assertEqual([r["state"] for r in self.scores()], ["skipped"])

    def test_sampling_rate_0_never_queues_and_force_overrides_it(self):
        self.start(rate=0)
        self.rt.rng = lambda: 0.0
        self.rt.advance("t1", F, to="polish", outputs="x")
        self.complete("t1")
        self.assertEqual([r["state"] for r in self.scores()], ["skipped"])
        self.assertEqual(self.rt.queue_scores(self.run_id, force=True), 1)
        (row,) = self.scores()
        self.assertEqual((row["state"], row["attempts"], row["error"]), ("pending", 0, None))

    def test_force_resets_failed_rows_but_not_scored_ones(self):
        self.start()
        self.drive()
        first, second = self.scores()[:2]
        with self.store.tx() as c:
            c.execute("UPDATE scores SET state='failed', attempts=3, error='x', tried_at=5 WHERE id=?", (first["id"],))
            c.execute("UPDATE scores SET state='scored', attempts=1, label='good' WHERE id=?", (second["id"],))
        self.assertEqual(self.rt.queue_scores(self.run_id, force=True), 1)
        by_id = {r["id"]: r for r in self.scores()}
        self.assertEqual((by_id[first["id"]]["state"], by_id[first["id"]]["attempts"], by_id[first["id"]]["error"],
                          by_id[first["id"]]["tried_at"]), ("pending", 0, None, None))
        self.assertEqual((by_id[second["id"]]["state"], by_id[second["id"]]["label"]), ("scored", "good"))

    def test_a_stage_that_ended_without_advance_is_not_scored(self):
        self.start()
        self.complete("t1")
        self.assertEqual(self.scores(), [])

    def test_a_factory_without_scorers_queues_nothing(self):
        self.start(extra_files={"scorers/by-worker/scorer.md": None, "scorers/by-stage/scorer.md": None,
                                "scorers/whole-run/scorer.md": None})
        self.drive()
        self.assertEqual(self.scores(), [])

    def test_an_error_while_queuing_does_not_reach_task_completed(self):
        self.start()
        self.rt.advance("t1", F, to="polish", outputs="x")
        with mock.patch.object(scorers, "enqueue", side_effect=RuntimeError("boom")):
            self.complete("t1")
        self.assertEqual(self.scores(), [])
        self.assertEqual(self.fake.tasks["t2"]["assignee"], W)
        self.assertEqual(self.rt.describe(self.run_id)[0]["status"], "running")

    def test_no_blueprint_factory_scores_the_single_task(self):
        f = {"scorers/by-worker/scorer.md": scorer("By Worker", "workers: [foreman]"),
             "scorers/whole-run/scorer.md": scorer("Whole Run", "scopeMode: task")}
        self.compiled, self.fake, self.store, self.settings = apply_tree(self, make_tree(self.tmp, f))
        self.rt = Runtime(self.store, self.fake, self.settings)
        self.run_id = self.rt.start_run("demo", "do it")
        self.complete("t1")
        self.assertEqual({(r["scorer"], r["subject_kind"]) for r in self.scores()},
                         {("By Worker", "task"), ("Whole Run", "run")})


if __name__ == "__main__":
    unittest.main()
