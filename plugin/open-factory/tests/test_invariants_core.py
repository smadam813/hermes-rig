import unittest

from helpers import MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from invariants import check_core, foreman_name
from loader import load_tree

W = "workers/foreman/worker.md"
BLUEPRINT = "blueprint:\n  worker: foreman\n  start: {to: a}\n  stages:\n    a: {worker: foreman, prompt: p, to: end}\n"


def worker(front: str = "", body: str = "Work.\n") -> str:
    return f"---\n{front}---\n{body}"


def automation(front: str) -> str:
    return f"---\n{front}---\nDo it.\n"


SCHEDULE = "triggers:\n  - {provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * *'}}\n"


class CoreRules(TmpDirMixin, unittest.TestCase):
    def codes(self, files):
        return [(f.code, f.path) for f in check_core(load_tree(make_tree(self.tmp, files))[0])]

    def test_minimal_tree_has_no_findings(self):
        self.assertEqual(self.codes({}), [])

    def test_no_workers(self):
        self.assertEqual(self.codes({W: None}), [("E_NO_WORKERS", "")])

    def test_no_foreman(self):
        self.assertEqual(self.codes({W: worker("workerRole: custom\n")}), [("E_FOREMAN_COUNT", "")])

    def test_two_foremen(self):
        self.assertEqual(self.codes({"workers/zed/worker.md": worker("workerRole: foreman\n")}),
                         [("E_FOREMAN_COUNT", "workers/zed/worker.md")])

    def test_runner_unknown_everywhere(self):
        self.assertEqual(self.codes({"workers/w/worker.md": worker("runner: missing\n")}),
                         [("E_RUNNER_UNKNOWN", "workers/w/worker.md")])
        self.assertEqual(self.codes({"factory.yaml": MINIMAL_FACTORY + "scorerDefaults: {runner: gone}\n"}),
                         [("E_RUNNER_UNKNOWN", "factory.yaml")])
        self.assertEqual(self.codes({"factory.yaml": MINIMAL_FACTORY.replace("model: m1", "model: m1\n  runner: gone")}),
                         [("E_RUNNER_UNKNOWN", "factory.yaml")])
        self.assertEqual(self.codes({"automations/a/automation.md": automation("runner: gone\n" + SCHEDULE)}),
                         [("E_RUNNER_UNKNOWN", "automations/a/automation.md")])
        self.assertEqual(self.codes({"scorers/s/scorer.md": "---\nname: s\nrunner: gone\n---\nr\n"}),
                         [("E_RUNNER_UNKNOWN", "scorers/s/scorer.md")])

    def test_runner_known_and_null_runner_ok(self):
        self.assertEqual(self.codes({"workers/w/worker.md": worker("runner: box\n"),
                                     "workers/v/worker.md": worker("runner: null\n"),
                                     "runners/box.yaml": "platform: {linux: {dockerImage: x}}\n"}), [])

    def test_spawnable_unknown(self):
        self.assertEqual(self.codes({"workers/w/worker.md": worker("spawnableBy: [foreman, ghost]\n")}),
                         [("E_SPAWNABLE_UNKNOWN", "workers/w/worker.md")])

    def test_spawnable_with_blueprint(self):
        self.assertEqual(self.codes({"factory.yaml": MINIMAL_FACTORY + BLUEPRINT,
                                     "workers/w/worker.md": worker("spawnableBy: []\n")}),
                         [("E_SPAWNABLE_WITH_BLUEPRINT", "workers/w/worker.md")])

    def test_repo_unknown(self):
        self.assertEqual(self.codes({"workers/w/worker.md": worker("requiredRepos: [{owner: acme, name: other}]\n")}),
                         [("E_REPO_UNKNOWN", "workers/w/worker.md")])
        self.assertEqual(self.codes({"automations/a/automation.md": automation(
            "requiredRepos: [{owner: nobody, name: app}]\n" + SCHEDULE)}),
                         [("E_REPO_UNKNOWN", "automations/a/automation.md")])
        self.assertEqual(self.codes({"workers/w/worker.md": worker("requiredRepos: [{owner: acme, name: app}]\n")}), [])

    def test_codeforge_required_on_repositories(self):
        factory = MINIMAL_FACTORY.replace("repositories:", "codeForges: [github, gitlab]\nrepositories:")
        self.assertEqual(self.codes({"factory.yaml": factory}), [("E_CODEFORGE_REQUIRED", "factory.yaml")])

    def test_codeforge_required_on_ambiguous_required_repo(self):
        factory = MINIMAL_FACTORY.replace(
            "repositories:\n  - owner: acme\n    name: app\n",
            "codeForges: [github, gitlab]\nrepositories:\n  - {owner: acme, name: app, codeForge: github}\n"
            "  - {owner: acme, name: app, codeForge: gitlab}\n")
        self.assertEqual(self.codes({"factory.yaml": factory,
                                     "workers/w/worker.md": worker("requiredRepos: [{owner: acme, name: app}]\n")}),
                         [("E_CODEFORGE_REQUIRED", "workers/w/worker.md")])
        self.assertEqual(self.codes({"factory.yaml": factory, "workers/w/worker.md": worker(
            "requiredRepos: [{owner: acme, name: app, codeForge: gitlab}]\n")}), [])

    def test_single_forge_is_inherited(self):
        factory = MINIMAL_FACTORY.replace("repositories:", "codeForges: [github]\nrepositories:")
        self.assertEqual(self.codes({"factory.yaml": factory, "workers/w/worker.md": worker(
            "requiredRepos: [{owner: acme, name: app, codeForge: github}]\n")}), [])

    def test_automation_worker_unknown(self):
        self.assertEqual(self.codes({"automations/a/automation.md": automation("worker: ghost\n" + SCHEDULE)}),
                         [("E_AUTOMATION_WORKER_UNKNOWN", "automations/a/automation.md")])

    def test_automation_stage_without_blueprint(self):
        self.assertEqual(self.codes({"automations/a/automation.md": automation("stage: a\n" + SCHEDULE)}),
                         [("E_AUTOMATION_STAGE_NO_BLUEPRINT", "automations/a/automation.md")])

    def test_automation_stage_with_overrides(self):
        self.assertEqual(self.codes({"factory.yaml": MINIMAL_FACTORY + BLUEPRINT,
                                     "automations/a/automation.md": automation("stage: a\nmodel: m2\n" + SCHEDULE)}),
                         [("E_AUTOMATION_STAGE_OVERRIDES", "automations/a/automation.md")])

    def test_schedule_cron_missing(self):
        self.assertEqual(self.codes({"automations/a/automation.md": automation(
            "triggers:\n  - {provider: schedule, event: cron_fired}\n")}),
                         [("E_SCHEDULE_CRON_MISSING", "automations/a/automation.md")])

    def test_schedule_on_other_trigger(self):
        self.assertEqual(self.codes({"automations/a/automation.md": automation(
            "triggers:\n  - {provider: github, event: issue_opened, schedule: {cron: '0 9 * * *'}}\n")}),
                         [("E_SCHEDULE_ON_OTHER_TRIGGER", "automations/a/automation.md")])

    def test_schedule_unnamed_twice(self):
        two = ("triggers:\n  - {provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * *'}}\n"
               "  - {provider: schedule, event: cron_fired, schedule: {cron: '0 17 * * *'}}\n")
        self.assertEqual(self.codes({"automations/a/automation.md": automation(two)}),
                         [("E_SCHEDULE_UNNAMED", "automations/a/automation.md")])
        named = two.replace("{cron: '0 17 * * *'}", "{cron: '0 17 * * *', name: evening}")
        self.assertEqual(self.codes({"automations/a/automation.md": automation(named)}), [])

    def test_wrongly_typed_fields_never_raise(self):
        self.codes({"factory.yaml": "schemaVersion: '0.1'\nname: x\nrepositories: 5\nworkerDefaults: [1]\nblueprint: 3\ncodeForges: x\n",
                    "workers/w/worker.md": worker("spawnableBy: 4\nrequiredRepos: [1, {owner: 2}]\nrunner: [x]\n"),
                    "automations/a/automation.md": automation("triggers: [1, {schedule: 3}]\nworker: [x]\n"),
                    "scorers/s/scorer.md": "---\nrunner: {}\n---\nr\n"})

    def test_every_example_has_no_findings(self):
        for d in example_dirs():
            with self.subTest(d.name):
                self.assertEqual(check_core(load_tree(d)[0]), [])

    def test_foreman_name(self):
        self.assertEqual(foreman_name(load_tree(make_tree(self.tmp))[0]), "foreman")
        self.assertIsNone(foreman_name(load_tree(make_tree(self.tmp, {"workers/b/worker.md": worker("workerRole: foreman\n")}))[0]))
