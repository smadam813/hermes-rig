# Real Repositories and Pull Requests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A repository marked `github: true` in the rig's settings is cloned from GitHub at apply, each run branches from its current default branch, and a finished run ends in a real pull request opened by the plugin.

**Architecture:** The rig's image gains the `gh` tool, signed in by `GH_TOKEN` from `.env`. A new module, `github.py`, is the only one that runs `gh`; `repos.py` (the only one that runs `git`) gains clone, fetch, push and a few read helpers. `compile.py` clones at apply. `runtime.py` fetches and records a starting commit per repository when a run starts, marks those rows `pending` in the transaction that marks the run `done`, and then calls a new module, `publish.py`, which pushes `factory/<run>` and opens the pull request. Repositories not marked in settings stay local scratch repositories.

**Tech Stack:** Python 3.14 in the pinned Hermes image: standard library, the plugin's existing modules, `unittest`. `git` 2.47. The `gh` command-line tool, installed in a rig image built on the pinned Hermes image.

**Spec:** `docs/superpowers/specs/2026-12-13-real-repositories-design.md`. Section 6.10 refines sections 6.1 to 6.9 and wins where they differ. `docs/rig-findings.md` records how Hermes v1.0.3 behaves in this rig.

**Needs from the owner before Task 1 can finish:** a fine-grained GitHub token in `.env` as `GH_TOKEN` (one test repository, contents and pull-request write), and that repository's `owner/name` in `.env` as `OF_E2E_REPO`. Without them Task 1's worker check and Task 9's end-to-end script print `SKIPPED` and the spec's requirement 6.10.7 is not met.

## Global Constraints

- Nothing outside this rig is touched. Nothing is installed on the Mac. Secrets only in `.env`.
- Plugin Python imports only the standard library, `jsonschema`, `referencing` and `ruamel.yaml`. No `import yaml`. No Hermes private modules, and no reading of Hermes's own database or files.
- `board.py` is the only module that runs `hermes`. `repos.py` is the only module that runs `git`. `github.py` is the only module that runs `gh`.
- Every `runs.db` write is inside a `BEGIN IMMEDIATE` transaction (`store.tx()`). No `git` or `gh` call happens inside a transaction.
- An existing `runs.db` (schema version 4) is upgraded in place, keeping its rows.
- No hardcoded repository, organisation, worker or stage names in plugin code.
- The plugin pushes only the branch `factory/<run>`, never with force.
- The token never appears in logs, `runs.db`, `compiled.json`, board text, a repository's git config, a remote URL, or anything the plugin prints.
- A repository not marked `github: true` in settings, and every example factory, causes no clone, fetch, push or `gh` call.
- A failed push or pull request leaves the run `done` and its worktree in place.
- The Hermes image stays pinned by digest; the rig's image is built on that pin.
- Hook callbacks never raise. Publishing never blocks or fails a run, and scoring does not wait for it.
- Unit tests run with `docker compose --profile tests run --rm tests` (the entrypoint is already `unittest`; a focused run is `docker compose --profile tests run --rm tests -k <name>`). They never run `gh`, the real `hermes` command, or reach the network. Git tests use local bare repositories as remotes.
- Existing tests pass unchanged, with one allowed exception: a test that lists every "Not enforced" line for a factory gains the scratch-repository line from Task 4.
- Plugin version becomes `0.5.0` in `cli.py` and `plugin.yaml` (Task 8), and `rig/checks/05-cron-script.sh` expects it.

## Review Focus

1. **The default branch was renamed after apply.** A run must start from the new default branch, not the name apply stored. Test in Task 6.
2. **The request is empty, one very long line, or starts with blank lines.** The pull request's title must be non-empty and at most 72 characters. Test in Task 7.
3. **Two processes publish the same run at once** (the hook and reconcile). There must be one pull request; a "pull request already exists" refusal is resolved by looking the pull request up. Test in Task 7.
4. **The token expires between run start and run end.** The push fails; the row becomes `failed` with a reason that does not contain the token; `hermes factory publish <run>` succeeds once the token is replaced. Test in Task 7.
5. **The repository's folder already holds something else:** a scratch repository from an earlier apply, or a clone whose `origin` is written differently (`git@github.com:o/n.git`, no `.git`, different letter case). The first is refused without deleting anything; the second is recognised as the same repository. Tests in Tasks 3 and 5.

---

### Task 1: The rig image has `gh`, signed in, and a worker can use it

**Files:**
- Create: `rig/hermes/Dockerfile`
- Create: `rig/checks/11-gh-worker.sh`
- Modify: `compose.yaml`, `.env.example`, `rig/verify.sh`, `rig/checks/README.md`, `docs/rig-findings.md`

**Interfaces:**
- Produces: inside the `hermes` container, for any user and any `HOME`: `gh` on `PATH`; `GH_TOKEN` and `OF_E2E_REPO` in the environment when set in `.env`; git asks `gh` for github.com credentials through system git configuration.

- [ ] **Step 1: Write `rig/hermes/Dockerfile`**

Start `FROM` the same pinned image reference `compose.yaml` uses (tag and digest). As root, install `gh` at one pinned version from GitHub's official apt repository (`https://cli.github.com/packages`), then run:

