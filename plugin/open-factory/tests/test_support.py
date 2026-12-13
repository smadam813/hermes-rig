import os
import unittest
from pathlib import Path

from automations import plan as plan_jobs
from blueprint import parse_blueprint
from helpers import EXAMPLES, MINIMAL_FACTORY, TmpDirMixin, make_tree
from loader import load_tree
from resolve import resolve
from support import classify, load_settings

LOCAL = {"model_map": {"default": "local-model"}}


class Support(TmpDirMixin, unittest.TestCase):
    def classify(self, files=None, settings=LOCAL, allow=False, root=None):
        tree = load_tree(root or make_tree(self.tmp, files))[0]
        jobs = plan_jobs(tree, "demo")[0]
        return classify(tree, parse_blueprint(tree)[0], resolve(tree)[0], settings=settings, allow_unenforced=allow,
                        scheduled=sorted({j.automation for j in jobs}))

    def test_model_mapped_warning_names_both_models(self):
        f = [x for x in self.classify() if x.code == "W_MODEL_MAPPED"]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0].severity, f[0].path), ("warning", "workers/foreman/worker.md"))
        self.assertIn("m1", f[0].message)
        self.assertIn("local-model", f[0].message)

    def test_explicit_mapping_wins_and_identity_is_silent(self):
        f = self.classify(settings={"model_map": {"m1": "other", "default": "local-model"}})
        self.assertIn("other", [x for x in f if x.code == "W_MODEL_MAPPED"][0].message)
        f = self.classify(settings={"model_map": {"m1": "m1"}})
        self.assertEqual([x for x in f if x.code.startswith(("W_MODEL", "E_MODEL"))], [])

    def test_unmapped_model_without_default_is_error(self):
        f = [x for x in self.classify(settings={}) if x.severity == "error"]
        self.assertEqual([(x.code, x.path) for x in f], [("E_MODEL_UNMAPPED", "workers/foreman/worker.md")])

    def test_harness_ignored_and_its_model_mapped(self):
        f = self.classify({"workers/w/worker.md": "---\nharness: {type: codex, model: gpt}\n---\nx\n"})
        self.assertIn(("W_HARNESS_IGNORED", "workers/w/worker.md"), [(x.code, x.path) for x in f])
        mapped = [x.message for x in f if x.code == "W_MODEL_MAPPED" and x.path == "workers/w/worker.md"]
        self.assertTrue(mapped and "gpt" in mapped[0])

    def test_deny_all_network_policy_refused_then_allowed_with_flag(self):
        files = {"factory.yaml": MINIMAL_FACTORY + "networkPolicy: {}\n"}
        f = self.classify(files)
        self.assertEqual([(x.code, x.path) for x in f if x.severity == "error"], [("E_NETWORK_POLICY", "factory.yaml")])
        f = self.classify(files, allow=True)
        self.assertEqual([x for x in f if x.severity == "error"], [])
        self.assertEqual([x.code for x in f if "NETWORK" in x.code], ["W_NETWORK_POLICY"])

    def test_null_network_policy_is_not_a_policy(self):
        f = self.classify({"workers/w/worker.md": "---\nnetworkPolicy: null\n---\nx\n"})
        self.assertEqual([x for x in f if "NETWORK" in x.code], [])

    def test_every_unsupported_feature_is_listed(self):
        factory = MINIMAL_FACTORY.replace("    name: app\n", "    name: app\n  - owner: acme\n    name: archive\n    deferred: true\n")
        factory += ("secrets: [GH_TOKEN]\nmcpServers: {tracker: {url: 'https://mcp.example'}}\n"
                    "integrations: [{type: slack}]\ncloudProviders: {aws: {roleArn: 'arn:aws:iam::1:role/x'}}\n")
        f = self.classify({
            "factory.yaml": factory,
            "runners/linux-box.yaml": "platform: {linux: {dockerImage: 'node:22'}}\n",
            "webhooks/deploys.yaml": "secretName: HOOK\n",
            "automations/on-issue/automation.md": "---\ntriggers: [{provider: github, event: issue_opened}]\n---\nGo.\n",
            "benchmarks/smoke/suite.yaml": "name: Smoke\nscopeMode: task\n",
        })
        self.assertEqual([x for x in f if x.severity == "error"], [])
        text = "\n".join(x.message for x in f if x.code == "W_NOT_ENFORCED")
        for item in ("linux-box", "GH_TOKEN", "tracker", "slack", "aws", "deploys", "on-issue", "github", "Smoke", "acme/archive"):
            self.assertIn(item, text)

    def test_schedule_trigger_is_honoured_not_warned(self):
        auto = "---\ntriggers: [{provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * *'}}]\n---\nGo.\n"
        f = self.classify({"automations/nightly/automation.md": auto})
        self.assertEqual([x for x in f if x.code == "W_NOT_ENFORCED"], [])
        self.assertIn("1 schedule automation", " ".join(x.message for x in f if x.code == "I_HONOURED"))

    def test_honoured_summary_counts(self):
        f = self.classify(root=EXAMPLES / "blueprint-human-gate")
        lines = [x.message for x in f if x.code == "I_HONOURED"]
        self.assertTrue(all(x.severity == "info" for x in f if x.code == "I_HONOURED"))
        self.assertIn("1 worker", lines[0])
        self.assertTrue(any("blueprint" in l and "2 stages" in l and "1 gate" in l for l in lines), lines)
        f = self.classify({"skills/a/SKILL.md": "x", "workers/foreman/skills/b/SKILL.md": "x",
                           "scorers/s/scorer.md": "---\nname: s\nscopeMode: task\n---\nr\n"})
        lines = " | ".join(x.message for x in f if x.code == "I_HONOURED")
        self.assertIn("2 skills", lines)
        self.assertIn("1 scorer", lines)
        self.assertNotIn("blueprint", lines)

    def test_load_settings_missing_file_is_empty(self):
        self.assertEqual(load_settings(self.tmp / "nope.yaml"), {})
        p = self.tmp / "s.yaml"
        p.write_text("model_map:\n  default: x\n")
        self.assertEqual(load_settings(p), {"model_map": {"default": "x"}})
        old = os.environ.get("OPEN_FACTORY_HOME")
        os.environ["OPEN_FACTORY_HOME"] = str(self.tmp)
        try:
            (self.tmp / "settings.yaml").write_text("model_map: {default: y}\n")
            self.assertEqual(load_settings(), {"model_map": {"default": "y"}})
        finally:
            if old is None:
                del os.environ["OPEN_FACTORY_HOME"]
            else:
                os.environ["OPEN_FACTORY_HOME"] = old
