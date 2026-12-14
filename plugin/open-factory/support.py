"""Sort a factory into what this runtime honours, accepts without enforcing, or refuses."""
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from ruamel.yaml import YAML

try:
    from . import paths
    from .findings import Finding, error, info, warning
except ImportError:
    import paths
    from findings import Finding, error, info, warning


def load_settings(path: Path | None = None) -> dict:
    """Plugin settings from YAML; default $OPEN_FACTORY_HOME/settings.yaml. A missing file is {}."""
    if path is None:
        path = paths.home() / "settings.yaml"
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Plugin settings {path} are not valid YAML: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def model_id(e) -> str | None:
    if e is None:
        return None
    if e.model:
        return e.model
    if e.harness and isinstance(e.harness.get("model"), str) and e.harness["model"]:
        return e.harness["model"]
    return None


def _is_schedule(trigger) -> bool:
    return isinstance(trigger, dict) and trigger.get("provider") == "schedule"


def model_for(model: str | None, settings: dict) -> str | None:
    """The model this runtime uses for `model`: model_map[model], else model_map["default"], else None."""
    mm = settings.get("model_map") if isinstance(settings, dict) else None
    mm = mm if isinstance(mm, dict) else {}
    target = mm.get(model) if model is not None else None
    if not isinstance(target, str) or not target:
        target = mm.get("default")
    return target if isinstance(target, str) and target else None


class _Report:
    def __init__(self, settings: dict):
        self.settings = settings
        self.out: list[Finding] = []

    def model(self, label: str, path: str, model: str | None) -> None:
        target = model_for(model, self.settings)
        if target is None:
            shown = f"model '{model}'" if model else "no model"
            self.out.append(error("E_MODEL_UNMAPPED", path,
                                  f"{label} uses {shown}, which model_map does not map and there is no model_map.default."))
        elif target != model:
            shown = f"model '{model}'" if model else "no model of its own"
            self.out.append(warning("W_MODEL_MAPPED", path, f"{label} asks for {shown}; this runtime uses '{target}' instead."))

    def not_enforced(self, path: str, message: str) -> None:
        self.out.append(warning("W_NOT_ENFORCED", path, message))


def repo_setting(settings: dict, key: str) -> tuple[bool, str | None]:
    """(is the repository on GitHub, its configured path or None) for `owner/name` in the settings."""
    repos = settings.get("repositories") if isinstance(settings, dict) else None
    value = repos.get(key) if isinstance(repos, dict) else None
    if isinstance(value, str):
        return False, value
    if isinstance(value, dict):
        path = value.get("path")
        return value.get("github") is True, path if isinstance(path, str) and path else None
    return False, None


