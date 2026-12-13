"""The blueprint state machine (SPEC §5.3; design section 8 rules 2, 4, 5 and 10).

Pure: no I/O, no store, no board. A run's position is a stack of frames, one per scope it is
inside, outermost first. Each function takes a stack and returns a Step that says who acts next.
"""
import json
from dataclasses import dataclass

try:
    from .blueprint import Blueprint, Edge
except ImportError:
    from blueprint import Blueprint, Edge

MAX_FOLLOWS = 1000


class IllegalMove(Exception):
    pass


@dataclass(frozen=True)
class Frame:
    scope: str     # "" for the root scope, else the nested-scope stage's name
    driver: str    # the worker that drives this scope
    at: str        # "start", or the name of a stage in this scope
    phase: str     # "work" | "route"


@dataclass(frozen=True)
class Step:
    kind: str                   # "work" | "route" | "done"
    worker: str                 # who acts next; "" when done
    frames: tuple[Frame, ...]   # the new stack; () when done
    entered: tuple[str, ...]    # stages entered by this step, outermost first
    left: tuple[str, ...]       # nested scopes that reached end in this step, innermost first


def driver_of(bp: Blueprint, scope: str) -> str:
    if scope == "":
        return bp.worker
    stage = bp.stages.get(scope)
    if stage is None or stage.start is None:
        raise IllegalMove(f"'{scope}' is not a scope in this blueprint")
    return stage.worker


def options(bp: Blueprint, frames: tuple[Frame, ...]) -> list[Edge]:
    if not frames:
        return []
    top = frames[-1]
    if top.at == "start":
        if top.scope == "":
            return list(bp.start)
        return list(bp.stages[top.scope].start or [])
    return list(bp.stages[top.at].edges) or [Edge("end", None)]


class _Mover:
    """Applies one call's moves, collecting what was entered and left."""

    def __init__(self, bp: Blueprint, frames: tuple[Frame, ...]):
        self.bp = bp
        self.stack = list(frames)
        self.entered: list[str] = []
        self.left: list[str] = []
        self.follows = 0

    def step(self, kind: str, worker: str) -> Step:
        return Step(kind, worker, tuple(self.stack), tuple(self.entered), tuple(self.left))

    def enter(self, to: str) -> Step:
        """Enter `to` from the top frame, then keep taking automatic edges until someone must act."""
        while True:
            top = self.stack[-1]
            if to == "end":
                self.stack.pop()
                if not self.stack:
                    # The bottom frame: the root scope, or an entry stage's scope (rule 10) whose
                    # nested-scope stage was never entered, so there is nothing to leave.
                    return Step("done", "", (), tuple(self.entered), tuple(self.left))
                self.left.append(top.scope)
                parent = self.stack[-1]
                self.stack[-1] = Frame(parent.scope, parent.driver, parent.at, "route")
            else:
                stage = self.bp.stages[to]
                self.entered.append(to)
                self.stack[-1] = Frame(top.scope, top.driver, to, "work")
                if stage.start is None:
                    return self.step("work", stage.worker)
                self.stack.append(Frame(to, stage.worker, "start", "route"))
            nxt = self.automatic()
            if nxt is None:
                return self.step("route", self.stack[-1].driver)
            to = nxt

    def follow(self) -> Step:
        nxt = self.automatic()
        if nxt is None:
            return self.step("route", self.stack[-1].driver)
        return self.enter(nxt)

    def automatic(self) -> str | None:
        """Rule 6: a frame in route phase with exactly one unconditional edge takes it at once."""
        edges = options(self.bp, tuple(self.stack))
        if self.stack[-1].phase != "route" or len(edges) != 1 or edges[0].when is not None:
            return None
        self.follows += 1
        if self.follows > MAX_FOLLOWS:
            raise IllegalMove("blueprint loops without a decision")
        return edges[0].to


def _check(frames: tuple[Frame, ...]) -> None:
    if not frames:
        raise IllegalMove("the run has already finished")


def choose(bp: Blueprint, frames: tuple[Frame, ...], to: str) -> Step:
    _check(frames)
    legal = [e.to for e in options(bp, frames)]
    if to not in legal:
        allowed = ", ".join(legal) or "none"
        raise IllegalMove(f"'{to}' is not a legal next stage here; legal: {allowed}")
    return _Mover(bp, frames).enter(to)


def finish_work(bp: Blueprint, frames: tuple[Frame, ...]) -> Step:
    _check(frames)
    top = frames[-1]
    m = _Mover(bp, frames)
    m.stack[-1] = Frame(top.scope, top.driver, top.at, "route")
    return m.follow()


def initial(bp: Blueprint, entry_stage: str | None = None) -> Step:
    if entry_stage is None:
        return _Mover(bp, (Frame("", bp.worker, "start", "route"),)).follow()
    stage = bp.stages.get(entry_stage)
    if stage is None:
        raise IllegalMove(f"'{entry_stage}' is not a stage in this blueprint")
    frame = Frame(stage.scope, driver_of(bp, stage.scope), "start", "route")
    return _Mover(bp, (frame,)).enter(entry_stage)


def to_json(frames: tuple[Frame, ...]) -> str:
    return json.dumps([{"scope": f.scope, "driver": f.driver, "at": f.at, "phase": f.phase} for f in frames])


def from_json(text: str) -> tuple[Frame, ...]:
    return tuple(Frame(d["scope"], d["driver"], d["at"], d["phase"]) for d in json.loads(text))
