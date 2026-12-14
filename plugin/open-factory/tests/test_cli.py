import contextlib
import io
import json
import os
import re
import shlex
import unittest
from unittest import mock
from pathlib import Path

import cli
from store import one
from helpers import (SCORED_FOREMAN, SCORED_WRITER, FakeBoard, FakeGitHub, make_remote, TmpDirMixin, make_tree, plugin_env, run_cli,
                     fire_automation, fire_files, scored_files)


class VersionCommand(unittest.TestCase):
    def test_version_prints_name_and_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "open-factory 0.5.0")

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

    def test_apply_prints_scheduled_jobs(self):
        body = ("---\ntriggers:\n  - {provider: schedule, event: cron_fired, "
                "schedule: {name: 'main', cron: '0 2 * * *'}}\n---\nDo the thing.\n")
        root = make_tree(self.tmp, {"automations/nightly/automation.md": body})
        code, out, err = run_cli(["apply", str(root)], board=FakeBoard())
        self.assertEqual(code, 0, err)
        self.assertIn("Scheduled of-demo.nightly.main (0 2 * * *, UTC) for automation 'nightly'.", out)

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


class AutomationRun(TmpDirMixin, unittest.TestCase):
    SPACED = "GitHub PR labeled"
    SETTINGS = "model_map:\n  default: local-model\n  big: other-model\n"

    def applied(self):
        home, board = self.tmp / "home", FakeBoard()
        root = make_tree(self.tmp, fire_files(
            {f"automations/{self.SPACED}/automation.md": fire_automation("", "Label the PR.\n")}))
        code, _, err = self.cli(["apply", str(root)], home, board)
        self.assertEqual(code, 0, err)
        return home, board

    def cli(self, argv, home, board):
        return run_cli(argv, settings_text=self.SETTINGS, home=home, board=board)

    def run_count(self, home):
        import store as store_mod
        with plugin_env(home, home / "hermes-root"):
            with store_mod.Store().read() as c:
                return c.execute("SELECT COUNT(*) FROM runs").fetchone()[0]

    def test_apply_with_a_schedule_hermes_refuses_fails(self):
        board = FakeBoard()
        board.cron_fail = {"0 9 * * 1": "Invalid cron expression '0 9 * * 1'"}
        root = make_tree(self.tmp, fire_files())
        code, out, err = self.cli(["apply", str(root)], self.tmp / "home", board)
        self.assertEqual(code, 1, out)
        self.assertIn("Failed:", err)
        self.assertRegex(err, r"of-demo\.\w[\w.-]*")
        self.assertIn("Invalid cron expression '0 9 * * 1'", err)

    def test_run_automation_starts_a_run(self):
        home, board = self.applied()
        code, out, err = self.cli(["run", "demo", "--automation", "sweep"], home, board)
        self.assertEqual(code, 0, err)
        self.assertRegex(out.strip(), r"^Started run r[0-9a-f]{8} on board of-\S+ \(automation 'sweep'\)\.$")

    def test_run_automation_json(self):
        home, board = self.applied()
        code, out, err = self.cli(["run", "demo", "--automation", "sweep", "--json"], home, board)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["automation"], "sweep")
        for key in ("run", "board", "tasks"):
            self.assertIn(key, data)

    def test_run_automation_is_skipped_while_one_is_open(self):
        home, board = self.applied()
        first = json.loads(self.cli(["run", "demo", "--automation", "sweep", "--json"], home, board)[1])["run"]
        code, out, err = self.cli(["run", "demo", "--automation", "sweep"], home, board)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"Skipped: run {first} started by automation 'sweep' is still running.\n")
        code, out, _ = self.cli(["run", "demo", "--automation", "sweep", "--json"], home, board)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"run": None, "skipped": first, "status": "running"})
        self.assertEqual(self.run_count(home), 1)

    def test_run_automation_with_spaces_in_its_name(self):
        home, board = self.applied()
        code, out, err = self.cli(["run", "demo", "--automation", self.SPACED], home, board)
        self.assertEqual(code, 0, err)
        self.assertIn(f"(automation '{self.SPACED}')", out)

    def test_the_job_script_starts_a_run(self):
        home, board = self.applied()
        scripts = sorted((home / "hermes-root" / "scripts").glob("of-demo.github-pr-labeled*.sh"))
        self.assertEqual(len(scripts), 1)
        last = scripts[0].read_text(encoding="utf-8").strip().splitlines()[-1]
        words = shlex.split(last)
        self.assertEqual(words[:3], ["exec", "hermes", "factory"])
        code, out, err = self.cli(words[3:], home, board)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("Started run"), out)

    def test_the_job_script_of_a_dash_named_automation_starts_a_run(self):
        # "-x sweep" is the ruling's example; argparse already takes a dash-led value with a space as a value, so
        # "-nightly" (no space) is the name the old `--automation <name>` script actually broke on.
        home, board = self.tmp / "home", FakeBoard()
        root = make_tree(self.tmp, fire_files({f"automations/{n}/automation.md": fire_automation("", "Sweep.\n")
                                               for n in ("-x sweep", "-nightly")}))
        code, _, err = self.cli(["apply", str(root)], home, board)
        self.assertEqual(code, 0, err)
        for name, script in (("-x sweep", "of-demo.x-sweep.sh"), ("-nightly", "of-demo.nightly.sh")):
            path = home / "hermes-root" / "scripts" / script
            words = shlex.split(path.read_text(encoding="utf-8").strip().splitlines()[-1])
            self.assertEqual(words[:3], ["exec", "hermes", "factory"])
            code, out, err = self.cli(words[3:], home, board)
            self.assertEqual(code, 0, (name, err))
            self.assertTrue(out.startswith("Started run "), out)
            self.assertIn(f"(automation '{name}')", out)

    def test_run_automation_usage_errors(self):
        home, board = self.applied()
        usage = ('usage: hermes factory run <factory> "<request>" [--stage S], '
                 'or: hermes factory run <factory> --automation <name>')
        for argv in (["run", "demo", "do it", "--automation", "sweep"],
                     ["run", "demo", "--automation", "sweep", "--stage", "review"],
                     ["run", "demo"]):
            code, out, err = self.cli(argv, home, board)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("usage", err, argv)
        for argv in (["run", "demo", "do it", "--automation", "sweep"],
                     ["run", "demo", "--automation", "sweep", "--stage", "review"]):
            code, _, err = self.cli(argv, home, board)
            self.assertIn(usage, err, argv)
        code, out, err = self.cli(["run", "demo", "--automation", "nope"], home, board)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("'nope'", err)
        self.assertEqual(self.run_count(home), 0)

    def test_status_shows_the_automation(self):
        home, board = self.applied()
        fired = json.loads(self.cli(["run", "demo", "--automation", "sweep", "--json"], home, board)[1])["run"]
        by_hand = json.loads(self.cli(["run", "demo", "build it", "--stage", "review", "--json"], home, board)[1])["run"]
        _, out, _ = self.cli(["status", fired], home, board)
        lines = out.splitlines()
        self.assertTrue(lines[1].startswith("Request: "), out)
        self.assertEqual(lines[2], "Automation: sweep")
        _, out, _ = self.cli(["status", by_hand], home, board)
        self.assertNotIn("Automation:", out)
        _, out, _ = self.cli(["status", fired, "--json"], home, board)
        self.assertEqual(json.loads(out)["automation"], "sweep")

    def test_status_counts_skipped_firings(self):
        home, board = self.applied()
        fired = json.loads(self.cli(["run", "demo", "--automation", "sweep", "--json"], home, board)[1])["run"]
        _, out, _ = self.cli(["status", fired], home, board)
        self.assertNotIn("Skipped firings", out)
        data = json.loads(self.cli(["status", fired, "--json"], home, board)[1])
        self.assertEqual((data["skipped_firings"], data["last_skipped_at"]), (0, ""))
        for _ in range(2):
            code, out, err = self.cli(["run", "demo", "--automation", "sweep"], home, board)
            self.assertEqual((code, out, err),
                             (0, f"Skipped: run {fired} started by automation 'sweep' is still running.\n", ""))
        data = json.loads(self.cli(["status", fired, "--json"], home, board)[1])
        self.assertEqual(data["skipped_firings"], 2)
        self.assertRegex(data["last_skipped_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        _, out, _ = self.cli(["status", fired], home, board)
        lines = out.splitlines()
        self.assertEqual(lines[2], "Automation: sweep")
        self.assertEqual(lines[3], f"Skipped firings: 2 (last {data['last_skipped_at']})")
        _, table, _ = self.cli(["status"], home, board)
        self.assertNotIn("Skipped", table)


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


def good(*_a):
    return '{"label": "good", "reason": "It did the job."}'


class ScoreCommands(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.old_judge = cli.JUDGE
        self.addCleanup(setattr, cli, "JUDGE", self.old_judge)
        cli.JUDGE = good

    def started(self, rate=None):
        """An applied scored factory with a run driven to the end; returns (home, board, run id, runtime)."""
        import store as store_mod
        from runtime import Runtime
        from support import load_settings
        home, board = self.tmp / "home", FakeBoard()
        self.assertEqual(run_cli(["apply", str(make_tree(self.tmp, scored_files(rate)))], home=home, board=board)[0], 0)
        config = home / "hermes-root" / "config.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("model:\n", "model:\n  base_url: http://h:8000/v1\n", 1),
                          encoding="utf-8")
        code, out, err = run_cli(["run", "demo", "write it", "--json"], home=home, board=board)
        self.assertEqual(code, 0, err)
        env = plugin_env(home, home / "hermes-root")
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.store = store_mod.Store()
        rt = Runtime(self.store, board, load_settings())
        rt.advance("t1", SCORED_FOREMAN, to="polish", outputs="the draft")
        board.finish("t1")
        rt.task_completed("t1")
        rt.materialize(json.loads(out)["run"])
        rt.advance("t2", SCORED_WRITER, to="end", outputs="done")
        board.finish("t2")
        rt.task_completed("t2")
        for task in ("t1", "t2"):
            board.add_session(task, f"s-{task}", [{"role": "user", "content": "go"},
                                                  {"role": "assistant", "content": f"text of {task}"}])
        return home, board, json.loads(out)["run"], rt

    def test_scores_with_none_prints_no_scores(self):
        code, out, err = run_cli(["scores"], board=FakeBoard())
        self.assertEqual((code, out.strip(), err), (0, "No scores.", ""))

    def test_scores_table_and_summary(self):
        from store import insert, one, update
        home, board, run_id, _ = self.started()
        with self.store.tx() as c:
            task = one(c, "SELECT * FROM assignments WHERE worker='writer'")
            base = dict(run_id=run_id, factory="demo", subject_kind="task", subject_id=str(task["id"]),
                        worker="writer", stage="polish", passing_score=0.5, created_at=1.0)
            for row in c.execute("SELECT id FROM scores").fetchall():
                c.execute("DELETE FROM scores WHERE id=?", (row["id"],))
            insert(c, "scores", scorer="Task Compliance", state="scored", label="compliant", score=1.0, passed=1,
                   reason="Followed\n  it.", **base)
            insert(c, "scores", scorer="Answer Quality", state="scored", label="weak", score=0.2, passed=0,
                   reason="Thin.", **dict(base, subject_kind="stage", subject_id="1"))
            insert(c, "scores", scorer="Whole Run", state="pending", **dict(base, subject_kind="run", subject_id=run_id))
            insert(c, "scores", scorer="Never Sampled", state="skipped", error="not sampled", **base)
            insert(c, "scores", scorer="Other", state="failed", error="connection\nrefused " + "x" * 80,
                   **dict(base, subject_kind="run", subject_id=run_id))
        code, out, err = run_cli(["scores"], home=home, board=board)
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^RUN +SCORER +SUBJECT +RESULT +SCORE +PASS$")
        self.assertEqual(lines[1].split(None, 6)[:2], [run_id, "Task"])
        self.assertRegex(lines[1], r"Task Compliance +task t2 \(writer\) +compliant +1\.00 +pass$")
        self.assertRegex(lines[2], r"Answer Quality +stage polish \(writer\) +weak +0\.20 +fail$")
        self.assertRegex(lines[3], r"Whole Run +run +pending$")
        self.assertRegex(lines[4], r"Never Sampled +task t2 \(writer\) +not sampled$")
        self.assertRegex(lines[5], r"Other +run +failed: connection refused x+$")   # the newline became a space
        self.assertLessEqual(len(lines[5].split("failed: ")[1]), 60)
        self.assertEqual(lines[0].index("SCORER"), lines[1].index("Task Compliance"))
        self.assertIn("\nTask Compliance: 1 scored, 1 passed, mean 1.00\n", out)
        self.assertIn("\nAnswer Quality: 1 scored, 0 passed, mean 0.20\n", out)
        self.assertIn("\nWhole Run: 0 scored, 1 pending\n", out)
        self.assertIn("\nNever Sampled: 0 scored, 1 not sampled\n", out)
        self.assertIn("\nOther: 0 scored, 1 failed", out)
        self.assertNotIn("Followed it.", out)
        code, out, _ = run_cli(["scores", run_id], home=home, board=board)
        self.assertIn("\n  Followed it.\n", out)   # one line, whitespace collapsed
        self.assertIn("\n  Thin.\n", out)
        data = json.loads(run_cli(["scores", "--json"], home=home, board=board)[1])
        self.assertEqual(set(data), {"scores", "summary"})
        self.assertEqual(len(data["scores"]), 5)
        self.assertEqual(sorted(s["scorer"] for s in data["summary"]),
                         ["Answer Quality", "Never Sampled", "Other", "Task Compliance", "Whole Run"])

    def test_scores_for_a_factory_by_slug_or_name_and_unknown_target(self):
        home, board, run_id, rt = self.started()
        for target in ("demo", "Demo"):
            code, out, err = run_cli(["scores", target], home=home, board=board)
            self.assertEqual(code, 0, err)
            self.assertIn(run_id, out)
        code, out, err = run_cli(["scores", "nope"], home=home, board=board)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err.strip(), "No run or factory 'nope'.")

    def test_scores_for_an_applied_factory_without_runs_exits_0(self):
        home, board = self.tmp / "home", FakeBoard()
        run_cli(["apply", str(make_tree(self.tmp, scored_files()))], home=home, board=board)
        code, out, err = run_cli(["scores", "demo"], home=home, board=board)
        self.assertEqual((code, out.strip(), err), (0, "No scores.", ""))

    def test_scores_starts_no_pass(self):
        home, board, run_id, _ = self.started()
        calls = []
        cli.JUDGE = lambda *a: calls.append(a) or good()
        code, out, _ = run_cli(["scores", run_id], home=home, board=board)
        self.assertEqual((code, calls), (0, []))
        self.assertEqual(out.count("pending"), 3 + 3)   # three rows and three summary lines

    def test_score_forces_sampled_out_rows_and_scores_them(self):
        home, board, run_id, _ = self.started(rate=0)
        code, out, _ = run_cli(["scores", run_id], home=home, board=board)
        self.assertEqual(out.count("not sampled"), 3 + 3)
        code, out, err = run_cli(["score", run_id], home=home, board=board)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("good"), 3)
        self.assertNotIn("not sampled", out)
        self.assertIn("It did the job.", out)

    def test_score_exits_1_when_a_row_could_not_be_scored(self):
        from judge import JudgeError

        def down(*_a):
            raise JudgeError("connection refused")

        cli.JUDGE = down
        home, board, run_id, _ = self.started()
        code, out, _ = run_cli(["score", run_id], home=home, board=board)
        self.assertEqual(code, 1)
        self.assertEqual(out.count("pending"), 3 + 3)

    def test_score_says_when_it_waits_for_another_process_pass(self):
        import fcntl
        import threading
        home, board, run_id, _ = self.started()
        cli.JUDGE = lambda *a: good()
        held = open(home / "scoring.lock", "w")
        fcntl.flock(held, fcntl.LOCK_EX)
        timer = threading.Timer(0.3, held.close)
        timer.start()
        try:
            code, out, err = run_cli(["score", run_id], home=home, board=board)
        finally:
            timer.join()
        self.assertEqual(code, 0)
        self.assertEqual(err.strip(), "Waiting for a scoring pass in another process…")
        self.assertEqual(out.count("good"), 3)

    def test_score_unknown_run_exits_2(self):
        code, out, err = run_cli(["score", "rnothing"], board=FakeBoard())
        self.assertEqual((code, out), (2, ""))
        self.assertIn("rnothing", err)


