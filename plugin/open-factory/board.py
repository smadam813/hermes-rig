"""The only module that runs `hermes kanban`, `hermes profile` and `hermes cron`."""
import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable

Runner = Callable[[list[str], "str | None"], tuple[int, str, str]]  # (argv, stdin) -> (rc, stdout, stderr)

TIMEOUT_SECONDS = 180
ACTOR = "open-factory"

_JOB_ID_LINE = re.compile(r"^\s+([0-9a-f]{6,})\s+\[")
_JOB_NAME_LINE = re.compile(r"^\s+Name:\s+(.*)$")
_JOB_SCHEDULE_LINE = re.compile(r"^\s+Schedule:\s+(.*)$")
_CREATED_LINE = re.compile(r"^Created job:\s*([0-9a-f]+)", re.M)


class BoardError(Exception):
    """A hermes command failed; the message ends with the last 300 characters of stderr."""


@dataclass
class Comment:
    author: str
    body: str
    created_at: int


@dataclass
class TaskInfo:
    id: str
    status: str
    assignee: "str | None"
    summary: "str | None"
    comments: list[Comment] = field(default_factory=list)
    sessions: list[str] = field(default_factory=list)   # session ids of the task's board runs, oldest first


def _subprocess_runner(argv: list[str], stdin: "str | None") -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT_SECONDS} s"
    return p.returncode, p.stdout, p.stderr


class Board:
    def __init__(self, run: "Runner | None" = None):
        self._run = run or _subprocess_runner

    def _do(self, argv: list[str], stdin: "str | None" = None) -> str:
        rc, out, err = self._run(argv, stdin)
        if rc != 0:
            raise BoardError(f"`{' '.join(argv[:5])}` exited {rc}: {err[-300:]}")
        return out

    def _kanban(self, board: str, *args: str, stdin: "str | None" = None) -> str:
        return self._do(["hermes", "kanban", "--board", board, *args], stdin)

    def ensure_board(self, slug: str, name: str) -> None:
        rc, _, err = self._run(["hermes", "kanban", "boards", "create", slug, "--name", name], None)
        if rc == 0:
            return
        listing = self._do(["hermes", "kanban", "boards", "list"])
        if slug not in listing.split():
            raise BoardError(f"`hermes kanban boards create` exited {rc} and board '{slug}' is not listed: {err[-300:]}")

    def remove_board(self, slug: str) -> None:
        self._do(["hermes", "kanban", "boards", "rm", slug])

    def create_task(self, board: str, *, title: str, body: str, assignee: str, workdir: str,
                    key: str, parent: "str | None" = None, model: "str | None" = None) -> str:
        args = ["create", "--body-file", "-", "--assignee", assignee, "--workspace", f"dir:{workdir}",
                "--idempotency-key", key, "--created-by", ACTOR, "--json"]
        if parent is not None:
            args += ["--parent", parent]
        if model is not None:
            args += ["--model", model]
        args += ["--", title]   # free text last, after `--`: a title like `-y` is not an option
        out = self._kanban(board, *args, stdin=body)
        try:
            return str(json.loads(out)["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise BoardError(f"`hermes kanban create` printed no task id: {out[-300:]}") from exc

    def show(self, board: str, task_id: str) -> TaskInfo:
        out = self._kanban(board, "show", task_id, "--json")
        try:
            data = json.loads(out)
            task = data["task"]
            comments = [Comment(str(c.get("author")), str(c.get("body")), int(c.get("created_at") or 0))
                        for c in data.get("comments") or []]
            sessions = [str(e["payload"]["session_id"]) for e in data.get("events") or []
                        if e.get("kind") == "owner_admitted" and (e.get("payload") or {}).get("session_id")]
            return TaskInfo(str(task.get("id", task_id)), str(task["status"]), task.get("assignee"),
                            data.get("latest_summary"), comments, sessions)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise BoardError(f"`hermes kanban show` printed unexpected output: {out[-300:]}") from exc

    def export_session(self, profile: str, session_id: str) -> "dict | None":
        """One session as Hermes exports it (`messages` and more); None when Hermes has no usable such session."""
        rc, out, _ = self._run(["hermes", "-p", profile, "sessions", "export", "--format", "jsonl",
                                "--session-id", session_id, "-"], None)
        if rc != 0:
            return None
        first = next((line for line in out.splitlines() if line.strip()), "")
        try:
            data = json.loads(first)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def comment(self, board: str, task_id: str, text: str) -> None:
        self._kanban(board, "comment", task_id, "--author", ACTOR, "--", text)

    def block(self, board: str, task_id: str, reason: str) -> None:
        self._kanban(board, "block", task_id, "--kind", "needs_input", "--", reason)

    def unblock(self, board: str, task_id: str) -> None:
        self._kanban(board, "unblock", task_id)

    def archive(self, board: str, task_ids: list[str]) -> None:
        self._kanban(board, "archive", *task_ids)

    def link(self, board: str, parent: str, child: str) -> None:
        self._kanban(board, "link", parent, child)

    def delete_profile(self, name: str) -> None:
        self._do(["hermes", "profile", "delete", "-y", name])

    def cron_listing(self) -> list[dict]:
        """Every Hermes cron job, paused ones included, as {"id", "name", "schedule"}, in listing order.

        A job without a Name line has name ""; one without a Schedule line has schedule "". The schedule is
        what Hermes shows, which may be written differently from what the job was created with."""
        jobs: list[dict] = []
        for line in self._do(["hermes", "cron", "list", "--all"]).splitlines():
            found = _JOB_ID_LINE.match(line)
            if found:
                jobs.append({"id": found.group(1), "name": "", "schedule": ""})
                continue
            named = _JOB_NAME_LINE.match(line)
            if named and jobs and not jobs[-1]["name"]:
                jobs[-1]["name"] = named.group(1).strip()
                continue
            scheduled = _JOB_SCHEDULE_LINE.match(line)
            if scheduled and jobs and not jobs[-1]["schedule"]:
                jobs[-1]["schedule"] = scheduled.group(1).strip()
        return jobs

    def cron_jobs(self) -> list[tuple[str, str]]:
        """(job id, job name) for every Hermes cron job, paused ones included; a job without a name has name ""."""
        return [(job["id"], job["name"]) for job in self.cron_listing()]

    def cron_create(self, name: str, schedule: str, script: str) -> str:
        """Create a script-only job (no model call, UTC, output kept local); returns its id."""
        argv = ["hermes", "cron", "create", "--name", name, "--no-agent", "--script", script,
                "--timezone", "UTC", "--deliver", "local", "--", schedule]
        rc, out, err = self._run(argv, None)
        if rc != 0:
            raise BoardError(f"`hermes cron create` failed for job {name} (exit {rc}): "
                             f"{(err.strip() or out.strip())[-300:]}")
        found = _CREATED_LINE.search(out)
        if not found:
            raise BoardError(f"`hermes cron create` printed no job id for job {name}: {out[-300:]}")
        return found.group(1)

    def cron_remove(self, job_id: str) -> None:
        rc, out, err = self._run(["hermes", "cron", "remove", job_id], None)
        if rc != 0:
            raise BoardError(f"`hermes cron remove` failed for job {job_id} (exit {rc}): "
                             f"{(err.strip() or out.strip())[-300:]}")
