"""Runs: start, and queue the board tasks that do the work (store first, board second)."""
import json
import os
import random
import secrets
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

try:
    from . import automations, compile as compiler, engine, paths, prompts, publish as publisher, repos, scorers
    from .board import ACTOR as BOARD_ACTOR, Board, BoardError
    from .github import GitHub, redact
    from .prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from .resolve import slug as slugify
    from .store import Store, event, insert, one, rows, update
    from .support import load_settings
except ImportError:
    import automations
    import compile as compiler
    import engine
    from board import ACTOR as BOARD_ACTOR, Board, BoardError
    from github import GitHub, redact
    import paths
    import prompts
    import publish as publisher
    import repos
    import scorers
    from prompts import MAX_OUTPUT_CHARS, task_body, task_title
    from resolve import slug as slugify
    from store import Store, event, insert, one, rows, update
    from support import load_settings

__all__ = ["GATE_BLOCK_GRACE", "MAX_OUTPUT_CHARS", "MAX_REQUEUES", "NO_ANSWER", "RETRY_NOTE", "RunError", "Runtime",
           "default_runtime", "log_exception"]

MAX_REQUEUES = 2   # rule 9: a stage that ends without a legal advance is queued again at most this often
ACTIVE_RUN = ("running", "waiting")
OPEN_RUN = (*ACTIVE_RUN, "paused")   # a run an automation's next firing waits for
NO_ANSWER = "(unblocked without an answer)"   # a gated task was unblocked with no comment from a person
BLOCK_REASON_CHARS = 200
FINISHED_RUN = ("done", "cancelled")
# Seconds a newly opened gate is left alone before a missing gate_blocked event means its block failed: until
# then the tool call that opened it may still be commenting and blocking. Mirrors hooks.RECONCILE_EVERY (hooks
# imports this module, so it cannot be imported from there).
GATE_BLOCK_GRACE = 60.0
RETRY_NOTE = "This stage is being retried after the run was paused."


class RunError(Exception):
    """`code`: unknown_factory | unknown_run | unknown_stage | unknown_worker | not_paused | no_open_gate | finished
    | unknown_automation | empty_automation | automation_active (with `run` and `status`: the open run in the way)
    | fetch_failed."""

    def __init__(self, code: str, message: str = "", *, run: str | None = None, status: str | None = None):
        super().__init__(message or code)
        self.code = code
        self.run, self.status = run, status


def log_exception(context: str) -> None:
    """Append `context` and the exception being handled to $OPEN_FACTORY_HOME/plugin.log. Never raises."""
    try:
        path = paths.home() / "plugin.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} pid {os.getpid()} {context}\n{traceback.format_exc()}")
    except Exception:
        pass


def _internal(exc: Exception) -> dict:
    return {"result": "rejected", "error": "internal",
            "message": f"The factory tool failed ({type(exc).__name__}: {exc}); stop and report this."}


@dataclass
class _GateOpened:
    """A gate was opened in the store; the board must still be told (store first, board second)."""
    board: str
    task_id: str
    gate: str
    question: str
    run_id: str
    gate_id: int


@dataclass
class _Spawned:
    """A spawn assignment was stored; the board must still get its task (store first, board second)."""
    run_id: str
    assignment_id: int
    caller_task: str
    worker: str


@dataclass
class _Checkout:
    """A repository a run checks out. `base` and `base_sha` are set for a GitHub clone only: the default branch
    and the commit the run's branch starts from, read after a fetch when the run starts."""
    key: str
    path: Path
    worktree: Path
    base: str | None = None
    base_sha: str | None = None


