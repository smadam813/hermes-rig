"""Publish a finished run: push its branch to each GitHub repository and open one pull request there.

Never holds a store transaction across a git or gh call: rows are read, the work is done, then each row's
result is written in its own short transaction. Safe to run twice at once (the hook and reconcile)."""
import json
import re
from collections.abc import Callable
from pathlib import Path

try:
    from . import repos
    from .github import GitHubError, redact
    from .store import event, one
except ImportError:
    import repos
    from github import GitHubError, redact
    from store import event, one

TITLE_LIMIT = 72
BODY_LIMIT = 65536     # GitHub refuses a pull request body this long or longer
SECTION_LIMIT = 20000  # each of the request, summary and final stage; three of them and the rest stay under BODY_LIMIT
CUT_NOTE = "… (cut to fit a pull request; the full text is in the run's record)"


def pr_title(request: str, run_id: str) -> str:
    """The request's first non-blank line, cut to TITLE_LIMIT characters; a fixed title when there is none."""
    line = next((s.strip() for s in (request or "").splitlines() if s.strip()), "")
    if not line:
        return f"Open Factory run {run_id}"
    return line if len(line) <= TITLE_LIMIT else line[:TITLE_LIMIT - 1] + "…"


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _paragraphs(text: str | None) -> list[str]:
    return [p for p in (_norm(part) for part in re.split(r"\n\s*\n", text or "")) if p]


def _repeats(inner: str | None, outer: str | None) -> bool:
    """True when `inner` is `outer` again, or whole paragraphs of it in order (spacing and case aside). A phrase
    inside a paragraph is not a repeat: "pass" does not repeat "The password check passed."."""
    a, b = _paragraphs(inner), _paragraphs(outer)
    return bool(a) and any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1))


def _cut(text: str) -> str:
    return text if len(text) <= SECTION_LIMIT else text[:SECTION_LIMIT - len(CUT_NOTE) - 2].rstrip() + "\n\n" + CUT_NOTE


def pr_body(*, request: str, run_id: str, factory: str, summary: str | None, outputs: str | None = None,
            dirty: bool) -> str:
    """The request, then the summary and/or the final stage's outputs (one that repeats the other is shown once),
    the "Opened by" line, and a note when uncommitted changes were left behind. The request, summary and outputs
    are each cut to SECTION_LIMIT characters, so the body stays under GitHub's BODY_LIMIT."""
    parts = [_cut((request or "").strip())] if (request or "").strip() else []
    show_summary, show_outputs = bool(_norm(summary)), bool(_norm(outputs))
    if show_summary and show_outputs:
        if _repeats(summary, outputs):
            show_summary = False
        elif _repeats(outputs, summary):
            show_outputs = False
    if show_summary:
        parts += ["## Summary", _cut(summary.strip())]
    if show_outputs:
        parts += ["## Final stage", _cut(outputs.strip())]
    parts.append(f"---\nOpened by open-factory. Factory: {factory}. Run: {run_id}.")
    if dirty:
        parts.append("Uncommitted changes were left in the run's worktree and are not part of this pull request.")
    return "\n\n".join(parts)


def _log(context: str) -> None:
    try:
        from .runtime import log_exception
    except ImportError:
        from runtime import log_exception
    log_exception(context)