class ApplyGitHubOutput(TmpDirMixin, unittest.TestCase):
    def apply(self, protection="protected", kind="fine-grained", two=False):
        from github import RepoInfo
        gh = FakeGitHub()
        gh.kind = kind
        repos = [("acme", "app")] + ([("acme", "lib")] if two else [])
        settings = "model_map:\n  default: local-model\nrepositories:\n"
        listing = "repositories:\n"
        for owner, name in repos:
            key = f"{owner}/{name}"
            gh.remotes[key] = str(make_remote(self, name))
            gh.info[key] = RepoInfo("main", protection)
            settings += f"  {key}:\n    github: true\n"
            listing += f"  - owner: {owner}\n    name: {name}\n"
        factory = f'schemaVersion: "0.1"\nname: demo\n{listing}workerDefaults:\n  model: m1\n'
        root = make_tree(self.tmp, {"factory.yaml": factory})
        return run_cli(["apply", str(root)], settings_text=settings, board=FakeBoard(), github=gh,
                       environ={"GH_TOKEN": "github_pat_x"})

    def test_cloned_and_protected(self):
        code, out, err = self.apply()
        self.assertEqual(code, 0, err)
        self.assertIn("Cloned acme/app, default branch main, protected.\n", out)
        self.assertNotIn("Warning", out)

    def test_unprotected_warns(self):
        _, out, _ = self.apply("unprotected")
        self.assertIn("Cloned acme/app, default branch main, not protected.\n", out)
        self.assertIn("Warning: acme/app's default branch main is not protected: anything holding the token "
                      "can push to it.\n", out)

    def test_unknown_protection_warns(self):
        _, out, _ = self.apply("unknown")
        self.assertIn("Cloned acme/app, default branch main, protection could not be checked.\n", out)
        self.assertIn("Warning: could not check whether acme/app's default branch main is protected "
                      "(the token may not be allowed to read that).\n", out)

    def test_classic_token_warning_is_printed_once(self):
        _, out, _ = self.apply(kind="classic", two=True)
        self.assertEqual(out.count("Warning: GH_TOKEN does not look like a fine-grained token."), 1)
        self.assertIn("Cloned acme/lib", out)

    def test_scratch_factory_prints_no_github_lines(self):
        gh = FakeGitHub()
        code, out, _ = run_cli(["apply", str(make_tree(self.tmp))], board=FakeBoard(), github=gh)
        self.assertEqual(code, 0)
        self.assertNotIn("Cloned", out)
        self.assertEqual(gh.calls, [])