```dockerfile
RUN git config --system credential.https://github.com.helper "" \
 && git config --system --add credential.https://github.com.helper "!gh auth git-credential"
```

Keep the image's entrypoint and user unchanged.

- [ ] **Step 2: Point compose at it**

In `compose.yaml`, give the `hermes` service `build: ./rig/hermes` and `image: factory-hermes:local`. Leave the `tests` service on the plain pinned image. Add to `.env.example`, with a comment for each: `GH_TOKEN=` and `OF_E2E_REPO=`.

- [ ] **Step 3: Add a check to `rig/verify.sh`**

`gh-present`: PASS when `inside gh --version` exits 0. It must not need a token.

- [ ] **Step 4: Build and verify**

Run: `docker compose up -d --build && sh rig/verify.sh`
Expected: every line `PASS`, including `PASS gh-present`, and `all checks passed`.

- [ ] **Step 5: Write `rig/checks/11-gh-worker.sh`**

Model it on `rig/checks/09-tool-context.sh` and use `drop_profile` and `drop_board` from `rig/checks/lib.sh` so nothing is left behind. If `GH_TOKEN` or `OF_E2E_REPO` is unset inside the container, print `RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)` and exit 0. Otherwise have a worker task run, in its own terminal, `gh auth status`, `gh repo view "$OF_E2E_REPO" --json defaultBranchRef` and `git ls-remote "https://github.com/$OF_E2E_REPO.git" HEAD`, writing each exit status to a file in the task's workdir. Print `RESULT: yes` when all three are 0, otherwise `RESULT: no` with the failing command's output, with any occurrence of the token replaced by `***`.

- [ ] **Step 6: Run it**

Run: `sh rig/checks/11-gh-worker.sh`
Expected: `RESULT: yes`. If it is `no`, fix the rig (environment or git configuration reaching worker terminals) before any later task; that is spec 6.10.7. If it is `SKIPPED`, stop and report that the owner's token is needed.

- [ ] **Step 7: Record the finding**

Add section 12 to `docs/rig-findings.md` in the file's existing form (question, result, command, what was observed, "For the next plan"): does `gh` work for a worker through the firewall. Add the 11 row to `rig/checks/README.md`.

- [ ] **Step 8: Commit**

```bash
git add rig/hermes rig/checks/11-gh-worker.sh rig/checks/README.md rig/verify.sh compose.yaml .env.example docs/rig-findings.md
git commit -m "Add gh to the rig image and check that a worker can use it"
```

---

### Task 2: `github.py`, the only module that runs `gh`

**Files:**
- Create: `plugin/open-factory/github.py`
- Modify: `plugin/open-factory/tests/helpers.py` (add `FakeGitHub`)
- Test: `plugin/open-factory/tests/test_github.py`

**Interfaces:**
- Produces:

```python
Runner = Callable[[list[str], str | None], tuple[int, str, str]]   # argv, stdin -> (exit, stdout, stderr)

class GitHubError(Exception): ...          # str() never contains the token

@dataclass(frozen=True)
class RepoInfo:
    default_branch: str
    protection: str                        # "protected" | "unprotected" | "unknown"

def redact(text: str, environ: Mapping[str, str] | None = None) -> str   # GH_TOKEN's value -> "***"
def same_repo(url: str, key: str) -> bool  # is `url` github.com's repository "owner/name"?

class GitHub:
    def __init__(self, run: Runner | None = None, environ: Mapping[str, str] | None = None): ...
    def token_kind(self) -> str            # "fine-grained" | "classic" | "none"
    def clone_url(self, key: str) -> str   # "https://github.com/<owner>/<name>.git"
    def repo_info(self, key: str) -> RepoInfo
    def find_pr(self, key: str, branch: str) -> str | None        # URL of a pull request whose head is `branch`
    def create_pr(self, key: str, *, branch: str, base: str, title: str, body: str) -> str   # its URL
```

- `tests/helpers.py` gains `FakeGitHub` with the same methods and these attributes: `remotes: dict[str, str]` (key -> local path `clone_url` returns), `info: dict[str, RepoInfo]`, `kind: str = "fine-grained"`, `prs: dict[tuple[str, str], str]` (key, branch -> URL), `calls: list[tuple]`, `fail: dict[str, str]` (method name -> message; that method raises `GitHubError(message)`), and `exists_on_create: bool = False` (when true, `create_pr` first stores a URL in `prs` and then raises `GitHubError("a pull request already exists")`).

Commands `GitHub` runs (each with a 60-second limit; a non-zero exit raises `GitHubError` with the redacted last 300 characters of stderr):
- `repo_info`: `gh api repos/<key>` for `default_branch`; `gh api repos/<key>/branches/<branch>` for the boolean `protected`; `gh api repos/<key>/rules/branches/<branch>` for a JSON list. Protection is `protected` when the flag is true or the list is non-empty, `unprotected` when the flag is false and the list is empty, and `unknown` when either of those two calls fails or returns something unexpected. A failure of the first call raises.
- `find_pr`: `gh pr list --repo <key> --head <branch> --state all --json url --limit 1`.
- `create_pr`: `gh pr create --repo <key> --head <branch> --base <base> --title <title> --body-file -` with the body on stdin; the URL is the last non-empty line of stdout.

