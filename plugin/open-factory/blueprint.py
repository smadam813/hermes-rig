"""The blueprint graph (SPEC §5.3): a model the engine can run, and the rules it must obey.

Never raises on malformed input: it builds as much of the model as it can and reports the
rest as findings. Shape and type errors are the schema's job.
"""
from dataclasses import dataclass, field
from pathlib import Path

try:
    from .findings import Finding, error
    from .invariants import foreman_name
    from .loader import FactoryTree
except ImportError:
    from findings import Finding, error
    from invariants import foreman_name
    from loader import FactoryTree

RESERVED = ("start", "end", "foreman")
F = "factory.yaml"


@dataclass(frozen=True)
class Edge:
    to: str                      # stage name or "end"
    when: str | None             # None = unconditional


@dataclass(frozen=True)
class Gate:
    name: str
    when: str | None
    prompt: str | None
    outputs: str | None


@dataclass
class Stage:
    name: str
    worker: str                  # resolved: own `worker`, else the enclosing scope's
    scope: str                   # name of the enclosing scope; "" for the root
    prompt: str | None           # resolved text for a leaf stage; None for a nested scope
    inputs: str | None
    outputs: str | None
    gates: list[Gate] = field(default_factory=list)       # declared order
    edges: list[Edge] = field(default_factory=list)       # declared order
    start: list[Edge] | None = None                       # set only when this stage is a nested scope
    children: list[str] = field(default_factory=list)     # stage names in the nested scope, else []


@dataclass
class Blueprint:
    worker: str
    start: list[Edge]
    stages: dict[str, Stage]     # every stage at every depth, by globally unique name


def _text(value) -> str | None:
    return value if isinstance(value, str) else None


def _edges(raw) -> list[Edge]:
    if isinstance(raw, str):
        return [Edge(raw, None)]
    edges = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("stage"), str):
                edges.append(Edge(item["stage"], _text(item.get("when"))))
    return edges


def _gates(raw) -> list[Gate]:
    if not isinstance(raw, dict):
        return []
    return [Gate(str(name), _text(g.get("when")), _text(g.get("prompt")), _text(g.get("outputs")))
            for name, g in raw.items() if isinstance(g, dict)]


def _scope_label(scope: str) -> str:
    return "the root scope" if scope == "" else f"scope '{scope}'"


