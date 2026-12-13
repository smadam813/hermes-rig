"""Shared test helpers: small factory trees on disk and the example factories."""
import os
import tempfile
from pathlib import Path

MINIMAL_FACTORY = (
    'schemaVersion: "0.1"\n'
    "name: demo\n"
    "repositories:\n"
    "  - owner: acme\n"
    "    name: app\n"
    "workerDefaults:\n"
    "  model: m1\n"
)

MINIMAL_FOREMAN = "---\nworkerRole: foreman\n---\nYou are the foreman.\n"

EXAMPLES = Path(os.environ.get("FACTORY_EXAMPLES", "/factories/examples-0.1"))
EXAMPLES_V1ALPHA1 = Path(os.environ.get("FACTORY_EXAMPLES_V1ALPHA1", "/factories/examples"))


def make_tree(tmp: Path, files: dict[str, str | None] | None = None) -> Path:
    """Write a minimal valid factory in a fresh folder under tmp, then overlay files.

    A value of None deletes that file.
    """
    root = Path(tempfile.mkdtemp(dir=tmp))
    base = {"factory.yaml": MINIMAL_FACTORY, "workers/foreman/worker.md": MINIMAL_FOREMAN}
    for rel, text in {**base, **(files or {})}.items():
        path = root / rel
        if text is None:
            if path.exists():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
    return root


def example_dirs(base: Path | None = None) -> list[Path]:
    base = base or EXAMPLES
    return sorted(d for d in base.iterdir() if (d / "factory.yaml").is_file())


class TmpDirMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


def run_cli(argv: list[str], settings_text: str = "model_map:\n  default: local-model\n") -> tuple[int, str, str]:
    """Run `hermes factory <argv>` without Hermes; settings come from a temporary OPEN_FACTORY_HOME."""
    import contextlib
    import io

    import cli

    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as home:
        Path(home, "settings.yaml").write_text(settings_text, encoding="utf-8")
        old = os.environ.get("OPEN_FACTORY_HOME")
        os.environ["OPEN_FACTORY_HOME"] = home
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main(argv)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
        finally:
            if old is None:
                os.environ.pop("OPEN_FACTORY_HOME", None)
            else:
                os.environ["OPEN_FACTORY_HOME"] = old
    return code, out.getvalue(), err.getvalue()


class FakeBoard:
    """In-memory stand-in for board.Board: same methods, no subprocess."""

    def __init__(self):
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.boards: set[str] = set()
        self._next = 1

    def _task(self, task_id: str) -> dict:
        from board import BoardError
        if task_id not in self.tasks:
            raise BoardError(f"no such task {task_id}")
        return self.tasks[task_id]

    def ensure_board(self, slug, name):
        self.calls.append(("ensure_board", slug, name))
        self.boards.add(slug)

    def remove_board(self, slug):
        self.calls.append(("remove_board", slug))
        self.boards.discard(slug)

    def create_task(self, board, *, title, body, assignee, workdir, key, parent=None):
        self.calls.append(("create_task", board, title, body, assignee, workdir, key, parent))
        for tid, t in self.tasks.items():
            if t["key"] == key:
                return tid
        tid = f"t{self._next}"
        self._next += 1
        waiting = parent is not None and self._task(parent)["status"] != "done"
        self.tasks[tid] = {"board": board, "title": title, "body": body, "assignee": assignee, "workdir": workdir,
                           "key": key, "parent": parent, "status": "todo" if waiting else "ready",
                           "summary": None, "comments": []}
        return tid

    def show(self, board, task_id):
        from board import Comment, TaskInfo
        t = self._task(task_id)
        return TaskInfo(task_id, t["status"], t["assignee"], t["summary"],
                        [Comment(*c) for c in t["comments"]])

    def comment(self, board, task_id, text):
        self.calls.append(("comment", board, task_id, text))
        self._task(task_id)["comments"].append(("open-factory", text, len(self._task(task_id)["comments"])))

    def block(self, board, task_id, reason):
        self.calls.append(("block", board, task_id, reason))
        self._task(task_id)["status"] = "blocked"

    def unblock(self, board, task_id):
        self.calls.append(("unblock", board, task_id))
        self._task(task_id)["status"] = "ready"

    def archive(self, board, task_ids):
        self.calls.append(("archive", board, list(task_ids)))
        for tid in task_ids:
            self._task(tid)["status"] = "archived"

    def link(self, board, parent, child):
        self.calls.append(("link", board, parent, child))
        self._task(child)["parent"] = parent
        if self._task(parent)["status"] != "done" and self._task(child)["status"] == "ready":
            self._task(child)["status"] = "todo"

    def delete_profile(self, name):
        self.calls.append(("delete_profile", name))

    # test helpers
    def finish(self, task_id: str, summary: str = "") -> None:
        self._task(task_id)["status"] = "done"
        self._task(task_id)["summary"] = summary
        for t in self.tasks.values():
            if t["parent"] == task_id and t["status"] == "todo":
                t["status"] = "ready"

    def human_comment(self, task_id: str, text: str, at: int) -> None:
        self._task(task_id)["comments"].append(("default", text, at))
