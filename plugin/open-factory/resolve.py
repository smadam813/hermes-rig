"""Inheritance (SPEC §4): the effective settings of every worker, automation and scorer."""
import copy
import re
from dataclasses import dataclass, field

try:
    from .findings import Finding, error
    from .invariants import foreman_name
    from .loader import FactoryTree
except ImportError:
    from findings import Finding, error
    from invariants import foreman_name
    from loader import FactoryTree

PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@dataclass
class Exec:                       # effective execution settings
    model: str | None             # model shorthand; None when a harness is selected (or nothing is)
    harness: dict | None          # {"type", "model", "reasoningLevel"?, "auth"?}
    runner: str | None
    secrets: list[str] = field(default_factory=list)
    mcp_servers: dict = field(default_factory=dict)
    network_policy: dict | None = None   # None = no policy applies
    required_repos: list[dict] = field(default_factory=list)


@dataclass
class ResolvedWorker:
    name: str                     # folder name, verbatim
    profile: str                  # "of-<factory slug>-<worker slug>"
    role: str                     # "foreman" | "custom" | other declared role
    prompt: str
    exec: Exec
    skills: list[tuple[str, str]] # (skill name, path relative to root); worker-level wins on name clash
    spawnable_by: list[str] | None


@dataclass
class ResolvedFactory:
    name: str
    workers: dict[str, ResolvedWorker]
    automations: dict[str, tuple[Exec | None, dict, str]]   # name -> (exec or None when stage-targeted, frontmatter, body)
    scorer_exec: dict[str, Exec]                            # scorer slug -> effective settings


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def _merge_harness(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if key in ("type", "model"):
            if value is not None:          # null inherits
                out[key] = value
        elif key == "reasoningLevel":
            if value is None or value == "":
                out.pop(key, None)         # null (or empty) clears
            else:
                out[key] = value
        elif key == "auth":
            if value is None:
                out.pop(key, None)         # null clears
            else:
                out[key] = copy.deepcopy(value)
        else:
            out[key] = copy.deepcopy(value)  # x- extensions travel along
    return out


def _apply(parent: Exec, data: dict, *, network: bool) -> Exec:
    """One level of the cascade: `data` overrides `parent`."""
    e = copy.deepcopy(parent)
    if data.get("model") is not None:
        e.model, e.harness = data["model"], None
    elif isinstance(data.get("harness"), dict):
        base = e.harness if e.harness is not None else ({"type": None, "model": e.model} if e.model is not None else {})
        e.harness, e.model = _merge_harness(base, data["harness"]), None
    if data.get("runner") is not None:
        e.runner = data["runner"]
    if isinstance(data.get("secrets"), list):
        e.secrets = list(data["secrets"])
    if isinstance(data.get("mcpServers"), dict):
        e.mcp_servers = copy.deepcopy(data["mcpServers"])
    if network and data.get("networkPolicy") is not None:
        e.network_policy = copy.deepcopy(data["networkPolicy"])
    return e


def _repos(value) -> list[dict]:
    return [copy.deepcopy(r) for r in value] if isinstance(value, list) else []


def resolve(tree: FactoryTree) -> tuple[ResolvedFactory, list[Finding]]:
    factory = tree.factory.data if tree.factory is not None else {}
    name = factory.get("name") if isinstance(factory.get("name"), str) else ""
    findings: list[Finding] = []

    defaults = factory.get("workerDefaults") if isinstance(factory.get("workerDefaults"), dict) else {}
    top_policy = factory.get("networkPolicy")
    root = _apply(Exec(None, None, None, network_policy=copy.deepcopy(top_policy) if top_policy is not None else None),
                  defaults, network=True)

    shared = dict(tree.skill_paths.get("", []))
    workers: dict[str, ResolvedWorker] = {}
    profiles: dict[str, str] = {}
    for wname in sorted(tree.workers):
        doc = tree.workers[wname]
        e = _apply(root, doc.data, network=True)
        e.required_repos = _repos(doc.data.get("requiredRepos"))
        profile = f"of-{slug(name)}-{slug(wname)}"
        if not slug(wname) or not slug(name) or not PROFILE_RE.match(profile):
            findings.append(error("E_PROFILE_NAME", doc.path,
                                  f"Worker '{wname}' gives the Hermes profile name '{profile}', which is empty or longer "
                                  "than 64 characters after slugging."))
        elif profile in profiles:
            findings.append(error("E_PROFILE_COLLISION", doc.path,
                                  f"Worker '{wname}' and worker '{profiles[profile]}' both become Hermes profile '{profile}'."))
        else:
            profiles[profile] = wname
        skills = dict(shared)
        skills.update(dict(tree.skill_paths.get(wname, [])))
        spawnable = doc.data.get("spawnableBy")
        workers[wname] = ResolvedWorker(
            name=wname, profile=profile,
            role=doc.data.get("workerRole") if isinstance(doc.data.get("workerRole"), str) else "custom",
            prompt=doc.body, exec=e, skills=sorted(skills.items()),
            spawnable_by=list(spawnable) if isinstance(spawnable, list) else None)

    foreman = foreman_name(tree)
    automations: dict[str, tuple[Exec | None, dict, str]] = {}
    for aname, doc in tree.automations.items():
        data = doc.data
        if "stage" in data:
            automations[aname] = (None, data, doc.body)
            continue
        target = data.get("worker") if isinstance(data.get("worker"), str) else foreman
        base = workers[target].exec if target in workers else root
        e = _apply(base, data, network=False)
        e.required_repos = _repos(base.required_repos) + _repos(data.get("requiredRepos"))
        automations[aname] = (e, data, doc.body)

    sdefaults = factory.get("scorerDefaults") if isinstance(factory.get("scorerDefaults"), dict) else {}
    scorer_root = _apply(Exec(None, None, None), sdefaults, network=False)
    scorer_exec = {s: _apply(scorer_root, doc.data, network=False) for s, doc in tree.scorers.items()}

    return ResolvedFactory(name=name, workers=workers, automations=automations, scorer_exec=scorer_exec), findings
