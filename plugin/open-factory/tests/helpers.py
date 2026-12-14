"""Shared test helpers: small factory trees on disk and the example factories."""
import contextlib
import os
import tempfile
from unittest import mock
import textwrap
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


@contextlib.contextmanager
def plugin_env(home: Path, hermes_root: Path):
    """Point OPEN_FACTORY_HOME and OPEN_FACTORY_HERMES_ROOT at the given folders; restore on exit."""
    saved = {k: os.environ.get(k) for k in ("OPEN_FACTORY_HOME", "OPEN_FACTORY_HERMES_ROOT")}
    os.environ["OPEN_FACTORY_HOME"], os.environ["OPEN_FACTORY_HERMES_ROOT"] = str(home), str(hermes_root)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def make_hermes_root(base: Path) -> Path:
    """A Hermes root with a small config.yaml, as `apply` expects to find it."""
    root = Path(tempfile.mkdtemp(dir=base))
    (root / "config.yaml").write_text(
        "model:\n  default: root-model\ncompression:\n  threshold: 0.4\nplugins:\n  enabled: []\n"
        "kanban:\n  dispatch_profiles: [other]\n", encoding="utf-8")
    return root


def make_remote(test, name: str = "remote") -> Path:
    """A local bare repository with one commit on main, standing in for a GitHub remote."""
    import subprocess

    def git(*args):
        subprocess.run(["git", *map(str, args)], capture_output=True, text=True, check=True)

    remote = Path(tempfile.mkdtemp(dir=test.tmp)) / f"{name}.git"
    git("init", "--bare", "-b", "main", remote)
    seed = Path(tempfile.mkdtemp(dir=test.tmp)) / "seed"
    git("clone", remote, seed)
    commit_file(seed, "a.txt", "one")
    git("-C", seed, "push", "origin", "HEAD:main")
    remote_seed[remote] = seed
    return remote


remote_seed: dict = {}   # remote path -> the working clone make_remote seeded it from


def commit_file(repo, name: str, text: str) -> None:
    import subprocess
    Path(repo, name).write_text(text)
    for args in (["add", name], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", f"add {name}"]):
        subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)


def apply_tree(test, root: Path, settings: dict | None = None, allow_unenforced: bool = False,
               github=None, environ=None):
    """Apply the factory at `root` into fresh folders under test.tmp. Returns (compiled, board, store, settings)."""
    import compile as compiler
    import store as store_mod

    base = Path(tempfile.mkdtemp(dir=test.tmp))
    home, hermes_root = base / "home", make_hermes_root(base)
    env = plugin_env(home, hermes_root)
    env.__enter__()
    test.addCleanup(env.__exit__, None, None, None)
    used = dict(settings or {})
    used.setdefault("model_map", {"default": "local-model"})
    used.setdefault("workspaces_root", str(base / "workspaces"))
    board, store = FakeBoard(), store_mod.Store()
    validation, compiled = compiler.apply(root, settings=used, board=board, store=store,
                                          allow_unenforced=allow_unenforced, github=github, environ=environ)
    test.assertTrue(validation.ok, [f.message for f in validation.findings if f.severity == "error"])
    return compiled, board, store, used


