"""Runs: start, and queue the board tasks that do the work (store first, board second)."""
import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path

try:
    from . import compile as compiler, engine, paths, repos
    from .prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from .resolve import slug as slugify
    from .store import Store, event, insert, one, rows, update
except ImportError:
    import compile as compiler
    import engine
    import paths
    import repos
    from prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from resolve import slug as slugify
    from store import Store, event, insert, one, rows, update

__all__ = ["MAX_OUTPUT_CHARS", "RunError", "Runtime"]


class RunError(Exception):
    """`code`: unknown_factory | unknown_run | unknown_stage | not_paused | no_open_gate | finished."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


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
