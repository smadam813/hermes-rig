"""Translate Warp Factories v1alpha1 trees into Open Factory Spec 0.1 trees.

Used once to build factories/examples-0.1/ from the pinned Warp examples, which
are written in Warp's v1alpha1 dialect rather than Open Factory Spec 0.1. The
translation is mechanical and keeps every value:

- `schemaVersion` becomes "0.1".
- `workerRole` values are lower-cased (FOREMAN -> foreman).
- harness `auth.source`: managedSecret -> secret, workerEnvironment -> environment.
- A scorer without `name` takes its folder name.
- Any key the 0.1 schema does not allow is moved, unchanged, under an `x-warp`
  mapping on the same object (the spec's extension mechanism).

Everything else (folder names, bodies, stage files, skills) is copied byte for byte.
Run inside the Hermes image (it has ruamel.yaml, jsonschema and referencing):

  docker run --rm --network none -v "$PWD:/w" -w /w --entrypoint /opt/hermes/.venv/bin/python \
    nousresearch/hermes-agent:v1.0.3@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761 \
    factories/translate-v1alpha1.py factories/examples factories/examples-0.1 plugin/open-factory/schemas
"""
import io
import json
import shutil
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from ruamel.yaml import YAML

AUTH_SOURCES = {"managedSecret": "secret", "workerEnvironment": "environment"}


def yaml_rt():
    y = YAML(typ="rt")
    y.width = 4096
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def validators(schema_dir: Path):
    reg = Registry()
    for f in schema_dir.glob("*.schema.json"):
        reg = reg.with_resource(f.name, Resource.from_contents(json.loads(f.read_text())))
    return lambda kind: Draft202012Validator({"$ref": f"{kind}.schema.json"}, registry=reg)


def kind_of(rel: Path) -> str | None:
    parts = rel.parts
    if parts == ("factory.yaml",):
        return "factory"
    if len(parts) == 3 and parts[0] == "workers" and parts[2] == "worker.md":
        return "worker"
    if len(parts) == 3 and parts[0] == "automations" and parts[2] == "automation.md":
        return "automation"
    if len(parts) == 3 and parts[0] == "scorers" and parts[2] == "scorer.md":
        return "scorer"
    if len(parts) == 2 and parts[0] == "runners" and rel.suffix == ".yaml":
        return "runner"
    if len(parts) == 2 and parts[0] == "webhooks" and rel.suffix == ".yaml":
        return "webhook"
    if len(parts) == 3 and parts[0] == "benchmarks" and parts[2] == "suite.yaml":
        return "benchmark-suite"
    if len(parts) == 4 and parts[0] == "benchmarks" and parts[2] == "tasks" and rel.suffix == ".yaml":
        return "benchmark-task"
    return None


def walk_errors(errors):
    for e in errors:
        yield e
        yield from walk_errors(e.context or [])


def move_unknown_keys(data, validator) -> None:
    """Move keys the schema rejects as additional properties under x-warp, until none remain."""
    for _ in range(50):
        moved = False
        for e in walk_errors(validator.iter_errors(data)):
            if e.validator != "additionalProperties" or not isinstance(e.instance, dict):
                continue
            allowed = set((e.schema.get("properties") or {}))
            extras = [k for k in e.instance if k not in allowed and not str(k).startswith("x-")]
            if not extras:
                continue
            target = data
            for step in e.absolute_path:
                target = target[step]
            if not isinstance(target, dict):
                continue
            bag = target.setdefault("x-warp", {})
            for k in extras:
                if k in target:
                    bag[k] = target.pop(k)
                    moved = True
            if moved:
                break
        if not moved:
            return


def fix_values(kind: str, data, rel: Path) -> None:
    if kind == "factory":
        data["schemaVersion"] = "0.1"
    if kind == "worker" and isinstance(data.get("workerRole"), str):
        data["workerRole"] = data["workerRole"].lower()
    if kind == "scorer" and "name" not in data:
        data.insert(0, "name", rel.parts[1])
    harness = data.get("harness")
    if isinstance(harness, dict) and isinstance(harness.get("auth"), dict):
        src = harness["auth"].get("source")
        if src in AUTH_SOURCES:
            harness["auth"]["source"] = AUTH_SOURCES[src]


def translate_file(src: Path, dst: Path, kind: str, rel: Path, validator) -> list[str]:
    y = yaml_rt()
    text = src.read_text(encoding="utf-8")
    if src.suffix == ".md":
        lines = text.splitlines(keepends=True)
        close = next(i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") == "---")
        front, body = "".join(lines[1:close]), "".join(lines[close + 1:])
        data = y.load(front) or y.load("{}")
    else:
        data, body = y.load(text), None
    fix_values(kind, data, rel)
    move_unknown_keys(data, validator)
    out = io.StringIO()
    y.dump(data, out)
    dumped = out.getvalue()
    dst.write_text(f"---\n{dumped}---\n{body}" if body is not None else dumped, encoding="utf-8")
    plain = json.loads(json.dumps(YAML(typ="safe").load(dumped) or {}, default=str))
    return [f"{rel}: /{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator.iter_errors(plain)]


def main(src_root: Path, dst_root: Path, schema_dir: Path) -> int:
    validator_for = validators(schema_dir)
    if dst_root.exists():
        shutil.rmtree(dst_root)
    problems = []
    for factory in sorted(p.parent for p in src_root.glob("*/factory.yaml")):
        out = dst_root / factory.name
        shutil.copytree(factory, out, symlinks=True)
        for f in sorted(factory.rglob("*")):
            rel = f.relative_to(factory)
            kind = kind_of(rel)
            if kind and f.is_file() and not f.is_symlink():
                problems += [f"{factory.name}/{p}" for p in
                             translate_file(f, out / rel, kind, rel, validator_for(kind))]
    for p in problems:
        print("remaining schema problem:", p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
