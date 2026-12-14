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
    from . import compile as compiler, judge, scorers
    from .board import Board, BoardError
    from .github import GitHub
    from .loader import NotAFactory
    from .repos import RepoError
    from .runtime import RunError, Runtime
    from .store import Store, one, rows
    from .resolve import slug as slugify
    from .support import load_settings
    from .validate import factory_label, validate_path
except ImportError:
    import compile as compiler
    import judge
    import scorers
    from board import Board, BoardError
    from github import GitHub
    from loader import NotAFactory
    from repos import RepoError
    from runtime import RunError, Runtime
    from store import Store, one, rows
    from resolve import slug as slugify
    from support import load_settings
    from validate import factory_label, validate_path

NAME = "open-factory"
VERSION = "0.5.0"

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
                         description="Start a run of an applied factory, from a request or from one of its automations "
                                     "(--automation NAME, which is what a cron job runs). A firing skipped because "
                                     "the automation's last run is still open also exits 0. "
                                     "Exit 0: started or skipped; 1: failed; 2: unknown factory, stage or "
                                     "automation, or no request.")
    run.add_argument("factory", help="Factory slug or name")
    run.add_argument("request", nargs="?", help="What the factory should do")
    run.add_argument("--automation", help="Start the run this automation asks for instead of giving a request")
    run.add_argument("--stage", help="Start at this stage instead of the blueprint's start")
    run.add_argument("--json", action="store_true", help="Print the run as JSON")
    ans = sub.add_parser("answer", help="Answer a run's open gate",
                         description="Record the answer to a run's open gate, comment it on the task and unblock it. "
                                     "Exit 0: answered; 1: no open gate, or the board failed; 2: unknown run.")
    ans.add_argument("run", help="Run id")
    ans.add_argument("text", help="The answer")
    st = sub.add_parser("status", help="Show where runs are and who they wait on",
                        description="Without a run: a table of every run. With a run: its request, status and "
                                    "visits. Exit 0: shown; 2: unknown run.")
    st.add_argument("run", nargs="?", help="Run id")
    st.add_argument("--json", action="store_true", help="Print the runs as JSON")
    res = sub.add_parser("resume", help="Set a paused run going again",
                         description="Unblock a paused run's blocked task, or queue its stage again. "
                                     "Exit 0: resumed; 1: not paused, or the board failed; 2: unknown run.")
    res.add_argument("run", help="Run id")
    can = sub.add_parser("cancel", help="Cancel a run and archive its open tasks",
                         description="Exit 0: cancelled; 1: already finished, or the board failed; 2: unknown run.")
    can.add_argument("run", help="Run id")
    sc = sub.add_parser("scores", help="Show scores and, per scorer, how many passed",
                        description="Without a target: every score. With a run id: that run's scores and the judge's "
                                    "reasons. With a factory slug or name: that factory's. Reads only. "
                                    "Exit 0: shown; 2: no such run or factory.")
    sc.add_argument("target", nargs="?", help="Run id, or factory slug or name")
    sc.add_argument("--json", action="store_true", help="Print the scores and the summary as JSON")
    sr = sub.add_parser("score", help="Score a run now, whatever its sampling rate",
                        description="Queue every score due for a run (sampled out or failed ones too), judge them "
                                    "now and show the result. Exit 0: all scored; 1: some failed or still pending; "
                                    "2: unknown run.")
    sr.add_argument("run", help="Run id")
    sr.add_argument("--json", action="store_true", help="Print the scores and the summary as JSON")
    pub = sub.add_parser("publish", help="Push a finished run's branches and open (or retry) its pull requests",
                         description="Retry the pull requests of a done run, failed ones included, and show them. "
                                     "Exit 0: nothing failed; 1: a pull request still failed, or the run is not "
                                     "done; 2: unknown run.")
    pub.add_argument("run", help="Run id")
    r = sub.add_parser("remove", help="Remove an applied factory's profiles, board and compiled copy")
    r.add_argument("factory", help="Factory slug or name")
    r.add_argument("--force", action="store_true", help="Remove even though the factory has active runs")


GITHUB_FACTORY = GitHub    # tests replace this to avoid running `gh`
BOARD_FACTORY = Board    # tests replace this to avoid running `hermes`
JUDGE = judge.complete   # tests replace this to avoid calling a model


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
    github = GITHUB_FACTORY()
    try:
        v, compiled = compiler.apply(Path(args.path), settings=settings, board=BOARD_FACTORY(), store=Store(),
                                     allow_unenforced=args.allow_unenforced, force=args.force, environ=os.environ,
                                     github=github)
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
    for item in compiled.schedules:
        print(f"Scheduled {item['job']} ({item['schedule']}, UTC) for automation '{item['automation']}'.")
    _print_github(compiled, github)
    return 0


PROTECTION_TEXT = {"protected": "protected", "unprotected": "not protected",
                   "unknown": "protection could not be checked"}