- [ ] **Step 1: Write the failing tests** in `tests/test_github.py`, using a recording runner that returns canned `(exit, stdout, stderr)` per argv prefix:

```python
def test_token_kind(self):
    self.assertEqual(GitHub(environ={"GH_TOKEN": "github_pat_abc"}).token_kind(), "fine-grained")
    self.assertEqual(GitHub(environ={"GH_TOKEN": "ghp_abc"}).token_kind(), "classic")
    self.assertEqual(GitHub(environ={}).token_kind(), "none")

def test_clone_url_has_no_token(self):
    self.assertEqual(GitHub(environ={"GH_TOKEN": "github_pat_abc"}).clone_url("acme/api"),
                     "https://github.com/acme/api.git")

def test_same_repo_forms(self):
    for url in ("https://github.com/acme/api.git", "https://github.com/acme/api", "https://github.com/Acme/API.git",
                "git@github.com:acme/api.git", "ssh://git@github.com/acme/api"):
        self.assertTrue(same_repo(url, "acme/api"), url)
    for url in ("https://github.com/acme/api-two.git", "https://example.com/acme/api.git", "/tmp/acme/api"):
        self.assertFalse(same_repo(url, "acme/api"), url)

def test_repo_info_three_protection_results(self): ...
    # flag true -> "protected"; flag false + rules "[]" -> "unprotected"; flag false + rules '[{"type":"x"}]' -> "protected";
    # branches call exits 1 -> "unknown"; rules call exits 1 -> "unknown"; first call exits 1 -> GitHubError

def test_find_pr(self): ...        # '[{"url":"https://github.com/acme/api/pull/7"}]' -> that URL; '[]' -> None
def test_create_pr_passes_body_on_stdin_and_returns_last_line(self): ...
def test_error_message_is_redacted(self):
    gh = GitHub(run=lambda argv, stdin: (1, "", "bad token github_pat_SECRET here"), environ={"GH_TOKEN": "github_pat_SECRET"})
    with self.assertRaises(GitHubError) as cm:
        gh.find_pr("acme/api", "factory/r1")
    self.assertNotIn("github_pat_SECRET", str(cm.exception))
    self.assertIn("***", str(cm.exception))
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k test_github`
Expected: FAIL, `No module named 'github'`.

- [ ] **Step 3: Implement `github.py` and `FakeGitHub`** to the interfaces above. The default runner follows `board._subprocess_runner`.

- [ ] **Step 4: Run the tests**

Run: `docker compose --profile tests run --rm tests -k test_github`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/github.py plugin/open-factory/tests/test_github.py plugin/open-factory/tests/helpers.py
git commit -m "Add github.py, the only module that runs gh"
```

---

### Task 3: `repos.py` learns clone, fetch, push and reading a branch

**Files:**
- Modify: `plugin/open-factory/repos.py`
- Test: `plugin/open-factory/tests/test_repos.py`

**Interfaces:**
- Produces (all raise `RepoError` on failure; none ever passes `--force`):

```python
def origin_url(path: Path) -> str | None            # None when `path` is not a repository or has no origin
def clone(url: str, path: Path) -> None
def fetch(path: Path) -> None                       # fetches origin with --prune and re-reads origin's HEAD
def default_branch(path: Path) -> str               # origin's HEAD branch name, as of the last fetch
def rev(path: Path, ref: str) -> str                # full commit id
def commits_since(path: Path, base_sha: str, branch: str) -> int
def dirty(worktree: Path) -> bool                   # uncommitted or untracked changes
def push(path: Path, branch: str) -> None           # origin, refs/heads/<branch>:refs/heads/<branch>
def add_worktree(repo: Path, dest: Path, branch: str, start: str | None = None) -> None
```

`add_worktree` keeps its current behaviour; `start` is used only when the branch is created.

- [ ] **Step 1: Write the failing tests.** Each makes a bare repository with one commit on `main` under `self.tmp` as the remote:

```python
def test_clone_then_origin_url_and_default_branch(self): ...   # origin_url == remote path; default_branch == "main"
def test_origin_url_none_for_scratch_and_missing(self): ...    # ensure_repo'd path -> None; missing path -> None
def test_fetch_follows_a_renamed_default_branch(self): ...
    # in the remote: rename main to trunk and point HEAD at it; fetch(clone); default_branch(clone) == "trunk"
def test_worktree_starts_from_given_start(self): ...
    # push a second commit to the remote, fetch, add_worktree(..., "factory/r1", start="origin/main");
    # rev(dest, "HEAD") == rev(clone, "origin/main")
def test_commits_since_and_dirty(self): ...
    # base = rev(...); commits_since == 0 and dirty False; write a file -> dirty True; commit -> commits_since == 1, dirty False
def test_push_creates_only_that_branch(self): ...
    # after push(clone, "factory/r1") the remote has refs/heads/factory/r1 and main is unchanged
def test_push_does_not_force(self): ...
    # remote's factory/r1 moved to an unrelated commit -> push raises RepoError
