import textwrap
import unittest
from collections import deque

from blueprint import Edge, parse_blueprint
from engine import (Frame, IllegalMove, Step, choose, driver_of, finish_work, from_json, initial, options,
                    to_json)
from helpers import MINIMAL_FACTORY, TmpDirMixin, example_dirs, make_tree
from loader import load_tree

WORKER = "---\nworkerRole: custom\n---\nHelp.\n"

NESTED = """
    worker: foreman
    start: {to: n}
    stages:
      n:
        worker: a
        start: {to: n1}
        stages:
          n1: {prompt: do n1, to: end}
        to: last
      last: {worker: foreman, prompt: do last, to: end}
"""


class Engine(TmpDirMixin, unittest.TestCase):
    def bp(self, yaml_text: str, allow: tuple[str, ...] = ()):
        overlay = {"factory.yaml": MINIMAL_FACTORY + "blueprint:\n" + textwrap.indent(textwrap.dedent(yaml_text), "  ")}
        overlay.update({f"workers/{w}/worker.md": WORKER for w in ("a", "b")})
        bp, findings = parse_blueprint(load_tree(make_tree(self.tmp, overlay))[0])
        self.assertEqual([f.code for f in findings if f.code not in allow], [])
        return bp

    def test_linear_auto_enters_first_stage(self):
        bp = self.bp("""
            worker: foreman
            start: {to: one}
            stages:
              one: {prompt: p, to: two}
              two: {prompt: p, to: end}
        """)
        step = initial(bp)
        self.assertEqual((step.kind, step.worker, step.frames[-1].at, step.entered), ("work", "foreman", "one", ("one",)))
        self.assertEqual(step.frames, (Frame("", "foreman", "one", "work"),))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker, step.frames[-1].at, step.entered), ("work", "foreman", "two", ("two",)))
        step = finish_work(bp, step.frames)
        self.assertEqual(step, Step("done", "", (), (), ()))

    CONDITIONAL_START = """
        worker: foreman
        start:
          to:
            - {stage: one, when: small}
            - {stage: two, when: large}
        stages:
          one: {prompt: p, to: end}
          two: {worker: a, prompt: p, to: end}
    """

    def test_conditional_start_needs_a_route(self):
        bp = self.bp(self.CONDITIONAL_START)
        step = initial(bp)
        self.assertEqual((step.kind, step.worker, step.entered), ("route", "foreman", ()))
        self.assertEqual(step.frames, (Frame("", "foreman", "start", "route"),))
        self.assertEqual(options(bp, step.frames), [Edge("one", "small"), Edge("two", "large")])
        step = choose(bp, step.frames, "two")
        self.assertEqual((step.kind, step.worker, step.entered), ("work", "a", ("two",)))
        self.assertEqual(step.frames, (Frame("", "foreman", "two", "work"),))

    def test_illegal_target_is_refused(self):
        bp = self.bp("""
            worker: foreman
            start:
              to:
                - {stage: n, when: nested}
                - {stage: last, when: plain}
            stages:
              n:
                worker: a
                start: {to: n1}
                stages:
                  n1: {prompt: p, to: end}
                to: last
              last: {prompt: p, to: end}
        """, allow=("E_BP_END_UNREACHABLE",))  # the validator wants an explicit end; the engine copes anyway
        frames = initial(bp).frames
        with self.assertRaises(IllegalMove):
            choose(bp, frames, "nowhere")
        with self.assertRaises(IllegalMove):
            choose(bp, frames, "n1")
        with self.assertRaises(IllegalMove):
            choose(bp, frames, "end")

    def test_child_stage_then_route_by_driver(self):
        bp = self.bp("""
            worker: foreman
            start: {to: x}
            stages:
              x:
                worker: a
                prompt: p
                to:
                  - {stage: end, when: good}
                  - {stage: x, when: bad}
        """)
        step = initial(bp)
        self.assertEqual((step.kind, step.worker), ("work", "a"))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("route", "foreman", (), ()))
        self.assertEqual(step.frames, (Frame("", "foreman", "x", "route"),))
        self.assertEqual(options(bp, step.frames), [Edge("end", "good"), Edge("x", "bad")])

    def test_single_unconditional_edge_is_followed_without_a_route(self):
        bp = self.bp("""
            worker: foreman
            start: {to: x}
            stages:
              x: {worker: a, prompt: p, to: y}
              y: {worker: b, prompt: p, to: end}
        """)
        step = finish_work(bp, initial(bp).frames)
        self.assertEqual((step.kind, step.worker, step.entered), ("work", "b", ("y",)))
        self.assertEqual(step.frames, (Frame("", "foreman", "y", "work"),))

    def test_nested_scope_descends_and_returns(self):
        bp = self.bp(NESTED.replace("start: {to: n}", "start: {to: [{stage: n, when: go}]}", 1))
        step = initial(bp)
        self.assertEqual(step.kind, "route")
        step = choose(bp, step.frames, "n")
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("work", "a", ("n", "n1"), ()))
        self.assertEqual(step.frames, (Frame("", "foreman", "n", "work"), Frame("n", "a", "n1", "work")))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("work", "foreman", ("last",), ("n",)))
        self.assertEqual(step.frames, (Frame("", "foreman", "last", "work"),))
        self.assertEqual(finish_work(bp, step.frames).kind, "done")

    def test_nested_scope_with_conditional_start_routes_to_its_driver(self):
        bp = self.bp("""
            worker: foreman
            start: {to: n}
            stages:
              n:
                worker: a
                start:
                  to:
                    - {stage: n1, when: small}
                    - {stage: n2, when: large}
                stages:
                  n1: {worker: b, prompt: p, to: end}
                  n2: {prompt: p, to: end}
                to: end
        """)
        step = initial(bp)
        self.assertEqual((step.kind, step.worker, step.entered), ("route", "a", ("n",)))
        self.assertEqual(step.frames, (Frame("", "foreman", "n", "work"), Frame("n", "a", "start", "route")))
        self.assertEqual(options(bp, step.frames), [Edge("n1", "small"), Edge("n2", "large")])
        step = choose(bp, step.frames, "n1")
        self.assertEqual((step.kind, step.worker, step.entered), ("work", "b", ("n1",)))
        step = finish_work(bp, step.frames)
        self.assertEqual(step, Step("done", "", (), (), ("n",)))

    def test_loop_revisits_a_stage(self):
        bp = self.bp("""
            worker: foreman
            start: {to: draft}
            stages:
              draft: {worker: a, prompt: p, to: check}
              check:
                prompt: p
                to:
                  - {stage: draft, when: weak}
                  - {stage: end, when: fine}
        """)
        step = initial(bp)
        self.assertEqual((step.worker, step.entered), ("a", ("draft",)))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker, step.entered), ("work", "foreman", ("check",)))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker), ("route", "foreman"))
        step = choose(bp, step.frames, "draft")
        self.assertEqual((step.kind, step.worker, step.entered), ("work", "a", ("draft",)))
        step = finish_work(bp, step.frames)
        self.assertEqual(step.entered, ("check",))
        step = finish_work(bp, step.frames)
        self.assertEqual(choose(bp, step.frames, "end"), Step("done", "", (), (), ()))

    def test_stage_without_edges_ends_its_scope(self):
        bp = self.bp("""
            worker: foreman
            start: {to: n}
            stages:
              n:
                worker: a
                start: {to: n1}
                stages:
                  n1: {prompt: p}
                to: last
              last: {prompt: p, to: end}
        """, allow=("E_BP_END_UNREACHABLE",))  # the validator wants an explicit end; the engine copes anyway
        frames = initial(bp).frames
        self.assertEqual(options(bp, frames), [Edge("end", None)])
        step = finish_work(bp, frames)
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("work", "foreman", ("last",), ("n",)))

    def test_entry_at_stage_ends_at_its_scope(self):
        bp = self.bp(NESTED)
        step = initial(bp, "n1")
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("work", "a", ("n1",), ()))
        self.assertEqual(step.frames, (Frame("n", "a", "n1", "work"),))
        self.assertEqual(finish_work(bp, step.frames), Step("done", "", (), (), ()))

    def test_entry_at_a_nested_scope_descends(self):
        bp = self.bp(NESTED)
        step = initial(bp, "n")
        self.assertEqual((step.worker, step.entered), ("a", ("n", "n1")))
        step = finish_work(bp, step.frames)
        self.assertEqual((step.kind, step.worker, step.entered, step.left), ("work", "foreman", ("last",), ("n",)))

    def test_unknown_entry_stage(self):
        bp = self.bp(NESTED)
        for name in ("nowhere", "start", "end"):
            with self.assertRaises(IllegalMove):
                initial(bp, name)

    def test_driver_of(self):
        bp = self.bp(NESTED)
        self.assertEqual(driver_of(bp, ""), "foreman")
        self.assertEqual(driver_of(bp, "n"), "a")
        with self.assertRaises(IllegalMove):
            driver_of(bp, "last")

    def test_frames_round_trip_json(self):
        bp = self.bp(NESTED)
        frames = initial(bp).frames
        self.assertEqual(len(frames), 2)
        self.assertEqual(from_json(to_json(frames)), frames)
        self.assertEqual(from_json(to_json(())), ())

    def test_automatic_loop_is_refused(self):
        bp = self.bp(NESTED)
        # Validation forbids it, but make n1 a nested scope whose only start edge re-enters itself.
        n1 = bp.stages["n1"]
        n1.scope, n1.start, n1.children = "n1", [Edge("n1", None)], ["n1"]
        with self.assertRaisesRegex(IllegalMove, "blueprint loops without a decision"):
            initial(bp)

    def test_every_example_blueprint_can_reach_done(self):
        checked = 0
        for folder in example_dirs():
            tree, _ = load_tree(folder)
            bp, _ = parse_blueprint(tree)
            if bp is None:
                continue
            checked += 1
            with self.subTest(example=folder.name):
                self.assertTrue(self.reaches_done(bp), f"{folder.name} never reaches done")
        self.assertGreater(checked, 0)

    @staticmethod
    def reaches_done(bp) -> bool:
        seen, todo = set(), deque([initial(bp)])
        while todo and len(seen) < 2000:
            step = todo.popleft()
            if step.kind == "done":
                return True
            if step.frames in seen:
                continue
            seen.add(step.frames)
            if step.kind == "work":
                todo.append(finish_work(bp, step.frames))
            else:
                todo.extend(choose(bp, step.frames, e.to) for e in options(bp, step.frames))
        return False


if __name__ == "__main__":
    unittest.main()
