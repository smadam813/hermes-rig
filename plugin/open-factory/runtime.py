"""Runs: start, and queue the board tasks that do the work (store first, board second)."""
import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path

try:
    from . import compile as compiler, engine, paths, prompts, repos
    from .prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from .resolve import slug as slugify
    from .store import Store, event, insert, one, rows, update
except ImportError:
    import compile as compiler
    import engine
    import paths
    import prompts
    import repos
    from prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from resolve import slug as slugify
    from store import Store, event, insert, one, rows, update

__all__ = ["MAX_OUTPUT_CHARS", "MAX_REQUEUES", "RunError", "Runtime"]

MAX_REQUEUES = 2   # rule 9: a stage that ends without a legal advance is queued again at most this often
ACTIVE_RUN = ("running", "waiting")


class RunError(Exception):
    """`code`: unknown_factory | unknown_run | unknown_stage | not_paused | no_open_gate | finished."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _internal(exc: Exception) -> dict:
    return {"result": "error", "error": "internal",
            "message": f"The factory tool failed ({type(exc).__name__}: {exc}); stop and report this."}


class Runtime:
    def __init__(self, store: Store, board, settings: dict, now: Callable[[], float] = time.time):
        self.store, self.board, self.settings, self.now = store, board, settings, now

    def _compiled(self, factory: str):
        """Find an applied factory by slug, then by name."""
        for candidate in (factory, slugify(factory)):
            try:
                return compiler.load_compiled(candidate)
            except KeyError:
                pass
        for d in compiler.list_compiled():
            if d["name"] == factory:
                return compiler.load_compiled(d["slug"])
        raise RunError("unknown_factory", f"No applied factory '{factory}'.")

    def _worktrees(self, compiled, workdir: Path, run_id: str) -> None:
        names = [key.split("/", 1)[1] for key in compiled.checkout]
        for key in compiled.checkout:
            owner, name = key.split("/", 1)
            folder = f"{owner}-{name}" if names.count(name) > 1 else name
            repos.add_worktree(Path(compiled.repos[key]), workdir / folder, f"factory/{run_id}")

    def start_run(self, factory: str, request: str, entry_stage: str | None = None) -> str:
        compiled = self._compiled(factory)
        bp = compiled.blueprint
        step = None
        if bp is not None:
            try:
                step = engine.initial(bp, entry_stage)
            except engine.IllegalMove as exc:
                raise RunError("unknown_stage", str(exc)) from exc
        elif entry_stage is not None:
            raise RunError("unknown_stage", f"'{entry_stage}' is not a stage: this factory has no blueprint.")
        run_id = "r" + secrets.token_hex(4)
        workdir = paths.workspaces_root(self.settings) / "runs" / run_id
        workdir.mkdir(parents=True, exist_ok=True)
        self._worktrees(compiled, workdir, run_id)
        now = self.now()
        with self.store.tx() as c:
            fields = dict(run_id=run_id, state="pending", after_task=None, created_at=now)
            if step is not None:
                insert(c, "runs", id=run_id, factory=compiled.slug, board=compiled.board, request=request,
                       status="running", entry_stage=entry_stage, workdir=str(workdir),
                       frames=engine.to_json(step.frames), created_at=now, updated_at=now)
                top = step.frames[-1]
                aid = insert(c, "assignments", kind=step.kind, worker=step.worker, scope=top.scope,
                             stage=top.at, **fields)
                for name in step.entered:
                    stage = bp.stages[name]
                    if stage.start is None:
                        insert(c, "visits", run_id=run_id, assignment_id=aid, scope=stage.scope, stage=name,
                               worker=stage.worker, state="active", started_at=now)
                event(c, run_id, "run_started", factory=compiled.slug, entry_stage=entry_stage)
            else:
                foreman = next(n for n, w in compiled.resolved.workers.items() if w.role == "foreman")
                insert(c, "runs", id=run_id, factory=compiled.slug, board=compiled.board, request=request,
                       status="running", entry_stage=None, workdir=str(workdir), frames="[]",
                       created_at=now, updated_at=now)
                insert(c, "assignments", kind="single", worker=foreman, scope="", stage="", final=1, **fields)
                event(c, run_id, "run_started", factory=compiled.slug, entry_stage=None)
        self.materialize(run_id)
        return run_id

    def _history(self, c, run_id: str) -> list[dict]:
        history = []
        for v in rows(c, "SELECT * FROM visits WHERE run_id=? AND state='done' ORDER BY id", run_id):
            try:
                outputs = json.loads(v["outputs"]) if v["outputs"] else None
            except ValueError:
                outputs = v["outputs"]
            gates = [{"name": g["name"], "answer": g["answer"]} for g in
                     rows(c, "SELECT * FROM gates WHERE visit_id=? AND answer IS NOT NULL ORDER BY id", v["id"])]
            history.append({"stage": v["stage"], "worker": v["worker"], "outputs": outputs, "gates": gates})
        return history

    def materialize(self, run_id: str) -> list[str]:
        """Create the board task of every pending assignment whose predecessor is done. Returns new task ids."""
        with self.store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
            if run is None:
                raise RunError("unknown_run", f"No run {run_id}.")
            if run["status"] in ("cancelled", "done"):
                return []
            pending = rows(c, "SELECT * FROM assignments WHERE run_id=? AND state='pending' ORDER BY id", run_id)
            history = self._history(c, run_id)
        if not pending:
            return []
        compiled = self._compiled(run["factory"])
        bp = compiled.blueprint
        created = []
        for a in pending:
            if a["after_task"] is not None and self.board.show(run["board"], a["after_task"]).status != "done":
                continue
            stage = bp.stages.get(a["stage"]) if bp is not None and a["kind"] == "work" else None
            options = engine.options(bp, engine.from_json(run["frames"])) if a["kind"] == "route" else []
            body = task_body(run=run, factory_name=compiled.name, kind=a["kind"], stage=stage, options=options,
                             history=history, note=a["note"])
            title = task_title(run_id, a["kind"], a["stage"], run["request"])
            task_id = self.board.create_task(run["board"], title=title, body=body,
                                             assignee=compiled.profiles[a["worker"]], workdir=run["workdir"],
                                             key=f"of:{run_id}:{a['id']}", parent=a["after_task"])
            with self.store.tx() as c:
                update(c, "assignments", a["id"], task_id=task_id, state="active")
            created.append(task_id)
        return created

    # --- Worker tools: the shared checks, status and advance ----------------------------------

    def _check(self, c, task_id: str | None, profile: str | None):
        """The checks every worker tool makes, in order (Review Focus 5).

        Returns a rejection dict, or (run, assignment, compiled) for the calling task.
        """
        a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id) if task_id else None
        run = one(c, "SELECT * FROM runs WHERE id=?", a["run_id"]) if a is not None else None
        if run is None:
            return prompts.rejection("not_in_run")
        compiled = self._compiled(run["factory"])
        if compiled.profiles.get(a["worker"]) != profile:
            return prompts.rejection("wrong_worker")
        if run["status"] not in ACTIVE_RUN:
            return prompts.rejection("run_not_active", status=run["status"])
        if a["state"] in ("finished", "abandoned"):
            return prompts.rejection("not_current")
        return run, a, compiled

    @staticmethod
    def _latest_visit(c, run_id: str, stage: str):
        return one(c, "SELECT * FROM visits WHERE run_id=? AND stage=? ORDER BY id DESC LIMIT 1", run_id, stage)

    def _status(self, c, run, a, compiled) -> dict:
        out = {"result": "ok", "run": run["id"], "factory": compiled.name, "request": run["request"]}
        if a["state"] == "handed_off":
            return {**out, "mode": "complete", "instructions": prompts.complete_instructions(bool(a["final"]))}
        if a["kind"] not in ("work", "route"):
            return {**out, "mode": "single", "instructions": prompts.single_instructions()}
        bp = compiled.blueprint
        frames = engine.from_json(run["frames"])
        top = frames[-1]
        edges = [{"to": e.to, "when": e.when} for e in engine.options(bp, frames)]
        history = [{**h, "gates": {g["name"]: g["answer"] for g in h["gates"]}} for h in self._history(c, run["id"])]
        if a["kind"] == "route":
            return {**out, "mode": "route", "after": top.at, "next": edges, "history": history,
                    "instructions": prompts.route_instructions()}
        stage = bp.stages[a["stage"]]
        drives = a["worker"] == top.driver
        visit = self._latest_visit(c, run["id"], stage.name)
        answers = {g["name"]: g for g in rows(c, "SELECT * FROM gates WHERE visit_id=? ORDER BY id",
                                               visit["id"] if visit else None)}
        gates = [{"name": g.name, "when": g.when, "prompt": g.prompt, "outputs": g.outputs,
                  "state": answers[g.name]["state"] if g.name in answers else "pending",
                  "answer": answers[g.name]["answer"] if g.name in answers else None} for g in stage.gates]
        draft = None
        if visit is not None and any(visit[k] is not None for k in ("draft_outputs", "draft_to", "draft_reason")):
            draft = {"outputs": visit["draft_outputs"], "to": visit["draft_to"], "reason": visit["draft_reason"]}
        return {**out, "mode": "work",
                "stage": {"name": stage.name, "prompt": stage.prompt, "inputs": stage.inputs, "outputs": stage.outputs},
                "gates": gates, "next": edges if drives else [], "you_choose_next": drives, "draft": draft,
                "history": history,
                "instructions": prompts.work_instructions(you_choose_next=drives,
                                                          outputs_expected=bool(stage.outputs))}

    def status(self, task_id: str | None, profile: str | None) -> dict:
        try:
            with self.store.tx() as c:
                got = self._check(c, task_id, profile)
                if isinstance(got, dict):
                    return got
                return self._status(c, *got)
        except Exception as exc:  # a tool handler never raises
            return _internal(exc)

    def advance(self, task_id: str | None, profile: str | None, *, outputs: str | None = None,
                to: str | None = None, reason: str | None = None, gates: dict | None = None) -> dict:
        try:
            with self.store.tx() as c:
                got = self._check(c, task_id, profile)
                if isinstance(got, dict):
                    return got
                return self._advance(c, *got, outputs=outputs, to=to, reason=reason, gates=gates)
        except Exception as exc:  # a tool handler never raises
            return _internal(exc)

    def _advance(self, c, run, a, compiled, *, outputs, to, reason, gates) -> dict:
        if a["state"] == "handed_off":
            return self._handed_off(c, a)
        if a["kind"] not in ("work", "route"):
            return prompts.rejection("no_blueprint")
        bp = compiled.blueprint
        frames = engine.from_json(run["frames"])
        top = frames[-1]
        legal = [e.to for e in engine.options(bp, frames)]
        drives = a["worker"] == top.driver
        if a["kind"] == "work":
            stage = bp.stages[a["stage"]]
            if stage.outputs and not (outputs or "").strip():
                return prompts.rejection("outputs_required", stage=stage.name, expected=stage.outputs)
        if drives or a["kind"] == "route":
            if not to:
                return prompts.rejection("to_required", legal=legal)
            if to not in legal:
                return prompts.rejection("illegal_to", to=to, legal=legal)
        # Gates (Task 7) are checked here, before anything is recorded.
        now = self.now()
        if a["kind"] == "work":
            visit = self._latest_visit(c, run["id"], stage.name)
            if visit is not None:
                update(c, "visits", visit["id"], state="done", outputs=outputs, chosen_to=to if drives else None,
                       reason=reason, ended_at=now)
            recorded = outputs
            step = engine.choose(bp, frames, to) if drives else engine.finish_work(bp, frames)
        else:
            left = self._latest_visit(c, run["id"], top.at) if top.at != "start" else None
            recorded = None
            if left is not None:
                update(c, "visits", left["id"], chosen_to=to, reason=reason)
                recorded = left["outputs"]
            step = engine.choose(bp, frames, to)
        event(c, run["id"], "advanced", task=a["task_id"], worker=a["worker"], mode=a["kind"], stage=a["stage"],
              to=to if drives or a["kind"] == "route" else None)
        result = self._apply(c, run, a, compiled, step, recorded, now)
        if a["kind"] == "work" and not drives:
            result["note"] = prompts.NOT_DRIVER_NOTE
        return result

    def _apply(self, c, run, a, compiled, step: engine.Step, recorded, now: float) -> dict:
        """Save the engine's step: frames, visits, and who acts next."""
        bp = compiled.blueprint
        update(c, "runs", run["id"], frames=engine.to_json(step.frames), updated_at=now)
        for scope in step.left:   # a nested scope gets its visit when it finishes, with the outputs that ended it
            stage = bp.stages[scope]
            insert(c, "visits", run_id=run["id"], assignment_id=a["id"], scope=stage.scope, stage=scope,
                   worker=stage.worker, state="done", outputs=recorded, started_at=now, ended_at=now)
        if step.kind == "done":
            update(c, "assignments", a["id"], state="handed_off", final=1)
            return {"result": "run_complete", "instructions": prompts.run_complete_instructions()}
        top = step.frames[-1]
        same = step.worker == a["worker"]
        if same:
            update(c, "assignments", a["id"], kind=step.kind, scope=top.scope, stage=top.at)
            target = a["id"]
        else:
            update(c, "assignments", a["id"], state="handed_off")
            target = insert(c, "assignments", run_id=run["id"], kind=step.kind, worker=step.worker, scope=top.scope,
                            stage=top.at, state="pending", after_task=a["task_id"], created_at=now)
        for name in step.entered:
            stage = bp.stages[name]
            if stage.start is None:
                insert(c, "visits", run_id=run["id"], assignment_id=target, scope=stage.scope, stage=name,
                       worker=stage.worker, state="active", started_at=now)
        if same:
            run = one(c, "SELECT * FROM runs WHERE id=?", run["id"])
            a = one(c, "SELECT * FROM assignments WHERE id=?", a["id"])
            return {"result": "continue", "status": self._status(c, run, a, compiled)}
        return {"result": "handoff", "next_worker": step.worker,
                "instructions": prompts.handoff_instructions(step.worker)}

    def _handed_off(self, c, a) -> dict:
        """The answer to a repeated advance from a task that already handed off: nothing changes."""
        if a["final"]:
            return {"result": "run_complete", "instructions": prompts.run_complete_instructions()}
        nxt = one(c, "SELECT worker FROM assignments WHERE after_task=? ORDER BY id DESC LIMIT 1", a["task_id"])
        worker = nxt["worker"] if nxt is not None else ""
        return {"result": "handoff", "next_worker": worker, "instructions": prompts.handoff_instructions(worker)}

    # --- Board hooks: a task completed or blocked -------------------------------------------

    def task_completed(self, task_id: str, summary: str | None = None) -> None:
        """The board says the task is done. Safe to call twice, and from any process."""
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)
            if a is None or a["state"] in ("finished", "abandoned"):
                return
            run = one(c, "SELECT * FROM runs WHERE id=?", a["run_id"])
            now = self.now()
            ends_run = False
            if a["state"] == "handed_off":
                update(c, "assignments", a["id"], state="finished")
                ends_run = bool(a["final"])
            elif a["kind"] in ("single", "spawn"):
                update(c, "assignments", a["id"], state="finished")
                ends_run = a["kind"] == "single"
            else:   # active or gated: the task ended without a legal advance (rule 9)
                update(c, "assignments", a["id"], state="abandoned")
                if run["status"] in ACTIVE_RUN:
                    if a["attempt"] <= MAX_REQUEUES:
                        insert(c, "assignments", run_id=run["id"], kind=a["kind"], worker=a["worker"],
                               scope=a["scope"], stage=a["stage"], attempt=a["attempt"] + 1, state="pending",
                               after_task=task_id, note=prompts.REQUEUE_NOTE, created_at=now)
                        event(c, run["id"], "task_requeued", task=task_id, stage=a["stage"], attempt=a["attempt"] + 1)
                    else:
                        reason = f"{a['stage']}: finished {a['attempt']} times without calling factory_advance"
                        update(c, "runs", run["id"], status="paused", pause_reason=reason, updated_at=now)
                        event(c, run["id"], "run_paused", reason=reason)
            if ends_run and run["status"] in ACTIVE_RUN:
                update(c, "runs", run["id"], status="done", updated_at=now)
                event(c, run["id"], "run_done", task=task_id, summary=summary)
        self.materialize(a["run_id"])

    def task_blocked(self, task_id: str, reason: str | None = None) -> None:
        """The board says the task is blocked. A gate blocks its own task (`gated`); anything else pauses the run."""
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)
            if a is None or a["state"] in ("gated", "finished", "abandoned"):
                return
            run = one(c, "SELECT * FROM runs WHERE id=?", a["run_id"])
            if run["status"] not in ACTIVE_RUN:
                return
            why = f"task {task_id} was blocked: {reason}"
            update(c, "runs", run["id"], status="paused", pause_reason=why, updated_at=self.now())
            event(c, run["id"], "run_paused", reason=why)
