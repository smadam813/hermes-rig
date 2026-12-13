"""`hermes factory ...`: argument parsing and dispatch.

Works both inside Hermes (imported as part of the plugin package) and on its own
(`import cli`) so the tests can drive it without Hermes.
"""
import argparse
import json
import sys
from pathlib import Path

try:
    from .loader import NotAFactory
    from .support import load_settings
    from .validate import factory_label, validate_path
except ImportError:
    from loader import NotAFactory
    from support import load_settings
    from validate import factory_label, validate_path

NAME = "open-factory"
VERSION = "0.1.0"

GROUPS = (("error", "Refused"), ("warning", "Not enforced"), ("info", "Honoured"))


def register_cli(parser: argparse.ArgumentParser) -> None:
    """setup_fn for ctx.register_cli_command: add the factory subcommands."""
    sub = parser.add_subparsers(dest="factory_command", metavar="<command>")
    sub.add_parser("version", help="Print the plugin name and version")
    v = sub.add_parser("validate", help="Check a factory tree and report what this runtime will honour",
                       description="Check an Open Factory Spec 0.1 tree. Exit 0: it can be applied; "
                                   "1: problems must be fixed; 2: not a factory.")
    v.add_argument("path", help="Folder containing factory.yaml")
    v.add_argument("--allow-unenforced", action="store_true",
                   help="Accept a restrictive networkPolicy this runtime cannot enforce (reported as a warning)")
    v.add_argument("--json", action="store_true", help="Print the findings as JSON")


def _print_text(v) -> None:
    for severity, title in GROUPS:
        group = [f for f in v.findings if f.severity == severity]
        if not group:
            continue
        print(title if severity == "info" else f"{title} ({len(group)})")
        for f in group:
            print(f"  {f.path}: {f.message}" if f.path else f"  {f.message}")
    errors = sum(1 for f in v.findings if f.severity == "error")
    print(f"OK: {factory_label(v)} can be applied." if v.ok else f"FAILED: {errors} problem(s) must be fixed.")


def _validate(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        v = validate_path(Path(args.path), settings=settings, allow_unenforced=args.allow_unenforced)
    except NotAFactory:
        print(f"Not a factory: {args.path} (no factory.yaml found)", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": v.ok, "findings": [
            {"severity": f.severity, "code": f.code, "path": f.path, "message": f.message} for f in v.findings]}, indent=2))
    else:
        _print_text(v)
    return 0 if v.ok else 1


def dispatch(args: argparse.Namespace) -> int:
    """Run the parsed command; returns the process exit code."""
    command = getattr(args, "factory_command", None)
    if command == "version":
        print(f"{NAME} {VERSION}")
        return 0
    if command == "validate":
        return _validate(args)
    print("usage: hermes factory <command> (try: hermes factory --help)", file=sys.stderr)
    return 2


def handle(args: argparse.Namespace) -> None:
    """handler_fn for Hermes: turn dispatch's return value into the exit status."""
    code = dispatch(args)
    if code:
        raise SystemExit(code)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hermes factory")
    register_cli(parser)
    return dispatch(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
