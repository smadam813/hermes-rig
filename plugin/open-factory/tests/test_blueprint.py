import os
import textwrap
import unittest

from blueprint import Edge, parse_blueprint
from helpers import EXAMPLES, MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from loader import load_tree

HELPER = "---\nworkerRole: custom\n---\nHelp.\n"


class Blueprints(TmpDirMixin, unittest.TestCase):
    def bp(self, yaml_text: str, files: dict | None = None, workers=("helper", "other")):
        overlay = {"factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(yaml_text), "  ")}
        overlay.update({f"workers/{w}/worker.md": HELPER for w in workers})
        overlay.update(files or {})
        self.root = make_tree(self.tmp, overlay)
        return parse_blueprint(load_tree(self.root)[0])

    def codes(self, yaml_text, files=None):
        return [(f.code, f.path) for f in self.bp(yaml_text, files)[1]]

    LINEAR = """
        worker: foreman
        start: {to: a}
        stages:
          a: {worker: foreman, prompt: do a, to: b}
          b: {worker: helper, prompt: do b, to: end}
    """

    def test_no_blueprint(self):
        self.assertEqual(parse_blueprint(load_tree(make_tree(self.tmp))[0]), (None, []))

    def test_linear_is_clean(self):
        bp, findings = self.bp(self.LINEAR)
        self.assertEqual(findings, [])
        self.assertEqual(bp.worker, "foreman")
        self.assertEqual(bp.start, [Edge("a", None)])
        self.assertEqual(list(bp.stages), ["a", "b"])
        self.assertEqual(bp.stages["b"].worker, "helper")
        self.assertEqual(bp.stages["b"].prompt, "do b")
        self.assertEqual(bp.stages["a"].scope, "")

    def test_human_gate_example_model(self):
        bp, findings = parse_blueprint(load_tree(EXAMPLES / "blueprint-human-gate")[0])
        self.assertEqual(findings, [])
        gated = [s for s in bp.stages.values() if s.gates]
        self.assertTrue(gated)
        self.assertTrue(all(s.worker for s in bp.stages.values()))
        gate = gated[0].gates[0]
        self.assertEqual(gate.name, "audience-choice")
        self.assertIsNone(gate.when)
        self.assertTrue(gate.prompt and gate.outputs)

    def test_string_to_is_one_unconditional_edge(self):
        bp, _ = self.bp(self.LINEAR)
        self.assertEqual(bp.stages["a"].edges, [Edge(to="b", when=None)])

    def test_conditional_edges_keep_declared_order(self):
        bp, findings = self.bp("""
            worker: foreman
            start: {to: a}
            stages:
              a:
                worker: foreman
                prompt: p
                to:
                  - {stage: end, when: done}
                  - {stage: b, when: more}
                  - {stage: a, when: again}
              b: {worker: foreman, prompt: p, to: end}
        """)
        self.assertEqual(findings, [])
        self.assertEqual(bp.stages["a"].edges, [Edge("end", "done"), Edge("b", "more"), Edge("a", "again")])

    NESTED = """
        worker: foreman
        start: {to: build}
        stages:
          build:
            worker: helper
            start: {to: code}
            stages:
              code: {worker: helper, prompt: write it, to: check}
              check: {worker: other, prompt: check it, to: end}
            to: end
    """

    def test_nested_scope_children_and_scope_names(self):
        bp, findings = self.bp(self.NESTED)
        self.assertEqual(findings, [])
        self.assertEqual(list(bp.stages), ["build", "code", "check"])
        build = bp.stages["build"]
        self.assertIsNone(build.prompt)
        self.assertEqual(build.children, ["code", "check"])
        self.assertEqual(build.start, [Edge("code", None)])
        self.assertEqual(bp.stages["code"].scope, "build")
        self.assertEqual(bp.stages["check"].scope, "build")
        self.assertEqual(bp.stages["code"].children, [])
        self.assertIsNone(bp.stages["code"].start)

    def test_stage_inherits_scope_worker(self):
        bp, findings = self.bp("""
            worker: foreman
            start: {to: build}
            stages:
              build:
                worker: helper
                start: {to: code}
                stages:
                  code: {prompt: write it, to: end}
                to: end
        """)
        self.assertEqual(bp.stages["code"].worker, "helper")
        self.assertEqual(findings, [])

    def test_unreachable_stage_is_allowed(self):
        bp, findings = self.bp(self.LINEAR.rstrip(" ") + "          orphan: {worker: foreman, prompt: p, to: end}\n")
        self.assertEqual(findings, [])
        self.assertIn("orphan", bp.stages)

    def test_prompt_file_is_read(self):
        bp, findings = self.bp(self.LINEAR.replace("prompt: do b", "prompt: {file: stages/b.md}"),
                               {"stages/b.md": "From\r\nfile\n"})
        self.assertEqual(findings, [])
        self.assertEqual(bp.stages["b"].prompt, "From\nfile\n")

    # --- one test per rule ---
    def test_worker_not_foreman(self):
        self.assertEqual(self.codes(self.LINEAR.replace("worker: foreman\n        start", "worker: helper\n        start")),
                         [("E_BP_WORKER_NOT_FOREMAN", "factory.yaml")])

    def test_stage_names(self):
        for bad in ("start", "end", "foreman", "a/b", "' '"):
            with self.subTest(bad):
                text = self.LINEAR.rstrip(" ") + f"          {bad}: {{worker: foreman, prompt: p, to: end}}\n"
                self.assertEqual(self.codes(text), [("E_BP_STAGE_NAME", "factory.yaml")])
        # the same name in a nested scope and the root scope
        dup = self.NESTED.replace("check: {worker: other, prompt: check it, to: end}",
                                  "check: {worker: other, prompt: check it, to: end}\n              code2: {worker: other, prompt: p, to: end}")
        dup = dup.replace("code2", "build")
        self.assertEqual(self.codes(dup), [("E_BP_STAGE_NAME", "factory.yaml")])

    def test_stage_worker_unknown(self):
        self.assertEqual(self.codes(self.LINEAR.replace("worker: helper", "worker: ghost")),
                         [("E_BP_STAGE_WORKER_UNKNOWN", "factory.yaml")])

    def test_stage_shape(self):
        both = self.NESTED.replace("start: {to: code}", "prompt: also\n            start: {to: code}")
        self.assertEqual(self.codes(both), [("E_BP_STAGE_SHAPE", "factory.yaml")])
        neither = self.LINEAR.replace("prompt: do b, ", "")
        self.assertEqual(self.codes(neither), [("E_BP_STAGE_SHAPE", "factory.yaml")])

    def test_prompt_file_missing(self):
        self.assertEqual(self.codes(self.LINEAR.replace("prompt: do b", "prompt: {file: stages/none.md}")),
                         [("E_BP_PROMPT_FILE", "factory.yaml")])

    def test_prompt_file_not_regular(self):
        self.assertEqual(self.codes(self.LINEAR.replace("prompt: do b", "prompt: {file: stages}"), {"stages/x.md": "x"}),
                         [("E_BP_PROMPT_FILE", "factory.yaml")])

    def test_prompt_file_outside_root(self):
        self.assertEqual(self.codes(self.LINEAR.replace("prompt: do b", "prompt: {file: ../outside.md}")),
                         [("E_BP_PROMPT_FILE", "factory.yaml")])
        (self.tmp / "outside.md").write_text("secret")
        self.assertEqual(self.codes(self.LINEAR.replace("prompt: do b", "prompt: {file: ../outside.md}")),
                         [("E_BP_PROMPT_FILE", "factory.yaml")])
        self.assertEqual(self.codes(self.LINEAR.replace("prompt: do b", "prompt: {file: /etc/hostname}")),
                         [("E_BP_PROMPT_FILE", "factory.yaml")])

    def test_prompt_file_through_symlink(self):
        (self.tmp / "outside.md").write_text("secret")
        linked_file = self.LINEAR.replace("prompt: do b", "prompt: {file: stages/s.md}")
        self.bp(linked_file, {"stages/other.md": "x"})
        os.symlink(self.tmp / "outside.md", self.root / "stages" / "s.md")
        bp, findings = parse_blueprint(load_tree(self.root)[0])
        self.assertEqual([(f.code, f.path) for f in findings], [("E_BP_PROMPT_FILE", "factory.yaml")])
        self.assertIsNone(bp.stages["b"].prompt)

        # a symlinked folder on the way, even one pointing inside the root
        self.bp(linked_file, {"real/s.md": "inside"})
        os.symlink(self.root / "real", self.root / "stages")
        bp, findings = parse_blueprint(load_tree(self.root)[0])
        self.assertEqual([(f.code, f.path) for f in findings], [("E_BP_PROMPT_FILE", "factory.yaml")])

    def test_edge_target_not_sibling(self):
        self.assertEqual(self.codes(self.LINEAR.replace("to: b}", "to: ghost}")),
                         [("E_BP_EDGE_TARGET", "factory.yaml"), ("E_BP_END_UNREACHABLE", "factory.yaml")])
        self.assertEqual(self.codes(self.NESTED.replace("to: check}", "to: build}")),
                         [("E_BP_EDGE_TARGET", "factory.yaml"), ("E_BP_END_UNREACHABLE", "factory.yaml")])

    def test_start_to_end(self):
        self.assertEqual(self.codes(self.LINEAR.replace("start: {to: a}", "start: {to: end}")),
                         [("E_BP_EDGE_TARGET", "factory.yaml"), ("E_BP_END_UNREACHABLE", "factory.yaml")])

    def test_end_unreachable(self):
        self.assertEqual(self.codes(self.LINEAR.replace("to: end}", "to: a}")),
                         [("E_BP_END_UNREACHABLE", "factory.yaml")])

    def test_containment_cycle(self):
        text = """
            worker: foreman
            start: {to: outer}
            stages:
              outer:
                worker: helper
                start: {to: inner}
                stages:
                  inner:
                    worker: other
                    start: {to: deepest}
                    stages:
                      deepest:
                        worker: helper
                        start: {to: leaf}
                        stages:
                          leaf: {worker: helper, prompt: p, to: end}
                        to: end
                    to: end
                to: end
        """
        self.assertEqual(self.codes(text), [("E_BP_CONTAINMENT_CYCLE", "factory.yaml")])

    def test_foreman_nested(self):
        self.assertEqual(self.codes(self.NESTED.replace("check: {worker: other", "check: {worker: foreman")),
                         [("E_BP_FOREMAN_NESTED", "factory.yaml")])
        self.assertEqual(self.codes(self.NESTED.replace("build:\n            worker: helper", "build:\n            worker: foreman")
                                    .replace("code: {worker: helper", "code: {worker: other")),
                         [("E_BP_FOREMAN_NESTED", "factory.yaml")])

    def test_automation_stage_unknown(self):
        auto = "---\nstage: ghost\ntriggers: [{provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * *'}}]\n---\nGo.\n"
        self.assertEqual(self.codes(self.LINEAR, {"automations/nightly/automation.md": auto}),
                         [("E_AUTOMATION_STAGE_UNKNOWN", "automations/nightly/automation.md")])
        ok = auto.replace("stage: ghost", "stage: b")
        self.assertEqual(self.codes(self.LINEAR, {"automations/nightly/automation.md": ok}), [])

    def test_malformed_input_never_raises(self):
        for text in ("3\n", "worker: foreman\nstart: 5\nstages: [1, 2]\n",
                     "worker: foreman\nstart: {to: [1, {stage: 2}]}\nstages: {a: 7, b: {to: {x: 1}, gates: [1]}}\n"):
            with self.subTest(text):
                self.bp(text)

    def test_every_example_parses_clean(self):
        for d in example_dirs():
            with self.subTest(d.name):
                self.assertEqual(parse_blueprint(load_tree(d)[0])[1], [])
