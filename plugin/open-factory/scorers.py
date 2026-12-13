"""Scorers: their definitions, which finished work is due a score, and the scoring pass."""
import fcntl
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass

try:
    from . import compile as compiler, judge, paths
    from .board import BoardError
    from .store import insert, one, rows, update
    from .resolve import slug as slugify
    from .support import model_for, model_id
except ImportError:
    import compile as compiler
    import judge
    import paths
    from board import BoardError
    from store import insert, one, rows, update
    from resolve import slug as slugify
    from support import model_for, model_id

NOT_SAMPLED = "not sampled"
MAX_ATTEMPTS = 3
RETRY_AFTER = 300.0                    # seconds between attempts on one row
DEFAULT_TIMEOUT = 600.0                # settings: scorers.timeout_seconds
DEFAULT_TRANSCRIPT_CHARS = 400_000     # settings: scorers.max_transcript_chars
MAX_PLAYBOOK_CHARS = 20_000

Complete = Callable[[str, str, str, list[dict], float], str]      # judge.complete's signature


@dataclass(frozen=True)
class Label:
    value: str
    score: float
    description: str


@dataclass(frozen=True)
class ScorerDef:
    name: str
    slug: str
    rubric: str
    labels: tuple[Label, ...]
    passing_score: float
    sampling_rate: float               # percent, 0 to 100; 100 when the file does not say
    workers: tuple[str, ...]
    stages: tuple[str, ...]
    whole_run: bool
    model: str | None                  # the judge model after model_map; None when nothing maps


def definitions(compiled, settings: dict) -> list[ScorerDef]:
    """The factory's scorers, sorted by name. A compiled factory without its tree has none."""
    tree, resolved = compiled.tree, compiled.resolved
    if tree is None or resolved is None:
        return []
    out = []
    for slug, doc in tree.scorers.items():
        data = doc.data
        effective = resolved.scorer_exec.get(slug)
        labels = tuple(Label(str(item["value"]), float(item["score"]),
                             item.get("description") if isinstance(item.get("description"), str) else "")
                       for item in data.get("labels") or [])
        rate = data.get("samplingRate")
        out.append(ScorerDef(
            name=str(data.get("name")), slug=slug, rubric=doc.body, labels=labels,
            passing_score=float(data.get("passingScore", 0)),
            sampling_rate=float(rate) if isinstance(rate, (int, float)) and not isinstance(rate, bool) else 100.0,
            workers=tuple(data.get("workers") or ()), stages=tuple(data.get("stages") or ()),
            whole_run=data.get("scopeMode") == "task",
            model=model_for(model_id(effective), settings)))
    return sorted(out, key=lambda d: d.name)


def _subjects(c, run, d: ScorerDef) -> list[tuple[str, str, str, str]]:
    """(subject_kind, subject_id, worker, stage) for each finished piece of work the scorer is about."""
    if d.workers:
        marks = ", ".join("?" * len(d.workers))
        found = rows(c, f"SELECT * FROM assignments WHERE run_id=? AND state='finished' AND task_id IS NOT NULL "
                        f"AND worker IN ({marks}) ORDER BY id", run["id"], *d.workers)
        return [("task", str(a["id"]), a["worker"], a["stage"]) for a in found]
    if d.stages:
        marks = ", ".join("?" * len(d.stages))
        found = rows(c, f"SELECT v.* FROM visits v JOIN assignments a ON a.id=v.assignment_id "
                        f"WHERE v.run_id=? AND v.state='done' AND a.state='finished' AND v.stage IN ({marks}) "
                        f"ORDER BY v.id", run["id"], *d.stages)
        return [("stage", str(v["id"]), v["worker"], v["stage"]) for v in found]
    if d.whole_run and run["status"] == "done":
        return [("run", run["id"], "", "")]
    return []


def enqueue(c, compiled, run_id: str, settings: dict, *, now: float, rng: Callable[[], float] = random.random,
            force: bool = False) -> int:
    """Write the score rows that are due for the run, inside the caller's transaction. Returns rows written or reset.

    Sampling is decided here, once per scorer and subject: a sampled-out row is kept as 'skipped'. With `force`,
    skipped and failed rows of the run go back to pending and new rows are always pending."""
    run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
    if run is None:
        return 0
    count = 0
    for d in definitions(compiled, settings):
        for kind, subject_id, worker, stage in _subjects(c, run, d):
            existing = one(c, "SELECT * FROM scores WHERE scorer=? AND subject_kind=? AND subject_id=?",
                           d.name, kind, subject_id)
            if existing is not None:
                if force and existing["state"] in ("skipped", "failed"):
                    update(c, "scores", existing["id"], state="pending", attempts=0, error=None, tried_at=None)
                    count += 1
                continue
            sampled = force or rng() * 100 < d.sampling_rate
            insert(c, "scores", run_id=run_id, factory=run["factory"], scorer=d.name, subject_kind=kind,
                   subject_id=subject_id, worker=worker, stage=stage, state="pending" if sampled else "skipped",
                   passing_score=d.passing_score, model=d.model, error=None if sampled else NOT_SAMPLED,
                   created_at=now)
            count += 1
    return count


