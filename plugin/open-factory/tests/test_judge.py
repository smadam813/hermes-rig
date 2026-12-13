import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import judge

LABELS = ["approve", "block", "insufficient_evidence"]


class Render(unittest.TestCase):
    def test_render_shows_user_assistant_calls_and_tool_results(self):
        export = {"system_prompt": "SECRET-SOUL", "messages": [
            {"role": "user", "content": "Do it."},
            {"role": "assistant", "content": "", "reasoning": "thinking…", "tool_calls": [
                {"function": {"name": "terminal", "arguments": "{\"command\": \"echo hi\"}"}}]},
            {"role": "tool", "tool_name": "terminal", "content": "{\"output\": \"hi\"}"},
            {"role": "assistant", "content": "done"}]}
        text = judge.render_session(export)
        self.assertIn("USER:\nDo it.", text)
        self.assertIn('CALL terminal {"command": "echo hi"}', text)
        self.assertIn('TOOL terminal:\n{"output": "hi"}', text)
        self.assertIn("ASSISTANT:\ndone", text)
        self.assertNotIn("thinking", text)
        self.assertNotIn("SECRET-SOUL", text)

    def test_render_cuts_one_oversized_tool_result(self):
        text = judge.render_session({"messages": [
            {"role": "tool", "tool_name": "t", "content": "x" * 10_000}]})
        self.assertEqual(text.count("x"), 4000)
        self.assertIn("[cut 6000 characters]", text)

    def test_render_survives_odd_messages(self):
        for export in ({}, {"messages": "nope"}, {"messages": None}, [], None,
                       {"messages": [None, 3, "x", {"role": "assistant", "content": None},
                                     {"role": "assistant", "tool_calls": "oops"},
                                     {"role": "assistant", "tool_calls": [None, {"function": "f"}, {}]},
                                     {"role": "tool", "content": None}]}):
            self.assertIsInstance(judge.render_session(export), str)

    def test_message_without_string_content_keeps_its_calls(self):
        text = judge.render_session({"messages": [{"role": "assistant", "content": None, "tool_calls": [
            {"function": {"name": "n", "arguments": "{}"}}]}]})
        self.assertIn("CALL n {}", text)
        self.assertNotIn("ASSISTANT", text)


class Prompt(unittest.TestCase):
    def test_fit_keeps_the_start_and_the_end(self):
        text = "A" * 1000 + "B" * 1000
        out = judge.fit(text, 400)
        self.assertTrue(out.startswith("A" * 100))
        self.assertTrue(out.endswith("B" * 300))
        self.assertIn("[1600 characters of the conversation left out]", out)
        self.assertEqual(judge.fit("short", 400), "short")

    def test_messages_carry_rubric_labels_subject_and_transcript_in_order(self):
        m = judge.build_messages(rubric="RUBRIC", labels=[("approve", 1.0, "Good."), ("block", 0.2, "")],
                                 subject="SUBJECT", transcript="TRANSCRIPT")
        self.assertEqual([x["role"] for x in m], ["system", "user"])
        self.assertIn('{"label":', m[0]["content"])
        u = m[1]["content"]
        self.assertLess(u.index("# Rubric"), u.index("# Labels"))
        self.assertLess(u.index("# Labels"), u.index("# What is being graded"))
        self.assertLess(u.index("# What is being graded"), u.index("# Transcript"))
        self.assertIn("- approve (score 1.0): Good.", u)
        for part in ("RUBRIC", "SUBJECT", "TRANSCRIPT"):
            self.assertIn(part, u)


class Parse(unittest.TestCase):
    def test_parse_accepts_plain_fenced_and_wrapped_json(self):
        for text in ('{"label": "approve", "reason": "Fine."}',
                     '```json\n{"label": "approve", "reason": "Fine."}\n```',
                     'Here is my verdict: {"label": " Approve ", "reason": "Fine."} Thanks.',
                     'Draft {"note": 1} then {"label": "approve", "reason": "Fine."}'):
            self.assertEqual(judge.parse_reply(text, LABELS), ("approve", "Fine."))

    def test_parse_refuses_what_is_not_a_declared_label(self):
        for text in (None, "", "approve", '{"label": "excellent"}', '{"reason": "no label"}',
                     '{"label": 3}', "{broken"):
            with self.assertRaises(judge.JudgeError):
                judge.parse_reply(text, LABELS)

    def test_parse_error_quotes_the_reply(self):
        with self.assertRaises(judge.JudgeError) as caught:
            judge.parse_reply('{"label": "excellent"}', LABELS)
        self.assertIn("excellent", str(caught.exception))

    def test_parse_error_quote_is_cut(self):
        with self.assertRaises(judge.JudgeError) as caught:
            judge.parse_reply("z" * 1000, LABELS)
        self.assertLess(len(str(caught.exception)), 400)

    def test_reason_is_optional_and_cut(self):
        self.assertEqual(judge.parse_reply('{"label": "block"}', LABELS), ("block", ""))
        self.assertEqual(judge.parse_reply('{"label": "block", "reason": 5}', LABELS), ("block", ""))
        _, reason = judge.parse_reply(json.dumps({"label": "block", "reason": "r" * 5000}), LABELS)
        self.assertEqual(len(reason), judge.MAX_REASON_CHARS)


class Endpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_endpoint_reads_the_root_config(self):
        (self.root / "config.yaml").write_text("model:\n  base_url: http://h:8000/v1\n  api_key: k\n")
        self.assertEqual(judge.endpoint(self.root), ("http://h:8000/v1", "k"))

    def test_api_key_defaults_to_none(self):
        (self.root / "config.yaml").write_text("model:\n  base_url: http://h:8000/v1\n")
        self.assertEqual(judge.endpoint(self.root), ("http://h:8000/v1", "none"))

    def test_missing_base_url_or_file_is_an_error(self):
        with self.assertRaises(judge.JudgeError):
            judge.endpoint(self.root)
        for text in ("model: {}\n", "model:\n  base_url: 5\n", "- a\n", "model: x\n"):
            (self.root / "config.yaml").write_text(text)
            with self.assertRaises(judge.JudgeError) as caught:
                judge.endpoint(self.root)
            self.assertIn("model.base_url", str(caught.exception))


class Complete(unittest.TestCase):
    def serve(self, respond):
        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["path"] = self.path
                seen["headers"] = dict(self.headers)
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                respond(self)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/v1", seen

    @staticmethod
    def answer(body, status=200):
        def respond(h):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            h.send_response(status)
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
        return respond

    def test_complete_posts_and_returns_the_content(self):
        base, seen = self.serve(self.answer({"choices": [{"message": {"content": "REPLY"}}]}))
        self.assertEqual(judge.complete(base, "none", "m", [{"role": "user", "content": "x"}], 5), "REPLY")
        self.assertEqual(seen["path"], "/v1/chat/completions")
        self.assertEqual(seen["body"]["model"], "m")
        self.assertEqual(seen["body"]["temperature"], 0)
        self.assertEqual(seen["body"]["messages"], [{"role": "user", "content": "x"}])
        self.assertEqual(seen["headers"]["Authorization"], "Bearer none")
        self.assertEqual(seen["headers"]["Content-Type"], "application/json")

    def test_trailing_slash_in_base_url_is_fine(self):
        base, seen = self.serve(self.answer({"choices": [{"message": {"content": "R"}}]}))
        self.assertEqual(judge.complete(base + "/", "none", "m", [], 5), "R")
        self.assertEqual(seen["path"], "/v1/chat/completions")

    def test_complete_turns_every_failure_into_judge_error(self):
        def slow(h):
            time.sleep(1)
        cases = [(self.answer({"error": "x"}, 500), 5), (self.answer(b"not json"), 5),
                 (self.answer({"choices": []}), 5), (self.answer({"choices": [{"message": {"content": None}}]}), 5),
                 (self.answer({"choices": [{"message": {"content": ""}}]}), 5),
                 (self.answer([1]), 5), (slow, 0.2)]
        for respond, timeout in cases:
            base, _ = self.serve(respond)
            with self.assertRaises(judge.JudgeError):
                judge.complete(base, "none", "m", [], timeout)

    def test_garbage_and_truncated_replies_are_judge_errors(self):
        def garbage(h):
            h.wfile.write(b"not http at all\r\n\r\n")
            h.close_connection = True

        def truncated(h):
            h.send_response(200)
            h.send_header("Content-Length", "1000")
            h.end_headers()
            h.wfile.write(b'{"choices"')
            h.close_connection = True
        for respond in (garbage, truncated):
            base, _ = self.serve(respond)
            with self.assertRaises(judge.JudgeError):
                judge.complete(base, "none", "m", [], 5)

    def test_nothing_listening_is_a_judge_error(self):
        server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        port = server.server_port
        server.server_close()
        with self.assertRaises(judge.JudgeError):
            judge.complete(f"http://127.0.0.1:{port}/v1", "none", "m", [], 2)

    def test_unusable_base_url_is_a_judge_error(self):
        with self.assertRaises(judge.JudgeError):
            judge.complete("not a url", "none", "m", [], 1)


if __name__ == "__main__":
    unittest.main()
