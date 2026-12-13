import unittest

from helpers import MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from loader import load_tree
from resolve import resolve, slug

SCHEDULE = "triggers: [{provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * *'}}]\n"


def worker(front: str = "", body: str = "Work.\n") -> str:
    return f"---\n{front}---\n{body}"


def defaults(text: str) -> str:
    """MINIMAL_FACTORY with workerDefaults replaced by text (already indented by two spaces)."""
    return MINIMAL_FACTORY.replace("workerDefaults:\n  model: m1\n", "workerDefaults:\n" + text)


class Resolve(TmpDirMixin, unittest.TestCase):
    def run_resolve(self, files):
        return resolve(load_tree(make_tree(self.tmp, files))[0])

    def test_slug(self):
        self.assertEqual(slug("Poteto Factory Foreman"), "poteto-factory-foreman")
        self.assertEqual(slug("--A__b  c--"), "a-b-c")
        self.assertEqual(slug("Ünïcode!"), "n-code")
        self.assertEqual(slug("***"), "")

    def test_profile_names(self):
        rf, findings = self.run_resolve({})
        self.assertEqual(findings, [])
        self.assertEqual(rf.name, "demo")
        self.assertEqual(rf.workers["foreman"].profile, "of-demo-foreman")
        self.assertEqual(rf.workers["foreman"].role, "foreman")
        self.assertEqual(rf.workers["foreman"].prompt, "You are the foreman.\n")

    def test_profile_collision(self):
        rf, findings = self.run_resolve({"workers/My Worker/worker.md": worker(), "workers/my-worker/worker.md": worker()})
        self.assertEqual([(f.code, f.path) for f in findings], [("E_PROFILE_COLLISION", "workers/my-worker/worker.md")])

    def test_profile_name_too_long(self):
        long = "w" * 70
        _, findings = self.run_resolve({f"workers/{long}/worker.md": worker()})
        self.assertEqual([(f.code, f.path) for f in findings], [("E_PROFILE_NAME", f"workers/{long}/worker.md")])
        _, findings = self.run_resolve({"workers/***/worker.md": worker()})
        self.assertEqual([(f.code, f.path) for f in findings], [("E_PROFILE_NAME", "workers/***/worker.md")])

    def test_worker_inherits_defaults(self):
        rf, _ = self.run_resolve({"factory.yaml": defaults("  model: m1\n  runner: box\n  secrets: [A]\n  mcpServers: {s: {url: 'https://x'}}\n")})
        e = rf.workers["foreman"].exec
        self.assertEqual((e.model, e.harness, e.runner, e.secrets, e.mcp_servers, e.network_policy, e.required_repos),
                         ("m1", None, "box", ["A"], {"s": {"url": "https://x"}}, None, []))

    def test_null_model_inherits_and_null_reasoning_clears(self):
        factory = defaults("  harness: {type: claude-code, model: opus, reasoningLevel: high, auth: {source: environment}}\n")
        rf, _ = self.run_resolve({"factory.yaml": factory,
                                  "workers/w/worker.md": worker("model: null\n"),
                                  "workers/r/worker.md": worker("harness: {reasoningLevel: null, auth: null}\n"),
                                  "workers/t/worker.md": worker("harness: {type: null, model: sonnet}\n")})
        self.assertEqual(rf.workers["w"].exec.harness,
                         {"type": "claude-code", "model": "opus", "reasoningLevel": "high", "auth": {"source": "environment"}})
        self.assertIsNone(rf.workers["w"].exec.model)
        self.assertEqual(rf.workers["r"].exec.harness, {"type": "claude-code", "model": "opus"})
        self.assertEqual(rf.workers["t"].exec.harness,
                         {"type": "claude-code", "model": "sonnet", "reasoningLevel": "high", "auth": {"source": "environment"}})

    def test_null_runner_and_network_policy_inherit(self):
        factory = defaults("  model: m1\n  runner: box\n") + "networkPolicy: {allowedHosts: [a.example]}\n"
        rf, _ = self.run_resolve({"factory.yaml": factory, "workers/w/worker.md": worker("runner: null\nnetworkPolicy: null\n"),
                                  "workers/d/worker.md": worker("networkPolicy: {}\n")})
        self.assertEqual(rf.workers["w"].exec.runner, "box")
        self.assertEqual(rf.workers["w"].exec.network_policy, {"allowedHosts": ["a.example"]})
        self.assertEqual(rf.workers["d"].exec.network_policy, {})

    def test_secrets_replace_and_empty_list_clears(self):
        factory = defaults("  model: m1\n  secrets: [A, B]\n")
        rf, _ = self.run_resolve({"factory.yaml": factory, "workers/w/worker.md": worker("secrets: [C]\n"),
                                  "workers/e/worker.md": worker("secrets: []\n")})
        self.assertEqual(rf.workers["foreman"].exec.secrets, ["A", "B"])
        self.assertEqual(rf.workers["w"].exec.secrets, ["C"])
        self.assertEqual(rf.workers["e"].exec.secrets, [])

    def test_mcp_servers_replace_not_merge(self):
        factory = defaults("  model: m1\n  mcpServers: {a: {url: 'https://a'}, b: {url: 'https://b'}}\n")
        rf, _ = self.run_resolve({"factory.yaml": factory, "workers/w/worker.md": worker("mcpServers: {c: {command: run}}\n"),
                                  "workers/e/worker.md": worker("mcpServers: {}\n")})
        self.assertEqual(rf.workers["w"].exec.mcp_servers, {"c": {"command": "run"}})
        self.assertEqual(rf.workers["e"].exec.mcp_servers, {})

    def test_lower_model_displaces_inherited_harness(self):
        factory = defaults("  harness: {type: codex, model: gpt}\n")
        rf, _ = self.run_resolve({"factory.yaml": factory, "workers/w/worker.md": worker("model: m2\n")})
        self.assertEqual((rf.workers["w"].exec.model, rf.workers["w"].exec.harness), ("m2", None))
        rf, _ = self.run_resolve({"workers/h/worker.md": worker("harness: {type: codex, model: gpt}\n")})
        self.assertEqual((rf.workers["h"].exec.model, rf.workers["h"].exec.harness), (None, {"type": "codex", "model": "gpt"}))
        rf, _ = self.run_resolve({"workers/r/worker.md": worker("harness: {reasoningLevel: high}\n")})
        self.assertEqual((rf.workers["r"].exec.model, rf.workers["r"].exec.harness),
                         (None, {"type": None, "model": "m1", "reasoningLevel": "high"}))

    def test_automation_required_repos_are_additive(self):
        factory = MINIMAL_FACTORY.replace("    name: app\n", "    name: app\n  - owner: acme\n    name: lib\n")
        rf, _ = self.run_resolve({"factory.yaml": factory,
                                  "workers/foreman/worker.md": worker("workerRole: foreman\nrequiredRepos: [{owner: acme, name: app}]\n"),
                                  "automations/a/automation.md": worker("requiredRepos: [{owner: acme, name: lib}]\nmodel: m9\n" + SCHEDULE)})
        e, front, body = rf.automations["a"]
        self.assertEqual(e.required_repos, [{"owner": "acme", "name": "app"}, {"owner": "acme", "name": "lib"}])
        self.assertEqual(e.model, "m9")
        self.assertEqual(rf.workers["foreman"].exec.required_repos, [{"owner": "acme", "name": "app"}])
        self.assertEqual(body, "Work.\n")
        self.assertIn("triggers", front)

    def test_automation_targets_named_worker(self):
        rf, _ = self.run_resolve({"workers/w/worker.md": worker("model: mw\nsecrets: [S]\n"),
                                  "automations/a/automation.md": worker("worker: w\n" + SCHEDULE)})
        e = rf.automations["a"][0]
        self.assertEqual((e.model, e.secrets), ("mw", ["S"]))

    def test_stage_targeted_automation_has_no_exec(self):
        factory = MINIMAL_FACTORY + "blueprint:\n  worker: foreman\n  start: {to: a}\n  stages:\n    a: {worker: foreman, prompt: p, to: end}\n"
        rf, _ = self.run_resolve({"factory.yaml": factory, "automations/a/automation.md": worker("stage: a\n" + SCHEDULE)})
        self.assertIsNone(rf.automations["a"][0])

    def test_scorer_does_not_inherit_worker_model(self):
        rf, _ = self.run_resolve({"scorers/s/scorer.md": "---\nname: s\nscopeMode: task\n---\nr\n"})
        self.assertIsNone(rf.scorer_exec["s"].model)
        rf, _ = self.run_resolve({"factory.yaml": MINIMAL_FACTORY + "scorerDefaults: {model: judge, secrets: [J]}\n",
                                  "scorers/s/scorer.md": "---\nname: s\nscopeMode: task\n---\nr\n",
                                  "scorers/t/scorer.md": "---\nname: t\nscopeMode: task\nmodel: own\nsecrets: []\n---\nr\n"})
        self.assertEqual((rf.scorer_exec["s"].model, rf.scorer_exec["s"].secrets), ("judge", ["J"]))
        self.assertEqual((rf.scorer_exec["t"].model, rf.scorer_exec["t"].secrets), ("own", []))

    def test_worker_skill_wins_over_shared_skill_of_same_name(self):
        rf, _ = self.run_resolve({"skills/review/SKILL.md": "shared", "skills/style/SKILL.md": "shared",
                                  "workers/foreman/skills/review/SKILL.md": "mine"})
        self.assertEqual(rf.workers["foreman"].skills,
                         [("review", "workers/foreman/skills/review"), ("style", "skills/style")])

    def test_spawnable_by(self):
        rf, _ = self.run_resolve({"workers/w/worker.md": worker("spawnableBy: [foreman]\n")})
        self.assertEqual(rf.workers["w"].spawnable_by, ["foreman"])
        self.assertIsNone(rf.workers["foreman"].spawnable_by)

    def test_every_example_resolves_clean(self):
        for d in example_dirs():
            with self.subTest(d.name):
                rf, findings = resolve(load_tree(d)[0])
                self.assertEqual(findings, [])
                for w in rf.workers.values():
                    self.assertTrue((w.exec.model is None) != (w.exec.harness is None), w.name)