class _Unscorable(Exception):
    """The row can never be scored (factory or scorer gone, no judge model): fail it at once."""


class _NoConversation(Exception):
    """No session of any task to read yielded text: an attempt that counts."""


def has_due(store, now: float) -> bool:
    """Is any pending row due an attempt? Read-only."""
    with store.read() as c:
        return one(c, "SELECT 1 AS x FROM scores WHERE state='pending' AND (tried_at IS NULL OR ? - tried_at >= ?) "
                      "LIMIT 1", now, RETRY_AFTER) is not None


def _setting(settings: dict, key: str, default: float) -> float:
    section = settings.get("scorers") if isinstance(settings, dict) else None
    value = section.get(key) if isinstance(section, dict) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return value
    return default


def _text(value) -> str:
    return value if isinstance(value, str) and value.strip() else "(none)"


def _visit_lines(visits) -> list[str]:
    return [f"- stage {v['stage']}, worker {v['worker']}: recorded outputs: {_text(v['outputs'])}" for v in visits]


def _task_subject(c, compiled, a) -> tuple[list[str], list]:
    worker = compiled.resolved.workers.get(a["worker"]) if compiled.resolved is not None else None
    lines = [f"The work of worker '{a['worker']}' on one board task ({a['task_id']}).", "",
             f"Worker '{a['worker']}' instructions:",
             worker.prompt[:MAX_PLAYBOOK_CHARS] if worker is not None else "(the worker is no longer in the factory)"]
    if a["kind"] == "spawn":
        lines += ["", f"It was spawned with this note: {_text(a['note'])}"]
    visits = rows(c, "SELECT * FROM visits WHERE assignment_id=? ORDER BY id", a["id"])
    lines += ["", "Stages this task worked on:", *(_visit_lines(visits) or ["(none)"])]
    return lines, [a]


def _stage_subject(c, compiled, run, v) -> tuple[list[str], list]:
    bp = compiled.blueprint
    stage = bp.stages.get(v["stage"]) if bp is not None else None
    nested = stage is not None and stage.start is not None
    if nested:
        previous = one(c, "SELECT id FROM visits WHERE run_id=? AND stage=? AND id<? ORDER BY id DESC LIMIT 1",
                       run["id"], v["stage"], v["id"])
        tasks = rows(c, "SELECT * FROM assignments WHERE task_id IS NOT NULL AND id IN "
                        "(SELECT assignment_id FROM visits WHERE run_id=? AND scope=? AND id>? AND id<?) ORDER BY id",
                     run["id"], v["stage"], previous["id"] if previous is not None else 0, v["id"])
    else:
        tasks = rows(c, "SELECT * FROM assignments WHERE id=? AND task_id IS NOT NULL", v["assignment_id"])
    kind = "nested scope" if nested else "stage"
    lines = [f"One visit of {kind} '{v['stage']}' (worker {v['worker']}).", ""]
    if stage is not None and stage.prompt is not None:
        lines += ["Stage prompt:", stage.prompt, ""]
    if stage is None:
        lines += ["(the stage is no longer in the blueprint)", ""]
    lines += [f"Declared outputs: {_text(stage.outputs if stage is not None else None)}",
              f"Recorded outputs: {_text(v['outputs'])}"]
    gates = rows(c, "SELECT * FROM gates WHERE visit_id=? ORDER BY id", v["id"])
    for g in gates:
        holds = {None: "did not say whether it holds", 0: "said it does not hold"}.get(g["holds"], "said it holds")
        lines.append(f"Gate {g['name']}: the worker {holds} ({_text(g['holds_reason'])}); "
                     f"question: {_text(g['question'])}; answer: {_text(g['answer'])}")
    lines += [f"Next stage chosen: {_text(v['chosen_to'])}; reason: {_text(v['reason'])}", "",
              f"The transcript may cover other stages too; grade only {kind} '{v['stage']}'."]
    return lines, tasks