def _print_github(compiled, github) -> None:
    for key, info in compiled.github.items():
        branch, protection = info["default_branch"], info["protection"]
        print(f"{'Cloned' if info['cloned'] else 'Fetched'} {key}, default branch {branch}, "
              f"{PROTECTION_TEXT[protection]}.")
        if protection == "unprotected":
            print(f"Warning: {key}'s default branch {branch} is not protected: anything holding the token "
                  "can push to it.")
        elif protection == "unknown":
            print(f"Warning: could not check whether {key}'s default branch {branch} is protected "
                  "(the token may not be allowed to read that).")
    if compiled.github and github.token_kind() == "classic":
        print("Warning: GH_TOKEN does not look like a fine-grained token. Use one scoped to this repository "
              "with contents and pull-request write only.")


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
    automation = args.automation
    if automation is not None:
        if args.request is not None or args.stage is not None:
            print('usage: hermes factory run <factory> "<request>" [--stage S], '
                  'or: hermes factory run <factory> --automation <name>', file=sys.stderr)
            return 2
    elif args.request is None or not args.request.strip():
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
        if automation is not None:
            run_id = runtime.fire(args.factory, automation)
        else:
            run_id = runtime.start_run(args.factory, args.request, args.stage)
    except RunError as exc:
        if exc.code == "automation_active":
            if args.json:
                print(json.dumps({"run": None, "skipped": exc.run, "status": exc.status}))
            else:
                print(f"Skipped: run {exc.run} started by automation '{automation}' is still {exc.status}.")
            return 0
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
        data = {"run": run_id, "board": run["board"], "tasks": tasks}
        if automation is not None:
            data["automation"] = automation
        print(json.dumps(data))
    else:
        label = f" (automation '{automation}')" if automation is not None else ""
        print(f"Started run {run_id} on board {run['board']}{label}.")
        if runtime.last_board_error is not None:
            print(f"Its first task will be queued by reconcile (board error: {runtime.last_board_error}).")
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


def _runtime() -> Runtime:
    return Runtime(Store(), BOARD_FACTORY(), load_settings())


COLUMNS = (("RUN", "run"), ("FACTORY", "factory"), ("STATUS", "status"), ("STAGE", "stage"),
           ("WAITING ON", "waiting_on"))


def status_table(runs: list[dict]) -> str:
    """RUN  FACTORY  STATUS  STAGE  WAITING ON, one line per run; `No runs.` when there are none."""
    if not runs:
        return "No runs."
    table = [[title for title, _ in COLUMNS]] + [[str(d[key] or "") for _, key in COLUMNS] for d in runs]
    widths = [max(len(line[i]) for line in table) for i in range(len(COLUMNS))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(line, widths)).rstrip() for line in table)


def _first_line(text: str | None) -> str:
    return (text or "").strip().splitlines()[0] if (text or "").strip() else ""


def _run_text(d: dict) -> str:
    status = f"{d['status']} ({d['pause_reason']})" if d["status"] == "paused" and d["pause_reason"] else d["status"]
    lines = [f"Run {d['run']} ({d['factory']})", f"Request: {d['request']}"]
    if d.get("automation"):
        lines.append(f"Automation: {d['automation']}")
    if d.get("skipped_firings"):
        lines.append(f"Skipped firings: {d['skipped_firings']} (last {d['last_skipped_at']})")
    lines.append(f"Status: {status}")
    lines.extend(_pull_request_lines(d))
    if d["stage"]:
        lines.append(f"Stage: {d['stage']}")
    if d["waiting_on"]:
        lines.append(f"Waiting on: {d['waiting_on']}")
    for n, v in enumerate(d["visits"], 1):
        first = _first_line(v["outputs"])
        lines.append(f"{n}. {v['stage']} ({v['worker']})" + (f": {first}" if first else ""))
        for g in v["gates"]:
            lines.append(f"   Gate {g['name']}: {g['question'] or g['state']}")
            if g["answer"] is not None:
                lines.append(f"   Answer: {g['answer']}")
    return "\n".join(lines)


def _pull_request_lines(d: dict) -> list[str]:
    lines = []
    for pr in d.get("pull_requests", []):
        if pr["state"] == "opened":
            lines.append(f"Pull request: {pr['url']}"
                         + (" (uncommitted changes were left in the worktree)" if pr["dirty"] else ""))
        elif pr["state"] == "failed":
            reason = " ".join((pr["error"] or "").split())   # git's stderr can run to many lines
            lines.append(f"Pull request: failed: {reason}. Retry with: hermes factory publish {d['run']}")
        elif pr["state"] == "skipped":
            lines.append(f"No changes in {pr['repo']}")
        elif pr["state"] == "pending":
            lines.append(f"Pull request: pending for {pr['repo']}")
    return lines


def _publish(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    runtime = Runtime(Store(), BOARD_FACTORY(), settings, github=GITHUB_FACTORY())
    try:
        d = runtime.describe(args.run)[0]
    except RunError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not d["pull_requests"]:
        print(f"Run {args.run} has no GitHub repositories.")
        return 0
    if d["status"] == "cancelled":
        print(f"Run {args.run} was cancelled; it is not published.")
        return 1
    if d["status"] != "done":
        print(f"Run {args.run} is {d['status']}; it is published when it finishes.")
        return 1
    runtime.publish(args.run, retry_failed=True)
    d = runtime.describe(args.run)[0]
    for line in _pull_request_lines(d):
        print(line)
    return 1 if any(pr["state"] in ("failed", "pending") for pr in d["pull_requests"]) else 0


def _status(args: argparse.Namespace) -> int:
    try:
        runtime = _runtime()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    runtime.reconcile()
    try:
        runs = runtime.describe(args.run)
    except RunError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(runs[0] if args.run else runs, indent=2))
    else:
        print(_run_text(runs[0]) if args.run else status_table(runs))
    return 0


