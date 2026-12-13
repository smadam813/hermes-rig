import unittest

from helpers import EXAMPLES_V1ALPHA1, MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from loader import load_tree
from schema import validate_schemas


class SchemaValidation(TmpDirMixin, unittest.TestCase):
    def test_minimal_tree_is_schema_valid(self):
        self.assertEqual(validate_schemas(load_tree(make_tree(self.tmp))[0]), [])

    def test_unknown_key_rejected_but_x_extension_allowed(self):
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + "bogus: 1\nx-hermes: {anything: true}\n"})
        f = validate_schemas(load_tree(root)[0])
        self.assertEqual([(x.code, x.path) for x in f], [("E_SCHEMA", "factory.yaml")])
        self.assertIn("bogus", f[0].message)

    def test_wrong_schema_version(self):
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY.replace('"0.1"', '"9.9"')})
        self.assertTrue(any(x.path == "factory.yaml" for x in validate_schemas(load_tree(root)[0])))

    def test_each_file_kind_uses_its_own_schema(self):
        root = make_tree(self.tmp, {"runners/r.yaml": "platform: {os: plan9}\n",
                                    "scorers/s/scorer.md": "---\nname: 5\n---\nrubric\n"})
        paths = {x.path for x in validate_schemas(load_tree(root)[0])}
        self.assertEqual(paths, {"runners/r.yaml", "scorers/s/scorer.md"})

    def test_findings_sorted_by_path_then_pointer_with_pointer_in_message(self):
        root = make_tree(self.tmp, {"workers/foreman/worker.md": "---\nworkerRole: foreman\nmodel: 7\nrunner: 3\n---\nx\n",
                                    "automations/a/automation.md": "---\ntriggers: []\n---\nx\n"})
        f = validate_schemas(load_tree(root)[0])
        self.assertEqual([x.path for x in f], sorted(x.path for x in f))
        worker = [x.message for x in f if x.path == "workers/foreman/worker.md"]
        self.assertTrue(worker[0].startswith("/model: "), worker)
        self.assertTrue(worker[1].startswith("/runner: "), worker)
        self.assertTrue(all(x.code == "E_SCHEMA" and x.severity == "error" for x in f))

    def test_benchmark_files_checked(self):
        root = make_tree(self.tmp, {"benchmarks/s/suite.yaml": "name: S\nworker: foreman\ntasks: [t]\n",
                                    "benchmarks/s/tasks/t.yaml": "title: T\n"})
        self.assertEqual({x.path for x in validate_schemas(load_tree(root)[0])}, {"benchmarks/s/tasks/t.yaml"})

    def test_every_example_is_schema_valid(self):
        for d in example_dirs():
            with self.subTest(d.name):
                self.assertEqual(validate_schemas(load_tree(d)[0]), [])

    def test_untranslated_warp_example_gets_one_clear_finding(self):
        for d in example_dirs(EXAMPLES_V1ALPHA1):
            with self.subTest(d.name):
                f = validate_schemas(load_tree(d)[0])
                self.assertEqual([(x.code, x.path) for x in f], [("E_SCHEMA_VERSION", "factory.yaml")])
                self.assertIn("v1alpha1", f[0].message)
                self.assertIn("0.1", f[0].message)


class UnquotedVersion(TmpDirMixin, unittest.TestCase):
    def test_unquoted_version_is_ordinary_schema_error_with_hint(self):
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY.replace('"0.1"', "0.1") + "bogus: 1\n"})
        f = validate_schemas(load_tree(root)[0])
        self.assertEqual([x.code for x in f], ["E_SCHEMA", "E_SCHEMA"])
        version = [x.message for x in f if x.message.startswith("/schemaVersion")]
        self.assertEqual(len(version), 1)
        self.assertIn("quotes", version[0])