def _run_subject(c, run) -> tuple[list[str], list]:
    visits = rows(c, "SELECT * FROM visits WHERE run_id=? AND state='done' ORDER BY id", run["id"])
    tasks = rows(c, "SELECT * FROM assignments WHERE run_id=? AND task_id IS NOT NULL ORDER BY id", run["id"])
    lines = [f"The whole run {run['id']}.", "", "Finished stages, in order:", *(_visit_lines(visits) or ["(none)"])]
    return lines, tasks


def _subject(c, compiled, run, row) -> tuple[str, list]:
    """The subject text, and the assignments whose board tasks are read, in assignment order."""
    kind = row["subject_kind"]
    if kind == "task":
        a = one(c, "SELECT * FROM assignments WHERE id=?", int(row["subject_id"]))
        found = None if a is None else _task_subject(c, compiled, a)
    elif kind == "stage":
        v = one(c, "SELECT * FROM visits WHERE id=?", int(row["subject_id"]))
        found = None if v is None else _stage_subject(c, compiled, run, v)
    elif kind == "run":
        found = _run_subject(c, run)
    else:
        found = None
    if found is None:
        raise _Unscorable(f"{kind} {row['subject_id']} is not in the store")
    lines, tasks = found
    head = [f"Factory: {compiled.name}", f"Request: {run['request']}", "", "Graded:"]
    return "\n".join(head + lines), list(tasks)


def _transcript(board, compiled, run, tasks: list) -> str:
    parts = []
    for a in tasks:
        profile = compiled.profiles.get(a["worker"])
        if profile is None:
            continue
        info = board.show(run["board"], a["task_id"])
        for n, session_id in enumerate(info.sessions, 1):
            export = board.export_session(profile, session_id)
            text = judge.render_session(export) if export is not None else ""
            if text.strip():
                parts.append(f"## Task {a['task_id']}, worker {a['worker']}, session {n}\n{text}")
    return "\n\n".join(parts)


def _score_row(store, board, settings: dict, row, complete: Complete, cache: dict) -> tuple[str, float, str, float]:
    """Judge one row. Returns (label, score, reason, passing_score of the scorer as defined now). Raises _Unscorable, or anything else for a counted attempt."""
    with store.read() as c:
        run = one(c, "SELECT * FROM runs WHERE id=?", row["run_id"])
    slug = row["factory"]
    if slug not in cache:
        try:
            cache[slug] = compiler.load_compiled(slug)
        except KeyError:
            cache[slug] = None
    compiled = cache[slug]
    if compiled is None:
        raise _Unscorable(f"factory '{slug}' is no longer applied")
    d = next((d for d in definitions(compiled, settings) if d.name == row["scorer"]), None)
    if d is None:
        raise _Unscorable(f"scorer '{row['scorer']}' is no longer in the factory")
    if d.model is None:
        raise _Unscorable(f"no model is mapped for scorer '{d.name}'")
    if run is None:
        raise _Unscorable(f"run {row['run_id']} is not in the store")
    with store.read() as c:
        subject, tasks = _subject(c, compiled, run, row)
    transcript = _transcript(board, compiled, run, tasks)
    if not transcript:
        raise _NoConversation(f"no conversation found for {row['subject_kind']} {row['subject_id']}")
    limit = int(_setting(settings, "max_transcript_chars", DEFAULT_TRANSCRIPT_CHARS))
    messages = judge.build_messages(rubric=d.rubric, labels=[(l.value, l.score, l.description) for l in d.labels],
                                    subject=subject, transcript=judge.fit(transcript, limit))
    base_url, api_key = judge.endpoint()
    reply = complete(base_url, api_key, d.model, messages, _setting(settings, "timeout_seconds", DEFAULT_TIMEOUT))
    label, reason = judge.parse_reply(reply, [l.value for l in d.labels])
    score = next(l.score for l in d.labels if l.value == label)
    return label, score, reason, d.passing_score


