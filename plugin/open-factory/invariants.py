"""Cross-file rules that JSON Schema cannot express (SPEC §4, §5).

Read defensively: a missing or wrongly typed field is the schema's job, so a rule that
cannot read what it needs is skipped, never raised.
"""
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
