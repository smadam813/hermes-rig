import unittest

from helpers import EXAMPLES, EXAMPLES_V1ALPHA1, TmpDirMixin, example_dirs, make_tree
from loader import NotAFactory, load_tree


class LoadTree(TmpDirMixin, unittest.TestCase):
    def test_minimal_tree_loads(self):
        tree, findings = load_tree(make_tree(self.tmp))
        self.assertEqual(findings, [])
        self.assertEqual(tree.factory.data["name"], "demo")
        self.assertEqual(list(tree.workers), ["foreman"])
        self.assertEqual(tree.workers["foreman"].path, "workers/foreman/worker.md")

    def test_not_a_factory(self):
        some_file = self.tmp / "file.txt"
        some_file.write_text("x")
        for bad in (self.tmp / "nope", some_file, make_tree(self.tmp, {"factory.yaml": None})):
            with self.subTest(str(bad)), self.assertRaises(NotAFactory):
                load_tree(bad)

    def test_frontmatter_and_body_split_with_crlf(self):
        root = make_tree(self.tmp, {"workers/w/worker.md": "---\r\ndescription: d\r\n---\r\nLine one\r\nLine two\r\n"})
        tree, findings = load_tree(root)
        self.assertEqual(tree.workers["w"].data, {"description": "d"})
        self.assertEqual(tree.workers["w"].body, "Line one\nLine two\n")

    def test_empty_frontmatter_is_empty_mapping(self):
        root = make_tree(self.tmp, {"workers/w/worker.md": "---\n---\nbody\n"})
        self.assertEqual(load_tree(root)[0].workers["w"].data, {})

    def test_broken_files_become_findings_and_loading_continues(self):
        root = make_tree(self.tmp, {
            "workers/a/worker.md": "no fence at all\n",
            "workers/b/worker.md": "---\ndescription: d\nbody never closes\n",
            "runners/r.yaml": "platform: {os: linux\n",
            "runners/dup.yaml": "description: a\ndescription: b\n",
            "webhooks/list.yaml": "- not\n- a mapping\n",
        })
        tree, findings = load_tree(root)
        self.assertEqual(sorted((f.code, f.path) for f in findings), [
            ("E_FRONTMATTER", "workers/a/worker.md"),
            ("E_FRONTMATTER", "workers/b/worker.md"),
            ("E_NOT_MAPPING", "webhooks/list.yaml"),
            ("E_YAML", "runners/dup.yaml"),
            ("E_YAML", "runners/r.yaml"),
        ])
        self.assertIn("foreman", tree.workers)      # the good file still loaded
        self.assertNotIn("a", tree.workers)
        for f in findings:
            self.assertEqual(f.severity, "error")
            self.assertNotIn("Traceback", f.message)

    def test_broken_factory_yaml_is_a_finding(self):
        tree, findings = load_tree(make_tree(self.tmp, {"factory.yaml": "name: [unclosed\n"}))
        self.assertIsNone(tree.factory)
        self.assertEqual([(f.code, f.path) for f in findings], [("E_YAML", "factory.yaml")])

    def test_names_with_spaces_are_kept_verbatim(self):
        tree, _ = load_tree(EXAMPLES / "poteto-factory")
        self.assertIn("Poteto Factory Foreman", tree.workers)
        self.assertIn("GitHub PR labeled", tree.automations)
        self.assertIn("Code Quality", tree.scorers)

    def test_skills_and_stage_files_listed(self):
        tree, _ = load_tree(EXAMPLES / "product-change-implementation")
        self.assertEqual(tree.worker_skills["spec"], ["spec-format"])
        self.assertEqual(tree.skill_paths["spec"], [("spec-format", "workers/spec/skills/spec-format")])
        root = make_tree(self.tmp, {"skills/group/inner/SKILL.md": "x", "skills/top/SKILL.md": "x",
                                    "skills/top/scripts/run.py": "", "stages/a.md": "A", "stages/sub/b.md": "B"})
        tree, _ = load_tree(root)
        self.assertEqual(tree.shared_skills, ["inner", "top"])
        self.assertEqual(tree.skill_paths[""], [("inner", "skills/group/inner"), ("top", "skills/top")])
        self.assertEqual(tree.stage_files, ["stages/a.md", "stages/sub/b.md"])

    def test_benchmarks_loaded(self):
        root = make_tree(self.tmp, {"benchmarks/s1/suite.yaml": "name: S\nworker: foreman\ntasks: [t1]\n",
                                    "benchmarks/s1/tasks/t1.yaml": "title: T\nprompt: p\nsuccessCriteria: c\n"})
        tree, findings = load_tree(root)
        self.assertEqual(findings, [])
        self.assertEqual(tree.suites["s1"].data["name"], "S")
        self.assertEqual(list(tree.tasks["s1"]), ["t1"])
        self.assertEqual(tree.tasks["s1"]["t1"].path, "benchmarks/s1/tasks/t1.yaml")

    def test_symlinks_are_not_followed(self):
        root = make_tree(self.tmp)
        (root / "workers" / "linked").symlink_to(root / "workers" / "foreman")
        (root / "workers" / "real").mkdir()
        (root / "workers" / "real" / "worker.md").symlink_to(root / "workers" / "foreman" / "worker.md")
        self.assertEqual(list(load_tree(root)[0].workers), ["foreman"])

    def test_every_example_loads_without_findings(self):
        self.assertGreaterEqual(len(example_dirs()), 20)
        for d in example_dirs():
            with self.subTest(d.name):
                self.assertEqual(load_tree(d)[1], [])

    def test_untranslated_examples_still_load(self):
        # The original Warp v1alpha1 files are well-formed YAML; only the schema rejects them.
        for d in example_dirs(EXAMPLES_V1ALPHA1):
            with self.subTest(d.name):
                self.assertEqual(load_tree(d)[1], [])
