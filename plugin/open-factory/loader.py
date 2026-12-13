"""Read a factory tree from disk (SPEC §2, §3). Never follows symlinks."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml import YAML

try:
    from .findings import Finding, error
except ImportError:
    from findings import Finding, error


@dataclass
class Doc:
    path: str            # relative to root, POSIX separators
    data: dict           # parsed YAML mapping (frontmatter for .md)
    body: str            # Markdown body, "" for .yaml files


@dataclass
class FactoryTree:
    root: Path
    factory: Doc | None
    workers: dict[str, Doc] = field(default_factory=dict)             # key = folder name, verbatim
    automations: dict[str, Doc] = field(default_factory=dict)
    runners: dict[str, Doc] = field(default_factory=dict)             # key = file stem
    webhooks: dict[str, Doc] = field(default_factory=dict)
    scorers: dict[str, Doc] = field(default_factory=dict)             # key = slug folder name
    suites: dict[str, Doc] = field(default_factory=dict)              # key = suite slug
    tasks: dict[str, dict[str, Doc]] = field(default_factory=dict)    # suite slug -> task slug -> Doc
    shared_skills: list[str] = field(default_factory=list)            # skill folder names under skills/
    worker_skills: dict[str, list[str]] = field(default_factory=dict) # worker name -> skill folder names
    stage_files: list[str] = field(default_factory=list)              # relative paths under stages/
    # (skill name, skill folder relative to root); key "" = shared skills, else worker name.
    skill_paths: dict[str, list[tuple[str, str]]] = field(default_factory=dict)


class NotAFactory(Exception):
    """The root is missing, is not a directory, or has no factory.yaml."""

    def __init__(self, path):
        self.path = str(path)
        super().__init__(f"Not a factory: {self.path} (no factory.yaml found)")


def _plain(value):
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _yaml_problem(exc: Exception) -> str:
    problem = getattr(exc, "problem", None) or str(exc).strip().splitlines()[0]
    mark = getattr(exc, "problem_mark", None)
    where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
    return f"{problem}{where}"


def _parse_mapping(text: str, rel: str, findings: list[Finding], what: str = "file"):
    try:
        data = YAML(typ="safe").load(text)
    except Exception as exc:  # ruamel raises several unrelated error types
        findings.append(error("E_YAML", rel, f"The {what} is not valid YAML: {_yaml_problem(exc)}."))
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        findings.append(error("E_NOT_MAPPING", rel, f"The {what} must be a YAML mapping, not a {type(data).__name__}."))
        return None
    return _plain(data)


def _read_text(path: Path, rel: str, findings: list[Finding]) -> str | None:
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        findings.append(error("E_YAML", rel, "The file is not UTF-8 text."))
        return None
    except OSError as exc:
        findings.append(error("E_YAML", rel, f"The file could not be read: {exc.strerror or exc}."))
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _load_yaml(root: Path, rel: str, findings: list[Finding]) -> Doc | None:
    text = _read_text(root / rel, rel, findings)
    if text is None:
        return None
    data = _parse_mapping(text, rel, findings)
    return None if data is None else Doc(rel, data, "")


def _load_markdown(root: Path, rel: str, findings: list[Finding]) -> Doc | None:
    text = _read_text(root / rel, rel, findings)
    if text is None:
        return None
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        findings.append(error("E_FRONTMATTER", rel, "The file must begin with a --- line opening its YAML frontmatter."))
        return None
    close = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if close is None:
        findings.append(error("E_FRONTMATTER", rel, "The frontmatter has no closing --- line."))
        return None
    data = _parse_mapping("\n".join(lines[1:close]), rel, findings, "frontmatter")
    return None if data is None else Doc(rel, data, "\n".join(lines[close + 1:]))


def _regular_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _real_dirs(path: Path) -> list[Path]:
    if not path.is_dir() or path.is_symlink():
        return []
    return sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink())


def _real_files(path: Path, suffix: str) -> list[Path]:
    if not path.is_dir() or path.is_symlink():
        return []
    return sorted(p for p in path.iterdir() if p.suffix == suffix and _regular_file(p))


def _skills(root: Path, base: Path) -> list[tuple[str, str]]:
    """Every folder at or below base (not following symlinks) that contains a SKILL.md."""
    found = []
    if not base.is_dir() or base.is_symlink():
        return found
    for dirpath, dirnames, _ in os.walk(base, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not (here / d).is_symlink())
        if here != base and _regular_file(here / "SKILL.md"):
            found.append((here.name, here.relative_to(root).as_posix()))
    return sorted(found)


def _folder_docs(root: Path, folder: str, filename: str, findings: list[Finding]) -> dict[str, Doc]:
    docs = {}
    for d in _real_dirs(root / folder):
        if _regular_file(d / filename):
            doc = _load_markdown(root, f"{folder}/{d.name}/{filename}", findings)
            if doc is not None:
                docs[d.name] = doc
    return docs


def _file_docs(root: Path, folder: str, findings: list[Finding]) -> dict[str, Doc]:
    docs = {}
    for f in _real_files(root / folder, ".yaml"):
        doc = _load_yaml(root, f.relative_to(root).as_posix(), findings)
        if doc is not None:
            docs[f.stem] = doc
    return docs


def load_tree(root: Path) -> tuple[FactoryTree, list[Finding]]:
    root = Path(root)
    if not root.is_dir() or not _regular_file(root / "factory.yaml"):
        raise NotAFactory(root)
    findings: list[Finding] = []
    tree = FactoryTree(root=root, factory=_load_yaml(root, "factory.yaml", findings))
    tree.workers = _folder_docs(root, "workers", "worker.md", findings)
    tree.automations = _folder_docs(root, "automations", "automation.md", findings)
    tree.runners = _file_docs(root, "runners", findings)
    tree.webhooks = _file_docs(root, "webhooks", findings)
    tree.scorers = _folder_docs(root, "scorers", "scorer.md", findings)
    for d in _real_dirs(root / "benchmarks"):
        if _regular_file(d / "suite.yaml"):
            doc = _load_yaml(root, f"benchmarks/{d.name}/suite.yaml", findings)
            if doc is not None:
                tree.suites[d.name] = doc
        task_docs = _file_docs(root, f"benchmarks/{d.name}/tasks", findings)
        if task_docs or (d / "tasks").is_dir():
            tree.tasks[d.name] = task_docs
    shared = _skills(root, root / "skills")
    tree.skill_paths[""] = shared
    tree.shared_skills = [name for name, _ in shared]
    for d in _real_dirs(root / "workers"):
        own = _skills(root, d / "skills")
        if own:
            tree.skill_paths[d.name] = own
            tree.worker_skills[d.name] = [name for name, _ in own]
    stages = root / "stages"
    if stages.is_dir() and not stages.is_symlink():
        for dirpath, dirnames, filenames in os.walk(stages, followlinks=False):
            here = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
            tree.stage_files += [(here / f).relative_to(root).as_posix()
                                 for f in filenames if _regular_file(here / f)]
        tree.stage_files.sort()
    return tree, findings
