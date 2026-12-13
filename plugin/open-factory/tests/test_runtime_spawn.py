import unittest

from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree
from runtime import Runtime
from store import one, rows

WORKER = "---\nworkerRole: custom\n---\nYou help.\n"
PEER = "---\nworkerRole: custom\nspawnableBy: [helper]\n---\nYou help.\n"
LOCKED = "---\nworkerRole: custom\nspawnableBy: []\n---\nYou help.\n"
BLUEPRINT = "blueprint:\n  worker: foreman\n  start: {to: one}\n  stages:\n    one: {worker: foreman, prompt: p, to: end}\n"


class Spawn(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.setup_factory()

    def setup_factory(self, factory=MINIMAL_FACTORY, plain=False):
        files = {"factory.yaml": factory, "workers/helper/worker.md": WORKER}
        if not plain:   # spawnableBy is not allowed beside a blueprint
            files.update({"workers/locked/worker.md": LOCKED, "workers/peer/worker.md": PEER})
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, files))
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run("demo", "build it")
        self.foreman_task = "t1"

    def spawn_as_foreman(self, worker, prompt="do the thing"):
        return self.rt.spawn(self.foreman_task, "of-demo-foreman", worker, prompt)

    def test_foreman_spawns_a_default_worker(self):
        r = self.spawn_as_foreman("helper", "research the thing " * 5)
        self.assertEqual((r["result"], r["worker"]), ("spawned", "helper"))
        self.assertEqual(list(self.fake.tasks), ["t1", r["task"]])
        child = self.fake.tasks[r["task"]]
        self.assertEqual(child["assignee"], "of-demo-helper")
        self.assertEqual(child["key"], f"of:{self.run_id}:2")
        self.assertTrue(child["title"].startswith(f"{self.run_id} · helper: research the thing"))
        self.assertEqual(len(child["title"]), len(f"{self.run_id} · helper: ") + 50)
        self.assertIn("## Request\n\nbuild it", child["body"])
        self.assertIn("## Your task\n\nresearch the thing", child["body"])
        self.assertIn(("link", self.fake.calls[-1][1], r["task"], "t1"), self.fake.calls)
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", r["task"])
        self.assertEqual((a["kind"], a["state"], a["worker"]), ("spawn", "active", "helper"))

    def test_spawn_permissions(self):
        self.assertEqual(self.spawn_as_foreman("locked")["error"], "not_spawnable")
        self.assertEqual(self.spawn_as_foreman("peer")["error"], "not_spawnable")
        self.assertEqual(self.spawn_as_foreman("foreman")["error"], "not_spawnable")
        helper_task = self.spawn_as_foreman("helper")["task"]
        self.assertEqual(self.rt.spawn(helper_task, "of-demo-helper", "peer", "go")["result"], "spawned")
        self.assertEqual(self.rt.spawn(helper_task, "of-demo-helper", "helper", "go")["error"], "not_spawnable")
        self.assertEqual(self.rt.spawn(helper_task, "of-demo-helper", "locked", "go")["error"], "not_spawnable")

    def test_unknown_worker_lists_allowed_ones(self):
        r = self.spawn_as_foreman("nobody")
        self.assertEqual(r["error"], "unknown_worker")
        self.assertIn("`helper`", r["message"])
        self.assertNotIn("`locked`", r["message"])
        self.assertEqual(len(self.fake.tasks), 1)

    def test_empty_prompt_is_refused(self):
        self.assertEqual(self.spawn_as_foreman("helper", "  ")["error"], "prompt_required")
        self.assertEqual(len(self.fake.tasks), 1)

    def test_spawn_is_refused_when_the_factory_has_a_blueprint(self):
        self.setup_factory(MINIMAL_FACTORY + BLUEPRINT, plain=True)
        r = self.spawn_as_foreman("helper")
        self.assertEqual((r["result"], r["error"]), ("rejected", "has_blueprint"))
        self.assertEqual(len(self.fake.tasks), 1)

    def test_single_task_completion_ends_the_run_and_spawned_completion_does_not(self):
        child = self.spawn_as_foreman("helper")["task"]
        self.rt.task_completed(child, "helped")
        with self.store.tx() as c:
            self.assertEqual(one(c, "SELECT status FROM runs WHERE id=?", self.run_id)["status"], "running")
        self.rt.task_completed(self.foreman_task, "all done")
        with self.store.tx() as c:
            self.assertEqual(one(c, "SELECT status FROM runs WHERE id=?", self.run_id)["status"], "done")
            states = {r["kind"]: r["state"] for r in rows(c, "SELECT * FROM assignments WHERE run_id=?", self.run_id)}
        self.assertEqual(states, {"single": "finished", "spawn": "finished"})

    def test_status_for_single_lists_spawnable_workers(self):
        s = self.rt.status(self.foreman_task, "of-demo-foreman")
        self.assertEqual((s["mode"], s["can_spawn"]), ("single", ["helper"]))
        child = self.spawn_as_foreman("helper")["task"]
        s = self.rt.status(child, "of-demo-helper")
        self.assertEqual((s["mode"], s["can_spawn"]), ("single", ["peer"]))

    def test_a_task_outside_a_run_cannot_spawn(self):
        self.assertEqual(self.rt.spawn("nope", "of-demo-foreman", "helper", "go")["error"], "not_in_run")


if __name__ == "__main__":
    unittest.main()
