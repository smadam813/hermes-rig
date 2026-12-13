import json
import unittest
from pathlib import Path

from helpers import FIRE_SETTINGS, TmpDirMixin, apply_tree, fire_automation, fire_files, make_tree
from runtime import RunError, Runtime
from store import one, rows


class Fire(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, fire_files()), FIRE_SETTINGS)
        self.rt = Runtime(self.store, self.fake, settings)

    def run_row(self, run_id):
        with self.store.read() as c:
            return one(c, "SELECT * FROM runs WHERE id=?", run_id)

    def assignments(self, run_id):
        with self.store.read() as c:
            return rows(c, "SELECT * FROM assignments WHERE run_id=? ORDER BY id", run_id)

    def task_of(self, assignment):
        return self.fake.tasks[assignment["task_id"]]

    def runs_of(self, automation):
        with self.store.read() as c:
            return [r["id"] for r in rows(c, "SELECT id FROM runs WHERE automation=?", automation)]

    def test_fire_for_the_foreman_starts_at_the_blueprints_start(self):
        run_id = self.rt.fire("demo", "sweep")
        run = self.run_row(run_id)
        self.assertEqual((run["automation"], run["request"], run["entry_stage"], run["overrides"]),
                         ("sweep", "Run the sweep.", None, None))
        first = self.assignments(run_id)[0]
        self.assertEqual((first["kind"], first["stage"]), ("work", "plan"))
        task = self.task_of(first)
        self.assertEqual((task["assignee"], task["model"]), ("of-demo-lead", None))

    def test_fire_for_another_worker_is_one_task_with_no_stages(self):
        run_id = self.rt.fire("demo", "audit")
        found = self.assignments(run_id)
        self.assertEqual([(a["kind"], a["worker"], a["final"]) for a in found], [("single", "auditor", 1)])
        with self.store.read() as c:
            self.assertEqual(rows(c, "SELECT * FROM visits WHERE run_id=?", run_id), [])
        run = self.run_row(run_id)
        self.assertEqual((run["entry_stage"], run["frames"]), (None, "[]"))
        self.assertEqual(json.loads(run["overrides"]), {"worker": "auditor", "model": "other-model"})
        task = self.task_of(found[0])
        self.assertEqual((task["assignee"], task["model"]), ("of-demo-auditor", "other-model"))
        workdir = Path(run["workdir"])
        self.assertTrue((workdir / "docs" / ".git").exists())
        self.assertTrue((workdir / "api" / ".git").exists())
        self.fake.finish(found[0]["task_id"])
        self.rt.task_completed(found[0]["task_id"])
        self.assertEqual(self.run_row(run_id)["status"], "done")

    def test_fire_for_a_stage_ends_at_that_stages_scope(self):
        run_id = self.rt.fire("demo", "review-now")
        self.assertEqual(self.run_row(run_id)["entry_stage"], "review")
        first = self.assignments(run_id)[0]
        self.assertEqual((first["stage"], first["worker"]), ("review", "auditor"))
        self.assertIsNone(self.task_of(first)["model"])
        result = self.rt.advance(first["task_id"], "of-demo-auditor", to="end", outputs="reviewed")
        self.assertEqual(result["result"], "run_complete")
        self.fake.finish(first["task_id"])
        self.rt.task_completed(first["task_id"])
        found = self.assignments(run_id)
        self.assertEqual([(a["stage"], a["worker"]) for a in found], [("review", "auditor")])
        self.assertEqual(self.run_row(run_id)["status"], "done")

    def test_only_the_target_workers_tasks_get_the_model(self):
        run_id = self.rt.fire("demo", "tune")
        first = self.assignments(run_id)[0]
        self.assertEqual(self.rt.advance(first["task_id"], "of-demo-lead", to="review")["result"], "handoff")
        self.fake.finish(first["task_id"])
        self.rt.task_completed(first["task_id"])
        models = [(a["worker"], self.task_of(a)["model"]) for a in self.assignments(run_id)]
        self.assertEqual(models, [("lead", "other-model"), ("auditor", None)])

    def test_a_requeued_task_keeps_the_model(self):
        run_id = self.rt.fire("demo", "tune")
        first = self.assignments(run_id)[0]
        self.fake.finish(first["task_id"])
        self.rt.task_completed(first["task_id"])
        found = self.assignments(run_id)
        self.assertEqual([(a["worker"], a["attempt"], a["state"]) for a in found],
                         [("lead", 1, "abandoned"), ("lead", 2, "active")])
        self.assertEqual(self.task_of(found[1])["model"], "other-model")

    def test_fire_skips_while_a_run_of_the_automation_is_open(self):
        first = self.rt.fire("demo", "sweep")
        with self.assertRaises(RunError) as caught:
            self.rt.fire("demo", "sweep")
        self.assertEqual((caught.exception.code, caught.exception.run, caught.exception.status),
                         ("automation_active", first, "running"))
        self.assertEqual(self.runs_of("sweep"), [first])

    def test_fire_skips_while_the_last_run_is_paused_and_starts_after_cancel(self):
        first = self.rt.fire("demo", "sweep")
        with self.store.tx() as c:
            self.rt._pause(c, first, "model server down")
        with self.assertRaises(RunError) as caught:
            self.rt.fire("demo", "sweep")
        self.assertEqual((caught.exception.code, caught.exception.run, caught.exception.status),
                         ("automation_active", first, "paused"))
        self.rt.cancel(first)
        second = self.rt.fire("demo", "sweep")
        self.assertNotEqual(second, first)
        self.assertEqual(sorted(self.runs_of("sweep")), sorted([first, second]))

    def test_another_automation_and_a_hand_started_run_do_not_block(self):
        self.rt.fire("demo", "audit")
        self.rt.start_run("demo", "by hand")
        run_id = self.rt.fire("demo", "sweep")
        self.assertEqual(self.run_row(run_id)["automation"], "sweep")

    def test_a_stray_key_error_is_not_reported_as_an_unknown_automation(self):
        import automations
        original = automations.launch
        automations.launch = lambda *a, **k: {}["boom"]
        try:
            with self.assertRaises(KeyError):
                self.rt.fire("demo", "sweep")
        finally:
            automations.launch = original

    def test_fire_unknown_automation_and_factory(self):
        with self.assertRaises(RunError) as caught:
            self.rt.fire("demo", "nope")
        self.assertEqual(caught.exception.code, "unknown_automation")
        with self.assertRaises(RunError) as caught:
            self.rt.fire("nowhere", "sweep")
        self.assertEqual(caught.exception.code, "unknown_factory")
        with self.store.read() as c:
            self.assertEqual(rows(c, "SELECT * FROM runs"), [])

    def test_start_run_with_an_unknown_worker(self):
        with self.assertRaises(RunError) as caught:
            self.rt.start_run("demo", "x", worker="nobody")
        self.assertEqual(caught.exception.code, "unknown_worker")
        with self.assertRaises(RunError) as caught:
            self.rt.start_run("demo", "x", "review", worker="auditor")
        self.assertEqual(caught.exception.code, "unknown_stage")
        with self.store.read() as c:
            self.assertEqual(rows(c, "SELECT * FROM runs"), [])
        runs_dir = Path(self.rt.settings["workspaces_root"]) / "runs"
        self.assertEqual(list(runs_dir.iterdir()) if runs_dir.exists() else [], [])

    def test_start_run_model_without_model_worker_is_refused_before_anything_is_written(self):
        with self.assertRaises(ValueError) as caught:
            self.rt.start_run("demo", "x", model="other-model")
        self.assertEqual(str(caught.exception), "model needs model_worker")
        with self.store.read() as c:
            self.assertEqual(rows(c, "SELECT * FROM runs"), [])
        runs_dir = Path(self.rt.settings["workspaces_root"]) / "runs"
        self.assertEqual(list(runs_dir.iterdir()) if runs_dir.exists() else [], [])

    def test_skipped_firings_are_recorded_on_the_run_that_blocked_them(self):
        import re
        import time
        first = self.rt.fire("demo", "sweep")
        for _ in range(2):
            with self.assertRaises(RunError) as caught:
                self.rt.fire("demo", "sweep")
            self.assertEqual((caught.exception.code, caught.exception.run), ("automation_active", first))
        with self.store.read() as c:
            events = rows(c, "SELECT * FROM events WHERE kind='firing_skipped' ORDER BY id")
        self.assertEqual([(e["run_id"], json.loads(e["detail"])) for e in events],
                         [(first, {"automation": "sweep"})] * 2)
        d = self.rt.describe(first)[0]
        self.assertEqual(d["skipped_firings"], 2)
        self.assertRegex(d["last_skipped_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(d["last_skipped_at"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(events[-1]["at"])))
        self.assertEqual(self.rt.describe()[0]["skipped_firings"], 2)

    def test_a_run_nobody_skipped_against_has_no_skipped_firings(self):
        fired = self.rt.fire("demo", "sweep")
        by_hand = self.rt.start_run("demo", "by hand")
        for run_id in (fired, by_hand):
            d = self.rt.describe(run_id)[0]
            self.assertEqual((d["skipped_firings"], d["last_skipped_at"]), (0, ""))

    def test_describe_names_the_automation(self):
        fired = self.rt.fire("demo", "sweep")
        by_hand = self.rt.start_run("demo", "by hand")
        self.assertEqual(self.rt.describe(fired)[0]["automation"], "sweep")
        self.assertEqual(self.rt.describe(by_hand)[0]["automation"], "")


class FireEmpty(TmpDirMixin, unittest.TestCase):
    def test_fire_an_automation_with_no_body(self):
        root = make_tree(self.tmp, fire_files({"automations/blank/automation.md": fire_automation("", "  \n")}))
        _, fake, store, settings = apply_tree(self, root, FIRE_SETTINGS, allow_unenforced=True)
        with self.assertRaises(RunError) as caught:
            Runtime(store, fake, settings).fire("demo", "blank")
        self.assertEqual(caught.exception.code, "empty_automation")
        with store.read() as c:
            self.assertEqual(rows(c, "SELECT * FROM runs"), [])


if __name__ == "__main__":
    unittest.main()
