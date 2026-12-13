import json
import unittest

from helpers import EXAMPLES_V1ALPHA1, MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree, run_cli
from loader import NotAFactory
from validate import validate_path

FOREMAN = "---\nworkerRole: foreman\n---\nx\n"


class ValidateCommand(TmpDirMixin, unittest.TestCase):
    def test_minimal_tree_ok(self):
        code, out, err = run_cli(["validate", str(make_tree(self.tmp))])
        self.assertEqual(code, 0, out + err)
        lines = out.strip().splitlines()
        self.assertEqual(lines[-1], "OK: demo can be applied.")
        self.assertIn("Not enforced (1)", lines)
        self.assertIn("Honoured", lines)
        self.assertNotIn("Refused", out)
        self.assertIn("  workers/foreman/worker.md: Worker 'foreman' asks for model 'm1'; this runtime uses 'local-model' instead.", lines)

    def test_errors_exit_1_and_are_grouped(self):
        code, out, _ = run_cli(["validate", str(make_tree(self.tmp, {"workers/zed/worker.md": FOREMAN}))])
        self.assertEqual(code, 1)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], "Refused (1)")
        self.assertTrue(lines[1].startswith("  workers/zed/worker.md: "), lines[1])
        self.assertTrue(lines[-1].startswith("FAILED: 1 problem"), lines[-1])
        self.assertLess(out.index("Refused"), out.index("Not enforced"))
        self.assertLess(out.index("Not enforced"), out.index("Honoured"))

    def test_finding_without_path_prints_message_only(self):
        code, out, _ = run_cli(["validate", str(make_tree(self.tmp, {"workers/foreman/worker.md": "---\n---\nx\n"}))])
        self.assertEqual(code, 1)
        self.assertIn("\n  Exactly one worker must declare workerRole: foreman; none does.\n", out)

    def test_not_a_factory_exits_2(self):
        some_file = self.tmp / "file.txt"
        some_file.write_text("x")
        empty_dir = self.tmp / "empty"
        empty_dir.mkdir()
        for p in (str(self.tmp / "missing"), str(some_file), str(empty_dir)):
            with self.subTest(p):
                code, out, err = run_cli(["validate", p])
                self.assertEqual(code, 2)
                self.assertEqual(err.strip(), f"Not a factory: {p} (no factory.yaml found)")
                self.assertNotIn("Traceback", err)
                self.assertEqual(out, "")
        with self.assertRaises(NotAFactory):
            validate_path(empty_dir, settings={})

    def test_json_output_shape(self):
        code, out, _ = run_cli(["validate", "--json", str(make_tree(self.tmp))])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(set(data), {"ok", "findings"})
        self.assertIs(data["ok"], True)
        self.assertTrue(data["findings"])
        for f in data["findings"]:
            self.assertEqual(set(f), {"severity", "code", "path", "message"})
        code, out, _ = run_cli(["validate", "--json", str(make_tree(self.tmp, {"workers/zed/worker.md": FOREMAN}))])
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_schema_errors_skip_resolution(self):
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + "bogus: 1\n"})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        self.assertEqual({f.code for f in v.findings}, {"E_SCHEMA"})
        self.assertIsNone(v.resolved)
        self.assertFalse(v.ok)

    def test_untranslated_warp_tree_is_one_clear_refusal(self):
        code, out, _ = run_cli(["validate", str(EXAMPLES_V1ALPHA1 / "blueprint-linear")])
        self.assertEqual(code, 1)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], "Refused (1)")
        self.assertIn("v1alpha1", lines[1])
        self.assertEqual(len(lines), 3)

    def test_unmapped_settings_file_problem_exits_2(self):
        code, out, err = run_cli(["validate", str(make_tree(self.tmp))], settings_text="model_map: [unclosed\n")
        self.assertEqual(code, 2)
        self.assertIn("settings", err)
        self.assertNotIn("Traceback", err)

    def test_allow_unenforced_flag(self):
        root = str(make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + "networkPolicy: {}\n"}))
        self.assertEqual(run_cli(["validate", root])[0], 1)
        self.assertEqual(run_cli(["validate", "--allow-unenforced", root])[0], 0)

    def test_all_examples_validate(self):
        settings = {"model_map": {"default": "local-model"}}
        for d in example_dirs():
            with self.subTest(d.name):
                v = validate_path(d, settings=settings, allow_unenforced=True)
                self.assertEqual([f for f in v.findings if f.severity == "error"], [])
                self.assertTrue(v.ok)
                self.assertIsNotNone(v.resolved)

    def test_examples_without_flag_fail_only_on_network_policy(self):
        for d in example_dirs():
            with self.subTest(d.name):
                v = validate_path(d, settings={"model_map": {"default": "m"}})
                self.assertLessEqual({f.code for f in v.findings if f.severity == "error"}, {"E_NETWORK_POLICY"})


