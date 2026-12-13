import json
import unittest

from board import Board, BoardError, Comment
from helpers import FakeBoard


LISTING = """
┌──────────────┐
│ Scheduled Jobs (profile: default) │
└──────────────┘

  a980e5122f36 [paused]
    Name:      of-demo.tick.weekly
    Schedule:  0 9 * * 1
    Script:    of-demo.tick.sh

  0d43e4bf0f19 [active]
    Name:      of-demo.tick.weekly
    Schedule:  every 60m

  c187008a8a73 [active]
    Schedule:  every 90m
"""


class Recorder:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, argv, stdin):
        self.calls.append((argv, stdin))
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


class BoardCommands(unittest.TestCase):
    def test_create_task_command_and_id(self):
        run = Recorder((0, '{"id": "t_ab12"}', ""))
        tid = Board(run).create_task("of-demo", title="T", body="the body", assignee="of-demo-w",
                                     workdir="/work/x", key="k1")
        self.assertEqual(tid, "t_ab12")
        argv, stdin = run.calls[0]
        self.assertEqual(argv, ["hermes", "kanban", "--board", "of-demo", "create", "--body-file", "-",
                                "--assignee", "of-demo-w", "--workspace", "dir:/work/x",
                                "--idempotency-key", "k1", "--created-by", "open-factory", "--json", "--", "T"])
        self.assertEqual(stdin, "the body")

    def test_create_task_with_parent(self):
        run = Recorder((0, '{"id": "t2"}', ""))
        Board(run).create_task("b", title="T", body="", assignee="a", workdir="/w", key="k", parent="t1")
        self.assertEqual(run.calls[0][0][-4:], ["--parent", "t1", "--", "T"])

    def test_show_parses_task(self):
        shown = {"task": {"id": "t1", "status": "blocked", "assignee": "of-demo-w"},
                 "comments": [{"author": "default", "body": "Gate answer: teal.", "created_at": 1797183515}],
                 "events": [], "runs": [], "parents": [], "children": [], "latest_summary": "did it"}
        run = Recorder((0, json.dumps(shown), ""))
        info = Board(run).show("of-demo", "t1")
        self.assertEqual(run.calls[0][0], ["hermes", "kanban", "--board", "of-demo", "show", "t1", "--json"])
        self.assertEqual((info.id, info.status, info.assignee, info.summary), ("t1", "blocked", "of-demo-w", "did it"))
        self.assertEqual(info.comments, [Comment("default", "Gate answer: teal.", 1797183515)])

    def test_show_lists_session_ids_oldest_first(self):
        events = [{"kind": "owner_admitted", "payload": {"session_id": "s1", "db": "d"}, "run_id": 1},
                  {"kind": "heartbeat", "payload": None, "run_id": 1},
                  {"kind": "owner_admitted", "payload": {"session_id": "s2", "db": "d"}, "run_id": 2}]
        shown = {"task": {"id": "t1", "status": "done", "assignee": "w"}, "events": events}
        self.assertEqual(Board(Recorder((0, json.dumps(shown), ""))).show("b", "t1").sessions, ["s1", "s2"])

    def test_show_without_admitted_events_has_no_sessions(self):
        shown = {"task": {"id": "t1", "status": "ready", "assignee": "w"}, "events": [{"kind": "created"}]}
        self.assertEqual(Board(Recorder((0, json.dumps(shown), ""))).show("b", "t1").sessions, [])

    def test_export_session_runs_the_documented_command(self):
        run = Recorder((0, '{"id": "s1", "messages": [{"role": "user", "content": "hi"}]}\n', ""))
        self.assertEqual(Board(run).export_session("of-x-foreman", "s1")["messages"][0]["content"], "hi")
        self.assertEqual(run.calls[-1][0], ["hermes", "-p", "of-x-foreman", "sessions", "export", "--format",
                                            "jsonl", "--session-id", "s1", "-"])

    def test_export_session_is_none_when_hermes_refuses_or_prints_nothing_usable(self):
        for reply in ((1, "", "No session 's1'"), (0, "", ""), (0, "not json\n", ""), (0, "[1]\n", "")):
            self.assertIsNone(Board(Recorder(reply)).export_session("p", "s1"), reply)

    def test_fakeboard_sessions(self):
        fake = FakeBoard()
        tid = fake.create_task("b", title="T", body="", assignee="a", workdir="/w", key="k")
        fake.add_session(tid, "s1", [{"role": "user", "content": "hi"}])
        self.assertEqual(fake.show("b", tid).sessions, ["s1"])
        self.assertEqual(fake.export_session("a", "s1")["messages"][0]["content"], "hi")
        self.assertIsNone(fake.export_session("a", "nope"))

    def test_cron_jobs_reads_ids_and_names(self):
        run = Recorder((0, LISTING, ""))
        self.assertEqual(Board(run).cron_jobs(), [("a980e5122f36", "of-demo.tick.weekly"),
                                                  ("0d43e4bf0f19", "of-demo.tick.weekly"),
                                                  ("c187008a8a73", "")])
        self.assertEqual(run.calls[0][0], ["hermes", "cron", "list", "--all"])

    def test_cron_listing_reads_ids_names_and_schedules(self):
        run = Recorder((0, LISTING, ""))
        self.assertEqual(Board(run).cron_listing(),
                         [{"id": "a980e5122f36", "name": "of-demo.tick.weekly", "schedule": "0 9 * * 1"},
                          {"id": "0d43e4bf0f19", "name": "of-demo.tick.weekly", "schedule": "every 60m"},
                          {"id": "c187008a8a73", "name": "", "schedule": "every 90m"}])
        self.assertEqual(run.calls[0][0], ["hermes", "cron", "list", "--all"])

    def test_cron_listing_job_without_a_schedule_line_has_an_empty_schedule(self):
        run = Recorder((0, "  a980e5122f36 [active]\n    Name:      n1\n\n  0d43e4bf0f19 [active]\n"
                           "    Name:      n2\n    Schedule:  every 5m\n", ""))
        self.assertEqual(Board(run).cron_listing(),
                         [{"id": "a980e5122f36", "name": "n1", "schedule": ""},
                          {"id": "0d43e4bf0f19", "name": "n2", "schedule": "every 5m"}])

    def test_cron_jobs_empty_listing(self):
        run = Recorder((0, "No scheduled jobs in profile 'default'.\nCreate one with ...\n", ""))
        self.assertEqual(Board(run).cron_jobs(), [])

    def test_cron_create_argv_and_id(self):
        run = Recorder((0, "Created job: d7b9f5755386\n  Name: n\n", ""))
        self.assertEqual(Board(run).cron_create("of-demo.tick", "0 9 * * 1", "of-demo.tick.sh"), "d7b9f5755386")
        self.assertEqual(run.calls[0][0],
                         ["hermes", "cron", "create", "--name", "of-demo.tick", "--no-agent",
                          "--script", "of-demo.tick.sh", "--timezone", "UTC", "--deliver", "local",
                          "--", "0 9 * * 1"])

    def test_cron_create_finds_the_id_after_a_banner_line(self):
        run = Recorder((0, "hermes 1.2.3 (some banner)\nCreated job: d7b9f5755386\n  Name: n\n", ""))
        self.assertEqual(Board(run).cron_create("n", "0 9 * * 1", "n.sh"), "d7b9f5755386")

    def test_cron_create_failure_carries_stdout(self):
        run = Recorder((1, "Failed to create job: Invalid cron expression '61 9 * * 1': out of range\n", ""))
        with self.assertRaises(BoardError) as caught:
            Board(run).cron_create("of-demo.tick", "61 9 * * 1", "of-demo.tick.sh")
        self.assertIn("Invalid cron expression '61 9 * * 1'", str(caught.exception))
        self.assertIn("of-demo.tick", str(caught.exception))

    def test_cron_create_prefers_stderr_when_present(self):
        run = Recorder((1, "from stdout", "from stderr"))
        with self.assertRaises(BoardError) as caught:
            Board(run).cron_create("n", "0 9 * * 1", "n.sh")
        self.assertIn("from stderr", str(caught.exception))
        self.assertNotIn("from stdout", str(caught.exception))

    def test_cron_create_without_an_id_is_an_error(self):
        with self.assertRaises(BoardError):
            Board(Recorder((0, "something else\n", ""))).cron_create("n", "0 9 * * 1", "n.sh")

    def test_cron_remove_argv(self):
        run = Recorder((0, "", ""))
        Board(run).cron_remove("a980e5122f36")
        self.assertEqual(run.calls[0][0], ["hermes", "cron", "remove", "a980e5122f36"])

    def test_cron_remove_failure_raises(self):
        with self.assertRaises(BoardError) as caught:
            Board(Recorder((1, "No job with id zz\n", ""))).cron_remove("zz")
        self.assertIn("No job with id zz", str(caught.exception))

    def test_create_task_passes_the_model(self):
        run = Recorder((0, '{"id": "t1"}', ""))
        Board(run).create_task("b", title="T", body="", assignee="a", workdir="/w", key="k", model="m1")
        argv = run.calls[0][0]
        self.assertEqual(argv[argv.index("--model") + 1], "m1")
        self.assertLess(argv.index("--model"), argv.index("--"))

    def test_create_task_without_a_model_has_no_flag(self):
        run = Recorder((0, '{"id": "t1"}', ""))
        Board(run).create_task("b", title="T", body="", assignee="a", workdir="/w", key="k")
        self.assertNotIn("--model", run.calls[0][0])

    def test_fakeboard_crons(self):
        fake = FakeBoard()
        fake.cron_fail["61 9 * * 1"] = "Failed: out of range"
        a = fake.cron_create("n1", "0 9 * * 1", "n1.sh")
        b = fake.cron_create("n2", "every 1h", "n2.sh")
        self.assertEqual((a, b), ("c1", "c2"))
        with self.assertRaises(BoardError):
            fake.cron_create("n3", "61 9 * * 1", "n3.sh")
        self.assertEqual(fake.cron_jobs(), [("c1", "n1"), ("c2", "n2")])
        fake.cron_remove("c1")
        self.assertEqual(fake.cron_jobs(), [("c2", "n2")])
        with self.assertRaises(BoardError):
            fake.cron_remove("c1")
        self.assertEqual(fake.crons["c2"], {"name": "n2", "schedule": "every 1h", "script": "n2.sh"})
        t = fake.create_task("b", title="T", body="", assignee="a", workdir="/w", key="k", model="m1")
        self.assertEqual(fake.tasks[t]["model"], "m1")

    def test_simple_commands(self):
        run = Recorder((0, "", ""))
        b = Board(run)
        b.comment("b", "t1", "hello")
        b.block("b", "t1", "why")
        b.unblock("b", "t1")
        b.archive("b", ["t1", "t2"])
        b.link("b", "t1", "t2")
        b.remove_board("b")
        b.delete_profile("of-demo-w")
        self.assertEqual([c[0] for c in run.calls], [
            ["hermes", "kanban", "--board", "b", "comment", "t1", "--author", "open-factory", "--", "hello"],
            ["hermes", "kanban", "--board", "b", "block", "t1", "--kind", "needs_input", "--", "why"],
            ["hermes", "kanban", "--board", "b", "unblock", "t1"],
            ["hermes", "kanban", "--board", "b", "archive", "t1", "t2"],
            ["hermes", "kanban", "--board", "b", "link", "t1", "t2"],
            ["hermes", "kanban", "boards", "rm", "b"],
            ["hermes", "profile", "delete", "-y", "of-demo-w"],
        ])

    def test_free_text_that_looks_like_an_option_follows_a_double_dash(self):
        run = Recorder((0, '{"id": "t1"}', ""))
        b = Board(run)
        b.create_task("b", title="--force", body="", assignee="a", workdir="/w", key="k")
        b.comment("b", "t1", "-y")
        b.block("b", "t1", "--help")
        self.assertEqual([c[0][-2:] for c in run.calls], [["--", "--force"], ["--", "-y"], ["--", "--help"]])

    def test_nonzero_exit_raises_with_stderr_tail(self):
        with self.assertRaises(BoardError) as ctx:
            Board(Recorder((1, "", "boom"))).comment("b", "t1", "x")
        self.assertIn("boom", str(ctx.exception))

    def test_stderr_tail_is_limited(self):
        with self.assertRaises(BoardError) as ctx:
            Board(Recorder((1, "", "A" * 1000 + "end"))).comment("b", "t1", "x")
        self.assertTrue(str(ctx.exception).endswith("A" * 297 + "end"))
        self.assertNotIn("A" * 298 + "end", str(ctx.exception))

    def test_ensure_board_creates(self):
        run = Recorder((0, "", ""))
        Board(run).ensure_board("of-demo", "Demo")
        self.assertEqual(run.calls[0][0], ["hermes", "kanban", "boards", "create", "of-demo", "--name", "Demo"])
        self.assertEqual(len(run.calls), 1)

    def test_ensure_board_tolerates_existing(self):
        run = Recorder((1, "", "exists"), (0, "default\nof-demo  Demo\n", ""))
        Board(run).ensure_board("of-demo", "Demo")
        self.assertEqual(run.calls[1][0], ["hermes", "kanban", "boards", "list"])

    def test_ensure_board_raises_when_absent(self):
        run = Recorder((1, "", "nope"), (0, "default\n", ""))
        with self.assertRaises(BoardError):
            Board(run).ensure_board("of-demo", "Demo")