class Runtime:
    def __init__(self, store: Store, board, settings: dict, now: Callable[[], float] = time.time, github=None):
        self.store, self.board, self.settings, self.now = store, board, settings, now
        self.github = github   # None until something needs gh: see gh()
        self.last_board_error: str | None = None   # set by start_run when the run is stored but its task is not
        self.rng: Callable[[], float] = random.random   # decides sampling; tests replace it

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

    def gh(self):
        """The GitHub client, made on first use."""
        if self.github is None:
            self.github = GitHub()
        return self.github

    @staticmethod
    def _checkouts(compiled, workdir: Path, extra_repos=()) -> list[_Checkout]:
        """The repositories a run checks out. Each GitHub clone is fetched first, so the run starts from its
        current default branch even if that was renamed after apply. Runs git: never call inside a transaction."""
        keys = [*compiled.checkout, *(k for k in extra_repos if k not in compiled.checkout)]
        names = [key.split("/", 1)[1] for key in keys]
        out = []
        for key in keys:
            owner, name = key.split("/", 1)
            folder = f"{owner}-{name}" if names.count(name) > 1 else name
            checkout = _Checkout(key, Path(compiled.repos[key]), workdir / folder)
            if key in compiled.github:
                try:
                    repos.fetch(checkout.path)
                    checkout.base = repos.default_branch(checkout.path)
                    checkout.base_sha = repos.rev(checkout.path, "origin/" + checkout.base)
                except repos.RepoError as exc:   # not chained: the raw message may hold the token
                    raise RunError("fetch_failed", f"Could not fetch {key}, so the run was not started: "
                                                   f"{redact(str(exc))}") from None
            out.append(checkout)
        return out

    def start_run(self, factory: str, request: str, entry_stage: str | None = None, *, worker: str | None = None,
                  automation: str | None = None, model: str | None = None, model_worker: str | None = None,
                  extra_repos=()) -> str:
        """Start a run. `worker`: one task for that worker, with no stages. `model`: the model `model_worker`'s
        tasks in this run use. `extra_repos`: "owner/name" keys checked out besides the factory's own."""
        if model is not None and model_worker is None:
            raise ValueError("model needs model_worker")
        compiled = self._compiled(factory)
        bp = compiled.blueprint
        step = None
        if worker is not None:
            if entry_stage is not None:
                raise RunError("unknown_stage", f"A run for worker '{worker}' has no stages, so it cannot start "
                                                f"at '{entry_stage}'.")
            if worker not in compiled.resolved.workers:
                raise RunError("unknown_worker", f"Factory '{compiled.name}' has no worker '{worker}'.")
        elif bp is not None:
            try:
                step = engine.initial(bp, entry_stage)
            except engine.IllegalMove as exc:
                raise RunError("unknown_stage", str(exc)) from exc
        elif entry_stage is not None:
            raise RunError("unknown_stage", f"'{entry_stage}' is not a stage: this factory has no blueprint.")
        run_id = "r" + secrets.token_hex(4)
        workdir = paths.workspaces_root(self.settings) / "runs" / run_id
        checkouts = self._checkouts(compiled, workdir, extra_repos)   # before the folder: a failed fetch leaves none
        workdir.mkdir(parents=True, exist_ok=True)
        branch = f"factory/{run_id}"
        for co in checkouts:
            repos.add_worktree(co.path, co.worktree, branch, start=f"origin/{co.base}" if co.base else None)
        now = self.now()
        overrides = json.dumps({"worker": model_worker, "model": model}) if model is not None else None
        with self.store.tx() as c:
            fields = dict(run_id=run_id, state="pending", after_task=None, created_at=now)
            if step is not None:
                insert(c, "runs", id=run_id, factory=compiled.slug, board=compiled.board, request=request,
                       status="running", entry_stage=entry_stage, workdir=str(workdir),
                       frames=engine.to_json(step.frames), automation=automation, overrides=overrides,
                       created_at=now, updated_at=now)
                top = step.frames[-1]
                aid = insert(c, "assignments", kind=step.kind, worker=step.worker, scope=top.scope,
                             stage=top.at, **fields)
                for name in step.entered:
                    stage = bp.stages[name]
                    if stage.start is None:
                        insert(c, "visits", run_id=run_id, assignment_id=aid, scope=stage.scope, stage=name,
                               worker=stage.worker, state="active", started_at=now)
                event(c, run_id, "run_started", factory=compiled.slug, entry_stage=entry_stage, automation=automation)
            else:
                single = worker or next(n for n, w in compiled.resolved.workers.items() if w.role == "foreman")
                insert(c, "runs", id=run_id, factory=compiled.slug, board=compiled.board, request=request,
                       status="running", entry_stage=None, workdir=str(workdir), frames="[]",
                       automation=automation, overrides=overrides, created_at=now, updated_at=now)
                insert(c, "assignments", kind="single", worker=single, scope="", stage="", final=1, **fields)
                event(c, run_id, "run_started", factory=compiled.slug, entry_stage=None, automation=automation)
            for co in checkouts:
                if co.base is not None:
                    insert(c, "publishes", run_id=run_id, repo=co.key, path=str(co.path), worktree=str(co.worktree),
                           branch=branch, base=co.base, base_sha=co.base_sha, state="open", created_at=now,
                           updated_at=now)
        self.last_board_error = None
        try:
            self.materialize(run_id)
        except BoardError as exc:   # the run is stored: reconcile queues its first task once the board answers
            log_exception(f"start of run {run_id}: board step failed")
            self.last_board_error = str(exc)
        return run_id

    def fire(self, factory: str, automation: str) -> str:
        """Start the run an automation asks for, unless a run it started is still open. Returns the run id."""
        compiled = self._compiled(factory)
        if automation not in compiled.resolved.automations:
            raise RunError("unknown_automation", f"Factory '{compiled.name}' has no automation '{automation}'.")
        try:
            launch = automations.launch(compiled, automation, self.settings)
        except ValueError as exc:
            raise RunError("empty_automation", str(exc)) from None
        with self.store.read() as c:
            marks = ", ".join("?" * len(OPEN_RUN))
            open_run = one(c, f"SELECT id, status FROM runs WHERE factory=? AND automation=? AND status IN ({marks}) "
                              "ORDER BY created_at DESC, id DESC LIMIT 1", compiled.slug, automation, *OPEN_RUN)
        if open_run is not None:
            with self.store.tx() as c:   # recorded on the run in the way, so `status <run>` can show it
                event(c, open_run["id"], "firing_skipped", automation=automation)
            raise RunError("automation_active",
                           f"Run {open_run['id']} of automation '{automation}' is still {open_run['status']}.",
                           run=open_run["id"], status=open_run["status"])
        return self.start_run(compiled.slug, launch.request, launch.entry_stage, worker=launch.worker,
                              automation=automation, model=launch.model, model_worker=launch.model_worker,
                              extra_repos=launch.extra_repos)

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
            if run["status"] in ("cancelled", "done", "paused"):
                return []
            pending = rows(c, "SELECT * FROM assignments WHERE run_id=? AND state='pending' ORDER BY id", run_id)
            history = self._history(c, run_id)
            github = one(c, "SELECT 1 FROM publishes WHERE run_id=? LIMIT 1", run_id) is not None
        if not pending:
            return []
        compiled = self._compiled(run["factory"])
        bp = compiled.blueprint
        overrides = json.loads(run["overrides"]) if run["overrides"] else {}
        created = []
        for a in pending:
            if a["after_task"] is not None:
                after = self.board.show(run["board"], a["after_task"]).status
                if after == "archived":   # it will never finish: a person has to decide
                    with self.store.tx() as c:
                        if one(c, "SELECT status FROM runs WHERE id=?", run_id)["status"] in ACTIVE_RUN:
                            self._pause(c, run_id, f"task {a['after_task']} was archived")
                    break
                if after != "done":
                    continue
            stage = bp.stages.get(a["stage"]) if bp is not None and a["kind"] == "work" else None
            options = engine.options(bp, engine.from_json(run["frames"])) if a["kind"] == "route" else []
            body = task_body(run=run, factory_name=compiled.name, kind=a["kind"], stage=stage, options=options,
                             history=history, note=a["note"], github=github)
            title = task_title(run_id, a["kind"], a["stage"], run["request"], worker=a["worker"], prompt=a["note"])
            task_id = self.board.create_task(run["board"], title=title, body=body,
                                             assignee=compiled.profiles[a["worker"]], workdir=run["workdir"],
                                             key=f"of:{run_id}:{a['id']}", parent=a["after_task"],
                                             model=overrides.get("model") if a["worker"] == overrides.get("worker")
                                             else None)
            with self.store.tx() as c:
                changed = c.execute("UPDATE assignments SET task_id=?, state='active' WHERE id=? AND state='pending'",
                                    (task_id, a["id"])).rowcount
                status = one(c, "SELECT status FROM runs WHERE id=?", run_id)["status"]
            if changed:
                created.append(task_id)
            elif status == "cancelled":   # cancelled while the board made the task: take it back off the board
                try:
                    self.board.archive(run["board"], [task_id])
                except BoardError:
                    log_exception(f"materialize {run_id}: archiving task {task_id} of a cancelled run failed")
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
            if a["kind"] == "spawn":
                return {**out, "mode": "single", "task": a["note"], "can_spawn": self._spawnable(compiled, a["worker"]),
                        "instructions": prompts.spawned_task_instructions()}
            return {**out, "mode": "single", "can_spawn": self._spawnable(compiled, a["worker"]),
                    "instructions": prompts.single_instructions()}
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
                  "question": answers[g.name]["question"] if g.name in answers else None,
                  "answer": answers[g.name]["answer"] if g.name in answers else None} for g in stage.gates]
        answered = [g["name"] for g in gates if g["state"] == "answered"]
        draft = None
        if visit is not None and any(visit[k] is not None for k in ("draft_outputs", "draft_to", "draft_reason")):
            draft = {"outputs": visit["draft_outputs"], "to": visit["draft_to"], "reason": visit["draft_reason"]}
        return {**out, "mode": "work",
                "stage": {"name": stage.name, "prompt": stage.prompt, "inputs": stage.inputs, "outputs": stage.outputs},
                "gates": gates, "next": edges if drives else [], "you_choose_next": drives, "draft": draft,
                "history": history,
                "instructions": prompts.work_instructions(you_choose_next=drives,
                                                          outputs_expected=bool(stage.outputs),
                                                          answered=answered)}

    def _tool(self, task_id: str | None, profile: str | None, act: Callable) -> dict:
        """Run one worker tool: the shared checks, then a web-UI gate answer if any, then `act(c, run, a, compiled)`."""
        try:
            reblock = None
            with self.store.tx() as c:
                got = self._check(c, task_id, profile)
                if isinstance(got, dict):
                    return got
                run, a, _ = got
                gated = a["state"] == "gated"
                unblocked = (self._unblocked_gate(c, run["id"])
                             if a["kind"] == "work" and a["state"] in ("active", "gated") else None)
                if unblocked is not None:   # its block never reached the board: ask again on this task
                    update(c, "assignments", a["id"], state="gated")
                    update(c, "runs", run["id"], status="waiting", updated_at=self.now())
                    reblock = _GateOpened(run["board"], task_id, unblocked["name"], unblocked["question"],
                                          run["id"], unblocked["id"])
            if reblock is not None:
                return self._block_for_gate(reblock)
            if gated:   # the worker is running a gated task, so a person unblocked it (Review Focus 2)
                self._settle_from_comments(task_id)
            with self.store.tx() as c:
                got = self._check(c, task_id, profile)
                if isinstance(got, dict):
                    return got
                result = act(c, *got)
            if isinstance(result, _GateOpened):
                return self._block_for_gate(result)
            return result
        except Exception as exc:  # a tool handler never raises
            return _internal(exc)

    def status(self, task_id: str | None, profile: str | None) -> dict:
        return self._tool(task_id, profile, self._status)

    def advance(self, task_id: str | None, profile: str | None, *, outputs: str | None = None,
                to: str | None = None, reason: str | None = None, gates: dict | None = None) -> dict:
        return self._tool(task_id, profile, lambda c, run, a, compiled: self._advance(
            c, run, a, compiled, outputs=outputs, to=to, reason=reason, gates=gates))

    @staticmethod
    def _spawnable(compiled, caller: str) -> list[str]:
        """The workers `caller` may start with factory_spawn (SPEC 5.2 spawnableBy); never itself."""
        allowed = []
        for name, w in compiled.resolved.workers.items():
            if name == caller:
                continue
            if w.spawnable_by is None:
                ok = compiled.resolved.workers[caller].role == "foreman"
            else:
                ok = caller in w.spawnable_by
            if ok:
                allowed.append(name)
        return allowed

    def spawn(self, task_id: str | None, profile: str | None, worker: str | None, prompt: str | None) -> dict:
        """The factory_spawn tool: start another worker on a task, in a factory without a blueprint."""
        result = self._tool(task_id, profile, lambda c, run, a, compiled: self._spawn(
            c, run, a, compiled, worker, prompt))
        if not isinstance(result, _Spawned):
            return result
        try:
            return self._start_spawned(result)
        except Exception:  # the assignment is stored: the next materialize creates the task
            log_exception(f"spawn of {result.worker} in run {result.run_id}: board step failed")
            return {"result": "spawn_queued", "worker": result.worker,
                    "instructions": prompts.spawn_queued_instructions(result.worker)}

    def _spawn(self, c, run, a, compiled, worker, prompt):
        if compiled.blueprint is not None:
            return prompts.rejection("has_blueprint")
        allowed = self._spawnable(compiled, a["worker"])
        if worker not in compiled.resolved.workers:
            return prompts.rejection("unknown_worker", worker=worker, allowed=allowed)
        if worker not in allowed:
            return prompts.rejection("not_spawnable", worker=worker, allowed=allowed)
        if not (prompt or "").strip():
            return prompts.rejection("prompt_required")
        aid = insert(c, "assignments", run_id=run["id"], kind="spawn", worker=worker, scope="", stage="",
                     state="pending", after_task=None, note=prompt, created_at=self.now())
        event(c, run["id"], "worker_spawned", task=a["task_id"], worker=worker)
        return _Spawned(run["id"], aid, a["task_id"], worker)

    def _start_spawned(self, spawned: _Spawned) -> dict:
        """Create the child's task, then link it so its result reaches the caller's context."""
        self.materialize(spawned.run_id)
        with self.store.tx() as c:
            child = one(c, "SELECT task_id FROM assignments WHERE id=?", spawned.assignment_id)["task_id"]
            run = one(c, "SELECT board, status FROM runs WHERE id=?", spawned.run_id)
            board = run["board"]
        if child is None:   # the run was paused or cancelled meanwhile, so no task was made
            return prompts.rejection("run_not_active", status=run["status"])
        self.board.link(board, child, spawned.caller_task)
        return {"result": "spawned", "task": child, "worker": spawned.worker,
                "instructions": prompts.spawned_instructions(spawned.worker)}

    def open_gate(self, task_id: str | None, profile: str | None, gate: str, question: str | None) -> dict:
        """The factory_gate tool: open a gate on the current stage early, or ask a follow-up after an answer."""
        return self._tool(task_id, profile, lambda c, run, a, compiled: self._open_gate(
            c, run, a, compiled, gate, question))

    def _open_gate(self, c, run, a, compiled, name: str, question: str | None):
        if a["kind"] != "work" or a["state"] == "handed_off":
            return prompts.rejection("no_stage")
        stage = compiled.blueprint.stages[a["stage"]]
        gate = next((g for g in stage.gates if g.name == name), None)
        if gate is None:
            return prompts.rejection("unknown_gate", gate=name, declared=[g.name for g in stage.gates])
        visit = self._latest_visit(c, run["id"], stage.name)
        held = self._held_open(c, a, visit)
        if held is not None:
            return held
        return self._open(c, run, a, visit, gate, question=question)

    # --- Gates -------------------------------------------------------------------------------

    @staticmethod
    def _held_open(c, a, visit):
        """At most one gate is open per run: a gated task, or any open gate on the visit, rejects a new one."""
        row = one(c, "SELECT name FROM gates WHERE visit_id=? AND state='open' ORDER BY id LIMIT 1", visit["id"])
        if row is not None:
            return prompts.rejection("gate_open", gate=row["name"])
        if a["state"] == "gated":
            row = one(c, "SELECT name FROM gates WHERE run_id=? AND state='open' ORDER BY id LIMIT 1", a["run_id"])
            return prompts.rejection("gate_open", gate=row["name"] if row else "")
        return None

    @staticmethod
    def _gate_was_blocked(c, gate_id: int) -> bool:
        """The board blocked a task for this gate. Until it has, no unblock can have answered it."""
        return one(c, "SELECT 1 AS x FROM events WHERE kind='gate_blocked' AND json_extract(detail, '$.gate')=?",
                   gate_id) is not None

    def _unblocked_gate(self, c, run_id: str):
        """The run's open gate, if the board never blocked a task for it (the block failed after the commit).

        A gate opened less than GATE_BLOCK_GRACE ago is not reported: the call that opened it may still be
        commenting and blocking, and blocking it a second time would race that call."""
        gate = one(c, "SELECT * FROM gates WHERE run_id=? AND state='open' ORDER BY id DESC LIMIT 1", run_id)
        if gate is None or self._gate_was_blocked(c, gate["id"]):
            return None
        return None if self._gate_young(gate) else gate

    def _gate_young(self, gate) -> bool:
        """The gate opened less than GATE_BLOCK_GRACE ago: the call that opened it may still be blocking it."""
        return gate["opened_at"] is not None and gate["opened_at"] > self.now() - GATE_BLOCK_GRACE

    @staticmethod
    def _latest_gate(c, visit_id: int, name: str):
        return one(c, "SELECT * FROM gates WHERE visit_id=? AND name=? ORDER BY id DESC LIMIT 1", visit_id, name)

    def _open(self, c, run, a, visit, gate, *, question: str | None = None, holds: bool | None = None,
              holds_reason: str | None = None, draft: dict | None = None) -> _GateOpened:
        """Record an open gate in the store (step 1); the caller tells the board after the commit."""
        now = self.now()
        question = question or gate.prompt or gate.name
        gate_id = insert(c, "gates", run_id=run["id"], visit_id=visit["id"], name=gate.name, state="open",
                         holds=None if holds is None else int(holds), holds_reason=holds_reason, question=question,
                         opened_at=now)
        if draft is not None:
            update(c, "visits", visit["id"], draft_outputs=draft["outputs"], draft_to=draft["to"],
                   draft_reason=draft["reason"])
        update(c, "assignments", a["id"], state="gated")
        update(c, "runs", run["id"], status="waiting", updated_at=now)
        event(c, run["id"], "gate_opened", task=a["task_id"], gate=gate.name, question=question)
        return _GateOpened(run["board"], a["task_id"], gate.name, question, run["id"], gate_id)

    def _block_for_gate(self, opened: _GateOpened) -> dict:
        """Ask the gate's question on its task and block it; then record that the board holds the gate."""
        self.board.comment(opened.board, opened.task_id, f"Gate {opened.gate}: {opened.question}")
        self.board.block(opened.board, opened.task_id,
                         f"Gate {opened.gate}: {opened.question[:BLOCK_REASON_CHARS]}")
        with self.store.tx() as c:
            event(c, opened.run_id, "gate_blocked", gate=opened.gate_id, task=opened.task_id)
        return {"result": "gate_opened", "gate": opened.gate,
                "instructions": prompts.gate_opened_instructions(opened.gate)}

    def _check_gates(self, c, run, a, stage, visit, *, outputs, to, reason, gates):
        """Walk the stage's gates in declared order (rule 6).

        Returns None when every gate is settled, a rejection dict, or a _GateOpened. A rejection writes nothing.
        """
        held = self._held_open(c, a, visit)
        if held is not None:
            return held
        decisions = gates if isinstance(gates, dict) else {}
        skips = []
        opening = None
        for gate in stage.gates:
            latest = self._latest_gate(c, visit["id"], gate.name)
            if latest is not None and latest["state"] in ("answered", "skipped"):
                continue
            if latest is not None and latest["state"] == "open":
                return prompts.rejection("gate_open", gate=gate.name)
            if gate.when is None:
                opening = dict(gate=gate)
                break
            decision = decisions.get(gate.name)
            if not (isinstance(decision, dict) and isinstance(decision.get("holds"), bool)
                    and isinstance(decision.get("reason"), str)):
                return prompts.rejection("gate_decision_required", gate=gate.name, when=gate.when)
            if decision["holds"]:
                opening = dict(gate=gate, holds=True, holds_reason=decision["reason"])
                break
            skips.append((gate.name, decision["reason"]))
        for name, why in skips:
            insert(c, "gates", run_id=run["id"], visit_id=visit["id"], name=name, state="skipped", holds=0,
                   holds_reason=why)
        if opening is None:
            return None
        return self._open(c, run, a, visit, draft={"outputs": outputs, "to": to, "reason": reason}, **opening)

    def _record_answer(self, c, gate_row, text: str) -> str | None:
        """Settle an open gate with `text`. Returns the gated task's id, if there is one."""
        now = self.now()
        update(c, "gates", gate_row["id"], state="answered", answer=text, answered_at=now)
        a = one(c, "SELECT * FROM assignments WHERE run_id=? AND state='gated' ORDER BY id DESC LIMIT 1",
                gate_row["run_id"])
        if a is not None:
            update(c, "assignments", a["id"], state="active")
        run = one(c, "SELECT * FROM runs WHERE id=?", gate_row["run_id"])
        if run["status"] == "waiting":
            update(c, "runs", run["id"], status="running", updated_at=now)
        event(c, run["id"], "gate_answered", gate=gate_row["name"], task=a["task_id"] if a else None)
        return a["task_id"] if a is not None else None

    def answer(self, run_id: str, text: str) -> str:
        """`hermes factory answer`: record the answer, then comment and unblock (finding 4). Returns the gate name."""
        with self.store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
            if run is None:
                raise RunError("unknown_run", f"No run {run_id}.")
            gate = one(c, "SELECT * FROM gates WHERE run_id=? AND state='open' ORDER BY id DESC LIMIT 1", run_id)
            if gate is None:
                raise RunError("no_open_gate", f"Run {run_id} has no open gate.")
            task_id = self._record_answer(c, gate, text)
        if task_id is not None:
            self.board.comment(run["board"], task_id, f"Gate {gate['name']} answer: {text}")
            self._unblock(run["board"], task_id, f"answer for run {run_id}")
        return gate["name"]

    def _unblock(self, board: str, task_id: str, context: str) -> None:
        """Unblock a task. A failure on a task the board no longer shows blocked (a racing `answer` or `resume`
        unblocked it first) is logged, not raised: the task is where it should be."""
        try:
            self.board.unblock(board, task_id)
        except BoardError:
            if self.board.show(board, task_id).status == "blocked":
                raise
            log_exception(f"{context}: unblock of task {task_id} failed, but it is no longer blocked")

    def _settle_from_comments(self, task_id: str) -> None:
        """A gated task is running again or finished: a person answered on the board (comment, then unblock).

        The answer is the person's comments since the gate opened, joined by a blank line, else NO_ANSWER.
        """
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)
            if a is None or a["state"] != "gated":
                return
            run = one(c, "SELECT * FROM runs WHERE id=?", a["run_id"])
            gate = one(c, "SELECT * FROM gates WHERE run_id=? AND state='open' ORDER BY id DESC LIMIT 1", run["id"])
            blocked_once = gate is not None and self._gate_was_blocked(c, gate["id"])
        if not blocked_once:   # no task was ever blocked for it, so no person answered it: it stays open
            return
        info = self.board.show(run["board"], task_id)
        if info.status == "blocked":   # still waiting: the worker called a tool before its run stopped
            return
        text = self._person_answer(run, gate, info)
        with self.store.tx() as c:
            again = one(c, "SELECT * FROM gates WHERE id=?", gate["id"])
            if again["state"] == "open":
                self._record_answer(c, again, text)

    def _person_answer(self, run, gate, info) -> str:
        """A person's comments on the gated task since the gate opened, joined by a blank line, else NO_ANSWER."""
        since = int(gate["opened_at"] or 0)   # board comments carry whole seconds
        # Not a person: the plugin itself, or one of the factory's workers (`hermes kanban comment` defaults
        # the author to $HERMES_PROFILE).
        machines = {BOARD_ACTOR, *self._compiled(run["factory"]).profiles.values()}
        said = [cm.body for cm in info.comments if cm.created_at >= since and cm.author not in machines]
        return "\n\n".join(said) if said else NO_ANSWER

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
        if a["kind"] == "work" and stage.gates:
            visit = self._latest_visit(c, run["id"], stage.name)
            held = self._check_gates(c, run, a, stage, visit, outputs=outputs, to=to if drives else None,
                                     reason=reason, gates=gates)
            if held is not None:
                return held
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
        self._settle_from_comments(task_id)   # a gated task finished: settle its gate, then requeue as active
        found = self._record_completion(task_id, summary)
        if found is None:
            return
        run_id, repeat = found
        self.queue_scores(run_id)   # after the commit, before any board call; a repeat adds nothing
        self.publish(run_id)        # only a run that just became done has rows to publish
        if not repeat:
            self.materialize(run_id)

    def _record_completion(self, task_id: str, summary: str | None) -> tuple[str, bool] | None:
        """Store what the finished task means. Returns (run id, whether this was a repeat), None for an unknown task."""
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)
            if a is None:
                return None
            if a["state"] in ("finished", "abandoned"):
                return a["run_id"], True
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
                        self._pause(c, run["id"],
                                    f"{a['stage']}: finished {a['attempt']} times without calling factory_advance")
            if ends_run and run["status"] in (*ACTIVE_RUN, "paused"):   # the work is finished even when paused
                update(c, "runs", run["id"], status="done", updated_at=now)
                event(c, run["id"], "run_done", task=task_id, summary=summary)
                self._mark_publishable(c, run["id"], now)
        return a["run_id"], False

    @staticmethod
    def _mark_publishable(c, run_id: str, now: float) -> None:
        """In the transaction that marks the run done: its GitHub repositories are due to be published."""
        c.execute("UPDATE publishes SET state='pending', updated_at=? WHERE run_id=? AND state='open'", (now, run_id))

    def publish(self, run_id: str, *, retry_failed: bool = False) -> list[dict]:
        """Push a done run's branches and open its pull requests (publish.publish_run). Never raises, and never
        changes the run or its scoring: a failure is logged and [] returned."""
        try:
            return publisher.publish_run(self.store, self.board, self.gh(), run_id, now=self.now,
                                         retry_failed=retry_failed)
        except Exception:
            log_exception(f"publish {run_id}")
            return []

    def queue_scores(self, run_id: str, *, force: bool = False) -> int:
        """Write the score rows that are due for the run. Never raises: a failure is logged and counts as 0."""
        try:
            with self.store.read() as c:
                run = one(c, "SELECT factory FROM runs WHERE id=?", run_id)
            if run is None:
                return 0
            compiled = self._compiled(run["factory"])   # loaded before the write lock is taken
            with self.store.tx() as c:
                return scorers.enqueue(c, compiled, run_id, self.settings, now=self.now(), rng=self.rng, force=force)
        except Exception:
            log_exception(f"queue scores {run_id}")
            return 0

    def task_blocked(self, task_id: str, reason: str | None = None) -> None:
        """The board says the task is blocked. A gate blocks its own task (`gated`); anything else pauses the run."""
        with self.store.tx() as c:
            a = one(c, "SELECT * FROM assignments WHERE task_id=?", task_id)
            if a is None or a["state"] in ("gated", "finished", "abandoned"):
                return
            run = one(c, "SELECT * FROM runs WHERE id=?", a["run_id"])
            if run["status"] not in ACTIVE_RUN:
                return
            if a["kind"] in ("single", "spawn") and one(
                    c, "SELECT 1 AS x FROM assignments WHERE run_id=? AND kind='spawn' AND id!=? "
                       "AND state NOT IN ('finished', 'abandoned')", run["id"], a["id"]) is not None:
                return   # waiting for a spawned worker's result: a dependency wait, not a stop
            self._pause(c, run["id"], f"task {task_id} was blocked: {reason}")

    def _pause(self, c, run_id: str, reason: str) -> None:
        update(c, "runs", run_id, status="paused", pause_reason=reason, updated_at=self.now())
        event(c, run_id, "run_paused", reason=reason)

    # --- Control: describe, resume, cancel ----------------------------------------------------

    def describe(self, run_id: str | None = None, factory: str | None = None) -> list[dict]:
        """Where each run is, newest first. With `run_id`, that run only, with its visits."""
        with self.store.read() as c:
            if run_id is not None:
                found = rows(c, "SELECT * FROM runs WHERE id=?", run_id)
                if not found:
                    raise RunError("unknown_run", f"No run {run_id}.")
            elif factory is not None:
                found = rows(c, "SELECT * FROM runs WHERE factory IN (?, ?) ORDER BY created_at DESC, id DESC",
                             factory, slugify(factory))
            else:
                found = rows(c, "SELECT * FROM runs ORDER BY created_at DESC, id DESC")
            return [self._describe(c, run, visits=run_id is not None) for run in found]

    @staticmethod
    def _describe(c, run, *, visits: bool) -> dict:
        frames = engine.from_json(run["frames"]) if run["frames"] else ()
        stage = ""
        if frames and run["status"] not in FINISHED_RUN:
            top = frames[-1]
            stage = f"{top.scope}/{top.at}" if top.scope else top.at
        newest = one(c, "SELECT * FROM assignments WHERE run_id=? ORDER BY id DESC LIMIT 1", run["id"])
        waiting_on = ""
        if run["status"] == "running" and newest is not None:
            waiting_on = f"worker {newest['worker']}"
        elif run["status"] == "waiting":
            gate = one(c, "SELECT name FROM gates WHERE run_id=? AND state='open' ORDER BY id DESC LIMIT 1",
                       run["id"])
            waiting_on = f"a person: gate {gate['name'] if gate else ''}"
        skipped = one(c, "SELECT COUNT(*) AS n, MAX(at) AS last FROM events WHERE run_id=? AND kind='firing_skipped'",
                      run["id"])
        out = {"run": run["id"], "factory": run["factory"], "automation": run["automation"] or "",
               "status": run["status"], "request": run["request"],
               "stage": stage, "waiting_on": waiting_on, "task": (newest["task_id"] if newest else None) or "",
               "pause_reason": run["pause_reason"], "created_at": run["created_at"],
               "skipped_firings": skipped["n"],
               "last_skipped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(skipped["last"]))
               if skipped["n"] else "",
               "visits": [],
               "pull_requests": [{"repo": r["repo"], "state": r["state"], "url": r["url"] or "",
                                  "error": r["error"] or "", "dirty": bool(r["dirty"])}
                                 for r in rows(c, "SELECT * FROM publishes WHERE run_id=? ORDER BY repo", run["id"])]}
        if visits:
            for v in rows(c, "SELECT * FROM visits WHERE run_id=? ORDER BY id", run["id"]):
                gates = [{"name": g["name"], "state": g["state"], "question": g["question"], "answer": g["answer"]}
                         for g in rows(c, "SELECT * FROM gates WHERE visit_id=? ORDER BY id", v["id"])]
                out["visits"].append({"stage": v["stage"], "worker": v["worker"], "outputs": v["outputs"],
                                      "gates": gates})
        return out

    def _paused(self, c, run_id: str):
        run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
        if run is None:
            raise RunError("unknown_run", f"No run {run_id}.")
        if run["status"] != "paused":
            raise RunError("not_paused", f"Run {run_id} is {run['status']}, not paused.")
        return run

    @staticmethod
    def _resume_target(c, run_id: str):
        """The assignment a resume acts on: the newest one still open, else the newest (a spawned child that
        finished must not stand in for the caller that paused)."""
        return (one(c, "SELECT * FROM assignments WHERE run_id=? AND state NOT IN ('finished', 'abandoned') "
                       "ORDER BY id DESC LIMIT 1", run_id)
                or one(c, "SELECT * FROM assignments WHERE run_id=? ORDER BY id DESC LIMIT 1", run_id))

    def resume(self, run_id: str) -> None:
        self._resume(run_id)
        with self.store.read() as c:
            done = one(c, "SELECT 1 AS x FROM runs WHERE id=? AND status='done'", run_id) is not None
        if done:   # the final task had already handed off: the run ends here, so its scores are due
            self.queue_scores(run_id)
            self.publish(run_id)

    def _resume(self, run_id: str) -> None:
        """Rule 9: set a paused run going again. A blocked task is unblocked; otherwise the stage is queued again.

        A task still blocked at an open gate the board blocked it for goes back to waiting for its answer. A gate
        left open by the pause whose task is no longer blocked is settled the way a person's unblock settles it:
        from their comments. A run whose final task already handed off is done. A pending assignment whose
        predecessor was archived no longer waits for it."""
        with self.store.read() as c:
            run = self._paused(c, run_id)
            a = self._resume_target(c, run_id)
            gate = one(c, "SELECT * FROM gates WHERE run_id=? AND state='open' ORDER BY id DESC LIMIT 1", run_id)
            settles = gate is not None and self._gate_was_blocked(c, gate["id"])   # else the next task asks it
        # A pending assignment has no task yet: the task to look at is the predecessor it waits for.
        watched = (a["task_id"] or a["after_task"]) if a is not None else None
        info = self.board.show(run["board"], watched) if watched else None
        blocked = info is not None and info.status == "blocked"
        answer = None
        if settles and not blocked:
            answer = self._person_answer(run, gate, info) if info is not None and a["task_id"] else NO_ANSWER
        now = self.now()
        unblock = blocked
        target_gated = a is not None and a["state"] == "gated"   # what `answer` unblocks, if it settles the gate
        with self.store.tx() as c:   # store first ...
            self._paused(c, run_id)
            a = one(c, "SELECT * FROM assignments WHERE id=?", a["id"]) if a is not None else None
            was_open = gate is not None
            gate = one(c, "SELECT * FROM gates WHERE id=?", gate["id"]) if gate is not None else None
            gate_open = gate is not None and gate["state"] == "open"
            if was_open and not gate_open and target_gated:   # `answer` landed since the read and unblocks
                unblock = False                                   # this gated task itself
            if a is not None and a["state"] == "handed_off" and a["final"] and not blocked:
                update(c, "assignments", a["id"], state="finished")
                update(c, "runs", run_id, status="done", pause_reason=None, updated_at=now)
                event(c, run_id, "run_done", task=a["task_id"], summary=None)
                self._mark_publishable(c, run_id, now)
                return
            # Blocked for the gate: its event is written, or it is too young for its block to have been
            # recorded yet (the opener blocks, then records gate_blocked).
            if (gate_open and blocked and (self._gate_was_blocked(c, gate["id"]) or self._gate_young(gate))
                    and a["task_id"] and a["state"] in ("active", "gated")):
                update(c, "assignments", a["id"], state="gated")   # still waiting at its gate: leave it there
                update(c, "runs", run_id, status="waiting", pause_reason=None, updated_at=now)
                event(c, run_id, "run_resumed", task=None)
                return
            if gate_open and answer is not None:
                self._record_answer(c, gate, answer)
                a = one(c, "SELECT * FROM assignments WHERE id=?", a["id"]) if a is not None else None
            if a is not None and a["state"] == "pending" and info is not None and info.status == "archived":
                # its predecessor will never finish: queue it now, with no parent, and close the predecessor
                update(c, "assignments", a["id"], after_task=None)
                c.execute("UPDATE assignments SET state='finished' WHERE run_id=? AND task_id=? AND state='handed_off'",
                          (run_id, a["after_task"]))
            if blocked:
                if a["task_id"] and a["state"] in ("active", "gated"):
                    update(c, "assignments", a["id"], state="active")
            elif a is not None and a["state"] != "pending":   # a pending one still waits for its predecessor
                if a["state"] in ("active", "gated"):
                    update(c, "assignments", a["id"], state="abandoned")
                note = a["note"] if a["kind"] == "spawn" else RETRY_NOTE   # a spawned task keeps its prompt
                insert(c, "assignments", run_id=run_id, kind=a["kind"], worker=a["worker"], scope=a["scope"],
                       stage=a["stage"], attempt=1, state="pending", after_task=None, note=note, created_at=now)
            update(c, "runs", run_id, status="running", pause_reason=None, updated_at=now)
            event(c, run_id, "run_resumed", task=watched if unblock else None)
        if unblock:   # ... board second
            self.board.comment(run["board"], watched, "Run resumed.")
            self._unblock(run["board"], watched, f"resume of run {run_id}")
        self.materialize(run_id)

    def cancel(self, run_id: str) -> None:
        """Stop a run for good: abandon its work, skip its open gate, then comment on and archive its tasks."""
        with self.store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
            if run is None:
                raise RunError("unknown_run", f"No run {run_id}.")
            if run["status"] in FINISHED_RUN:
                raise RunError("finished", f"Run {run_id} is already {run['status']}.")
            open_work = rows(c, "SELECT * FROM assignments WHERE run_id=? AND state!='finished' ORDER BY id", run_id)
            for a in open_work:
                update(c, "assignments", a["id"], state="abandoned")
            c.execute("UPDATE gates SET state='skipped' WHERE run_id=? AND state='open'", (run_id,))
            update(c, "runs", run_id, status="cancelled", updated_at=self.now())
            event(c, run_id, "run_cancelled", previous=run["status"])
        tasks = [a["task_id"] for a in open_work if a["task_id"]
                 and self.board.show(run["board"], a["task_id"]).status != "done"]
        for task_id in tasks:
            self.board.comment(run["board"], task_id, "Run cancelled.")
        if tasks:
            self.board.archive(run["board"], tasks)

    # --- Reconcile: catch up with the board when a hook was missed ------------------------------

    def reconcile(self) -> None:
        """For every running or waiting run: queue what is due, then notice board tasks that finished, were
        blocked or were archived without the hook reaching the store. One run's failure does not stop the rest."""
        with self.store.tx() as c:
            run_ids = [r["id"] for r in rows(c, "SELECT id FROM runs WHERE status IN (?, ?) ORDER BY created_at, id",
                                             *ACTIVE_RUN)]
        for run_id in run_ids:
            try:
                self._reconcile_run(run_id)
            except Exception:
                log_exception(f"reconcile {run_id}")
        with self.store.read() as c:   # a done run whose publishing a crash or failed hook left undone
            pending = [r["run_id"] for r in rows(c, "SELECT DISTINCT run_id FROM publishes WHERE state='pending' "
                                                    "ORDER BY run_id")]
        for run_id in pending:
            try:
                self.publish(run_id)
            except Exception:
                log_exception(f"reconcile publish {run_id}")

    def _reconcile_run(self, run_id: str) -> None:
        self.materialize(run_id)
        with self.store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
            current = rows(c, "SELECT * FROM assignments WHERE run_id=? AND task_id IS NOT NULL "
                              "AND state IN ('active', 'gated', 'handed_off') ORDER BY id", run_id)
        for a in current:
            info = self.board.show(run["board"], a["task_id"])
            if info.status == "done":
                self.task_completed(a["task_id"], info.summary)
            elif info.status == "blocked" and a["state"] == "active" and self._answered_not_unblocked(a):
                # `answer` committed, then never reached the board
                self._unblock(run["board"], a["task_id"], f"reconcile of run {run_id}")
            elif info.status == "blocked" and a["state"] != "gated":   # a gated task waits at its gate
                self.task_blocked(a["task_id"], "found blocked")
            elif info.status == "archived":
                with self.store.tx() as c:
                    if one(c, "SELECT status FROM runs WHERE id=?", run_id)["status"] in ACTIVE_RUN:
                        self._pause(c, run_id, f"task {a['task_id']} was archived")
            elif a["state"] == "gated" and info.status != "blocked":
                with self.store.tx() as c:
                    gate = self._unblocked_gate(c, run_id)
                if gate is not None:   # the gate's block failed after the commit: block it now
                    self._block_for_gate(_GateOpened(run["board"], a["task_id"], gate["name"], gate["question"],
                                                     run_id, gate["id"]))

    def _answered_not_unblocked(self, a) -> bool:
        """The latest gate on the assignment's stage visit is answered: a blocked task is still waiting for the
        unblock that follows an answer (store first, board second), not stuck."""
        if a["kind"] != "work":
            return False
        with self.store.tx() as c:
            visit = self._latest_visit(c, a["run_id"], a["stage"])
            if visit is None or visit["state"] != "active":
                return False
            gate = one(c, "SELECT state FROM gates WHERE visit_id=? ORDER BY id DESC LIMIT 1", visit["id"])
        return gate is not None and gate["state"] == "answered"


_default: Runtime | None = None


def default_runtime() -> Runtime:
    """The runtime over the shared store, the real board and the plugin settings; one per process."""
    global _default
    if _default is None:
        _default = Runtime(Store(), Board(), load_settings())
    return _default
