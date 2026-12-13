import contextlib
import io
import json
import unittest

import cli
from helpers import FakeBoard, TmpDirMixin, make_tree, run_cli


class VersionCommand(unittest.TestCase):
    def test_version_prints_name_and_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "open-factory 0.1.0")

    def test_unknown_subcommand_exits_2(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            cli.main(["nonsense"])
        self.assertEqual(cm.exception.code, 2)


class FactoryCommands(TmpDirMixin, unittest.TestCase):
    def test_apply_prints_groups_and_applied_line(self):
        code, out, err = run_cli(["apply", str(make_tree(self.tmp))], board=FakeBoard())
        self.assertEqual(code, 0, err)
        self.assertIn("Honoured", out)
        self.assertIn("Applied demo: 1 worker profile(s), board of-demo.", out)

    def test_apply_invalid_exits_1_and_not_a_factory_exits_2(self):
        bad = make_tree(self.tmp, {"workers/foreman/worker.md": "---\nworkerRole: 5\n---\nx\n"})
        code, out, _ = run_cli(["apply", str(bad)], board=FakeBoard())
        self.assertEqual(code, 1)
        self.assertIn("FAILED:", out)
        code, _, err = run_cli(["apply", str(self.tmp / "nothing")], board=FakeBoard())
        self.assertEqual(code, 2)
        self.assertIn("Not a factory", err)

    def test_list_empty_and_after_apply(self):
        home = self.tmp / "home"
        code, out, _ = run_cli(["list"], home=home)
        self.assertEqual((code, out.strip()), (0, "No factories applied."))
        run_cli(["apply", str(make_tree(self.tmp))], home=home, board=FakeBoard())
        code, out, _ = run_cli(["list"], home=home)
        self.assertEqual(code, 0)
        self.assertRegex(out.strip(), r"^demo  1 workers  board of-demo  applied \d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ$")
        code, out, _ = run_cli(["list", "--json"], home=home)
        self.assertEqual(json.loads(out)[0]["slug"], "demo")

    def test_remove_by_slug_then_unknown_exits_2(self):
        home, board = self.tmp / "home", FakeBoard()
        run_cli(["apply", str(make_tree(self.tmp))], home=home, board=board)
        code, out, _ = run_cli(["remove", "demo"], home=home, board=board)
        self.assertEqual((code, out.strip()), (0, "Removed demo."))
        self.assertIn(("remove_board", "of-demo"), board.calls)
        code, _, err = run_cli(["remove", "demo"], home=home, board=board)
        self.assertEqual(code, 2)
        self.assertIn("No such factory: demo", err)

    def test_remove_unknown_exits_2(self):
        code, _, err = run_cli(["remove", "nope"], board=FakeBoard())
        self.assertEqual(code, 2)
        self.assertIn("No such factory: nope", err)


class RunCommand(TmpDirMixin, unittest.TestCase):
    def test_run_prints_run_id(self):
        home, board = self.tmp / "home", FakeBoard()
        run_cli(["apply", str(make_tree(self.tmp))], home=home, board=board)
        code, out, err = run_cli(["run", "demo", "build it"], home=home, board=board)
        self.assertEqual(code, 0, err)
        self.assertRegex(out.strip(), r"^Started run r[0-9a-f]{8} on board of-demo\.$")
        code, out, _ = run_cli(["run", "demo", "again", "--json"], home=home, board=board)
        data = json.loads(out)
        self.assertEqual((code, data["board"], data["tasks"]), (0, "of-demo", ["t2"]))

    def test_run_unknown_factory_exits_2(self):
        code, out, err = run_cli(["run", "nothing", "x"], board=FakeBoard())
        self.assertEqual((code, out), (2, ""))
        self.assertIn("nothing", err)

    def test_run_empty_request_is_a_usage_error(self):
        code, _, err = run_cli(["run", "demo", "  "], board=FakeBoard())
        self.assertEqual(code, 2)
        self.assertIn("usage", err)
