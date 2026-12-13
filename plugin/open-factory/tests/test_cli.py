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
        self.assertEqual(out.getvalue().strip(), "open-factory 0.2.0")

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

    def test_run_whose_first_task_failed_on_the_board_still_reports_the_run(self):
        from board import BoardError
        home, board = self.tmp / "home", FakeBoard()
        run_cli(["apply", str(make_tree(self.tmp))], home=home, board=board)

        def down(*args, **kwargs):
            raise BoardError("board down")

        board.create_task = down
        code, out, err = run_cli(["run", "demo", "build it"], home=home, board=board)
        self.assertEqual(code, 0, err)
        first, second = out.strip().splitlines()
        self.assertRegex(first, r"^Started run r[0-9a-f]{8} on board of-demo\.$")
        self.assertEqual(second, "Its first task will be queued by reconcile (board error: board down).")

    def test_run_unknown_factory_exits_2(self):
        code, out, err = run_cli(["run", "nothing", "x"], board=FakeBoard())
        self.assertEqual((code, out), (2, ""))
        self.assertIn("nothing", err)

    def test_run_empty_request_is_a_usage_error(self):
        code, _, err = run_cli(["run", "demo", "  "], board=FakeBoard())
        self.assertEqual(code, 2)
        self.assertIn("usage", err)


class AnswerCommand(TmpDirMixin, unittest.TestCase):
    GATED = ("blueprint:\n  worker: foreman\n  start: {to: one}\n  stages:\n"
             "    one:\n      worker: foreman\n      prompt: p\n      gates:\n        g: {prompt: 'Which?', outputs: a choice}\n"
             "      to: end\n")

    def started(self):
        from helpers import MINIMAL_FACTORY
        home, board = self.tmp / "home", FakeBoard()
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + self.GATED})
        self.assertEqual(run_cli(["apply", str(root)], home=home, board=board)[0], 0)
        code, out, err = run_cli(["run", "demo", "build it", "--json"], home=home, board=board)
        self.assertEqual(code, 0, err)
        return home, board, json.loads(out)["run"]

    def test_answer_prints_gate_name(self):
        home, board, run_id = self.started()
        board.tasks["t1"]["status"] = "blocked"
        import store as store_mod
        from helpers import plugin_env
        with plugin_env(home, home / "hermes-root"):
            with store_mod.Store().tx() as c:
                visit = c.execute("SELECT id FROM visits WHERE run_id=?", (run_id,)).fetchone()["id"]
                c.execute("INSERT INTO gates (run_id, visit_id, name, state, question, opened_at) "
                          "VALUES (?, ?, 'g', 'open', 'Which?', 1)", (run_id, visit))
                c.execute("UPDATE assignments SET state='gated' WHERE run_id=?", (run_id,))
                c.execute("UPDATE runs SET status='waiting' WHERE id=?", (run_id,))
        code, out, err = run_cli(["answer", run_id, "blue"], home=home, board=board)
        self.assertEqual((code, out.strip()), (0, f"Answered gate g on run {run_id}."), err)
        self.assertEqual(board.calls[-2:], [("comment", "of-demo", "t1", "Gate g answer: blue"),
                                            ("unblock", "of-demo", "t1")])

    def test_answer_without_gate_exits_1(self):
        home, board, run_id = self.started()
        code, out, err = run_cli(["answer", run_id, "blue"], home=home, board=board)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err.strip(), f"Run {run_id} has no open gate.")

    def test_answer_unknown_run_exits_2(self):
        code, out, err = run_cli(["answer", "rnothing", "blue"], board=FakeBoard())
        self.assertEqual((code, out), (2, ""))
        self.assertIn("rnothing", err)