def _lock(wait: bool, on_wait: Callable[[], None] | None = None) -> int | None:
    """The scoring lock's file descriptor (close it to release), or None when another process holds it.

    With `wait`, a held lock calls `on_wait` once and then blocks until it is free."""
    home = paths.home()
    home.mkdir(parents=True, exist_ok=True)
    fd = os.open(home / "scoring.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not wait:
                os.close(fd)
                return None
            if on_wait is not None:
                on_wait()
            fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _log(context: str) -> None:
    try:
        from .runtime import log_exception
    except ImportError:
        from runtime import log_exception
    log_exception(context)


def run_pass(store, board, settings: dict, *, complete: Complete = judge.complete, now: Callable[[], float] = time.time,
             run_id: str | None = None, wait: bool = False, on_wait: Callable[[], None] | None = None) -> dict | None:
    """Attempt every pending row that is due once (with `run_id`, every pending row of that run, due or not).
    Returns counts {"scored", "failed", "retry"}; None when another process holds the lock and `wait` is False.
    With `wait`, `on_wait` is called once if the lock is held, before blocking for it."""
    fd = _lock(wait, on_wait)
    if fd is None:
        return None
    try:
        out = {"scored": 0, "failed": 0, "retry": 0}
        with store.read() as c:
            if run_id is not None:
                listed = rows(c, "SELECT id FROM scores WHERE state='pending' AND run_id=? ORDER BY id", run_id)
            else:
                listed = rows(c, "SELECT id FROM scores WHERE state='pending' "
                                 "AND (tried_at IS NULL OR ? - tried_at >= ?) ORDER BY id", now(), RETRY_AFTER)
        cache: dict = {}
        for (score_id,) in listed:
            with store.read() as c:
                row = one(c, "SELECT * FROM scores WHERE id=?", score_id)
            if row is None or row["state"] != "pending":
                continue
            outcome = _attempt_row(store, board, settings, row, complete, now, cache)
            if outcome is not None:
                out[outcome] += 1
        return out
    finally:
        os.close(fd)


def _attempt_row(store, board, settings, row, complete, now, cache) -> str | None:
    """One attempt on one row, recorded. Returns which count it adds to; None when the row stopped being pending."""
    try:
        label, score, reason, passing_score = _score_row(store, board, settings, row, complete, cache)
        outcome = "scored"
        fields = dict(state="scored", label=label, score=score, passed=int(score >= passing_score),
                      passing_score=passing_score, reason=reason, scored_at=now(), error=None)
    except _Unscorable as exc:
        outcome, fields = "failed", dict(state="failed", error=str(exc))
    except Exception as exc:
        if not isinstance(exc, (judge.JudgeError, BoardError, _NoConversation)):
            _log(f"scoring {row['scorer']} {row['subject_kind']} {row['subject_id']}")
        attempts = row["attempts"] + 1
        outcome = "failed" if attempts >= MAX_ATTEMPTS else "retry"
        fields = dict(state="failed" if outcome == "failed" else "pending", attempts=attempts, tried_at=now(),
                      error=str(exc) or type(exc).__name__)
    with store.tx() as c:
        current = one(c, "SELECT state FROM scores WHERE id=?", row["id"])
        if current is None or current["state"] != "pending":
            return None
        update(c, "scores", row["id"], **fields)
    return outcome


def _subject_text(c, r) -> str:
    if r["subject_kind"] == "run":
        return "run"
    if r["subject_kind"] == "task":
        a = one(c, "SELECT task_id FROM assignments WHERE id=?", int(r["subject_id"]))
        return f"task {a['task_id'] if a is not None else r['subject_id']} ({r['worker']})"
    return f"{r['subject_kind']} {r['stage']} ({r['worker']})"


def results(c, *, run_id: str | None = None, factory: str | None = None) -> list[dict]:
    """Every score row (of one run, or of one factory by slug or name), newest run first, then in row order."""
    where, args = [], []
    if run_id is not None:
        where.append("s.run_id=?")
        args.append(run_id)
    if factory is not None:
        where.append("s.factory IN (?, ?)")
        args += [factory, slugify(factory)]
    found = rows(c, "SELECT s.* FROM scores s LEFT JOIN runs r ON r.id=s.run_id"
                    + (f" WHERE {' AND '.join(where)}" if where else "")
                    + " ORDER BY r.created_at DESC, s.run_id DESC, s.id", *args)
    return [{"run": r["run_id"], "factory": r["factory"], "scorer": r["scorer"], "subject": _subject_text(c, r),
             "state": r["state"], "label": r["label"], "score": r["score"], "passing_score": r["passing_score"],
             "passed": None if r["passed"] is None else bool(r["passed"]), "reason": r["reason"],
             "error": r["error"], "attempts": r["attempts"], "model": r["model"], "scored_at": r["scored_at"]}
            for r in found]


def summarize(found: list[dict]) -> list[dict]:
    """One entry per scorer, sorted by name: how many rows are scored, passed, pending, skipped and failed."""
    out = {}
    for r in found:
        e = out.setdefault(r["scorer"], {"scorer": r["scorer"], "scored": 0, "passed": 0, "mean": None,
                                         "pending": 0, "skipped": 0, "failed": 0, "_total": 0.0})
        if r["state"] == "scored":
            e["scored"] += 1
            e["passed"] += 1 if r["passed"] else 0
            e["_total"] += r["score"]
        else:
            e[r["state"]] += 1
    for e in out.values():
        total = e.pop("_total")
        e["mean"] = round(total / e["scored"], 4) if e["scored"] else None
    return [out[name] for name in sorted(out)]