def test_clone_failure_raises_repo_error(self): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k test_repos`
Expected: FAIL, `cannot import name 'clone'`.

- [ ] **Step 3: Implement** the functions in `repos.py` with the existing `_git` helper. Update the module docstring to say it also clones, fetches and pushes.

- [ ] **Step 4: Run the tests**

Run: `docker compose --profile tests run --rm tests -k test_repos`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/repos.py plugin/open-factory/tests/test_repos.py
git commit -m "Teach repos.py to clone, fetch, push and read a branch"
```

---

### Task 4: Settings and validate know which repositories are on GitHub

**Files:**
- Modify: `plugin/open-factory/support.py`, `rig/config/open-factory.yaml`
- Test: `plugin/open-factory/tests/test_support.py`, `plugin/open-factory/tests/test_validate.py`

**Interfaces:**
- Produces: `support.repo_setting(settings: dict, key: str) -> tuple[bool, str | None]`, returning (is it GitHub, configured path or None). A string value is `(False, <string>)`; a mapping is `(mapping.get("github") is True, mapping.get("path") if it is a non-empty string else None)`; anything else or no entry is `(False, None)`. Lookup is by exact key.
- `classify` adds, per repository the factory names (once per key):
  - GitHub and `GH_TOKEN` set in `environ`: `info("I_HONOURED", "", "repository <key> cloned from GitHub")`.
  - GitHub and no `GH_TOKEN`: `error("E_GITHUB_TOKEN", "factory.yaml", "Repository <key> is marked github: true but GH_TOKEN is not set.")`.
  - Not GitHub: `warning("W_NOT_ENFORCED", "factory.yaml", "Repository <key> is a local scratch repository: nothing is cloned from or pushed to GitHub.")`.
- `classify` makes no network or subprocess call. When `environ` is None it reads `os.environ`, as the existing secrets check does.

- [ ] **Step 1: Write the failing tests**

```python
def test_repo_setting_forms(self):
    s = {"repositories": {"a/one": "/x", "a/two": {"github": True}, "a/three": {"github": True, "path": "/y"},
                          "a/four": {"github": "yes"}, "a/five": 3}}
    self.assertEqual(repo_setting(s, "a/one"), (False, "/x"))
    self.assertEqual(repo_setting(s, "a/two"), (True, None))
    self.assertEqual(repo_setting(s, "a/three"), (True, "/y"))
    self.assertEqual(repo_setting(s, "a/four"), (False, None))
    self.assertEqual(repo_setting(s, "a/five"), (False, None))
    self.assertEqual(repo_setting({}, "a/one"), (False, None))

def test_github_repository_is_honoured_with_a_token(self): ...
def test_github_repository_without_token_is_refused(self): ...     # code E_GITHUB_TOKEN, validation not ok
def test_scratch_repository_is_reported_not_enforced(self): ...    # the exact message above
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k "repo_setting or github_repository or scratch_repository"`
Expected: FAIL.

- [ ] **Step 3: Implement.** Add a commented example to `rig/config/open-factory.yaml`:

```yaml
# repositories:
#   owner/name:
#     github: true     # clone from github.com/owner/name; without this the repository is a local scratch one
```

- [ ] **Step 4: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK. If a test that lists every "Not enforced" line fails, add the scratch-repository line to its expected list and change nothing else.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/support.py plugin/open-factory/tests rig/config/open-factory.yaml
git commit -m "Report GitHub and scratch repositories in validate"
```

---

### Task 5: Apply clones GitHub repositories

**Files:**
- Modify: `plugin/open-factory/compile.py`, `plugin/open-factory/cli.py` (the `apply` command's output only)
- Test: `plugin/open-factory/tests/test_compile.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: `GitHub`, `RepoInfo`, `GitHubError`, `same_repo`, `FakeGitHub` (Task 2); `repos.origin_url`, `clone`, `fetch` (Task 3); `support.repo_setting` (Task 4).
- Produces:
  - `compile.apply(..., github=None)` and `_apply(..., github)`. When `github` is None and at least one repository is GitHub, a `GitHub()` is made; otherwise none is made and no `gh` or network call happens.
  - `Compiled.github: dict[str, dict] = field(default_factory=dict)`, keyed by `owner/name`, each `{"default_branch": str, "protection": "protected" | "unprotected" | "unknown", "cloned": bool}` (`cloned` is true when this apply made the clone, false when it fetched). Written to `compiled.json`; an older `compiled.json` without the key loads as `{}`.
  - `ApplyRefused` codes: `repo_conflict` and `repo_unreachable`.
  - `tests/helpers.apply_tree(test, root, settings=None, allow_unenforced=False, github=None, environ=None)` passes `github` and `environ` through to `compile.apply`.

Behaviour for each repository the factory names that is GitHub, deferred or not (spec 6.10.2), at its configured path or the default `workspaces_root/repos/<owner>/<name>`:
1. No repository at the path: `repos.clone(github.clone_url(key), path)`.
2. A repository whose `origin_url` satisfies `same_repo(url, key)` or equals `github.clone_url(key)`: `repos.fetch(path)`.
3. Anything else at the path: raise `ApplyRefused("repo_conflict", "<path> already holds a repository that is not a clone of <key>. Move or delete it, then apply again.")`. Nothing is deleted.
4. Then `github.repo_info(key)` and store the result.

