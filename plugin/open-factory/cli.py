"""`hermes factory ...`: argument parsing and dispatch.

Works both inside Hermes (imported as part of the plugin package) and on its own
(`import cli`) so the tests can drive it without Hermes.
"""
import argparse
import json
import sys
from pathlib import Path

import os
import time

try:
    from . import compile as compiler
    from .board import Board, BoardError
    from .loader import NotAFactory
    from .repos import RepoError
    from .runtime import RunError, Runtime
    from .store import Store, one, rows
    from .support import load_settings
    from .validate import factory_label, validate_path
except ImportError:
    import compile as compiler
    from board import Board, BoardError
    from loader import NotAFactory
    from repos import RepoError
    from runtime import RunError, Runtime
    from store import Store, one, rows
    from support import load_settings
    from validate import factory_label, validate_path

NAME = "open-factory"
VERSION = "0.2.0"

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
    a = sub.add_parser("apply", help="Turn a factory into Hermes worker profiles and a board",
                       description="Validate a factory, then create its profiles, board and compiled copy. "
                                   "Exit 0: applied; 1: refused or failed; 2: not a factory.")
    a.add_argument("path", help="Folder containing factory.yaml")
    a.add_argument("--allow-unenforced", action="store_true",
                   help="Accept a restrictive networkPolicy this runtime cannot enforce (reported as a warning)")
    a.add_argument("--force", action="store_true", help="Apply even though the factory has active runs")
    sub.add_parser("list", help="List applied factories").add_argument("--json", action="store_true",
                                                                       help="Print the factories as JSON")
    run = sub.add_parser("run", help="Start a run: queue a request for a factory",
                         description="Start a run of an applied factory. Exit 0: started; 2: unknown factory or stage, "
                                     "or no request.")
    run.add_argument("factory", help="Factory slug or name")
    run.add_argument("request", help="What the factory should do")
    run.add_argument("--stage", help="Start at this stage instead of the blueprint's start")
    run.add_argument("--json", action="store_true", help="Print the run as JSON")
    ans = sub.add_parser("answer", help="Answer a run's open gate",
                         description="Record the answer to a run's open gate, comment it on the task and unblock it. "
                                     "Exit 0: answered; 1: no open gate, or the board failed; 2: unknown run.")
    ans.add_argument("run", help="Run id")
    ans.add_argument("text", help="The answer")
    r = sub.add_parser("remove", help="Remove an applied factory's profiles, board and compiled copy")
    r.add_argument("factory", help="Factory slug or name")
    r.add_argument("--force", action="store_true", help="Remove even though the factory has active runs")


BOARD_FACTORY = Board    # tests replace this to avoid running `hermes`


def _print_groups(v) -> None:
    for severity, title in GROUPS:
        group = [f for f in v.findings if f.severity == severity]
        if not group:
            continue
        print(title if severity == "info" else f"{title} ({len(group)})")
        for f in group:
            print(f"  {f.path}: {f.message}" if f.path else f"  {f.message}")


def _print_text(v) -> None:
    _print_groups(v)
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
    except NotAFactory as exc:
        print(f"Not a factory: {args.path} ({exc.reason})", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": v.ok, "findings": [
            {"severity": f.severity, "code": f.code, "path": f.path, "message": f.message} for f in v.findings]}, indent=2))
    else:
        _print_text(v)
    return 0 if v.ok else 1


def _apply(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        v, compiled = compiler.apply(Path(args.path), settings=settings, board=BOARD_FACTORY(), store=Store(),
                                     allow_unenforced=args.allow_unenforced, force=args.force, environ=os.environ)
    except NotAFactory as exc:
        print(f"Not a factory: {args.path} ({exc.reason})", file=sys.stderr)
        return 2
    except compiler.ApplyRefused as exc:
        if exc.validation is not None:
            _print_groups(exc.validation)
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    except (BoardError, RepoError) as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    _print_groups(v)
    if compiled is None:
        errors = sum(1 for f in v.findings if f.severity == "error")
        print(f"FAILED: {errors} problem(s) must be fixed.")
        return 1
    print(f"Applied {compiled.name}: {len(compiled.profiles)} worker profile(s), board {compiled.board}.")
    return 0


def _list(args: argparse.Namespace) -> int:
    items = compiler.list_compiled()
    if args.json:
        print(json.dumps(items, indent=2))
    elif not items:
        print("No factories applied.")
    for d in ([] if args.json else items):
        when = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(d["applied_at"]))
        print(f"{d['slug']}  {len(d['profiles'])} workers  board {d['board']}  applied {when}")
    return 0


def _remove(args: argparse.Namespace) -> int:
    items = compiler.list_compiled()
    match = next((d for d in items if d["slug"] == args.factory), None) or \
        next((d for d in items if d["name"] == args.factory), None)
    if match is None:
        print(f"No such factory: {args.factory}", file=sys.stderr)
        return 2
    try:
        compiler.remove(match["slug"], board=BOARD_FACTORY(), store=Store(), force=args.force)
    except compiler.ApplyRefused as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    except BoardError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    print(f"Removed {match['slug']}.")
    return 0


def _run(args: argparse.Namespace) -> int:
    if not args.request.strip():
        print("usage: hermes factory run <factory> \"<request>\" (the request must not be empty)", file=sys.stderr)
        return 2
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    store, board = Store(), BOARD_FACTORY()
    runtime = Runtime(store, board, settings)
    try:
        run_id = runtime.start_run(args.factory, args.request, args.stage)
    except RunError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (BoardError, RepoError) as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    with store.tx() as c:
        run = one(c, "SELECT board FROM runs WHERE id=?", run_id)
        tasks = [r["task_id"] for r in rows(c, "SELECT task_id FROM assignments WHERE run_id=? AND task_id IS NOT NULL "
                                               "ORDER BY id", run_id)]
    if args.json:
        print(json.dumps({"run": run_id, "board": run["board"], "tasks": tasks}))
    else:
        print(f"Started run {run_id} on board {run['board']}.")
    return 0


def _answer(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    runtime = Runtime(Store(), BOARD_FACTORY(), settings)
    try:
        gate = runtime.answer(args.run, args.text)
    except RunError as exc:
        if exc.code == "no_open_gate":
            print(f"Run {args.run} has no open gate.", file=sys.stderr)
            return 1
        print(str(exc), file=sys.stderr)
        return 2
    except BoardError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    print(f"Answered gate {gate} on run {args.run}.")
    return 0


def dispatch(args: argparse.Namespace) -> int:
    """Run the parsed command; returns the process exit code."""
    command = getattr(args, "factory_command", None)
    if command == "version":
        print(f"{NAME} {VERSION}")
        return 0
    if command == "validate":
        return _validate(args)
    if command == "apply":
        return _apply(args)
    if command == "list":
        return _list(args)
    if command == "run":
        return _run(args)
    if command == "answer":
        return _answer(args)
    if command == "remove":
        return _remove(args)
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