class PublishCommand(TmpDirMixin, unittest.TestCase):
    """`status` and `publish` over a GitHub-backed run (a local bare repository stands in for GitHub)."""
    SETTINGS = "model_map:\n  default: local-model\nrepositories:\n  acme/app:\n    github: true\n"
    ENV = {"GH_TOKEN": "github_pat_x"}

    def started(self, scratch=False):
        from helpers import MINIMAL_FACTORY, apply_tree
        from runtime import Runtime
        self.gh = FakeGitHub()
        settings = {}
        if not scratch:
            self.gh.remotes["acme/app"] = str(make_remote(self, "app"))
            settings = {"repositories": {"acme/app": {"github": True}}}
        _, self.board, self.store, settings = apply_tree(self, make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY}),
                                                         settings, github=self.gh, environ=self.ENV)
        self.home = Path(os.environ["OPEN_FACTORY_HOME"])
        self.rt = Runtime(self.store, self.board, settings, github=self.gh)
        self.run_id = self.rt.start_run("demo", "Fix it")
        return self.run_id

    def cli(self, argv):
        return run_cli(argv, settings_text=self.SETTINGS, home=self.home, board=self.board, github=self.gh,
                       environ=self.ENV)

    def finish(self, commit=True):
        from helpers import commit_file
        if commit:
            with self.store.read() as c:
                commit_file(one(c, "SELECT worktree FROM publishes WHERE run_id=?", self.run_id)["worktree"],
                            "b.txt", "work")
        self.board.finish("t1", "Done.")
        self.rt.task_completed("t1", "Done.")

    def set_rows(self, *rows_):
        """Replace the run's publishes rows with (repo, state, url, error, dirty) tuples."""
        with self.store.tx() as c:
            c.execute("DELETE FROM publishes WHERE run_id=?", (self.run_id,))
            for row in rows_:
                c.execute("INSERT INTO publishes (run_id, repo, state, url, error, dirty) VALUES (?, ?, ?, ?, ?, ?)",
                          (self.run_id, *row))

    def test_status_lines_for_each_state(self):
        self.started()
        self.set_rows(("o/a", "opened", "https://github.com/o/a/pull/1", None, 0),
                      ("o/b", "opened", "https://github.com/o/b/pull/2", None, 1),
                      ("o/c", "failed", None, "push refused:\n  ! [rejected]\n\thint: fetch first", 0), ("o/d", "skipped", None, None, 0),
                      ("o/e", "pending", None, None, 0), ("o/f", "open", None, None, 0))
        code, out, err = self.cli(["status", self.run_id])
        self.assertEqual(code, 0, err)
        status = out.splitlines().index("Status: running")
        self.assertEqual(out.splitlines()[status + 1:status + 6], [
            "Pull request: https://github.com/o/a/pull/1",
            "Pull request: https://github.com/o/b/pull/2 (uncommitted changes were left in the worktree)",
            f"Pull request: failed: push refused: ! [rejected] hint: fetch first. Retry with: hermes factory "
            f"publish {self.run_id}",
            "No changes in o/d",
            "Pull request: pending for o/e"])
        self.assertNotIn("o/f", out)

    def test_publish_command_retries_and_exits_0(self):
        self.started()
        self.gh.fail["create_pr"] = "boom"
        self.finish()
        self.assertEqual(self.rt.describe(self.run_id)[0]["pull_requests"][0]["state"], "failed")
        self.gh.fail.clear()
        code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.strip(), f"Pull request: {self.gh.prs[('acme/app', 'factory/' + self.run_id)]}")

    def test_publish_command_exits_1_when_still_failing(self):
        self.started()
        self.gh.fail["create_pr"] = "boom"
        self.finish()
        code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual(code, 1, err)
        self.assertIn("Pull request: failed: ", out)
        self.assertIn(f"Retry with: hermes factory publish {self.run_id}", out)

    def test_publish_command_on_cancelled_run_says_it_is_not_published(self):
        self.started()
        with self.store.tx() as c:
            c.execute("UPDATE runs SET status='cancelled' WHERE id=?", (self.run_id,))
        code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out.strip(), f"Run {self.run_id} was cancelled; it is not published.")
        self.assertEqual([c for c in self.gh.calls if c[0] == "create_pr"], [])

    def test_publish_command_exits_1_when_a_row_is_still_pending(self):
        self.started()
        self.finish()
        self.set_rows(("acme/app", "pending", None, None, 0))
        with mock.patch("runtime.Runtime.publish", return_value=[]):   # the retry swallowed its error
            code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual((code, err), (1, ""))
        self.assertIn("Pull request: pending for acme/app", out)

    def test_publish_command_unknown_run_exits_2(self):
        self.started()
        code, out, err = self.cli(["publish", "rnothing"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("rnothing", err)

    def test_publish_command_on_scratch_run(self):
        self.started(scratch=True)
        code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual((code, out.strip(), err), (0, f"Run {self.run_id} has no GitHub repositories.", ""))

    def test_publish_command_on_running_run_exits_1(self):
        self.started()
        code, out, err = self.cli(["publish", self.run_id])
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out.strip(), f"Run {self.run_id} is running; it is published when it finishes.")
        self.assertEqual([c for c in self.gh.calls if c[0] == "create_pr"], [])