A `RepoError` or `GitHubError` in steps 1, 2 or 4 raises `ApplyRefused("repo_unreachable", "<key>: <the error's message>")`. Repositories that are not GitHub go through `repos.ensure_repo` exactly as today. This happens where `ensure_repo` is called now, before `compiled.json` is written.

`hermes factory apply` prints, after its existing output, one line per GitHub repository:
- `Cloned <key>, default branch <b>, <P>.` or `Fetched <key>, default branch <b>, <P>.` where `<P>` is `protected`, `not protected` or `protection could not be checked`.
- For `unprotected`: `Warning: <key>'s default branch <b> is not protected: anything holding the token can push to it.`
- For `unknown`: `Warning: could not check whether <key>'s default branch <b> is protected (the token may not be allowed to read that).`
- Once, when `token_kind()` is `classic`: `Warning: GH_TOKEN does not look like a fine-grained token. Use one scoped to this repository with contents and pull-request write only.`

- [ ] **Step 1: Write the failing tests** (a local bare repository stands in for the remote through `FakeGitHub.remotes`; pass `environ={"GH_TOKEN": "github_pat_x"}` where apply takes it):

```python
def test_apply_clones_a_github_repository(self): ...
    # the path holds a clone whose origin is the remote; compiled.github[key] ==
    # {"default_branch": "main", "protection": "protected", "cloned": True}; compiled.json holds the same
def test_apply_again_fetches_and_sees_new_commits(self): ...       # "cloned" is False; origin/main matches the remote
def test_apply_refuses_a_scratch_repository_in_the_way(self): ...  # ensure_repo(path) first -> ApplyRefused "repo_conflict"; path untouched
def test_apply_clones_a_deferred_github_repository(self): ...
def test_apply_reports_unreachable(self): ...                      # FakeGitHub.fail["repo_info"] -> ApplyRefused "repo_unreachable"
def test_scratch_factory_makes_no_github_calls(self): ...          # github=FakeGitHub(); after apply, github.calls == []
def test_old_compiled_json_loads_without_github(self): ...         # remove the key from compiled.json; load_compiled(...).github == {}
def test_compiled_json_never_holds_the_token(self): ...            # "github_pat_x" not in compiled.json's text
def test_remove_leaves_the_clone_in_place(self): ...               # compile.remove(slug, ...); the clone's .git still exists
```

and in `tests/test_cli.py`, for the `apply` command: one test per line above (cloned/protected, unprotected warning, unknown warning, classic-token warning printed once for two repositories).

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k "test_compile or test_cli"`
Expected: FAIL on the new tests only.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/compile.py plugin/open-factory/cli.py plugin/open-factory/tests
git commit -m "Clone GitHub repositories at apply"
```

---

### Task 6: A run starts from the current default branch and records where it started

**Files:**
- Modify: `plugin/open-factory/store.py`, `plugin/open-factory/runtime.py`, `plugin/open-factory/prompts.py`
- Test: `plugin/open-factory/tests/test_store.py`, `plugin/open-factory/tests/test_runtime_start.py`

**Interfaces:**
- Consumes: `Compiled.github` (Task 5); `repos.fetch`, `default_branch`, `rev`, `add_worktree(start=)` (Task 3).
- Produces:
  - Schema version 5, appended to `SCHEMAS`:

```sql
CREATE TABLE IF NOT EXISTS publishes (
  id INTEGER PRIMARY KEY, run_id TEXT, repo TEXT, path TEXT, worktree TEXT, branch TEXT, base TEXT,
  base_sha TEXT, state TEXT, url TEXT, error TEXT, dirty INTEGER DEFAULT 0, created_at REAL, updated_at REAL,
  UNIQUE (run_id, repo));
```

    `repo` is `owner/name`, `path` the clone, `worktree` the run's folder for it, `branch` is `factory/<run>`, `base` the default branch name at run start, `base_sha` the commit the branch started from. `state` is `open` while the run is going, then `pending`, then `opened`, `skipped` or `failed`.
  - `Runtime.__init__(self, store, board, settings, now=time.time, github=None)`, stored as `self.github` (None means "make a `GitHub()` when first needed"). `default_runtime()` is unchanged.
  - `RunError` code `fetch_failed`.
  - `prompts.GITHUB_NOTE` and `prompts.task_body(..., github: bool = False)`.

Behaviour in `start_run`, for each repository the run checks out (`compiled.checkout` plus `extra_repos`) whose key is in `compiled.github`, before the run's folder is made and before anything is stored:
1. `repos.fetch(path)`. On `RepoError`, raise `RunError("fetch_failed", "Could not fetch <key>, so the run was not started: <message>")`. Nothing is stored and no folder is left behind.
2. `base = repos.default_branch(path)`; `base_sha = repos.rev(path, "origin/" + base)`.
3. Its worktree is made with `repos.add_worktree(path, dest, "factory/<run>", start="origin/" + base)`.
4. In the transaction that inserts the run, insert one `publishes` row per such repository with `state="open"`.

Other repositories get their worktree as today, and a factory with no GitHub repository makes no fetch. This applies to every way a run starts, including `worker=` and `automation=`.