def _final_task(c, run_id: str) -> str | None:
    """The task that ended the run (its run_done event), else the newest assignment's task."""
    done = one(c, "SELECT detail FROM events WHERE run_id=? AND kind='run_done' ORDER BY id DESC LIMIT 1", run_id)
    task = json.loads(done["detail"]).get("task") if done is not None else None
    if task:
        return task
    newest = one(c, "SELECT task_id FROM assignments WHERE run_id=? AND task_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                 run_id)
    return newest["task_id"] if newest is not None else None


def _summary(c, run_id: str) -> str | None:
    done = one(c, "SELECT detail FROM events WHERE run_id=? AND kind='run_done' ORDER BY id DESC LIMIT 1", run_id)
    return json.loads(done["detail"]).get("summary") if done is not None else None


def _final_outputs(c, run) -> str | None:
    """What the last finished stage of the run's own bottom scope recorded, None when it recorded nothing (`run`: its runs row, or any mapping
    with "id" and "entry_stage").

    The bottom scope is the scope whose end ends the run: the root scope ("") for a run started at the
    blueprint's start, and for a run started at a stage (rule 10) that stage's own scope, read from the entry
    stage's visit (stage names are unique in a blueprint, and every visit of a stage carries its scope). It is
    not the scope of the run's first visit: a nested-scope stage's visit is written when its scope finishes,
    after the visits inside it, so a run that enters a nested scope first has a nested visit first. Stages
    inside nested scopes are never taken for the end of the run."""
    scope = ""
    if run["entry_stage"]:
        entry = one(c, "SELECT scope FROM visits WHERE run_id=? AND stage=? ORDER BY id LIMIT 1",
                    run["id"], run["entry_stage"])
        if entry is None:
            return None
        scope = entry["scope"]
    last = one(c, "SELECT outputs FROM visits WHERE run_id=? AND state='done' AND scope=? ORDER BY id DESC LIMIT 1",
               run["id"], scope)
    # The last stage recorded nothing (a stage may declare no outputs): no final stage, never an earlier one's text.
    return last["outputs"] if last is not None and (last["outputs"] or "").strip() else None


def _attempt(github, run, row, summary: str | None, outputs: str | None = None) -> dict:
    """Push and open the pull request for one row. Runs git and gh; returns the outcome, never raises a
    RepoError or GitHubError (their message, redacted, becomes the error)."""
    dirty = False
    try:
        worktree = Path(row["worktree"])
        dirty = worktree.exists() and repos.dirty(worktree)   # a worktree that is gone holds nothing uncommitted
        # Commits made on a detached HEAD or another branch are not on the run's branch: never skip them.
        stray = repos.commits_since(worktree, row["branch"], "HEAD") if worktree.exists() else 0
        if stray:
            return {"state": "failed", "url": None, "dirty": dirty,
                    "error": f"{stray} commit(s) in {row['worktree']} are not on {row['branch']} (the worktree is "
                             f"on another branch or a detached HEAD); move them onto {row['branch']}"}
        n = repos.commits_since(Path(row["path"]), row["base_sha"], row["branch"])
        if n == 0:
            if dirty:
                return {"state": "failed", "url": None, "error": f"work was left uncommitted in {row['worktree']}",
                        "dirty": True}
            return {"state": "skipped", "url": None, "error": None, "dirty": False}
        repos.push(Path(row["path"]), row["branch"])
        url = github.find_pr(row["repo"], row["branch"])
        if url is None:
            try:
                url = github.create_pr(
                    row["repo"], branch=row["branch"], base=row["base"], title=pr_title(run["request"], run["id"]),
                    body=pr_body(request=run["request"], run_id=run["id"], factory=run["factory"], summary=summary,
                                 outputs=outputs, dirty=dirty))
            except GitHubError:
                url = github.find_pr(row["repo"], row["branch"])   # another process opened it first
                if url is None:
                    raise
        return {"state": "opened", "url": url, "error": None, "dirty": dirty}
    except (repos.RepoError, GitHubError) as exc:
        return {"state": "failed", "url": None, "error": redact(str(exc)), "dirty": dirty}


def _write(store, run, row, outcome: dict, now: float) -> dict:
    """Store one row's outcome; returns the row as it now stands, with `changed` (this call opened it, so it
    comments). Written only if no other process settled the row since it was read, except that an opening
    always replaces a failure. An event is written only when the state or URL changed."""
    with store.tx() as c:
        cur = one(c, "SELECT * FROM publishes WHERE id=?", row["id"])
        if cur["state"] == row["state"] or (cur["state"] == "failed" and outcome["state"] == "opened"):
            changed = (cur["state"], cur["url"]) != (outcome["state"], outcome["url"])
            c.execute("UPDATE publishes SET state=?, url=?, error=?, dirty=?, updated_at=? WHERE id=?",
                      (outcome["state"], outcome["url"], outcome["error"], int(outcome["dirty"]), now, row["id"]))
            if changed:
                detail = {"opened": {"url": outcome["url"]}, "failed": {"error": outcome["error"]}}
                event(c, run["id"], f"pr_{outcome['state']}", repo=row["repo"], **detail.get(outcome["state"], {}))
            return {"repo": row["repo"], "state": outcome["state"], "url": outcome["url"], "error": outcome["error"],
                    "dirty": bool(outcome["dirty"]), "changed": changed}
        return {"repo": cur["repo"], "state": cur["state"], "url": cur["url"], "error": cur["error"],
                "dirty": bool(cur["dirty"]), "changed": False}


def publish_run(store, board, github, run_id: str, *, now: Callable[[], float],
                retry_failed: bool = False) -> list[dict]:
    """Publish a done run's pending rows (and failed ones when retry_failed). One dict per row handled:
    {"repo", "state", "url", "error", "dirty"}. A row's failure does not stop the next."""
    states = ("pending", "failed") if retry_failed else ("pending",)
    with store.read() as c:
        run = one(c, "SELECT * FROM runs WHERE id=?", run_id)
        if run is None or run["status"] != "done":
            return []
        todo = c.execute(f"SELECT * FROM publishes WHERE run_id=? AND state IN ({', '.join('?' * len(states))}) "
                         "ORDER BY id", (run_id, *states)).fetchall()
        if not todo:
            return []
        summary, task = _summary(c, run_id), _final_task(c, run_id)
        outputs = _final_outputs(c, run)
    out = []
    for row in todo:
        result = _write(store, run, row, _attempt(github, run, row, summary, outputs), now())
        if result.pop("changed") and result["state"] == "opened" and task:   # store first, board second
            try:
                board.comment(run["board"], task, f"Pull request: {result['url']}")
            except Exception:   # a comment is a courtesy: log it and go on to the next row
                _log(f"publish {run_id}: pull request comment")
        out.append(result)
    return out
