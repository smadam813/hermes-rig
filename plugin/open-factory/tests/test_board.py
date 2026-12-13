import json
import unittest

from board import Board, BoardError, Comment
from helpers import FakeBoard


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