`prompts.GITHUB_NOTE`, exact text:

```
This run works in a clone of a GitHub repository. Commit your work on the current branch. Do not push and do not open a pull request: the factory pushes the branch and opens the pull request when the run finishes.
```

`task_body` adds a `## Repository` section with that text straight after the `## Request` section when `github` is true. The runtime passes `github=True` for every task of a run that has at least one `publishes` row.

- [ ] **Step 1: Write the failing tests**

```python
# test_store.py
def test_version_4_db_upgrades_to_5_keeping_rows(self): ...   # build a v4 db with one run; open Store; user_version == 5; run still there; publishes exists

# test_runtime_start.py  (FakeGitHub + local bare remote, applied through apply_tree(..., github=...))
def test_github_run_branches_from_origin_default_and_records_base(self): ...
    # add a commit to the remote AFTER apply; start_run; the worktree's HEAD == that new commit;
    # one publishes row: state "open", base "main", base_sha == that commit, branch "factory/<run>"
def test_run_follows_a_renamed_default_branch(self): ...       # rename main -> trunk in the remote after apply; row base == "trunk"
def test_fetch_failure_refuses_the_run_and_stores_nothing(self): ...
    # delete the remote; start_run raises RunError code "fetch_failed"; no rows in runs or publishes; no runs/<id> folder
def test_scratch_run_has_no_publish_rows_and_no_fetch(self): ...
def test_worker_run_and_automation_run_also_get_rows(self): ...
def test_task_body_has_the_repository_note_only_for_github_runs(self): ...   # first task's body contains GITHUB_NOTE / does not
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k "test_store or test_runtime_start"`
Expected: FAIL on the new tests only.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/store.py plugin/open-factory/runtime.py plugin/open-factory/prompts.py plugin/open-factory/tests
git commit -m "Start GitHub runs from the current default branch and record where they started"
```

---

### Task 7: A finished run is published

**Files:**
- Create: `plugin/open-factory/publish.py`
- Modify: `plugin/open-factory/runtime.py`
- Test: `plugin/open-factory/tests/test_publish.py`

**Interfaces:**
- Consumes: the `publishes` table and `Runtime.github` (Task 6); `GitHub.find_pr`, `create_pr`, `redact`, `GitHubError` (Task 2); `repos.commits_since`, `dirty`, `push` (Task 3); `board.comment(board, task_id, text)`.
- Produces:

```python
# publish.py
TITLE_LIMIT = 72
def pr_title(request: str, run_id: str) -> str
def pr_body(*, request: str, run_id: str, factory: str, summary: str | None, dirty: bool) -> str
def publish_run(store, board, github, run_id: str, *, now: Callable[[], float], retry_failed: bool = False) -> list[dict]
    # one dict per row it handled: {"repo", "state", "url", "error", "dirty"}

# runtime.py
def publish(self, run_id: str, *, retry_failed: bool = False) -> list[dict]   # never raises: a failure is logged, [] returned
```

`pr_title`: the first non-blank line of the request, stripped; if longer than 72 characters, the first 71 followed by `…`; if the request has no non-blank line, `Open Factory run <run>`.

`pr_body`, exact shape (the Summary section is left out when `summary` is empty or None; the last paragraph only when `dirty`):

```
<request>

## Summary

<summary>

---
Opened by open-factory. Factory: <factory>. Run: <run>.

Uncommitted changes were left in the run's worktree and are not part of this pull request.
```

Marking rows pending: in both places where `runtime.py` sets a run's status to `done` (`_record_completion` and `_resume`), the same transaction runs `UPDATE publishes SET state='pending', updated_at=? WHERE run_id=? AND state='open'`. A cancelled run's rows stay `open` and are never published.

Calling it: `task_completed` and `resume` call `self.publish(run_id)` straight after their existing `self.queue_scores(run_id)` call. `reconcile` also calls `self.publish(run_id)` for every run that has a `pending` row, each in its own `try` so one failure does not stop the rest.

`publish_run` handles the run's rows in state `pending`, and also `failed` when `retry_failed`. For each, with no transaction open during `git` or `gh` calls:
1. `n = repos.commits_since(path, base_sha, branch)`; `d = repos.dirty(worktree)` (a worktree that no longer exists counts as not dirty).
2. `n == 0` and not `d`: state `skipped`.
3. `n == 0` and `d`: state `failed`, error `work was left uncommitted in <worktree>`.
4. Otherwise `repos.push(path, branch)`, then `url = github.find_pr(repo, branch)`; if None, `github.create_pr(repo, branch=branch, base=base, title=..., body=...)`. If `create_pr` raises, call `find_pr` once more and use its URL if there is one; otherwise the row fails. State `opened` with the URL.
5. Any `RepoError` or `GitHubError`: state `failed`, error is the redacted message. The loop continues with the next row.
6. In one transaction: update the row (`state`, `url`, `error`, `dirty`, `updated_at`) and write an event `pr_opened`, `pr_skipped` or `pr_failed` with `repo` and `url` or `error`. Events are written only when the row's state or URL changed.
7. For a row that just became `opened`: `board.comment(run board, final task, "Pull request: <url>")`. The final task is the `task` of the run's `run_done` event; when that is missing, the newest assignment's task. A `BoardError` here is logged and does not change the row.

The summary for the body is the `summary` of the run's `run_done` event.

- [ ] **Step 1: Write the failing tests** in `tests/test_publish.py`. A shared helper applies a one-worker factory against a local bare remote with `FakeGitHub`, starts a run, optionally commits a file in the run's worktree, and completes the final task so the run is `done`.

```python
def test_title_rules(self):
    self.assertEqual(pr_title("Fix the login page\nmore", "r1"), "Fix the login page")
    self.assertEqual(pr_title("\n\n  Fix it  \n", "r1"), "Fix it")
    self.assertEqual(pr_title("", "r1"), "Open Factory run r1")
    long = "x" * 100
    self.assertEqual(len(pr_title(long, "r1")), 72)
    self.assertTrue(pr_title(long, "r1").endswith("…"))