class _Parser:
    def __init__(self, tree: FactoryTree):
        self.tree = tree
        self.root = Path(tree.root)
        self.foreman = foreman_name(tree)
        self.findings: list[Finding] = []
        self.stages: dict[str, Stage] = {}

    def err(self, code: str, message: str, path: str = F) -> None:
        self.findings.append(error(code, path, message))

    def read_prompt_file(self, stage: str, rel) -> str | None:
        def refuse(why: str):
            self.err("E_BP_PROMPT_FILE", f"Stage '{stage}' prompt file '{rel}' {why}.")
        if not isinstance(rel, str) or not rel.strip():
            return None
        candidate = Path(rel)
        if candidate.is_absolute():
            refuse("must be a path relative to the factory root")
            return None
        root = self.root.resolve()
        here = self.root
        for part in candidate.parts:
            if part == "..":
                refuse("resolves outside the factory root")
                return None
            here = here / part
            if here.is_symlink():
                refuse("is reached through a symlink")
                return None
        try:
            here.resolve().relative_to(root)
        except ValueError:
            refuse("resolves outside the factory root")
            return None
        if not here.exists():
            refuse("does not exist")
            return None
        if not here.is_file():
            refuse("is not a regular file")
            return None
        try:
            text = here.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            refuse("could not be read as UTF-8 text")
            return None
        return text.replace("\r\n", "\n").replace("\r", "\n")

    def check_name(self, name) -> bool:
        if not isinstance(name, str) or not name.strip() or "/" in name or name in RESERVED:
            self.err("E_BP_STAGE_NAME", f"Stage name '{name}' is not allowed: names must be non-empty, without '/', "
                                        "and not start, end or foreman.")
            return False
        if name in self.stages:
            self.err("E_BP_STAGE_NAME", f"Stage name '{name}' is used more than once; names are unique across the blueprint.")
            return False
        return True

    def scope(self, scope: str, worker: str, start_raw, stages_raw, ancestors: list[str]) -> list[str]:
        """Parse one scope; returns its stage names in declared order."""
        names: list[str] = []
        nested: list[tuple[str, dict, str]] = []
        if not isinstance(stages_raw, dict):
            return names
        for name, raw in stages_raw.items():
            if not self.check_name(name) or not isinstance(raw, dict):
                continue
            own = raw.get("worker")
            stage_worker = own if isinstance(own, str) and own.strip() else worker
            if isinstance(own, str) and own not in self.tree.workers:
                self.err("E_BP_STAGE_WORKER_UNKNOWN", f"Stage '{name}' names worker '{own}', which does not exist.")
            has_prompt, has_scope = "prompt" in raw, ("stages" in raw or "start" in raw)
            if has_prompt == has_scope or (has_scope and "stages" not in raw):
                self.err("E_BP_STAGE_SHAPE", f"Stage '{name}' must have either a prompt or nested start and stages, not "
                                             f"{'both' if has_prompt else 'neither'}.")
            prompt = None
            if has_prompt and not has_scope:
                p = raw["prompt"]
                prompt = p if isinstance(p, str) else (self.read_prompt_file(name, p.get("file")) if isinstance(p, dict) else None)
            if ancestors and stage_worker == self.foreman and not has_scope:
                self.err("E_BP_FOREMAN_NESTED", f"Stage '{name}' inside {_scope_label(scope)} is staffed by the foreman, "
                                                "which must not work inside a nested scope.")
            stage = Stage(name=name, worker=stage_worker, scope=scope, prompt=prompt,
                          inputs=_text(raw.get("inputs")), outputs=_text(raw.get("outputs")),
                          gates=_gates(raw.get("gates")), edges=_edges(raw.get("to")))
            self.stages[name] = stage
            names.append(name)
            if has_scope and not has_prompt:
                nested.append((name, raw, stage_worker))
        self.edges_and_reachability(scope, start_raw, names)
        chain = ancestors + [worker]
        for name, raw, stage_worker in nested:
            if stage_worker == self.foreman:
                self.err("E_BP_FOREMAN_NESTED", f"Nested scope '{name}' is staffed by the foreman, which must not "
                                                "staff a nested scope.")
            elif stage_worker in chain:
                self.err("E_BP_CONTAINMENT_CYCLE", f"Nested scope '{name}' is staffed by '{stage_worker}', which already "
                                                   "staffs a scope that contains it.")
            stage = self.stages[name]
            stage.start = _edges(_dictget(raw.get("start"), "to"))
            stage.children = self.scope(name, stage_worker, raw.get("start"), raw.get("stages"), chain)
        return names

    def edges_and_reachability(self, scope: str, start_raw, names: list[str]) -> None:
        siblings = set(names)
        start = _edges(_dictget(start_raw, "to"))
        for e in start:
            if e.to not in siblings:
                why = "may not be end" if e.to == "end" else "is not a stage in the same scope"
                self.err("E_BP_EDGE_TARGET", f"start.to target '{e.to}' in {_scope_label(scope)} {why}.")
        for name in names:
            for e in self.stages[name].edges:
                if e.to != "end" and e.to not in siblings:
                    self.err("E_BP_EDGE_TARGET", f"Stage '{name}' has an edge to '{e.to}', which is not end or a stage "
                                                 f"in {_scope_label(scope)}.")
        if start_raw is None:
            return
        seen, todo = set(), [e.to for e in start if e.to in siblings]
        reached_end = False
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            for e in self.stages[n].edges:
                if e.to == "end":
                    reached_end = True
                elif e.to in siblings:
                    todo.append(e.to)
        if not reached_end:
            self.err("E_BP_END_UNREACHABLE", f"end cannot be reached from start in {_scope_label(scope)}.")


def _dictget(value, key):
    return value.get(key) if isinstance(value, dict) else None


def parse_blueprint(tree: FactoryTree) -> tuple[Blueprint | None, list[Finding]]:
    data = tree.factory.data if tree.factory is not None else {}
    raw = data.get("blueprint")
    if not isinstance(raw, dict):
        return None, []
    p = _Parser(tree)
    worker = raw.get("worker") if isinstance(raw.get("worker"), str) else ""
    if p.foreman is not None and worker != p.foreman:
        p.err("E_BP_WORKER_NOT_FOREMAN", f"blueprint.worker is '{worker}', but the foreman is '{p.foreman}'.")
    p.scope("", worker, raw.get("start"), raw.get("stages"), [])
    for name, doc in tree.automations.items():
        stage = doc.data.get("stage")
        if isinstance(stage, str) and stage not in p.stages:
            p.err("E_AUTOMATION_STAGE_UNKNOWN", f"Automation '{name}' targets stage '{stage}', which is not in the blueprint.",
                  doc.path)
    bp = Blueprint(worker=worker, start=_edges(_dictget(raw.get("start"), "to")), stages=p.stages)
    return bp, sorted(p.findings, key=lambda f: (f.path, f.code))
