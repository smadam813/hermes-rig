"""Validate each factory file against the vendored Open Factory Spec 0.1 JSON Schemas."""
import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from referencing import Registry, Resource

try:
    from .findings import Finding, error
    from .loader import Doc, FactoryTree
except ImportError:
    from findings import Finding, error
    from loader import Doc, FactoryTree

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
SPEC_VERSION = "0.1"
MAX_MESSAGE = 300


@lru_cache(maxsize=1)
def _registry() -> Registry:
    # The schemas have no $id and refer to each other by bare file name, so each is
    # registered under its file name and validated with that name as its base URI.
    registry = Registry()
    for f in sorted(SCHEMA_DIR.glob("*.schema.json")):
        registry = registry.with_resource(f.name, Resource.from_contents(json.loads(f.read_text("utf-8"))))
    return registry


@lru_cache(maxsize=None)
def _validator(kind: str) -> Draft202012Validator:
    # A wrapper that $refs the file by name: the registry then resolves the file's own
    # relative references (common.schema.json#/...) against that name.
    return Draft202012Validator({"$ref": f"{kind}.schema.json"}, registry=_registry())


def _pointer(path) -> str:
    parts = [str(p).replace("~", "~0").replace("/", "~1") for p in path]
    return "/" + "/".join(parts)


def _doc_findings(doc: Doc, kind: str) -> list[tuple[str, str, Finding]]:
    out = []
    for err in _validator(kind).iter_errors(doc.data):
        if err.validator in ("oneOf", "anyOf") and err.context:
            err = best_match(err.context) or err
        message = err.message if len(err.message) <= MAX_MESSAGE else err.message[:MAX_MESSAGE - 1] + "…"
        pointer = _pointer(err.absolute_path)
        if kind == "factory" and pointer == "/schemaVersion" and str(doc.data.get("schemaVersion")) == SPEC_VERSION:
            message = f'must be the string "{SPEC_VERSION}"; put it in quotes: schemaVersion: "{SPEC_VERSION}"'
        out.append((doc.path, pointer, error("E_SCHEMA", doc.path, f"{pointer}: {message}")))
    return out


def _version_finding(tree: FactoryTree) -> Finding | None:
    if tree.factory is None or "schemaVersion" not in tree.factory.data:
        return None
    version = tree.factory.data["schemaVersion"]
    if version == SPEC_VERSION or not isinstance(version, (str, int, float)) or str(version) == SPEC_VERSION:
        return None   # an unquoted 0.1 is an ordinary schema error (see _doc_findings), not another dialect
    hint = (" This looks like a Warp Factories v1alpha1 tree, a different dialect; translate it to 0.1 first."
            if str(version) == "v1alpha1" else "")
    return error("E_SCHEMA_VERSION", "factory.yaml",
                 f"schemaVersion is '{version}', but this runtime reads Open Factory Spec {SPEC_VERSION} only.{hint}")


def validate_schemas(tree: FactoryTree) -> list[Finding]:
    """Every schema violation as an E_SCHEMA error, sorted by path then JSON pointer.

    A factory that declares another schemaVersion gets one E_SCHEMA_VERSION error instead:
    checking the rest of a different dialect against 0.1 would only produce noise.
    """
    wrong_version = _version_finding(tree)
    if wrong_version:
        return [wrong_version]
    pairs: list[tuple[Doc, str]] = []
    if tree.factory is not None:
        pairs.append((tree.factory, "factory"))
    pairs += [(d, "worker") for d in tree.workers.values()]
    pairs += [(d, "automation") for d in tree.automations.values()]
    pairs += [(d, "runner") for d in tree.runners.values()]
    pairs += [(d, "webhook") for d in tree.webhooks.values()]
    pairs += [(d, "scorer") for d in tree.scorers.values()]
    pairs += [(d, "benchmark-suite") for d in tree.suites.values()]
    pairs += [(d, "benchmark-task") for tasks in tree.tasks.values() for d in tasks.values()]
    found = []
    for doc, kind in pairs:
        found += _doc_findings(doc, kind)
    unique = {(path, pointer, f.message): f for path, pointer, f in found}   # several validators, one message
    return [unique[k] for k in sorted(unique)]