def test_body_shapes(self): ...                 # with and without summary; with and without the dirty paragraph; always names factory and run

def test_done_run_with_commits_opens_a_pull_request(self): ...
    # row state "opened", url set; remote has refs/heads/factory/<run>; remote main unchanged;
    # event pr_opened; FakeBoard final task has the comment "Pull request: <url>"; create_pr called with base "main"
def test_done_run_without_changes_is_skipped(self): ...        # state "skipped"; no push; github.calls has no create_pr
def test_uncommitted_only_fails_and_keeps_the_worktree(self): ...
    # state "failed", error "work was left uncommitted in <worktree>"; the file is still there;
    # then commit it and publish(run, retry_failed=True) -> "opened"
def test_commits_plus_uncommitted_opens_and_says_so(self): ...  # row dirty == 1; body passed to create_pr contains the dirty paragraph
def test_existing_pull_request_is_recorded_not_duplicated(self): ...   # FakeGitHub.prs preset -> state "opened" with that URL; no create_pr call
def test_create_refused_because_it_exists_is_resolved(self): ...       # exists_on_create=True -> "opened" with the stored URL
def test_push_failure_is_failed_redacted_and_retryable(self): ...
    # make the push fail (remote's factory/<run> moved to an unrelated commit); run stays "done"; state "failed";
    # then FakeGitHub.fail["find_pr"] = "denied github_pat_x": error contains "***" and not "github_pat_x";
    # clear the failures and publish(run, retry_failed=True) -> "opened"
def test_publish_twice_changes_nothing(self): ...               # second call: same row, one pr_opened event, one board comment
def test_publish_without_retry_leaves_failed_rows_alone(self): ...
def test_resume_to_done_publishes_without_a_summary(self): ...  # body has no "## Summary"
def test_cancelled_run_is_never_published(self): ...            # rows stay "open"; publish returns []
def test_reconcile_publishes_pending_rows(self): ...            # set a row back to "pending" by hand; reconcile(); "opened"
def test_publish_never_raises(self): ...                        # FakeGitHub whose find_pr raises RuntimeError -> Runtime.publish returns [] and logs
def test_two_repositories_one_fails_one_opens(self): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k test_publish`
Expected: FAIL, `No module named 'publish'`.

- [ ] **Step 3: Implement `publish.py` and the `runtime.py` changes.**

- [ ] **Step 4: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/publish.py plugin/open-factory/runtime.py plugin/open-factory/tests/test_publish.py
git commit -m "Push the run's branch and open a pull request when a run finishes"
```

---

### Task 8: `status` shows the pull request, and `publish` retries it

**Files:**
- Modify: `plugin/open-factory/runtime.py` (`_describe`), `plugin/open-factory/cli.py`, `plugin/open-factory/plugin.yaml`, `rig/checks/05-cron-script.sh`
- Test: `plugin/open-factory/tests/test_cli.py`, `plugin/open-factory/tests/test_runtime_control.py`

**Interfaces:**
- Consumes: `Runtime.publish` (Task 7).
- Produces:
  - `describe()` dicts gain `"pull_requests": [{"repo", "state", "url", "error", "dirty"}]`, ordered by repository, empty for a run with no rows. Included with and without `run_id`.
  - `hermes factory status <run>` adds, after the `Status:` line, one line per row:
    - `opened`: `Pull request: <url>`, with ` (uncommitted changes were left in the worktree)` appended when dirty.
    - `failed`: `Pull request: failed: <error>. Retry with: hermes factory publish <run>`
    - `skipped`: `No changes in <repo>`
    - `pending`: `Pull request: pending for <repo>`
    - `open`: nothing.
  - `hermes factory publish <run>`: calls `runtime.publish(run, retry_failed=True)`, then prints the same lines for that run. Exit 0 when no row is `failed` afterwards, 1 when one is, 2 for an unknown run (message on stderr, as `status` does). For a run with no rows it prints `Run <run> has no GitHub repositories.` and exits 0. For a run that is not `done` it prints `Run <run> is <status>; it is published when it finishes.` and exits 1.
  - `VERSION = "0.5.0"` in `cli.py`, `version: 0.5.0` in `plugin.yaml`, and `rig/checks/05-cron-script.sh` expects `open-factory 0.5.0`.

