import json
import os
import unittest
from unittest import mock

import paths
import tools
from helpers import TmpDirMixin, apply_tree, make_tree
from runtime import Runtime

F = "of-demo-foreman"
LINEAR = ('schemaVersion: "0.1"\nname: demo\nrepositories:\n  - owner: acme\n    name: app\n'
          "workerDefaults:\n  model: m1\nblueprint:\n  worker: foreman\n  start: {to: one}\n  stages:\n"
          "    one: {worker: foreman, prompt: do one, outputs: a result, to: two}\n"
          "    two: {worker: foreman, prompt: do two, to: end}\n")


def env(task="t1", profile=F):
    values = {"HERMES_KANBAN_TASK": task, "HERMES_PROFILE": profile}
    return mock.patch.dict(os.environ, {k: v for k, v in values.items() if v is not None})


class Tools(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for k in ("HERMES_KANBAN_TASK", "HERMES_PROFILE"):
            saved = os.environ.pop(k, None)
            if saved is not None:
                self.addCleanup(os.environ.__setitem__, k, saved)
        _, self.fake, self.store, settings = apply_tree(self, make_tree(self.tmp, {"factory.yaml": LINEAR}))
        self.rt = Runtime(self.store, self.fake, settings)
        self.run_id = self.rt.start_run("demo", "build it")

    def call(self, name, args=None):
        return json.loads(tools.handle(name, args, self.rt))

    def test_status_uses_task_and_profile_from_environment(self):
        with env():
            s = self.call("factory_status", {})
        self.assertEqual((s["mode"], s["run"], s["stage"]["name"]), ("work", self.run_id, "one"))

    def test_no_task_in_environment_is_not_in_run(self):
        for args in ({}, None):
            r = self.call("factory_status", args)
            self.assertEqual((r["result"], r["error"]), ("rejected", "not_in_run"))
        with env(task=None):
            self.assertEqual(self.call("factory_advance", {"to": "two"})["error"], "not_in_run")
        with env(profile="someone-else"):
            self.assertEqual(self.call("factory_status")["error"], "wrong_worker")

    def test_advance_passes_arguments_through(self):
        with env():
            r = self.call("factory_advance", {"outputs": "the result", "to": "two", "reason": "done",
                                              "gates": {}})
        self.assertEqual((r["result"], r["status"]["stage"]["name"]), ("continue", "two"))
        self.assertEqual(r["status"]["history"][0]["outputs"], "the result")
        seen = {}

        class Recorder:
            def advance(self, task_id, profile, **kw):
                seen.update(task_id=task_id, profile=profile, **kw)
                return {"result": "ok"}

            def open_gate(self, task_id, profile, gate, question):
                seen.update(gate=gate, question=question)
                return {"result": "ok"}

        gates = {"g": {"holds": False, "reason": "no"}}
        with env():
            tools.handle("factory_advance", {"outputs": "o", "to": "x", "reason": "r", "gates": gates}, Recorder())
            tools.handle("factory_gate", {"gate": "g", "question": "q?"}, Recorder())
        self.assertEqual(seen, {"task_id": "t1", "profile": F, "outputs": "o", "to": "x", "reason": "r",
                                "gates": gates, "gate": "g", "question": "q?"})

    def test_structured_outputs_are_passed_as_text(self):
        seen = {}

        class Recorder:
            def advance(self, task_id, profile, **kw):
                seen.update(kw)
                return {"result": "ok"}

        with env():
            tools.handle("factory_advance", {"outputs": {"a": 1}}, Recorder())
        self.assertEqual(seen["outputs"], '{"a": 1}')

    def test_handler_never_raises(self):
        class Broken:
            def status(self, task_id, profile):
                raise RuntimeError("boom")

        with env():
            r = json.loads(tools.handle("factory_status", {}, Broken()))
        self.assertEqual((r["result"], r["error"]), ("rejected", "internal"))
        self.assertIn("boom", r["message"])
        log = (paths.home() / "plugin.log").read_text(encoding="utf-8")
        self.assertIn("RuntimeError: boom", log)
        self.assertIn("factory_status", log)
        with mock.patch("runtime.default_runtime", side_effect=ValueError("bad settings")):
            r = json.loads(tools.handle("factory_status", {}))
        self.assertEqual(r["error"], "internal")

    def test_register_registers_four_tools_in_the_toolset(self):
        calls = []

        class Ctx:
            def register_tool(self, **kw):
                calls.append(kw)

        tools.register(Ctx())
        self.assertEqual([c["name"] for c in calls], ["factory_status", "factory_advance", "factory_gate", "factory_spawn"])
        for c in calls:
            self.assertEqual(c["toolset"], "open_factory")
            self.assertEqual(c["schema"]["name"], c["name"])
            self.assertEqual(c["description"], c["schema"]["description"])
            self.assertNotIn("task_id", c["schema"]["parameters"]["properties"])
        self.assertEqual(tools.TOOLSET, "open_factory")
        self.assertEqual(tools.SCHEMAS["factory_gate"]["parameters"]["required"], ["gate"])
        with env(), mock.patch("runtime.default_runtime", return_value=self.rt):
            s = json.loads(calls[0]["handler"]({}, task_id="hermes-own", session_id="s"))
        self.assertEqual((s["mode"], s["run"]), ("work", self.run_id))


if __name__ == "__main__":
    unittest.main()