def _control(args: argparse.Namespace, act: str) -> int:
    try:
        runtime = _runtime()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        getattr(runtime, act)(args.run)
    except RunError as exc:
        print(str(exc), file=sys.stderr)
        return 2 if exc.code == "unknown_run" else 1
    except BoardError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    print(f"{'Resumed' if act == 'resume' else 'Cancelled'} run {args.run}.")
    return 0


SCORE_COLUMNS = ("RUN", "SCORER", "SUBJECT", "RESULT", "SCORE", "PASS")


def _result_text(d: dict) -> str:
    if d["state"] == "scored":
        return d["label"] or ""
    if d["state"] == "skipped":
        return scorers.NOT_SAMPLED
    if d["state"] == "failed":
        return f"failed: {' '.join((d['error'] or '').split())[:60]}"
    return d["state"]


def _summary_line(e: dict) -> str:
    parts = [f"{e['scored']} scored"]
    if e["scored"]:
        parts += [f"{e['passed']} passed", f"mean {e['mean']:.2f}"]
    parts += [f"{e[state]} {text}" for state, text in (("pending", "pending"), ("skipped", scorers.NOT_SAMPLED),
                                                      ("failed", "failed")) if e[state]]
    return f"{e['scorer']}: {', '.join(parts)}"


def scores_text(found: list[dict], summary: list[dict], reasons: bool) -> str:
    """The scores table, then one summary line per scorer; `No scores.` when there are none."""
    if not found:
        return "No scores."
    table = [list(SCORE_COLUMNS)]
    for d in found:
        scored = d["state"] == "scored"
        table.append([d["run"], d["scorer"], d["subject"], _result_text(d), f"{d['score']:.2f}" if scored else "",
                      ("pass" if d["passed"] else "fail") if scored else ""])
    widths = [max(len(line[i]) for line in table) for i in range(len(SCORE_COLUMNS))]
    lines = []
    for n, line in enumerate(table):
        lines.append("  ".join(cell.ljust(w) for cell, w in zip(line, widths)).rstrip())
        if reasons and n and found[n - 1]["state"] == "scored" and found[n - 1]["reason"]:
            lines.append(f"  {' '.join(found[n - 1]['reason'].split())}")
    return "\n".join(lines + [""] + [_summary_line(e) for e in summary])


def _print_scores(found: list[dict], as_json: bool, reasons: bool) -> None:
    summary = scorers.summarize(found)
    print(json.dumps({"scores": found, "summary": summary}, indent=2) if as_json
          else scores_text(found, summary, reasons))


def _scores(args: argparse.Namespace) -> int:
    store, target = Store(), args.target
    with store.read() as c:
        if target is None:
            found = scorers.results(c)
        elif one(c, "SELECT 1 AS x FROM runs WHERE id=?", target) is not None:
            found = scorers.results(c, run_id=target)
        else:
            known = {slug for d in compiler.list_compiled() for slug in (d["slug"], d["name"])}
            known |= {r["factory"] for r in rows(c, "SELECT DISTINCT factory FROM runs")}
            if target not in known and slugify(target) not in known:
                print(f"No run or factory '{target}'.", file=sys.stderr)
                return 2
            found = scorers.results(c, factory=target)
    _print_scores(found, args.json, reasons=target is not None and bool(found) and found[0]["run"] == target)
    return 0


def _score(args: argparse.Namespace) -> int:
    try:
        runtime = _runtime()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        runtime.describe(args.run)
    except RunError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    runtime.queue_scores(args.run, force=True)
    scorers.run_pass(runtime.store, runtime.board, runtime.settings, complete=JUDGE, run_id=args.run, wait=True,
                    on_wait=lambda: print("Waiting for a scoring pass in another process…", file=sys.stderr, flush=True))
    with runtime.store.read() as c:
        found = scorers.results(c, run_id=args.run)
    _print_scores(found, args.json, reasons=True)
    return 1 if any(d["state"] in ("failed", "pending") for d in found) else 0


def chat_command(raw_args: str = "") -> str:
    """`/factory status` in chat: the same table as `hermes factory status`. Never raises."""
    if (raw_args or "").strip() not in ("", "status"):
        return "usage: /factory status"
    try:
        runtime = _runtime()
        runtime.reconcile()
        return status_table(runtime.describe())
    except Exception as exc:
        return f"Could not read the factory runs: {exc}"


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
    if command == "status":
        return _status(args)
    if command in ("resume", "cancel"):
        return _control(args, command)
    if command == "publish":
        return _publish(args)
    if command == "remove":
        return _remove(args)
    if command == "scores":
        return _scores(args)
    if command == "score":
        return _score(args)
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