- [ ] **Step 1: Write the failing tests**

```python
def test_describe_lists_pull_requests(self): ...
def test_status_lines_for_each_state(self): ...          # the four exact lines above
def test_publish_command_retries_and_exits_0(self): ...
def test_publish_command_exits_1_when_still_failing(self): ...
def test_publish_command_unknown_run_exits_2(self): ...
def test_publish_command_on_scratch_run(self): ...
def test_publish_command_on_running_run_exits_1(self): ...
def test_version_is_0_5_0(self): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests -k "test_cli or test_runtime_control"`
Expected: FAIL on the new tests, and on any existing test that expects `0.4.0` (update that expectation).

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite, then the rig check**

Run: `docker compose --profile tests run --rm tests`
Expected: OK.
Run: `docker compose restart hermes && sh rig/checks/05-cron-script.sh`
Expected: `RESULT: yes`.

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory rig/checks/05-cron-script.sh
git commit -m "Show pull requests in status, add the publish command, and move to 0.5.0"
```

---

### Task 9: End-to-end proof and documentation

**Files:**
- Create: `rig/e2e/08-github.sh`, `factories/local/github-demo/` (a `factory.yaml`, one worker, no blueprint needed beyond what `factories/local/cron-demo` shows)
- Modify: `rig/e2e/README.md`, `README.md`, `docs/rig-findings.md`, `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md`

**Interfaces:**
- Consumes: everything above; `OF_E2E_REPO` and `GH_TOKEN` from Task 1; `rig/e2e/lib.sh` (`forget_board`, `started`, `finish`).

- [ ] **Step 1: Write the demo factory.** `factories/local/github-demo/factory.yaml` cannot name the owner's repository (it is not known here), so the script in Step 2 writes a copy with `repositories` set from `OF_E2E_REPO` into a temporary folder under `/workspaces` inside the container, and applies that. The worker's instructions: create or update the file `open-factory-e2e.txt` in the repository with the request's text as its content, commit it, then finish.

- [ ] **Step 2: Write `rig/e2e/08-github.sh`** in the style of `rig/e2e/07-cron.sh`.
  - If `GH_TOKEN` or `OF_E2E_REPO` is unset inside the container: print `RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)` and exit 0.
  - Otherwise: save a copy of `/opt/data/open-factory/settings.yaml` inside the container (the copy `config-init` makes at every start), add `<OF_E2E_REPO>: {github: true}` under `repositories` in it, and restore the saved copy in cleanup (do not edit `rig/config/open-factory.yaml`). Apply the demo factory, start a run, wait for it to be `done`, and read the pull request's address from `hermes factory status <run>`.
  - Pass when: the address is printed; `gh pr view <address> --json headRefName,baseRefName,state` shows head `factory/<run>`, the default branch as base, and state `OPEN`; `hermes factory publish <run>` exits 0 and prints the same address.
  - Cleanup, always, pass or fail: `gh pr close <address> --delete-branch`, `hermes factory remove`, `forget_board`, remove the clone under `/workspaces/repos`, remove the temporary files. Print what is left if anything is.
  - Last line: `RESULT: pass` or `RESULT: fail`.

- [ ] **Step 3: Run it and the earlier scripts**

Run: `sh rig/e2e/08-github.sh`
Expected: `RESULT: pass`, and on GitHub the test repository has no open pull request or `factory/` branch left by the script.
Run: `sh rig/e2e/01-linear.sh && sh rig/e2e/07-cron.sh && sh rig/verify.sh`
Expected: `RESULT: pass` twice and `all checks passed`.

- [ ] **Step 4: Update the documents**

- `README.md`:
  - A new "Real repositories" section after "Run a factory": creating the fine-grained token (one repository; contents and pull requests, read and write), `GH_TOKEN` in `.env`, the `repositories` entry in `rig/config/open-factory.yaml`, rebuilding (`docker compose up -d --build`), what apply prints and its three warnings, that each run starts from the current default branch and is refused if the fetch fails, what happens when a run finishes (pushed branch, pull request, skipped when nothing was committed, uncommitted work never committed for the worker), the `status` lines, and `hermes factory publish <run>`.
  - Rewrite the "Where runs work" paragraph: scratch repositories remain the default, and it no longer says nothing is ever cloned or pushed.
  - Rewrite "Approvals and what not to put in here": the container may now hold one credential; a worker can do anything that token can do, so the token's scope and the default branch's protection are the real limits; listing a private repository is the owner's decision.
  - An upgrade note: rebuild the image and restart so long-running processes load 0.5.0.
- `docs/rig-findings.md`: an "End-to-end: real repositories" entry with the script's result and anything observed about `gh` that differed from Task 2's assumptions.
- `rig/e2e/README.md`: a row for 08 and its two environment variables.
- `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md`: beside the statement that "open a pull request" means "commit locally", and beside the statement that the container holds no credentials, add one line each: `Changed on 2026-12-13 for repositories marked github: true; see 2026-12-13-real-repositories-design.md.`

- [ ] **Step 5: Commit**

```bash
git add rig/e2e factories/local/github-demo README.md docs
git commit -m "Prove real repositories end to end and document them"
```