class ReviewFixesCli(TmpDirMixin, unittest.TestCase):
    def test_bad_keys_and_aliases_never_traceback(self):
        for text in ("1: x\n", "x-a: &a [*a]\n"):
            with self.subTest(text):
                code, out, err = run_cli(["validate", str(make_tree(self.tmp, {"factory.yaml": text}))])
                self.assertEqual(code, 1)
                self.assertIn("factory.yaml", out)
                self.assertEqual(err, "")

    def test_symlinked_worker_fails_validation(self):
        root = make_tree(self.tmp)
        (root / "workers" / "dev").mkdir()
        (root / "workers" / "dev" / "worker.md").symlink_to(root / "workers" / "foreman" / "worker.md")
        code, out, _ = run_cli(["validate", str(root)])
        self.assertEqual(code, 1)
        self.assertIn("workers/dev/worker.md", out)

    def test_symlinked_factory_yaml_message(self):
        real = make_tree(self.tmp)
        other = make_tree(self.tmp, {"factory.yaml": None})
        (other / "factory.yaml").symlink_to(real / "factory.yaml")
        code, _, err = run_cli(["validate", str(other)])
        self.assertEqual(code, 2)
        self.assertIn("symlink", err)


class ScheduleFindings(TmpDirMixin, unittest.TestCase):
    @staticmethod
    def auto(cron: str, enabled: bool = True) -> str:
        return (f"---\n{'' if enabled else 'enabled: false' + chr(10)}triggers:\n"
                f"  - {{provider: schedule, event: cron_fired, schedule: {{cron: '{cron}'}}}}\n---\nGo.\n")

    def test_schedule_findings_are_part_of_validation(self):
        root = make_tree(self.tmp, {"automations/off/automation.md": self.auto("@daily", False),
                                    "automations/fast/automation.md": self.auto("@every 90s")})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        self.assertTrue(v.ok, [f.message for f in v.findings if f.severity == "error"])
        self.assertIn("I_AUTOMATION_DISABLED", [f.code for f in v.findings])
        self.assertTrue(any(f.code == "W_NOT_ENFORCED" and "cannot be expressed" in f.message for f in v.findings))

    def test_honoured_line_counts_only_automations_that_get_a_job(self):
        root = make_tree(self.tmp, {"automations/working/automation.md": self.auto("@daily"),
                                    "automations/off/automation.md": self.auto("@daily", False),
                                    "automations/fast/automation.md": self.auto("@every 90s")})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        honoured = [f.message for f in v.findings if f.code == "I_HONOURED"]
        self.assertIn("1 schedule automation: working", honoured)
        self.assertFalse(any("off" in m or "fast" in m for m in honoured), honoured)

    def test_no_honoured_schedule_line_when_no_automation_gets_a_job(self):
        root = make_tree(self.tmp, {"automations/off/automation.md": self.auto("@daily", False)})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        self.assertFalse(any("schedule automation" in f.message for f in v.findings if f.code == "I_HONOURED"))

    def test_automations_sharing_a_script_fail_validation(self):
        named = lambda cron, n: self.auto(cron).replace("{cron:", "{name: " + n + ", cron:")
        root = make_tree(self.tmp, {"automations/Night Run/automation.md": named("@daily", "a"),
                                    "automations/night-run/automation.md": named("@hourly", "b")})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        self.assertFalse(v.ok)
        self.assertIn("E_SCHEDULE_JOB_NAME", [f.code for f in v.findings])

    def test_clashing_job_names_fail_validation(self):
        root = make_tree(self.tmp, {"automations/Night Run/automation.md": self.auto("@daily"),
                                    "automations/night-run/automation.md": self.auto("@hourly")})
        v = validate_path(root, settings={"model_map": {"default": "m"}})
        self.assertFalse(v.ok)
        self.assertIn("E_SCHEDULE_JOB_NAME", [f.code for f in v.findings])
