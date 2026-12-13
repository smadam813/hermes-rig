"""Cross-file rules that JSON Schema cannot express (SPEC §4, §5).

Read defensively: a missing or wrongly typed field is the schema's job, so a rule that
cannot read what it needs is skipped, never raised.
"""
import re

try:
    from .findings import Finding, error
    from .loader import Doc, FactoryTree
except ImportError:
    from findings import Finding, error
    from loader import Doc, FactoryTree

STAGE_OVERRIDES = ("model", "harness", "runner", "secrets", "mcpServers", "requiredRepos")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _str(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _factory(tree: FactoryTree) -> dict:
    return tree.factory.data if tree.factory is not None else {}


def foreman_name(tree: FactoryTree) -> str | None:
    """The single worker with workerRole: foreman, else None."""
    names = [n for n, d in tree.workers.items() if d.data.get("workerRole") == "foreman"]
    return names[0] if len(names) == 1 else None


def _forge_of(repo: dict, forges: list) -> str | None:
    return _str(repo.get("codeForge")) or (forges[0] if len(forges) == 1 and isinstance(forges[0], str) else None)


def _check_required_repos(doc: Doc, factory: dict, out: list[Finding]) -> None:
    forges = _list(factory.get("codeForges"))
    repos = [r for r in _list(factory.get("repositories")) if isinstance(r, dict)]
    for entry in _list(doc.data.get("requiredRepos")):
        if not isinstance(entry, dict) or not _str(entry.get("owner")) or not _str(entry.get("name")):
            continue
        owner, name, forge = entry["owner"], entry["name"], _str(entry.get("codeForge"))
        same = [r for r in repos if r.get("owner") == owner and r.get("name") == name]
        on_forges = {_forge_of(r, forges) for r in same}
        if forge is None and len(on_forges) > 1:
            out.append(error("E_CODEFORGE_REQUIRED", doc.path,
                             f"requiredRepos entry {owner}/{name} must name its codeForge: that repository exists on several forges."))
            continue
        if not any(forge is None or _forge_of(r, forges) in (None, forge) for r in same):
            where = f" on {forge}" if forge else ""
            out.append(error("E_REPO_UNKNOWN", doc.path,
                             f"requiredRepos entry {owner}/{name}{where} is not one of the repositories in factory.yaml."))


def _check_runner(value, path: str, where: str, runners: dict, out: list[Finding]) -> None:
    name = _str(value)
    if name is not None and name not in runners:
        out.append(error("E_RUNNER_UNKNOWN", path, f"{where} names runner '{name}', but runners/{name}.yaml does not exist."))


def _check_triggers(doc: Doc, out: list[Finding]) -> None:
    unnamed = 0
    for trigger in _list(doc.data.get("triggers")):
        if not isinstance(trigger, dict):
            continue
        provider = trigger.get("provider")
        schedule = trigger.get("schedule")
        if provider == "schedule":
            if not _str(_dict(schedule).get("cron")):
                out.append(error("E_SCHEDULE_CRON_MISSING", doc.path, "A schedule trigger must declare schedule.cron."))
            if not _str(_dict(schedule).get("name")):
                unnamed += 1
        elif "schedule" in trigger:
            out.append(error("E_SCHEDULE_ON_OTHER_TRIGGER", doc.path,
                             f"Only schedule triggers may declare schedule; this one has provider '{provider}'."))
    if unnamed > 1:
        out.append(error("E_SCHEDULE_UNNAMED", doc.path,
                         f"{unnamed} schedule triggers omit schedule.name; at most one may."))


def check_core(tree: FactoryTree) -> list[Finding]:
    out: list[Finding] = []
    factory = _factory(tree)
    workers = tree.workers
    has_blueprint = "blueprint" in factory and factory.get("blueprint") is not None

    if not workers:
        out.append(error("E_NO_WORKERS", "", "The factory has no workers: add at least workers/<name>/worker.md."))
    else:
        foremen = sorted(d.path for d in workers.values() if d.data.get("workerRole") == "foreman")
        if not foremen:
            out.append(error("E_FOREMAN_COUNT", "", "Exactly one worker must declare workerRole: foreman; none does."))
        for path in foremen[1:]:
            out.append(error("E_FOREMAN_COUNT", path,
                             f"Exactly one worker may declare workerRole: foreman; {foremen[0]} already does."))

    forges = _list(factory.get("codeForges"))
    if len(forges) > 1:
        for repo in _list(factory.get("repositories")):
            if isinstance(repo, dict) and not _str(repo.get("codeForge")):
                out.append(error("E_CODEFORGE_REQUIRED", "factory.yaml",
                                 f"Repository {repo.get('owner')}/{repo.get('name')} must declare codeForge: "
                                 "codeForges lists more than one forge."))

    _check_runner(_dict(factory.get("workerDefaults")).get("runner"), "factory.yaml", "workerDefaults", tree.runners, out)
    _check_runner(_dict(factory.get("scorerDefaults")).get("runner"), "factory.yaml", "scorerDefaults", tree.runners, out)

    for name, doc in workers.items():
        _check_runner(doc.data.get("runner"), doc.path, f"Worker '{name}'", tree.runners, out)
        if "spawnableBy" in doc.data:
            if has_blueprint:
                out.append(error("E_SPAWNABLE_WITH_BLUEPRINT", doc.path,
                                 "spawnableBy must not be declared when factory.yaml has a blueprint."))
            for entry in _list(doc.data.get("spawnableBy")):
                if isinstance(entry, str) and entry not in workers:
                    out.append(error("E_SPAWNABLE_UNKNOWN", doc.path, f"spawnableBy names '{entry}', which is not a worker."))
        _check_required_repos(doc, factory, out)

    for name, doc in tree.automations.items():
        data = doc.data
        _check_runner(data.get("runner"), doc.path, f"Automation '{name}'", tree.runners, out)
        target = data.get("worker")
        if isinstance(target, str) and target not in workers:
            out.append(error("E_AUTOMATION_WORKER_UNKNOWN", doc.path, f"Automation targets worker '{target}', which does not exist."))
        if "stage" in data:
            if not has_blueprint:
                out.append(error("E_AUTOMATION_STAGE_NO_BLUEPRINT", doc.path,
                                 "Automation targets a stage, but factory.yaml has no blueprint."))
            overrides = [k for k in STAGE_OVERRIDES if k in data]
            if overrides:
                out.append(error("E_AUTOMATION_STAGE_OVERRIDES", doc.path,
                                 f"A stage-targeted automation must not declare {', '.join(overrides)}."))
        _check_required_repos(doc, factory, out)
        _check_triggers(doc, out)

    for name, doc in tree.scorers.items():
        _check_runner(doc.data.get("runner"), doc.path, f"Scorer '{name}'", tree.runners, out)

    return sorted(out, key=lambda f: (f.path, f.code, f.message))


# --- runners, webhooks, scorers and benchmarks (SPEC §5.5 to §5.8) ---

_HEADER_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie"}


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _check_runner_platform(doc: Doc, out: list[Finding]) -> None:
    platform = _dict(doc.data.get("platform"))
    os_name = platform.get("os", "linux")
    has_linux, has_mac = "linux" in platform, "mac" in platform
    problem = None
    if os_name == "linux":
        if not _str(_dict(platform.get("linux")).get("dockerImage")):
            problem = "A linux runner must declare platform.linux.dockerImage."
        elif has_mac:
            problem = "A linux runner must not declare platform.mac."
    elif os_name == "macos" and has_linux:
        problem = "A macos runner must not declare platform.linux."
    elif os_name == "windows" and (has_linux or has_mac):
        problem = "A windows runner must not declare platform.linux or platform.mac."
    if problem:
        out.append(error("E_RUNNER_PLATFORM", doc.path, problem))


def _check_webhook(doc: Doc, out: list[Finding]) -> None:
    data = doc.data
    signature = data.get("authMode", "token") == "signature"
    if signature and "signatureScheme" not in data:
        out.append(error("E_WEBHOOK_SIGNATURE", doc.path, "signatureScheme is required when authMode is signature."))
    elif not signature and "signatureScheme" in data:
        out.append(error("E_WEBHOOK_SIGNATURE", doc.path, "signatureScheme is only allowed when authMode is signature."))
    header = data.get("deliveryIdHeader")
    if isinstance(header, str):
        if not _HEADER_TOKEN.match(header):
            out.append(error("E_WEBHOOK_HEADER", doc.path, f"deliveryIdHeader '{header}' is not a valid HTTP header name."))
        elif header.lower() in _CREDENTIAL_HEADERS:
            out.append(error("E_WEBHOOK_HEADER", doc.path, f"deliveryIdHeader must not name the credential header '{header}'."))


def _target_count(data: dict, keys: tuple[str, ...]) -> int:
    return sum(1 for k in keys if k in data and data.get(k) is not None)


def _check_scorer(doc: Doc, workers: dict, stage_names: set | None, out: list[Finding]) -> None:
    data = doc.data
    if not doc.body.strip():
        out.append(error("E_SCORER_BODY", doc.path, "The scorer's Markdown body (its rubric) must not be empty."))
    if _target_count(data, ("workers", "stages", "scopeMode")) != 1:
        out.append(error("E_SCORER_TARGET", doc.path, "A scorer must target exactly one of workers, stages or scopeMode: task."))
    else:
        unknown = [w for w in _list(data.get("workers")) if isinstance(w, str) and w not in workers]
        if unknown:
            out.append(error("E_SCORER_TARGET_UNKNOWN", doc.path, f"Scorer targets workers that do not exist: {', '.join(unknown)}."))
        if "stages" in data:
            if stage_names is None:
                out.append(error("E_SCORER_TARGET_UNKNOWN", doc.path, "Scorer targets stages, but factory.yaml has no blueprint."))
            else:
                missing = [s for s in _list(data.get("stages")) if isinstance(s, str) and s not in stage_names]
                if missing:
                    out.append(error("E_SCORER_TARGET_UNKNOWN", doc.path,
                                     f"Scorer targets stages that are not in the blueprint: {', '.join(missing)}."))
    labels = [l for l in _list(data.get("labels")) if isinstance(l, dict)]
    passing = _number(data.get("passingScore"))
    problems = []
    if isinstance(data.get("labels"), list) and len(data["labels"]) < 2:
        problems.append("needs at least 2 labels")
    values = [l.get("value") for l in labels]
    if len(values) != len(set(map(str, values))):
        problems.append("label values must be unique")
    scores = [s for s in (_number(l.get("score")) for l in labels) if s is not None]
    if passing is not None and scores:
        if not any(s >= passing for s in scores):
            problems.append("no label scores at or above passingScore")
        if not any(s < passing for s in scores):
            problems.append("no label scores below passingScore")
    if problems:
        out.append(error("E_SCORER_LABELS", doc.path, f"Scorer labels: {'; '.join(problems)}."))


def _check_suite(slug: str, doc: Doc, tree: FactoryTree, stage_names: set | None, out: list[Finding]) -> None:
    data = doc.data
    if _target_count(data, ("worker", "stage", "scopeMode")) != 1:
        out.append(error("E_SUITE_TARGET", doc.path, "A suite must target exactly one of worker, stage or scopeMode: task."))
    elif isinstance(data.get("worker"), str) and data["worker"] not in tree.workers:
        out.append(error("E_SUITE_TARGET", doc.path, f"Suite targets worker '{data['worker']}', which does not exist."))
    elif isinstance(data.get("stage"), str) and (stage_names is None or data["stage"] not in stage_names):
        where = "factory.yaml has no blueprint" if stage_names is None else "it is not in the blueprint"
        out.append(error("E_SUITE_TARGET", doc.path, f"Suite targets stage '{data['stage']}', but {where}."))
    listed = [t for t in _list(data.get("tasks")) if isinstance(t, str)]
    files = set(tree.tasks.get(slug, {}))
    problems = []
    missing = [t for t in dict.fromkeys(listed) if t not in files]
    if missing:
        problems.append(f"no task file for {', '.join(missing)}")
    unlisted = sorted(files - set(listed))
    if unlisted:
        problems.append(f"task files not listed in tasks: {', '.join(unlisted)}")
    twice = sorted({t for t in listed if listed.count(t) > 1})
    if twice:
        problems.append(f"listed more than once: {', '.join(twice)}")
    if problems:
        out.append(error("E_SUITE_TASKS", doc.path, f"Suite tasks: {'; '.join(problems)}."))
    configs = [c for c in _list(data.get("configurations")) if isinstance(c, dict)]
    names = [c.get("name") for c in configs if isinstance(c.get("name"), str)]
    problems = []
    dups = sorted({n for n in names if names.count(n) > 1})
    if dups:
        problems.append(f"duplicate configuration names: {', '.join(dups)}")
    ghosts = sorted({w.get("worker") for c in configs for w in _list(c.get("workers"))
                     if isinstance(w, dict) and isinstance(w.get("worker"), str) and w["worker"] not in tree.workers})
    if ghosts:
        problems.append(f"configurations reference unknown workers: {', '.join(ghosts)}")
    if problems:
        out.append(error("E_SUITE_CONFIG", doc.path, f"Suite configurations: {'; '.join(problems)}."))


def _dup_names(docs: dict[str, Doc], code: str, what: str, out: list[Finding]) -> None:
    seen: dict[str, str] = {}
    for doc in sorted(docs.values(), key=lambda d: d.path):
        name = doc.data.get("name")
        if not isinstance(name, str):
            continue
        if name in seen:
            out.append(error(code, doc.path, f"{what} name '{name}' is already used by {seen[name]}."))
        else:
            seen[name] = doc.path


def check_other(tree: FactoryTree, blueprint) -> list[Finding]:
    """Rules for runners, webhooks, scorers and benchmark suites. `blueprint` is a Blueprint or None."""
    out: list[Finding] = []
    stage_names = set(blueprint.stages) if blueprint is not None else None
    for doc in tree.runners.values():
        _check_runner_platform(doc, out)
    for doc in tree.webhooks.values():
        _check_webhook(doc, out)
    for doc in tree.scorers.values():
        _check_scorer(doc, tree.workers, stage_names, out)
    _dup_names(tree.scorers, "E_SCORER_NAME_DUP", "Scorer", out)
    for slug, doc in tree.suites.items():
        _check_suite(slug, doc, tree, stage_names, out)
    _dup_names(tree.suites, "E_SUITE_NAME_DUP", "Suite", out)
    return sorted(out, key=lambda f: (f.path, f.code, f.message))
