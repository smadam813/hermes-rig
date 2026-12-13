"""Run every check on a factory tree: loader, schema, cross-file rules, blueprint, inheritance, support."""
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

try:
    from .automations import plan as plan_jobs
    from .blueprint import Blueprint, parse_blueprint
    from .findings import Finding
    from .invariants import check_core, check_other
    from .loader import FactoryTree, load_tree
    from .resolve import ResolvedFactory, resolve, slug
    from .schema import validate_schemas
    from .support import classify
except ImportError:
    from automations import plan as plan_jobs
    from blueprint import Blueprint, parse_blueprint
    from findings import Finding
    from invariants import check_core, check_other
    from loader import FactoryTree, load_tree
    from resolve import ResolvedFactory, resolve, slug
    from schema import validate_schemas
    from support import classify


@dataclass
class Validation:
    tree: FactoryTree
    blueprint: Blueprint | None
    resolved: ResolvedFactory | None    # None when errors made resolving meaningless
    findings: list[Finding]

    @property
    def ok(self) -> bool:
        return not any(f.severity == "error" for f in self.findings)


def validate_path(path: Path, *, settings: dict, allow_unenforced: bool = False,
                  environ: Mapping[str, str] | None = None) -> Validation:
    """Validate the factory at `path`. Raises loader.NotAFactory unchanged."""
    tree, findings = load_tree(Path(path))
    schema_findings = validate_schemas(tree)
    findings += schema_findings
    if any(f.code == "E_SCHEMA_VERSION" for f in schema_findings):
        # A different dialect: the remaining checks would only describe 0.1 rules it never followed.
        return Validation(tree, None, None, findings)
    findings += check_core(tree)
    blueprint, bp_findings = parse_blueprint(tree)
    findings += bp_findings
    findings += check_other(tree, blueprint)
    resolved = None
    if not any(f.severity == "error" for f in schema_findings) and tree.factory is not None:
        resolved, resolve_findings = resolve(tree)
        findings += resolve_findings
        jobs, job_findings = plan_jobs(tree, slug(resolved.name))
        findings += classify(tree, blueprint, resolved, settings=settings, allow_unenforced=allow_unenforced,
                             environ=environ, scheduled=sorted({j.automation for j in jobs}))
        findings += job_findings
    return Validation(tree, blueprint, resolved, findings)


def factory_label(v: Validation) -> str:
    if v.resolved is not None and v.resolved.name:
        return v.resolved.name
    name = v.tree.factory.data.get("name") if v.tree.factory is not None else None
    return name if isinstance(name, str) and name else Path(v.tree.root).name