class ControlCommands(TmpDirMixin, unittest.TestCase):
    def started(self, blueprint=AnswerCommand.GATED):
        from helpers import MINIMAL_FACTORY
        home, board = self.tmp / "home", FakeBoard()
        root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + blueprint})
        self.assertEqual(run_cli(["apply", str(root)], home=home, board=board)[0], 0)
        code, out, err = run_cli(["run", "demo", "build it", "--json"], home=home, board=board)
        self.assertEqual(code, 0, err)
        return home, board, json.loads(out)["run"]

    def runtime(self, home, board):
        import store as store_mod
        from helpers import plugin_env
        from runtime import Runtime
        from support import load_settings
        env = plugin_env(home, home / "hermes-root")
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        return Runtime(store_mod.Store(), board, load_settings())

    def test_status_table_and_no_runs(self):
        code, out, err = run_cli(["status"], board=FakeBoard())
        self.assertEqual((code, out.strip(), err), (0, "No runs.", ""))
        home, board, run_id = self.started()
        code, out, err = run_cli(["status"], home=home, board=board)
        self.assertEqual(code, 0, err)
        header, row = out.strip().splitlines()
        self.assertRegex(header, r"^RUN +FACTORY +STATUS +STAGE +WAITING ON$")
        self.assertEqual(row.split(None, 4), [run_id, "demo", "running", "one", "worker foreman"])
        self.assertEqual(header.index("STAGE"), row.index("one"))
        code, out, _ = run_cli(["status", "--json"], home=home, board=board)
        self.assertEqual((code, [d["run"] for d in json.loads(out)]), (0, [run_id]))

    def test_status_runs_reconcile_first(self):
        home, board, run_id = self.started()
        board.tasks["t1"]["status"] = "blocked"
        code, out, _ = run_cli(["status"], home=home, board=board)
        self.assertEqual(code, 0)
        self.assertIn("paused", out)

    def test_status_one_run_shows_visits_and_gate_answers(self):
        home, board, run_id = self.started()
        rt = self.runtime(home, board)
        self.assertEqual(rt.advance("t1", "of-demo-foreman", to="end", outputs="o")["result"], "gate_opened")
        rt.answer(run_id, "customers")
        rt.advance("t1", "of-demo-foreman", to="end", outputs="first line\nsecond line")
        code, out, err = run_cli(["status", run_id], home=home, board=board)
        self.assertEqual(code, 0, err)
        self.assertIn("build it", out)
        self.assertIn("Status: running", out)
        self.assertIn("1. one (foreman): first line\n", out)
        self.assertNotIn("second line", out)
        self.assertIn("   Gate g: Which?\n", out)
        self.assertIn("   Answer: customers\n", out)
        code, out, _ = run_cli(["status", run_id, "--json"], home=home, board=board)
        self.assertEqual(json.loads(out)["visits"][0]["gates"][0]["answer"], "customers")

    def test_status_unknown_run_exits_2(self):
        code, out, err = run_cli(["status", "rnothing"], board=FakeBoard())
        self.assertEqual((code, out), (2, ""))
        self.assertIn("rnothing", err)

    def test_resume_and_cancel_messages(self):
        home, board, run_id = self.started()
        code, out, err = run_cli(["resume", run_id], home=home, board=board)
        self.assertEqual((code, out, err.strip()), (1, "", f"Run {run_id} is running, not paused."))
        board.tasks["t1"]["status"] = "blocked"
        self.runtime(home, board).task_blocked("t1", "stuck")
        code, out, err = run_cli(["resume", run_id], home=home, board=board)
        self.assertEqual((code, out.strip()), (0, f"Resumed run {run_id}."), err)
        code, out, err = run_cli(["cancel", run_id], home=home, board=board)
        self.assertEqual((code, out.strip()), (0, f"Cancelled run {run_id}."), err)
        code, out, err = run_cli(["cancel", run_id], home=home, board=board)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(run_id, err)
        for command in ("resume", "cancel"):
            code, _, err = run_cli([command, "rnothing"], board=FakeBoard())
            self.assertEqual(code, 2)
            self.assertIn("rnothing", err)


class ChatCommand(TmpDirMixin, unittest.TestCase):
    def test_factory_status_returns_the_table_and_other_args_get_usage(self):
        from helpers import plugin_env
        home = self.tmp / "home"
        (home / "hermes-root").mkdir(parents=True)
        (home / "settings.yaml").write_text("model_map:\n  default: local-model\n", encoding="utf-8")
        old = cli.BOARD_FACTORY
        cli.BOARD_FACTORY = FakeBoard
        self.addCleanup(setattr, cli, "BOARD_FACTORY", old)
        with plugin_env(home, home / "hermes-root"):
            self.assertEqual(cli.chat_command("status"), "No runs.")
            self.assertEqual(cli.chat_command(""), "No runs.")
            self.assertIn("usage", cli.chat_command("cancel r1").lower())