def run_cli(argv: list[str], settings_text: str = "model_map:\n  default: local-model\n",
            home: Path | None = None, board=None, github=None, environ=None) -> tuple[int, str, str]:
    """Run `hermes factory <argv>` without Hermes.

    Settings, the Hermes root and the workspaces live under `home` (a fresh temporary folder unless given,
    so several calls can share one). `board` replaces the real Board, `github` the real GitHub; `environ` is merged into os.environ.
    """
    import io

    import cli

    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as fresh:
        home = Path(home) if home is not None else Path(fresh)
        home.mkdir(parents=True, exist_ok=True)
        hermes_root = home / "hermes-root"
        if not hermes_root.exists():
            hermes_root.mkdir()
            (hermes_root / "config.yaml").write_text("model:\n  default: root-model\n", encoding="utf-8")
        if "workspaces_root" not in settings_text:
            settings_text += f"workspaces_root: {home / 'workspaces'}\n"
        (home / "settings.yaml").write_text(settings_text, encoding="utf-8")
        old_factory = cli.BOARD_FACTORY
        if board is not None:
            cli.BOARD_FACTORY = lambda: board
        old_github = cli.GITHUB_FACTORY
        if github is not None:
            cli.GITHUB_FACTORY = lambda: github
        try:
            with plugin_env(home, hermes_root), mock.patch.dict(os.environ, environ or {}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main(argv)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
        finally:
            cli.BOARD_FACTORY = old_factory
            cli.GITHUB_FACTORY = old_github
    return code, out.getvalue(), err.getvalue()


class FakeBoard:
    """In-memory stand-in for board.Board: same methods, no subprocess."""

    def __init__(self):
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.boards: set[str] = set()
        self.exports: dict[str, dict] = {}
        self.crons: dict[str, dict] = {}            # job id -> {"name", "schedule", "script"}
        self.cron_fail: dict[str, str] = {}         # schedule -> message: cron_create raises BoardError naming the job and carrying message
        self._next = 1
        self._next_cron = 1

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

    def create_task(self, board, *, title, body, assignee, workdir, key, parent=None, model=None):
        self.calls.append(("create_task", board, title, body, assignee, workdir, key, parent))
        if model is not None:
            self.calls[-1] += (model,)
        for tid, t in self.tasks.items():
            if t["key"] == key:
                return tid
        tid = f"t{self._next}"
        self._next += 1
        waiting = parent is not None and self._task(parent)["status"] != "done"
        self.tasks[tid] = {"board": board, "title": title, "body": body, "assignee": assignee, "workdir": workdir,
                           "key": key, "parent": parent, "status": "todo" if waiting else "ready",
                           "summary": None, "comments": [], "sessions": [], "model": model}
        return tid

    def show(self, board, task_id):
        from board import Comment, TaskInfo
        t = self._task(task_id)
        return TaskInfo(task_id, t["status"], t["assignee"], t["summary"],
                        [Comment(*c) for c in t["comments"]], list(t.get("sessions", [])))

    def export_session(self, profile, session_id):
        return self.exports.get(session_id)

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

    def cron_jobs(self):
        self.calls.append(("cron_jobs",))
        return [(job_id, job["name"]) for job_id, job in self.crons.items()]

    def cron_listing(self):
        self.calls.append(("cron_listing",))
        return [{"id": job_id, "name": job["name"], "schedule": job["schedule"]}
                for job_id, job in self.crons.items()]

    def cron_create(self, name, schedule, script):
        from board import BoardError
        self.calls.append(("cron_create", name, schedule, script))
        if schedule in self.cron_fail:
            raise BoardError(f"`hermes cron create` failed for job {name} (exit 1): {self.cron_fail[schedule]}")
        job_id = f"c{self._next_cron}"
        self._next_cron += 1
        self.crons[job_id] = {"name": name, "schedule": schedule, "script": script}
        return job_id

    def cron_remove(self, job_id):
        from board import BoardError
        self.calls.append(("cron_remove", job_id))
        if job_id not in self.crons:
            raise BoardError(f"no such job {job_id}")
        del self.crons[job_id]

    # test helpers
    def add_session(self, task_id: str, session_id: str, messages: list[dict]) -> None:
        self._task(task_id)["sessions"].append(session_id)
        self.exports[session_id] = {"id": session_id, "messages": messages}

    def finish(self, task_id: str, summary: str = "") -> None:
        self._task(task_id)["status"] = "done"
        self._task(task_id)["summary"] = summary
        for t in self.tasks.values():
            if t["parent"] == task_id and t["status"] == "todo":
                t["status"] = "ready"

    def human_comment(self, task_id: str, text: str, at: int) -> None:
        self._task(task_id)["comments"].append(("default", text, at))


# A factory with three scorers (one per subject kind) and a two-stage blueprint, for the scorer tests.
SCORED_FOREMAN = "of-demo-foreman"
SCORED_WRITER = "of-demo-writer"
SCORED_WORKER = "---\nworkerRole: custom\n---\nYou write.\n"
SCORED_BLUEPRINT = """
    worker: foreman
    start: {to: draft}
    stages:
      draft: {worker: foreman, prompt: write a draft, outputs: a draft, to: polish}
      polish: {worker: writer, prompt: polish it, to: end}
"""


class FakeGitHub:
    """In-memory stand-in for github.GitHub: same methods, no subprocess."""

    def __init__(self):
        self.remotes: dict[str, str] = {}                 # key -> local path clone_url returns
        self.info: dict[str, "RepoInfo"] = {}             # key -> RepoInfo
        self.kind = "fine-grained"
        self.prs: dict[tuple[str, str], str] = {}         # (key, branch) -> URL
        self.calls: list[tuple] = []
        self.fail: dict[str, str] = {}                    # method name -> message: that method raises GitHubError
        self.exists_on_create = False                     # create_pr stores a URL, then refuses: "already exists"
        self._next = 1

    def _enter(self, method: str, *args) -> None:
        from github import GitHubError
        self.calls.append((method, *args))
        if method in self.fail:
            raise GitHubError(self.fail[method])

    def token_kind(self):
        self._enter("token_kind")
        return self.kind

    def clone_url(self, key):
        self._enter("clone_url", key)
        return self.remotes[key]

    def repo_info(self, key):
        from github import RepoInfo
        self._enter("repo_info", key)
        return self.info.get(key) or RepoInfo("main", "unknown")

    def find_pr(self, key, branch):
        self._enter("find_pr", key, branch)
        return self.prs.get((key, branch))

    def create_pr(self, key, *, branch, base, title, body):
        from github import GitHubError
        self._enter("create_pr", key, branch, base, title, body)
        url = f"https://github.com/{key}/pull/{self._next}"
        self._next += 1
        self.prs[(key, branch)] = url
        if self.exists_on_create:
            raise GitHubError("a pull request already exists")
        return url


def scorer(name, target, rate=None, extra=""):
    sampling = f"samplingRate: {rate}\n" if rate is not None else ""
    return (f"---\nname: {name}\n{target}\nlabels:\n  - {{value: good, score: 1, description: fine}}\n"
            f"  - {{value: bad, score: 0, description: poor}}\npassingScore: 0.5\n{sampling}{extra}---\n"
            f"Grade the work. This is the rubric.\n")


def scored_files(rate=None, factory_extra="", blueprint=SCORED_BLUEPRINT):
    out = {"scorers/by-worker/scorer.md": scorer("By Worker", "workers: [writer]", rate),
           "scorers/by-stage/scorer.md": scorer("By Stage", "stages: [draft]", rate),
           "scorers/whole-run/scorer.md": scorer("Whole Run", "scopeMode: task", rate),
           "workers/writer/worker.md": SCORED_WORKER}
    out["factory.yaml"] = MINIMAL_FACTORY + factory_extra + (
        "blueprint:\n" + textwrap.indent(textwrap.dedent(blueprint), "  ") if blueprint else "")
    return out


class ScoredRun(TmpDirMixin):
    """A run of the scored factory: `start` applies it and starts a run, `drive` finishes it."""

    def start(self, rate=None, factory_extra="", extra_files=None, blueprint=SCORED_BLUEPRINT):
        from runtime import Runtime
        f = scored_files(rate, factory_extra, blueprint)
        f.update(extra_files or {})
        self.root = make_tree(self.tmp, f)
        self.compiled, self.fake, self.store, self.settings = apply_tree(self, self.root)
        self.rt = Runtime(self.store, self.fake, self.settings)
        self.run_id = self.rt.start_run("demo", "write it")

    def scores(self):
        from store import rows
        with self.store.tx() as c:
            return [dict(r) for r in rows(c, "SELECT * FROM scores ORDER BY id")]

    def complete(self, task_id):
        self.fake.finish(task_id)
        self.rt.task_completed(task_id)

    def drive(self):
        """foreman drafts and hands off; writer polishes and ends the run."""
        self.rt.advance("t1", SCORED_FOREMAN, to="polish", outputs="the draft")
        self.complete("t1")
        self.rt.materialize(self.run_id)
        self.rt.advance("t2", SCORED_WRITER, to="end", outputs="done")
        self.complete("t2")


# A factory whose automations start runs: foreman `lead`, worker `auditor`, a two-stage blueprint, and one
# automation per kind of target (the foreman, another worker, a stage), for the automation and fire tests.
FIRE_SETTINGS = {"model_map": {"default": "local-model", "big": "other-model"}}
FIRE_FACTORY = """\
schemaVersion: "0.1"
name: demo
repositories:
  - owner: acme
    name: api
  - owner: acme
    name: docs
    deferred: true
workerDefaults:
  model: m1
blueprint:
  worker: lead
  start: {to: plan}
  stages:
    plan: {worker: lead, prompt: plan the work, to: review}
    review: {worker: auditor, prompt: review the work, to: end}
"""
FIRE_TRIGGER = "triggers:\n  - {provider: schedule, event: cron_fired, schedule: {cron: '0 9 * * 1'}}\n"


def fire_automation(head: str, body: str) -> str:
    return f"---\n{head}{FIRE_TRIGGER}---\n{body}"


def fire_files(extra: dict[str, str] | None = None) -> dict[str, str]:
    files = {
        "factory.yaml": FIRE_FACTORY,
        "workers/foreman/worker.md": None,
        "workers/lead/worker.md": MINIMAL_FOREMAN,
        "workers/auditor/worker.md": "---\nworkerRole: custom\n---\nYou audit.\n",
        "automations/sweep/automation.md": fire_automation("", "\nRun the sweep.\n"),
        "automations/audit/automation.md": fire_automation(
            "worker: auditor\nmodel: big\nrequiredRepos:\n  - {owner: acme, name: docs}\n", "Audit the docs.\n"),
        "automations/same-model/automation.md": fire_automation(
            "worker: auditor\nmodel: anything-unmapped\n", "Check again.\n"),
        "automations/tune/automation.md": fire_automation("model: big\n", "Tune it.\n"),
        "automations/review-now/automation.md": fire_automation("stage: review\n", "Review the latest change.\n"),
    }
    files.update(extra or {})
    return files
TEMPLATE = EXAMPLES.parent / "templates" / "base"