def classify(tree, blueprint, resolved, *, settings: dict, allow_unenforced: bool,
             environ: Mapping[str, str] | None = None, scheduled: Sequence[str] = ()) -> list[Finding]:
    """`scheduled` names the automations `automations.plan` gives at least one cron job (the caller plans, so this
    module never imports automations)."""
    r = _Report(settings)
    factory = tree.factory.data if tree.factory is not None else {}
    F = "factory.yaml"

    # --- honoured ---
    honoured = [_plural(len(tree.workers), "worker") + " (one Hermes profile each)"]
    skill_dirs = {p for entries in tree.skill_paths.values() for _, p in entries}
    honoured.append(_plural(len(skill_dirs), "skill"))
    if blueprint is not None:
        gates = sum(len(s.gates) for s in blueprint.stages.values())
        honoured.append(f"blueprint with {_plural(len(blueprint.stages), 'stage')} and {_plural(gates, 'gate')}")
    if scheduled:
        honoured.append(_plural(len(scheduled), "schedule automation") + f": {', '.join(sorted(scheduled))}")
    if tree.scorers:
        honoured.append(_plural(len(tree.scorers), "scorer"))
    r.out += [info("I_HONOURED", "", line) for line in honoured]

    # --- models and harnesses ---
    if resolved is not None:
        for name, w in sorted(resolved.workers.items()):
            r.model(f"Worker '{name}'", tree.workers[name].path, model_id(w.exec))
        for name, (e, front, _) in sorted(resolved.automations.items()):
            if e is not None and ("model" in front or "harness" in front):
                r.model(f"Automation '{name}'", tree.automations[name].path, model_id(e))
        for name, e in sorted(resolved.scorer_exec.items()):
            r.model(f"Scorer '{name}'", tree.scorers[name].path, model_id(e))
    harness_docs = []
    if isinstance(factory.get("workerDefaults"), dict) and "harness" in factory["workerDefaults"]:
        harness_docs.append((F, "workerDefaults"))
    harness_docs += [(d.path, f"Worker '{n}'") for n, d in tree.workers.items() if isinstance(d.data.get("harness"), dict)]
    harness_docs += [(d.path, f"Automation '{n}'") for n, d in tree.automations.items() if isinstance(d.data.get("harness"), dict)]
    for path, label in harness_docs:
        r.out.append(warning("W_HARNESS_IGNORED", path,
                             f"{label} selects an explicit harness; this runtime runs every worker on Hermes, and only "
                             "the harness's model is used (through model_map)."))

    # --- accepted but not enforced ---
    for name, doc in sorted(tree.runners.items()):
        r.not_enforced(doc.path, f"Runner '{name}' (sandbox OS, image, compute shape) is not enforced: work runs in this rig's container.")
    secret_docs = [(F, "factory.yaml", factory.get("secrets"))]
    for key in ("workerDefaults", "scorerDefaults"):
        if isinstance(factory.get(key), dict):
            secret_docs.append((F, key, factory[key].get("secrets")))
    for kind, docs in (("Worker", tree.workers), ("Automation", tree.automations), ("Scorer", tree.scorers)):
        secret_docs += [(d.path, f"{kind} '{n}'", d.data.get("secrets")) for n, d in docs.items()]
    for path, label, secrets in secret_docs:
        if not (isinstance(secrets, list) and secrets):
            continue
        if environ is None:
            r.not_enforced(path, f"{label} secrets {', '.join(map(str, secrets))} are not provided by this runtime.")
        else:
            missing = [str(n) for n in secrets if str(n) not in environ]
            if missing:
                word = "secret" if len(missing) == 1 else "secrets"
                r.not_enforced(path, f"{label} {word} {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} "
                                     "not set in this runtime's environment.")
    mcp_docs = [(F, "factory.yaml", factory.get("mcpServers"))]
    for key in ("workerDefaults", "scorerDefaults"):
        if isinstance(factory.get(key), dict):
            mcp_docs.append((F, key, factory[key].get("mcpServers")))
    for kind, docs in (("Worker", tree.workers), ("Automation", tree.automations), ("Scorer", tree.scorers)):
        mcp_docs += [(d.path, f"{kind} '{n}'", d.data.get("mcpServers")) for n, d in docs.items()]
    for path, label, servers in mcp_docs:
        if isinstance(servers, dict) and servers:
            r.not_enforced(path, f"{label} MCP servers {', '.join(map(str, servers))} are not connected by this runtime.")
    for item in _list(factory.get("integrations")):
        if isinstance(item, dict):
            r.not_enforced(F, f"Integration '{item.get('type')}' is not connected by this runtime.")
    if isinstance(factory.get("cloudProviders"), dict):
        for provider in factory["cloudProviders"]:
            if not str(provider).startswith("x-"):
                r.not_enforced(F, f"Cloud provider '{provider}' identity federation is not set up by this runtime.")
    for name, doc in sorted(tree.webhooks.items()):
        r.not_enforced(doc.path, f"Webhook '{name}' is not served by this runtime.")
    for name, doc in sorted(tree.automations.items()):
        for t in _list(doc.data.get("triggers")):
            if isinstance(t, dict) and not _is_schedule(t):
                r.not_enforced(doc.path, f"Automation '{name}' trigger {t.get('provider')}/{t.get('event')} is not enforced: "
                                         "only schedule triggers start runs here.")
    for slug_, doc in sorted(tree.suites.items()):
        label = doc.data.get("name") if isinstance(doc.data.get("name"), str) else slug_
        r.not_enforced(doc.path, f"Benchmark suite '{label}' is not run by this runtime.")
    for repo in _list(factory.get("repositories")):
        if isinstance(repo, dict) and repo.get("deferred") is True:
            r.not_enforced(F, f"Repository {repo.get('owner')}/{repo.get('name')} is deferred; deferred checkout is not "
                              "enforced (it is prepared like any other repository).")
    token_set = bool((os.environ if environ is None else environ).get("GH_TOKEN"))
    seen_repos: set[str] = set()
    for repo in _list(factory.get("repositories")):
        if not isinstance(repo, dict) or not repo.get("owner") or not repo.get("name"):
            continue
        key = f"{repo['owner']}/{repo['name']}"
        if key in seen_repos:
            continue
        seen_repos.add(key)
        if repo_setting(settings, key)[0]:
            if token_set:
                r.out.append(info("I_HONOURED", "", f"repository {key} cloned from GitHub"))
            else:
                r.out.append(error("E_GITHUB_TOKEN", F, f"Repository {key} is marked github: true but GH_TOKEN is not set."))
        else:
            r.not_enforced(F, f"Repository {key} is a local scratch repository: nothing is cloned from or pushed to GitHub.")

    # --- network policy ---
    policy_docs = [(F, "factory.yaml", factory.get("networkPolicy"))]
    if isinstance(factory.get("workerDefaults"), dict):
        policy_docs.append((F, "workerDefaults", factory["workerDefaults"].get("networkPolicy")))
    for kind, docs in (("Worker", tree.workers), ("Automation", tree.automations)):
        policy_docs += [(d.path, f"{kind} '{n}'", d.data.get("networkPolicy")) for n, d in docs.items()]
    for path, label, policy in policy_docs:
        if isinstance(policy, dict):
            what = "deny-all" if not policy else "restrictive"
            if allow_unenforced:
                r.out.append(warning("W_NETWORK_POLICY", path,
                                     f"{label} declares a {what} networkPolicy that this runtime does not enforce "
                                     "(accepted with --allow-unenforced): workers keep open internet access."))
            else:
                r.out.append(error("E_NETWORK_POLICY", path,
                                   f"{label} declares a {what} networkPolicy that this runtime cannot enforce; workers "
                                   "would have open internet access. Pass --allow-unenforced to accept that."))
    return r.out


def _list(value) -> list:
    return value if isinstance(value, list) else []
