import unittest

from blueprint import parse_blueprint
from helpers import MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from invariants import check_other
from loader import load_tree

BLUEPRINT = "blueprint:\n  worker: foreman\n  start: {to: a}\n  stages:\n    a: {worker: foreman, prompt: p, to: end}\n"
LABELS = "labels: [{value: good, score: 1}, {value: bad, score: 0}]\npassingScore: 0.5\n"


def scorer(front: str, body: str = "Rubric.\n") -> str:
    return f"---\n{front}---\n{body}"


def suite(front: str) -> str:
    return front


TASK = "title: T\nprompt: p\nsuccessCriteria: c\n"


class OtherRules(TmpDirMixin, unittest.TestCase):
    def codes(self, files, blueprint=False):
        if blueprint:
            files = {"factory.yaml": MINIMAL_FACTORY + BLUEPRINT, **files}
        tree = load_tree(make_tree(self.tmp, files))[0]
        return [(f.code, f.path) for f in check_other(tree, parse_blueprint(tree)[0])]

    def test_minimal_tree_has_no_findings(self):
        self.assertEqual(self.codes({}), [])

    def test_runner_platform(self):
        bad = {
            "default os without linux image": "platform: {arch: aarch64}\n",
            "no platform at all": "description: d\n",
            "linux with mac": "platform: {os: linux, linux: {dockerImage: x}, mac: {version: '15'}}\n",
            "mac with linux": "platform: {os: macos, linux: {dockerImage: x}}\n",
            "windows with mac": "platform: {os: windows, mac: {version: '15'}}\n",
        }
        for label, text in bad.items():
            with self.subTest(label):
                self.assertEqual(self.codes({"runners/r.yaml": text}), [("E_RUNNER_PLATFORM", "runners/r.yaml")])
        good = ["platform: {linux: {dockerImage: x}}\n", "platform: {os: macos, mac: {version: '15'}}\n",
                "platform: {os: windows}\n"]
        for text in good:
            with self.subTest(text):
                self.assertEqual(self.codes({"runners/r.yaml": text}), [])

    def test_webhook_signature(self):
        self.assertEqual(self.codes({"webhooks/h.yaml": "secretName: S\nauthMode: signature\n"}),
                         [("E_WEBHOOK_SIGNATURE", "webhooks/h.yaml")])
        self.assertEqual(self.codes({"webhooks/h.yaml": "secretName: S\nsignatureScheme: hmac-sha256\n"}),
                         [("E_WEBHOOK_SIGNATURE", "webhooks/h.yaml")])
        self.assertEqual(self.codes({"webhooks/h.yaml": "secretName: S\nauthMode: signature\nsignatureScheme: hmac\n"}), [])

    def test_webhook_header(self):
        for header in ("Bad Header", "X:Y", "authorization", "Proxy-Authorization", "COOKIE", "Set-Cookie"):
            with self.subTest(header):
                self.assertEqual(self.codes({"webhooks/h.yaml": f"secretName: S\ndeliveryIdHeader: '{header}'\n"}),
                                 [("E_WEBHOOK_HEADER", "webhooks/h.yaml")])
        self.assertEqual(self.codes({"webhooks/h.yaml": "secretName: S\ndeliveryIdHeader: X-Delivery-Id\n"}), [])

    def test_scorer_body(self):
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nscopeMode: task\n" + LABELS, " \n\n")}),
                         [("E_SCORER_BODY", "scorers/s/scorer.md")])

    def test_scorer_target(self):
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\n" + LABELS)}),
                         [("E_SCORER_TARGET", "scorers/s/scorer.md")])
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nworkers: [foreman]\nscopeMode: task\n" + LABELS)}),
                         [("E_SCORER_TARGET", "scorers/s/scorer.md")])

    def test_scorer_target_unknown(self):
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nworkers: [ghost]\n" + LABELS)}),
                         [("E_SCORER_TARGET_UNKNOWN", "scorers/s/scorer.md")])
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nstages: [a]\n" + LABELS)}),
                         [("E_SCORER_TARGET_UNKNOWN", "scorers/s/scorer.md")])
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nstages: [zz]\n" + LABELS)}, blueprint=True),
                         [("E_SCORER_TARGET_UNKNOWN", "scorers/s/scorer.md")])
        self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nstages: [a]\n" + LABELS)}, blueprint=True), [])

    def test_scorer_name_dup(self):
        same = scorer("name: Same\nscopeMode: task\n" + LABELS)
        self.assertEqual(self.codes({"scorers/a/scorer.md": same, "scorers/b/scorer.md": same}),
                         [("E_SCORER_NAME_DUP", "scorers/b/scorer.md")])

    def test_scorer_labels(self):
        cases = {
            "one label": "labels: [{value: good, score: 1}]\npassingScore: 0.5\n",
            "duplicate value": "labels: [{value: x, score: 1}, {value: x, score: 0}]\npassingScore: 0.5\n",
            "none passing": "labels: [{value: a, score: 0.1}, {value: b, score: 0.2}]\npassingScore: 0.5\n",
            "none failing": "labels: [{value: a, score: 0.5}, {value: b, score: 1}]\npassingScore: 0.5\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.assertEqual(self.codes({"scorers/s/scorer.md": scorer("name: s\nscopeMode: task\n" + text)}),
                                 [("E_SCORER_LABELS", "scorers/s/scorer.md")])

    def test_suite_target(self):
        P = "benchmarks/s/suite.yaml"
        base = {"benchmarks/s/tasks/t.yaml": TASK}
        self.assertEqual(self.codes({**base, P: "name: S\ntasks: [t]\n"}), [("E_SUITE_TARGET", P)])
        self.assertEqual(self.codes({**base, P: "name: S\nworker: foreman\nscopeMode: task\ntasks: [t]\n"}), [("E_SUITE_TARGET", P)])
        self.assertEqual(self.codes({**base, P: "name: S\nworker: ghost\ntasks: [t]\n"}), [("E_SUITE_TARGET", P)])
        self.assertEqual(self.codes({**base, P: "name: S\nstage: a\ntasks: [t]\n"}), [("E_SUITE_TARGET", P)])
        self.assertEqual(self.codes({**base, P: "name: S\nstage: a\ntasks: [t]\n"}, blueprint=True), [])

    def test_suite_name_dup(self):
        files = {"benchmarks/a/suite.yaml": "name: S\nscopeMode: task\n", "benchmarks/b/suite.yaml": "name: S\nscopeMode: task\n"}
        self.assertEqual(self.codes(files), [("E_SUITE_NAME_DUP", "benchmarks/b/suite.yaml")])

    def test_suite_tasks(self):
        P = "benchmarks/s/suite.yaml"
        self.assertEqual(self.codes({P: "name: S\nscopeMode: task\ntasks: [missing]\n"}), [("E_SUITE_TASKS", P)])
        self.assertEqual(self.codes({P: "name: S\nscopeMode: task\ntasks: []\n", "benchmarks/s/tasks/t.yaml": TASK}),
                         [("E_SUITE_TASKS", P)])
        self.assertEqual(self.codes({P: "name: S\nscopeMode: task\ntasks: [t, t]\n", "benchmarks/s/tasks/t.yaml": TASK}),
                         [("E_SUITE_TASKS", P)])

    def test_suite_config(self):
        P = "benchmarks/s/suite.yaml"
        dup = "name: S\nscopeMode: task\nconfigurations: [{name: c}, {name: c}]\n"
        self.assertEqual(self.codes({P: dup}), [("E_SUITE_CONFIG", P)])
        ghost = "name: S\nscopeMode: task\nconfigurations: [{name: c, workers: [{worker: ghost, model: m}]}]\n"
        self.assertEqual(self.codes({P: ghost}), [("E_SUITE_CONFIG", P)])

    def test_malformed_input_never_raises(self):
        self.codes({"runners/r.yaml": "platform: 3\n", "webhooks/h.yaml": "authMode: [1]\ndeliveryIdHeader: 5\n",
                    "scorers/s/scorer.md": scorer("labels: 4\npassingScore: x\nworkers: 3\n"),
                    "benchmarks/s/suite.yaml": "tasks: 5\nconfigurations: [1, {workers: 2}]\n"})

    def test_every_example_has_no_findings(self):
        for d in example_dirs():
            with self.subTest(d.name):
                tree = load_tree(d)[0]
                self.assertEqual(check_other(tree, parse_blueprint(tree)[0]), [])
