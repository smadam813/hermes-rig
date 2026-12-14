"""apply / list / remove: turn a validated factory into Hermes profiles, a board and a compiled copy."""
import contextlib
import copy
import json
import os
import shutil
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ruamel.yaml import YAML

try:
    from . import automations, paths, repos
    from .github import GitHub, GitHubError, redact, same_repo
    from .blueprint import Blueprint, parse_blueprint
    from .loader import FactoryTree, load_tree
    from .resolve import ResolvedFactory, resolve, slug as slugify
    from .store import Store, rows
    from .support import model_for, model_id, repo_setting
    from .validate import Validation, validate_path
except ImportError:
    import automations
    import paths
    import repos
    from github import GitHub, GitHubError, redact, same_repo
    from blueprint import Blueprint, parse_blueprint
    from loader import FactoryTree, load_tree
    from resolve import ResolvedFactory, resolve, slug as slugify
    from store import Store, rows
    from support import model_for, model_id, repo_setting
    from validate import Validation, validate_path

ACTIVE = ("running", "waiting", "paused")
PLUGIN = "open-factory"
MARKER = ".open-factory"    # in each profile folder: the slug of the factory that created it


class ApplyRefused(Exception):
    """apply or remove declined to touch anything. `code` is E_ACTIVE_RUNS, E_PROFILE_EXISTS, E_ROOT_CONFIG,
    E_REPO_CONFLICT (a repository's folder holds something that is not a clone of it), E_REPO_UNREACHABLE
    (GitHub or git could not clone, fetch or describe a GitHub repository) or E_REPO_EMPTY (a GitHub repository
    has no commits on its default branch). Every code is raised before the factory, its profiles or its board
    are changed; the last two may leave a new clone behind, which the next apply fetches."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.validation: Validation | None = None


@dataclass
class Compiled:
    slug: str
    name: str
    board: str
    source: str
    applied_at: float
    profiles: dict[str, str]          # worker name -> profile name
    models: dict[str, str]            # worker name -> model actually used
    repos: dict[str, str]             # "owner/name" -> repository path
    checkout: list[str]               # "owner/name" keys every run gets a worktree of
    skills: dict[str, list[str]]      # worker name -> skill names installed
    tree_dir: Path
    schedules: list[dict] = field(default_factory=list)   # {"job", "automation", "schedule"} per cron job
    blueprint: Blueprint | None = None
    resolved: ResolvedFactory | None = None
    github: dict[str, dict] = field(default_factory=dict)   # "owner/name" -> {default_branch, protection, cloned}
    tree: FactoryTree | None = None   # set by apply and load_compiled; never written to compiled.json


def _factory_dir(slug: str) -> Path:
    return paths.factories_dir() / slug


def _read_compiled_json(slug: str) -> dict | None:
    path = _factory_dir(slug) / "compiled.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _active_runs(store: Store, slug: str) -> int:
    with store.tx() as c:
        marks = ", ".join("?" * len(ACTIVE))
        return len(rows(c, f"SELECT id FROM runs WHERE factory=? AND status IN ({marks})", slug, *ACTIVE))


def _refuse_active(store: Store, slug: str, what: str) -> None:
    n = _active_runs(store, slug)
    if n:
        raise ApplyRefused("E_ACTIVE_RUNS", f"Factory '{slug}' has {n} active run(s); finish or cancel them, "
                                            f"or pass --force to {what} anyway.")


def _copy_tree(src: Path, dest: Path) -> None:
    """Copy regular files only, skipping dotfiles and dot folders."""
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink())
        target = dest / Path(dirpath).relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            f = Path(dirpath) / name
            if not name.startswith(".") and f.is_file() and not f.is_symlink():
                shutil.copy2(f, target / name)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o600)


def _profile_config(root_text: str, model: str) -> str:
    yaml = YAML()
    yaml.default_flow_style = False
    cfg = yaml.load(root_text)
    m = cfg.get("model")
    if isinstance(m, dict):
        m["default"] = model
    else:
        cfg["model"] = {"default": model}
    plugins = cfg.get("plugins")
    if not isinstance(plugins, dict):
        plugins = cfg["plugins"] = {}
    enabled = plugins.get("enabled")
    if not isinstance(enabled, list):
        enabled = plugins["enabled"] = []
    if PLUGIN not in enabled:
        enabled.append(PLUGIN)
    kanban = cfg.get("kanban")
    if isinstance(kanban, dict):
        kanban.pop("dispatch_profiles", None)
    # Hermes hides plugin tools behind tool_search by default, and a worker that has to search for
    # factory_status may never find it (docs/rig-findings.md, "End-to-end"). Workers get every tool
    # directly.
    tools = cfg.get("tools")
    if not isinstance(tools, dict):
        tools = cfg["tools"] = {}
    search = tools.get("tool_search")
    if not isinstance(search, dict):
        search = tools["tool_search"] = {}
    search["enabled"] = "off"
    import io
    buf = io.StringIO()
    yaml.dump(cfg, buf)
    return buf.getvalue()


def _marker(profile_dir: Path) -> str | None:
    try:
        return (profile_dir / MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _safe_name(name: str) -> bool:
    return bool(name) and Path(name).name == name and name not in (".", "..")


def apply(path: Path, *, settings: dict, board, store: Store, allow_unenforced: bool = False,
          force: bool = False, environ: Mapping[str, str] | None = None,
          github=None) -> tuple[Validation, Compiled | None]:
    path = Path(path)
    v = validate_path(path, settings=settings, allow_unenforced=allow_unenforced, environ=environ)
    if not v.ok:
        return v, None
    slug = slugify(v.resolved.name)
    try:
        return v, _apply(path, v, slug, settings=settings, board=board, store=store, force=force,
                                github=github)
    except ApplyRefused as exc:
        exc.validation = v
        raise


DELETED_RECORDS = ".deleted"   # where `hermes profile delete` records a deleted profile's name


def _profile_home(pdir: Path) -> None:
    """Make a worker's profile folder. After `hermes profile delete` (a removed factory), Hermes refuses
    to make the folder while profiles/.deleted/<name> exists. `hermes profile create` would clear the
    record, but the running gateway starts serving the new profile at once, before its plugin link and
    config are written, and its workers never get the factory tools (docs/rig-findings.md,
    "End-to-end"). Clear the record ourselves instead, then make the folder."""
    try:
        pdir.mkdir(parents=True, exist_ok=True)
    except FileNotFoundError:
        record = pdir.parent / DELETED_RECORDS / pdir.name
        if not record.exists():
            raise
        record.unlink()
        pdir.mkdir(parents=True, exist_ok=True)


def _apply(path: Path, v: Validation, slug: str, *, settings: dict, board, store: Store, force: bool,
           github=None) -> Compiled:
    resolved, tree = v.resolved, v.tree
    if not force:
        _refuse_active(store, slug, "re-apply")

    root_config = paths.hermes_root() / "config.yaml"
    try:
        root_text = root_config.read_text(encoding="utf-8")
        if not isinstance(YAML(typ="safe").load(root_text), dict):
            raise ValueError("not a mapping")
    except Exception as exc:
        raise ApplyRefused("E_ROOT_CONFIG", f"Hermes root config {root_config} is missing or is not a YAML mapping "
                                            f"({exc}).") from exc

    previous = _read_compiled_json(slug) or {}
    owned = set((previous.get("profiles") or {}).values())
    previous_profiles = set(owned)
    profiles_dir = paths.hermes_root() / "profiles"
    for worker in sorted(resolved.workers.values(), key=lambda w: w.name):
        if (profiles_dir / worker.profile).exists() and worker.profile not in owned \
                and _marker(profiles_dir / worker.profile) != slug:
            raise ApplyRefused("E_PROFILE_EXISTS", f"Hermes profile '{worker.profile}' already exists and was not "
                                                   "created by this factory; remove or rename it first.")

    # Repositories: where each lives, and (before anything changes) whether a GitHub one's folder is in the way.
    factory = tree.factory.data
    repo_paths: dict[str, str] = {}
    github_keys: list[str] = []
    checkout: list[str] = []
    entries = [(r, r.get("deferred") is True) for r in factory.get("repositories") or [] if isinstance(r, dict)]
    for r, deferred in entries:
        key = f"{r['owner']}/{r['name']}"
        is_github, location = repo_setting(settings, key)
        repo_paths[key] = location or str(paths.workspaces_root(settings) / "repos" / r["owner"] / r["name"])
        if is_github and key not in github_keys:
            github_keys.append(key)
        if not deferred and key not in checkout:
            checkout.append(key)
    for w in resolved.workers.values():
        for r in w.exec.required_repos:
            key = f"{r.get('owner')}/{r.get('name')}"
            if key in repo_paths and key not in checkout:
                checkout.append(key)
    if github_keys and github is None:
        github = GitHub()
    for key in github_keys:
        _refuse_conflict(github, key, Path(repo_paths[key]))
    # Clone or fetch each GitHub repository now: a GitHub or network failure must leave the factory as it was.
    github_info = {key: _sync_github_repo(github, key, Path(repo_paths[key])) for key in github_keys}

    # The compiled copy of the tree.
    factory_dir = _factory_dir(slug)
    factory_dir.mkdir(parents=True, exist_ok=True)
    tree_dir, tree_new = factory_dir / "tree", factory_dir / "tree.new"
    shutil.rmtree(tree_new, ignore_errors=True)
    _copy_tree(Path(tree.root), tree_new)
    shutil.rmtree(tree_dir, ignore_errors=True)
    os.replace(tree_new, tree_dir)

    # Profiles and skills.
    plugin_target = paths.hermes_root() / "plugins" / PLUGIN
    names: dict[str, str] = {}
    models: dict[str, str] = {}
    skills: dict[str, list[str]] = {}
    for wname, w in sorted(resolved.workers.items()):
        model = model_for(model_id(w.exec), settings)
        names[wname], models[wname] = w.profile, model
        pdir = profiles_dir / w.profile
        _profile_home(pdir)
        (pdir / MARKER).write_text(slug + "\n", encoding="utf-8")
        # The plugin link first, then the files that make Hermes see a profile (config.yaml, SOUL.md),
        # so the gateway never picks up a new profile without the factory tools.
        link = pdir / "plugins" / PLUGIN
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink() or link.is_file():
            link.unlink()
        elif link.is_dir():
            shutil.rmtree(link)
        link.symlink_to(plugin_target)
        _write_private(pdir / "config.yaml", _profile_config(root_text, model))
        (pdir / "SOUL.md").write_text(w.prompt, encoding="utf-8")

        wanted = [(n, rel) for n, rel in w.skills if _safe_name(n)]
        skills_dir = pdir / "skills"
        for stale in (previous.get("skills") or {}).get(wname, []):
            if _safe_name(stale) and stale not in {n for n, _ in wanted}:
                shutil.rmtree(skills_dir / stale, ignore_errors=True)
        for n, rel in wanted:
            dest = skills_dir / n
            shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(tree_dir / rel, dest)
        skills[wname] = [n for n, _ in wanted]

    for profile in sorted(previous_profiles - set(names.values())):
        if (profiles_dir / profile).exists():
            board.delete_profile(profile)

    board_slug = f"of-{slug}"
    board.ensure_board(board_slug, resolved.name)

    # Scratch repositories (the GitHub ones were cloned or fetched above).
    for key, location in repo_paths.items():
        if key not in github_keys:
            repos.ensure_repo(Path(location))

    jobs, _ = automations.plan(tree, slug)
    compiled = Compiled(slug=slug, name=resolved.name, board=board_slug, source=str(path.resolve()),
                        applied_at=time.time(), profiles=names, models=models, repos=repo_paths,
                        checkout=checkout, skills=skills, tree_dir=tree_dir, schedules=[], github=github_info,
                        blueprint=v.blueprint, resolved=resolved, tree=tree)
    # Written before the jobs are made, so a refused job still leaves the factory applied; then written again
    # with the planned jobs that were created; if the sync fails, with the `of-<slug>.` jobs Hermes holds.
    _write_compiled(factory_dir, compiled)
    created: list[automations.Job] = []
    try:
        automations.sync(jobs, factory_slug=slug, board=board, scripts_dir=paths.scripts_dir(), created=created)
    except Exception:
        # The sync stopped somewhere, perhaps while clearing the old jobs: list what Hermes really holds.
        try:
            planned = {j.name: j for j in jobs}
            prefix = f"of-{slug}."
            held = [{"job": e["name"], "automation": planned[e["name"]].automation if e["name"] in planned else "",
                     "schedule": e["schedule"]}
                    for e in board.cron_listing() if e["name"].startswith(prefix)]
        except Exception:   # BoardError above all; nothing here may replace the sync's own error
            held = None   # Hermes cannot say: the jobs this sync created are the best answer
        with contextlib.suppress(OSError):   # never let the rewrite hide the sync's error
            if held is None:
                _set_schedules(compiled, created)
            else:
                compiled.schedules = held
            _write_compiled(factory_dir, compiled)
        raise
    _set_schedules(compiled, created)
    _write_compiled(factory_dir, compiled)
    return compiled


def _is_vacant(path: Path) -> bool:
    return not path.exists() or (path.is_dir() and not any(path.iterdir()))


def _refuse_conflict(github, key: str, path: Path) -> None:
    """Refuse when path holds something that is not a clone of key. Local only; deletes nothing."""
    if _is_vacant(path):
        return
    origin = repos.origin_url(path)
    if origin is None or not (same_repo(origin, key) or origin == github.clone_url(key)):
        raise ApplyRefused("E_REPO_CONFLICT", f"{path} already holds a repository that is not a clone of "
                                              f"{key}. Move or delete it, then apply again.")


def _sync_github_repo(github, key: str, path: Path) -> dict:
    """Ask GitHub about key, then clone it into path, or fetch it when path already holds a clone of it.
    A repository with no commits clones but has nothing to start a run from: refused as E_REPO_EMPTY."""
    info = None
    try:
        url = github.clone_url(key)
        info = github.repo_info(key)
        cloned = _is_vacant(path)
        if cloned:
            repos.clone(url, path)
        else:
            repos.fetch(path)   # fails on an empty repository: origin has no HEAD to set
    except (repos.RepoError, GitHubError) as exc:
        # A clone that still holds no branch from origin after the failure is a clone of an empty repository.
        if info is None or repos.origin_url(path) is None or _has_origin_branches(path):
            raise ApplyRefused("E_REPO_UNREACHABLE", f"{key}: {redact(str(exc))}") from exc
    if not _has_origin_branches(path):
        raise ApplyRefused("E_REPO_EMPTY", f"{key} has no commits on its default branch {info.default_branch}. "
                                           "Push a first commit, then apply again.")
    return {"default_branch": info.default_branch, "protection": info.protection, "cloned": cloned}


def _has_origin_branches(path: Path) -> bool:
    try:
        return repos.has_origin_branches(path)
    except repos.RepoError:
        return True   # cannot tell: report the original failure, not an empty repository


def _set_schedules(compiled: Compiled, jobs: list[automations.Job]) -> None:
    compiled.schedules = [{"job": j.name, "automation": j.automation, "schedule": j.schedule} for j in jobs]


def _write_compiled(factory_dir: Path, compiled: Compiled) -> None:
    data = {k: val for k, val in asdict(compiled).items() if k not in ("tree_dir", "blueprint", "resolved", "tree")}
    tmp = factory_dir / "compiled.json.tmp"
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, factory_dir / "compiled.json")


def load_compiled(slug: str, settings: dict | None = None) -> Compiled:
    data = _read_compiled_json(slug)
    if data is None:
        raise KeyError(slug)
    tree_dir = _factory_dir(slug) / "tree"
    tree, _ = load_tree(tree_dir)
    blueprint, _ = parse_blueprint(tree)
    resolved, _ = resolve(tree)
    return Compiled(**data, tree_dir=tree_dir, blueprint=blueprint, resolved=resolved,
                    tree=tree)


def list_compiled() -> list[dict]:
    out = []
    base = paths.factories_dir()
    if base.is_dir():
        for d in sorted(base.iterdir()):
            data = _read_compiled_json(d.name) if d.is_dir() else None
            if data is not None:
                out.append(data)
    return sorted(out, key=lambda d: d["slug"])


def remove(slug: str, *, board, store: Store, force: bool = False) -> None:
    data = _read_compiled_json(slug)
    if data is None:
        raise KeyError(slug)
    if not force:
        _refuse_active(store, slug, "remove it")
    automations.clear(slug, board=board, scripts_dir=paths.scripts_dir())
    for profile in data.get("profiles", {}).values():
        board.delete_profile(profile)
    board.remove_board(data["board"])
    shutil.rmtree(_factory_dir(slug))
