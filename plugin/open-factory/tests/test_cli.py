import contextlib
import io
import unittest

import cli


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
