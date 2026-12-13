"""Scorers: their definitions, and which finished work is due a score."""
import random
from collections.abc import Callable
from dataclasses import dataclass

try:
    from .store import insert, one, rows, update
    from .support import model_for, model_id
except ImportError:
    from store import insert, one, rows, update
    from support import model_for, model_id

NOT_SAMPLED = "not sampled"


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