class FakeBoardBehaviour(unittest.TestCase):
    def test_fakeboard_idempotency_and_parent_status(self):
        fb = FakeBoard()
        a = fb.create_task("b", title="A", body="", assignee="w", workdir="/w", key="ka")
        self.assertEqual(fb.create_task("b", title="A", body="", assignee="w", workdir="/w", key="ka"), a)
        self.assertEqual(len(fb.tasks), 1)
        self.assertEqual(a, "t1")
        self.assertEqual(fb.tasks[a]["status"], "ready")
        c = fb.create_task("b", title="C", body="", assignee="w", workdir="/w", key="kc", parent=a)
        self.assertEqual(fb.tasks[c]["status"], "todo")
        fb.finish(a, "done it")
        self.assertEqual(fb.tasks[c]["status"], "ready")
        self.assertEqual(fb.show("b", a).summary, "done it")
        self.assertEqual(fb.show("b", a).status, "done")

    def test_fakeboard_comments_block_unblock(self):
        fb = FakeBoard()
        t = fb.create_task("b", title="A", body="", assignee="w", workdir="/w", key="k")
        fb.block("b", t, "why")
        self.assertEqual(fb.show("b", t).status, "blocked")
        fb.human_comment(t, "teal", 5)
        fb.unblock("b", t)
        info = fb.show("b", t)
        self.assertEqual(info.status, "ready")
        self.assertEqual(info.comments, [Comment("default", "teal", 5)])
        fb.comment("b", t, "note")
        self.assertEqual(fb.show("b", t).comments[-1].author, "open-factory")
        self.assertEqual(fb.calls[0][0], "create_task")
        self.assertIn(("block", "b", t, "why"), fb.calls)


if __name__ == "__main__":
    unittest.main()
