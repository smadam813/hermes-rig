import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import hooks
import paths
import prompts
from helpers import MINIMAL_FACTORY, TmpDirMixin, apply_tree, make_tree, plugin_env
from runtime import Runtime
from store import one

F = "of-demo-foreman"
A = "of-demo-a"
WORKER = "---\nworkerRole: custom\n---\nYou help.\n"
HANDOFF = ("blueprint:\n  worker: foreman\n  start: {to: one}\n  stages:\n"
           "    one: {worker: foreman, prompt: p, outputs: a result, to: two}\n"
           "    two: {worker: a, prompt: p, to: end}\n")
HOOK_KW = dict(board="of-demo", run_id=1, assignee=F, profile_name=F, telemetry_schema_version="v")


class Hooks(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        saved = os.environ.pop("HERMES_KANBAN_TASK", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "HERMES_KANBAN_TASK", saved)

    def start(self):
        root = make_tree(self.tmp, {"workers/a/worker.md": WORKER, "factory.yaml": MINIMAL_FACTORY + HANDOFF})
        _, self.fake, self.store, settings = apply_tree(self, root)
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run("demo", "build it")
        patcher = mock.patch("runtime.default_runtime", return_value=self.rt)
        patcher.start()
        self.addCleanup(patcher.stop)

    def log(self):
        path = paths.home() / "plugin.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def test_completed_hook_drives_the_handoff(self):
        self.start()
        self.rt.advance("t1", F, to="two", outputs="x")
        self.fake.finish("t1", "s")
        hooks.on_completed(task_id="t1", summary="s", **HOOK_KW)
        self.assertEqual(list(self.fake.tasks), ["t1", "t2"])
        self.assertEqual(self.fake.tasks["t2"]["assignee"], A)
        self.assertEqual(self.log(), "")

    def test_blocked_hook_pauses_the_run(self):
        self.start()
        self.fake.block("of-demo", "t1", "stuck")
        hooks.on_blocked(task_id="t1", reason="stuck", **HOOK_KW)
        with self.store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", self.run_id)
        self.assertEqual((run["status"], run["pause_reason"]), ("paused", "task t1 was blocked: stuck"))

    def test_hooks_ignore_unknown_tasks_and_missing_store(self):
        self.start()
        hooks.on_completed(task_id="nope", summary="s", **HOOK_KW)
        hooks.on_blocked(task_id="nope", reason="r", **HOOK_KW)
        hooks.on_completed()
        self.assertEqual(list(self.fake.tasks), ["t1"])
        self.assertEqual(self.log(), "")
        with tempfile.TemporaryDirectory() as fresh, plugin_env(Path(fresh) / "home", Path(fresh)), \
                mock.patch("runtime.default_runtime", side_effect=AssertionError("store opened")):
            hooks.on_completed(task_id="t1", summary="s", **HOOK_KW)
            hooks.on_blocked(task_id="t1", reason="r", **HOOK_KW)
            hooks.on_tick()
            self.assertEqual(hooks.prompt_section({}), "")
            self.assertFalse(paths.db_path().exists())
            self.assertFalse((paths.home() / "plugin.log").exists())

    def test_hook_swallows_errors_and_logs(self):
        self.start()
        broken = mock.Mock()
        broken.task_completed.side_effect = RuntimeError("completed exploded")
        broken.task_blocked.side_effect = RuntimeError("blocked exploded")
        with mock.patch("runtime.default_runtime", return_value=broken):
            hooks.on_completed(task_id="t1", summary="s", **HOOK_KW)
            hooks.on_blocked(task_id="t1", reason="r", **HOOK_KW)
        log = self.log()
        self.assertIn("RuntimeError: completed exploded", log)
        self.assertIn("RuntimeError: blocked exploded", log)
        self.assertIn("kanban_task_completed t1", log)

    def test_prompt_section_only_inside_a_run(self):
        self.start()
        info = {"profile_name": F, "platform": "cli"}
        self.assertEqual(hooks.prompt_section(info), "")
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t99"}):
            self.assertEqual(hooks.prompt_section(info), "")
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t1"}):
            self.assertEqual(hooks.prompt_section(info), prompts.SECTION)
        self.assertLessEqual(len(prompts.SECTION), 4000)
        self.assertTrue(prompts.SECTION.startswith("You are working inside an Open Factory run."))

    def test_prompt_section_reads_while_another_process_writes(self):
        self.start()
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t1"}), self.store.tx():   # a writer holds the lock
            started = time.monotonic()
            self.assertEqual(hooks.prompt_section({}), prompts.SECTION)
            self.assertLess(time.monotonic() - started, 5)

    def test_tick_runs_reconcile_at_most_once_per_interval(self):
        self.start()
        self.assertEqual(hooks.RECONCILE_EVERY, 60.0)
        with mock.patch.object(self.rt, "reconcile") as reconcile:
            hooks.on_tick()
            first = hooks._thread
            hooks.on_tick()
            first.join(5)
            self.assertIs(hooks._thread, first)
            hooks.on_tick()
        self.assertEqual(reconcile.call_count, 1)
        self.assertTrue(first.daemon)

    def test_tick_runs_again_after_the_interval(self):
        self.start()
        with mock.patch.object(self.rt, "reconcile") as reconcile:
            hooks.on_tick()
            hooks._thread.join(5)
            lock = paths.home() / "reconcile.lock"
            old = lock.stat().st_mtime - hooks.RECONCILE_EVERY - 1
            os.utime(lock, (old, old))
            hooks.on_tick()
            hooks._thread.join(5)
        self.assertEqual(reconcile.call_count, 2)

    def test_tick_logs_a_failing_reconcile(self):
        self.start()
        with mock.patch.object(self.rt, "reconcile", side_effect=RuntimeError("reconcile exploded")):
            hooks.on_tick()
            hooks._thread.join(5)
        self.assertIn("RuntimeError: reconcile exploded", self.log())

    def test_register(self):
        hooks_seen, sections = [], []

        class Ctx:
            def register_hook(self, name, callback):
                hooks_seen.append((name, callback))

            def register_system_prompt_section(self, section_id, callback):
                sections.append((section_id, callback))

        hooks.register(Ctx())
        self.assertEqual(hooks_seen, [("kanban_task_completed", hooks.on_completed),
                                      ("kanban_task_blocked", hooks.on_blocked),
                                      ("on_kanban_dispatch_tick", hooks.on_tick)])
        self.assertEqual(sections, [("open-factory.run", hooks.prompt_section)])


if __name__ == "__main__":
    unittest.main()
