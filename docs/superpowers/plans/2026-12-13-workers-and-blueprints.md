# Workers and Blueprints Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `hermes factory apply` turns a validated factory into Hermes profiles and a board, and `hermes factory run` moves a request through the factory's blueprint (stages, transitions, nested scopes, human gates), with `status`, `answer`, `resume` and `cancel` to follow and steer it.

**Architecture:** A pure blueprint engine decides what happens next from a stack of scopes. A runtime layer records every run in one shared SQLite store and asks Hermes's task board to do the work through the `hermes kanban` command line, never through Hermes internals. Workers drive a run with four plugin tools; two board hooks and a periodic reconcile keep the store and the board in step.

**Tech Stack:** Python 3.14 in the pinned Hermes image: standard library (`sqlite3`, `subprocess`, `fcntl`), `ruamel.yaml`, and the plugin modules from step 1. `git` 2.47 in the image. `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md` (the design), sections 7, 8 and 10. "Rule n" below means design section 8, execution rule n. `docs/rig-findings.md` records how Hermes v1.0.3 behaves; "finding n" means its section n. Read both before starting. Blueprint semantics are Open Factory Spec `SPEC.md` §5.3 at commit `a2e08ab586c0c962b19a74cec89781c8bd6f88fa`.

**Scope:** The design's step 2. Scorers (step 3) and cron automations (step 4) get their own plans. This plan does build the "start a run at a stage" entry (rule 10) because the engine owns it, but nothing schedules it yet.

## Global Constraints

- Everything in the step 1 plan's Global Constraints still holds: the pinned image, the local model, `127.0.0.1:9121`, no contact with the owner's other Hermes project, nothing installed on the Mac, secrets only in `.env`.
- Plugin Python imports only: standard library, `jsonschema`, `referencing`, `ruamel.yaml`, and documented Hermes plugin APIs. No `import yaml`. No Hermes private modules (for example `hermes_cli.kanban_db`, `tools.kanban_tools`).
- The board is reached only by running `hermes kanban …` and `hermes profile …` as subprocesses, and only from `board.py`. Git is run only from `repos.py`.
- No domain assumptions in plugin code: no hardcoded worker, stage, gate or factory names.
- One shared store at `$OPEN_FACTORY_HOME/runs.db` (default `/opt/data/open-factory/runs.db`). Several processes write it at once (finding 3, finding 9); every write is inside a `BEGIN IMMEDIATE` transaction.
- Hook callbacks and tool handlers never raise. Hooks fire in whichever process commits the change, including the plugin's own `hermes kanban` subprocesses (finding 9), so they must not assume which process they are in.
- Store first, board second: commit the store change, then touch the board. Every task the plugin creates carries an `--idempotency-key`, so a repeat after a crash creates nothing new.
- Successor tasks are created only after the task before them is `done` on the board (rule 8).
- Tests use `unittest` and run with `docker compose --profile tests run --rm tests` (no network, no Hermes gateway). Unit tests never call the real `hermes` command; they use the fake board from Task 1.
- Profile names are `of-<factory slug>-<worker slug>` and the board slug is `of-<factory slug>`, using `resolve.slug`.

## Review Focus

Conditions the design implies but does not spell out. Each has a test in the task named.

1. A worker finishes its task on the board without calling `factory_advance` (the likely failure with a local model): the same stage is queued again with a note, at most twice, then the run is paused and says why (Task 6).
2. A person answers a gate in the web UI (comment, then unblock) instead of with `hermes factory answer`: the answer is still recorded, from the comments (Task 7).
3. `apply` would overwrite a Hermes profile it did not create (a user's own profile whose name happens to match): refused, nothing written (Task 4).
4. The completion hook is delivered twice, or reconcile and the hook both see the same finished task: exactly one successor task is created (Task 6).
5. A worker calls a factory tool for a run that was cancelled or paused, or from a task that is not the run's active one: the call is rejected with a message telling it to stop, and nothing changes (Tasks 6, 9).

## File Structure

```text
plugin/open-factory/
  paths.py       where things live: plugin home, Hermes root, store, compiled factories, workspaces
  board.py       the only module that runs `hermes kanban` / `hermes profile`
  repos.py       the only module that runs git: scratch repositories and per-run worktrees
  store.py       SQLite run store: connection, schema, transactions
  engine.py      pure blueprint state machine over a stack of frames
  compile.py     apply / list / remove: factory -> profiles, board, compiled copy
  runtime.py     runs: start, advance, gates, hand-offs, completion, pause, reconcile
  prompts.py     every piece of text a worker reads: task bodies, tool instructions, system-prompt section
  tools.py       tool schemas and thin handlers over runtime
  hooks.py       hook callbacks and the reconcile trigger
  cli.py         new subcommands (modify)
  __init__.py    register tools, hooks, system-prompt section, /factory (modify)
  tests/         one test module per new module; helpers.py gains FakeBoard and apply_example
rig/e2e/         end-to-end scripts run from the Mac against the live rig
docs/rig-findings.md   gains the end-to-end results
README.md              gains apply / run / status / answer
```

The design puts a factory's compiled copy at `/opt/data/open-factory/<factory>/`. This plan uses `/opt/data/open-factory/factories/<slug>/` so a factory can never collide with `settings.yaml` or `runs.db`.

## Shared vocabulary

Used by every task. Read once.

- **Run.** One request moving through one factory. Id `r` plus 8 hex characters. Status: `running`, `waiting` (a gate is open), `paused`, `done`, `cancelled`.
- **Frame.** One scope on the run's stack: which scope, which worker drives it, which stage it is at (`start` before the first stage), and a phase: `work` (the stage is being done) or `route` (an outgoing edge must be chosen).
- **Assignment.** One unit of board work for one worker: `work` (do a stage), `route` (choose an edge), `single` (a factory without a blueprint), `spawn` (a child started with `factory_spawn`). States: `pending` (no board task yet), `active`, `gated`, `handed_off` (the worker recorded its advance and must now complete the task), `finished`, `abandoned`.
- **Visit.** One execution of one stage, with its outputs. A stage visited three times in a loop has three visits.
- **Same worker continues inline.** After any transition, if the next assignment is for the same worker as the calling task, the tool returns the next instructions and the worker carries on in the same session. Otherwise the calling task completes and a new task is queued for the other worker. This covers rule 2 and is applied uniformly, including to a non-driving worker that is handed two stages in a row.

---

### Task 1: Paths, the board adapter and git helpers

**Files:**
- Create: `plugin/open-factory/paths.py`, `plugin/open-factory/board.py`, `plugin/open-factory/repos.py`
- Modify: `plugin/open-factory/support.py` (use `paths.home()`), `plugin/open-factory/tests/helpers.py`
- Test: `plugin/open-factory/tests/test_board.py`, `plugin/open-factory/tests/test_repos.py`

**Interfaces:**
- Consumes: `support.load_settings`.
- Produces:

```python
# paths.py
def home() -> Path                 # $OPEN_FACTORY_HOME, default /opt/data/open-factory
def hermes_root() -> Path          # $OPEN_FACTORY_HERMES_ROOT, default home().parent
def db_path() -> Path              # home() / "runs.db"
def factories_dir() -> Path        # home() / "factories"
def workspaces_root(settings: dict) -> Path   # settings["workspaces_root"], default /workspaces

# board.py
class BoardError(Exception): ...   # message ends with the last 300 characters of stderr
@dataclass
class Comment:  author: str; body: str; created_at: int
@dataclass
class TaskInfo: id: str; status: str; assignee: str | None; summary: str | None; comments: list[Comment]
Runner = Callable[[list[str], str | None], tuple[int, str, str]]   # (argv, stdin) -> (rc, stdout, stderr)
class Board:
    def __init__(self, run: Runner | None = None)       # default runner: subprocess, timeout 180 s, environment unchanged
    def ensure_board(self, slug: str, name: str) -> None
    def remove_board(self, slug: str) -> None
    def create_task(self, board: str, *, title: str, body: str, assignee: str, workdir: str,
                    key: str, parent: str | None = None) -> str            # returns the task id
    def show(self, board: str, task_id: str) -> TaskInfo
    def comment(self, board: str, task_id: str, text: str) -> None
    def block(self, board: str, task_id: str, reason: str) -> None
    def unblock(self, board: str, task_id: str) -> None
    def archive(self, board: str, task_ids: list[str]) -> None
    def link(self, board: str, parent: str, child: str) -> None
    def delete_profile(self, name: str) -> None

# repos.py
class RepoError(Exception): ...
def ensure_repo(path: Path) -> bool            # True when it had to be created
def add_worktree(repo: Path, dest: Path, branch: str) -> None

# tests/helpers.py
class FakeBoard:    # same methods as Board; no subprocess
    tasks: dict[str, dict]        # id -> {"board","title","body","assignee","workdir","key","parent","status","summary","comments"}
    calls: list[tuple]            # ("create_task", ...), ("block", board, id, reason), ... in order
    def finish(self, task_id: str, summary: str = "") -> None     # test helper: mark done
    def human_comment(self, task_id: str, text: str, at: int) -> None
```

Exact commands (finding 9 proved each of these from inside a worker):

| Method | Command |
|---|---|
| `ensure_board` | `hermes kanban boards create <slug> --name <name>`; a non-zero exit is fine when `hermes kanban boards list` then shows the slug, else `BoardError` |
| `remove_board` | `hermes kanban boards rm <slug>` (archives; never `--delete`) |
| `create_task` | `hermes kanban --board <b> create <title> --body-file - --assignee <a> --workspace dir:<workdir> --idempotency-key <key> --created-by open-factory --json` plus `--parent <p>` when given; body on stdin; id is `["id"]` of the JSON |
| `show` | `hermes kanban --board <b> show <id> --json`; status from `["task"]["status"]`, summary from `["latest_summary"]`, comments from `["comments"]` |
| `comment` | `hermes kanban --board <b> comment <id> --author open-factory <text>` |
| `block` | `hermes kanban --board <b> block <id> --kind needs_input <reason>` |
| `unblock` | `hermes kanban --board <b> unblock <id>` |
| `archive` | `hermes kanban --board <b> archive <ids…>` |
| `link` | `hermes kanban --board <b> link <parent> <child>` |
| `delete_profile` | `hermes profile delete -y <name>` (finding 1: never `rm -rf`) |

`FakeBoard.create_task` returns the existing id when the `key` was used before, like the real flag. Its ids are `t1`, `t2`, … A task created with a `parent` that is not `done` has status `todo`, else `ready`.

`repos.ensure_repo` creates a missing repository with `git init -b main <path>` and one empty commit made with `-c user.name=open-factory -c user.email=open-factory@localhost`. `add_worktree` runs `git -C <repo> worktree add -b <branch> <dest>`; when the branch already exists it runs the same without `-b`, and when `dest` already is a worktree it does nothing.

- [ ] **Step 1: Write the failing tests**

`test_board.py` drives `Board` with a recording runner:
- `test_create_task_command_and_id`: runner returns `(0, '{"id": "t_ab12"}', "")`; assert the returned id and that argv equals the table row exactly, with `--parent` present only when given, and stdin equal to the body.
- `test_show_parses_task`: runner returns the JSON shape recorded in finding 9; assert `status`, `summary` (from `latest_summary`) and one `Comment("default", "Gate answer: teal.", 1797183515)`.
- `test_nonzero_exit_raises_with_stderr_tail`: `(1, "", "boom")` makes `comment` raise `BoardError` whose message contains `boom`.
- `test_ensure_board_tolerates_existing`: `create` returns 1, `boards list` output contains the slug: no error. Slug absent from the listing: `BoardError`.
- `test_fakeboard_idempotency_and_parent_status`: same key twice gives one task; a child of an unfinished parent is `todo` and becomes `ready` after `finish(parent)`.

`test_repos.py` (real git, temporary folders):
- `test_ensure_repo_creates_main_with_one_commit`: returns `True` first, `False` the second time; `git rev-list --count main` is 1.
- `test_add_worktree_creates_branch_and_is_repeatable`: after two calls with the same arguments, `dest` exists and `git -C dest branch --show-current` prints the branch.

- [ ] **Step 2: Run the tests and watch them fail**

Run: `docker compose --profile tests run --rm tests 2>&1 | tail -15`
Expected: errors importing `board` and `repos`.

- [ ] **Step 3: Implement `paths.py`, `board.py`, `repos.py`, `FakeBoard`**; change `support.load_settings` to use `paths.home()`.

- [ ] **Step 4: Run the tests**

Run: `docker compose --profile tests run --rm tests 2>&1 | tail -5`
Expected: `OK`, 138 tests or more (131 before this task).

- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory/paths.py plugin/open-factory/board.py plugin/open-factory/repos.py plugin/open-factory/support.py plugin/open-factory/tests
git commit -m "Add the board adapter, git helpers and plugin paths"
```

---

### Task 2: The run store

**Files:**
- Create: `plugin/open-factory/store.py`
- Test: `plugin/open-factory/tests/test_store.py`

**Interfaces:**
- Consumes: `paths.db_path`.
- Produces:

```python
class Store:
    def __init__(self, path: Path | None = None)    # default paths.db_path(); creates the folder and the schema
    def tx(self)                                     # context manager -> sqlite3.Connection; BEGIN IMMEDIATE, commit on exit, rollback on exception
def insert(c, table: str, **fields) -> int           # returns lastrowid
def update(c, table: str, row_id, **fields) -> None  # by primary key `id`
def one(c, sql: str, *params) -> sqlite3.Row | None
def rows(c, sql: str, *params) -> list[sqlite3.Row]
def event(c, run_id: str, kind: str, **detail) -> None   # appends to `events`; detail stored as JSON
```

Connection settings: `journal_mode=WAL`, `busy_timeout=30000`, `foreign_keys=ON`, `isolation_level=None`, `row_factory=sqlite3.Row`. A new connection per `tx()`. `PRAGMA user_version` is 1.

Schema (all `TEXT` unless noted; times are `REAL` Unix seconds):

| Table | Columns |
|---|---|
| `runs` | `id` PK, `factory`, `board`, `request`, `status`, `entry_stage` NULL, `workdir`, `frames` (JSON), `pause_reason` NULL, `created_at`, `updated_at` |
| `assignments` | `id` INTEGER PK AUTOINCREMENT, `run_id`, `kind`, `worker`, `scope`, `stage`, `attempt` INTEGER default 1, `state`, `task_id` NULL UNIQUE, `after_task` NULL, `note` NULL, `final` INTEGER default 0, `created_at` |
| `visits` | `id` INTEGER PK, `run_id`, `assignment_id` INTEGER, `scope`, `stage`, `worker`, `state` (`open`/`done`), `outputs` NULL, `draft_outputs` NULL, `draft_to` NULL, `draft_reason` NULL, `chosen_to` NULL, `reason` NULL, `started_at`, `ended_at` NULL |
| `gates` | `id` INTEGER PK, `run_id`, `visit_id` INTEGER, `name`, `state` (`open`/`answered`/`skipped`), `holds` INTEGER NULL, `holds_reason` NULL, `question` NULL, `answer` NULL, `opened_at` NULL, `answered_at` NULL |
| `events` | `id` INTEGER PK, `run_id`, `at`, `kind`, `detail` (JSON) |

`final = 1` marks the assignment whose completion ends the run.

- [ ] **Step 1: Write the failing tests** in `test_store.py`
- `test_schema_is_created_once`: two `Store(path)` on one file; `user_version` is 1; the five tables exist.
- `test_tx_rolls_back_on_exception`: an insert inside a `tx()` that raises leaves the table empty.
- `test_insert_update_one_rows_event`: round trip one run and one event; `event` detail reads back as the same dict.
- `test_two_processes_write_without_locking_errors`: two `multiprocessing.Process` workers each do 200 `event` inserts in separate transactions on the same file; both exit 0 and the table has 400 rows.

- [ ] **Step 2: Run** `docker compose --profile tests run --rm tests 2>&1 | tail -15` — Expected: import error for `store`.
- [ ] **Step 3: Implement `store.py`.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory/store.py plugin/open-factory/tests/test_store.py && git commit -m "Add the shared run store"`

---

### Task 3: The blueprint engine

**Files:**
- Create: `plugin/open-factory/engine.py`
- Test: `plugin/open-factory/tests/test_engine.py`

**Interfaces:**
- Consumes: `blueprint.Blueprint`, `blueprint.Stage`, `blueprint.Edge` (fields as in `blueprint.py`: a stage has `worker`, `scope`, `edges`, `start`, `children`; `start is not None` means it is a nested scope).
- Produces:

```python
class IllegalMove(Exception): ...
@dataclass(frozen=True)
class Frame:
    scope: str     # "" for the root scope, else the nested-scope stage's name
    driver: str    # the worker that drives this scope
    at: str        # "start", or the name of a stage in this scope
    phase: str     # "work" | "route"
@dataclass(frozen=True)
class Step:
    kind: str                   # "work" | "route" | "done"
    worker: str                 # who acts next; "" when done
    frames: tuple[Frame, ...]   # the new stack; () when done
    entered: tuple[str, ...]    # stages entered by this step, outermost first
    left: tuple[str, ...]       # nested scopes that reached end in this step, innermost first

def driver_of(bp: Blueprint, scope: str) -> str
def initial(bp: Blueprint, entry_stage: str | None = None) -> Step
def options(bp: Blueprint, frames: tuple[Frame, ...]) -> list[Edge]
def choose(bp: Blueprint, frames: tuple[Frame, ...], to: str) -> Step
def finish_work(bp: Blueprint, frames: tuple[Frame, ...]) -> Step
def to_json(frames: tuple[Frame, ...]) -> str
def from_json(text: str) -> tuple[Frame, ...]
```

No I/O, no store, no board. The rules:

1. `options` is the top frame's legal edges: the scope's `start` edges when `at == "start"`, else the stage's `edges`. A stage with no edges behaves as one unconditional edge to `end`.
2. `choose` raises `IllegalMove` unless `to` is the target of one of `options`. It then *enters* `to`.
3. Entering a leaf stage: top frame becomes `(at=stage, phase="work")`; the step is `work` for the stage's `worker`.
4. Entering a nested scope: the parent frame's `at` becomes the nested stage, and a frame `(scope=stage, driver=stage.worker, at="start", phase="route")` is pushed. Then rule 6 applies to the new frame.
5. Entering `end`: pop the frame. An empty stack is `done`. Otherwise the parent frame (already at the nested stage) gets `phase="route"` and rule 6 applies.
6. Automatic follow (rule 4 of the design): when a frame is in phase `route` and `options` is exactly one edge with `when is None`, that edge is taken at once with no worker involved. Otherwise the step is `route` for the frame's `driver`.
7. `finish_work` sets the top frame to `phase="route"` and applies rule 6.
8. `initial(bp)` starts with one frame `("", bp.worker, "start", "route")` and applies rule 6. `initial(bp, entry_stage)` starts with one frame for that stage's scope `(stage.scope, driver_of(stage.scope), "start", "route")` and enters the stage directly, without checking edges. When that frame later reaches `end` the stack is empty, so the run ends there and does not continue into the parent scope (rule 10). An unknown `entry_stage` raises `IllegalMove`.
9. A guard against a blueprint whose automatic edges loop forever: more than 1,000 automatic follows in one call raises `IllegalMove("blueprint loops without a decision")`.

- [ ] **Step 1: Write the failing tests** in `test_engine.py`. Build blueprints with `helpers.make_tree` plus `blueprint.parse_blueprint`, with workers `foreman`, `a`, `b`.
- `test_linear_auto_enters_first_stage`: `start.to: one`, `one -> two -> end`, all foreman. `initial` is `work` for `foreman` at `one`, `entered == ("one",)`. `finish_work` gives `work` at `two`; again gives `done` with `frames == ()`.
- `test_conditional_start_needs_a_route`: two `when` start edges: `initial` is `route` for `foreman`, `options` lists both in declared order; `choose` of the second enters it.
- `test_illegal_target_is_refused`: `choose(frames, "nowhere")` and `choose` of a stage in another scope raise `IllegalMove`.
- `test_child_stage_then_route_by_driver`: stage `x` staffed by `a` with two conditional edges: after `finish_work` the step is `route` for `foreman`, not `a`.
- `test_single_unconditional_edge_is_followed_without_a_route`: `x` (worker `a`) `to: y` (worker `b`): `finish_work` gives `work` for `b` at `y`.
- `test_nested_scope_descends_and_returns`: root stage `n` is a nested scope staffed by `a` with `start.to: n1`, `n1 -> end`, and `n -> last -> end`. Choosing `n` gives `work` for `a` at `n1` with two frames and `entered == ("n", "n1")`; `finish_work` gives `work` for `foreman` at `last`, one frame, `left == ("n",)`.
- `test_nested_scope_with_conditional_start_routes_to_its_driver`.
- `test_loop_revisits_a_stage`: `draft -> check`, `check -> draft | end`: draft, check, choose draft, check, choose end is `done`.
- `test_stage_without_edges_ends_its_scope`.
- `test_entry_at_stage_ends_at_its_scope`: entering at `n1` of the nested example ends `done` after `n1`, never reaching `last`.
- `test_unknown_entry_stage`.
- `test_frames_round_trip_json`.
- `test_every_example_blueprint_can_reach_done`: for each folder in `helpers.example_dirs()` with a blueprint, search breadth-first from `initial` (at a `work` step call `finish_work`; at a `route` step try every option), keeping a set of seen `frames`; `done` must be found before 2,000 distinct states.

- [ ] **Step 2: Run** the tests — Expected: import error for `engine`.
- [ ] **Step 3: Implement `engine.py`.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory/engine.py plugin/open-factory/tests/test_engine.py && git commit -m "Add the blueprint engine"`

---

### Task 4: `apply`, `list`, `remove`

**Files:**
- Create: `plugin/open-factory/compile.py`
- Modify: `plugin/open-factory/cli.py`, `plugin/open-factory/support.py`, `plugin/open-factory/validate.py` (pass `environ` through), `plugin/open-factory/tests/helpers.py`
- Test: `plugin/open-factory/tests/test_compile.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: `validate.validate_path`, `resolve.slug`, `resolve.ResolvedFactory`, `Board`, `Store`, `repos.ensure_repo`, `paths.*`.
- Produces:

```python
# support.py
def model_for(model: str | None, settings: dict) -> str | None   # model_map[model], else model_map["default"], else None

# compile.py
class ApplyRefused(Exception): ...        # .code: "E_ACTIVE_RUNS" | "E_PROFILE_EXISTS" | "E_ROOT_CONFIG"; str() is one plain sentence
@dataclass
class Compiled:
    slug: str; name: str; board: str; source: str; applied_at: float
    profiles: dict[str, str]              # worker name -> profile name
    models: dict[str, str]                # worker name -> model actually used
    repos: dict[str, str]                 # "owner/name" -> repository path
    checkout: list[str]                   # "owner/name" keys every run gets a worktree of
    skills: dict[str, list[str]]          # worker name -> skill names installed
    tree_dir: Path
    blueprint: Blueprint | None           # parsed from tree_dir on load, not stored
    resolved: ResolvedFactory             # likewise
def apply(path: Path, *, settings: dict, board, store: Store, allow_unenforced: bool = False,
          force: bool = False, environ: Mapping[str, str] | None = None) -> tuple[Validation, Compiled | None]
def load_compiled(slug: str, settings: dict | None = None) -> Compiled    # KeyError when not applied
def list_compiled() -> list[dict]                                         # each compiled.json, sorted by slug
def remove(slug: str, *, board, store: Store, force: bool = False) -> None  # KeyError when not applied; ApplyRefused E_ACTIVE_RUNS

# tests/helpers.py
def apply_tree(test, root: Path, settings: dict | None = None) -> tuple[Compiled, FakeBoard, Store, dict]
#   points OPEN_FACTORY_HOME and OPEN_FACTORY_HERMES_ROOT at fresh folders under test.tmp (restored on
#   cleanup), writes a small root config.yaml there, uses workspaces_root under test.tmp, applies, asserts
#   ok; the last item is the settings dict it used (model_map.default "local-model" unless given)
def run_cli(argv, settings_text=..., home: Path | None = None, board=None) -> tuple[int, str, str]
#   new arguments: `home` reuses one OPEN_FACTORY_HOME across calls (apply, then list); `board` replaces
#   the real Board through cli.BOARD_FACTORY
```

On-disk result of a successful `apply`:

```text
$OPEN_FACTORY_HOME/factories/<slug>/tree/          copy of the factory (regular files only; no dotfiles)
$OPEN_FACTORY_HOME/factories/<slug>/compiled.json  every Compiled field except tree_dir, blueprint, resolved
<hermes root>/profiles/<profile>/SOUL.md           the worker's Markdown body
<hermes root>/profiles/<profile>/config.yaml       see below
<hermes root>/profiles/<profile>/plugins/open-factory -> <hermes root>/plugins/open-factory   (symlink)
<hermes root>/profiles/<profile>/skills/<skill>/   copied skill folders
```

Order, and what each step refuses:

1. `validate_path(path, settings=…, allow_unenforced=…, environ=environ)`. Not ok: return `(validation, None)`; nothing is written. `apply` takes `environ: Mapping[str, str] | None = None` (the CLI passes `os.environ`) and hands it down to `support.classify` as a new keyword argument. With an `environ`, a declared secret whose name is set there is no longer reported, and the others get `"<label> secret(s) <names> are not set in this runtime's environment."` (design section 7). Without one (`validate`), the step 1 message stays. Secret values are never read or written.
2. Active runs (status `running`, `waiting` or `paused`) for this factory and not `force`: `ApplyRefused("E_ACTIVE_RUNS")`.
3. Read `<hermes root>/config.yaml`. Missing or not a mapping: `ApplyRefused("E_ROOT_CONFIG")`.
4. A profile folder that exists and is not listed in the previous `compiled.json` for this slug: `ApplyRefused("E_PROFILE_EXISTS")` naming it. Checked for every worker before anything is written.
5. Copy the tree to `tree.new`, then replace `tree` with it.
6. Write each profile. `config.yaml` is the whole root config (finding 1 proved a full copy works) with `model.default` set to `model_for(worker's model id, settings)` and `open-factory` present in `plugins.enabled`. `kanban.dispatch_profiles` is removed if present (design section 7). The worker's model id is `exec.model`, else `exec.harness["model"]`. Files are written with mode 600 for `config.yaml`.
7. Skills: copy each of `ResolvedWorker.skills` into the profile's `skills/<name>/`, replacing a folder of that name. Remove skill folders listed in the previous `compiled.json` for that worker and no longer wanted. Never touch other folders in `skills/`.
8. Delete profiles that the previous `compiled.json` listed and this one does not (`board.delete_profile`).
9. `board.ensure_board("of-<slug>", name)`.
10. Repositories: every `repositories` entry maps to `settings["repositories"]["owner/name"]` if set, else `<workspaces root>/repos/<owner>/<name>`; `repos.ensure_repo` each. `checkout` is every non-deferred repository plus any named in a worker's `requiredRepos`.
11. Write `compiled.json` through a temporary file and `os.replace`. Its presence is what "applied" means.

`remove`: refuse on active runs unless `force`; delete the profiles; `board.remove_board`; delete `factories/<slug>/`. Run history stays in the store, and scratch repositories stay on disk.

CLI:

| Command | Output and exit code |
|---|---|
| `hermes factory apply <path> [--allow-unenforced] [--force]` | The same three groups as `validate`. Then `Applied <name>: <n> worker profile(s), board of-<slug>.` and exit 0; or the `FAILED:` line and exit 1; or `Refused: <sentence>` on stderr and exit 1; not a factory: exit 2 as for `validate` |
| `hermes factory list [--json]` | One line per factory: `<slug>  <n> workers  board <board>  applied <UTC time>`; `No factories applied.` when empty; exit 0 |
| `hermes factory remove <factory> [--force]` | `Removed <slug>.` exit 0; unknown: `No such factory: <x>` on stderr, exit 2; active runs: `Refused: …`, exit 1 |

`<factory>` everywhere on the command line is matched against the slug first, then the declared name.

- [ ] **Step 1: Write the failing tests** in `test_compile.py` (all through `apply_tree` or `compile.apply` with a `FakeBoard`)
- `test_apply_writes_profile_files`: minimal tree (`compiled, board, store, settings = apply_tree(self, root)`); `SOUL.md` equals the worker body; `config.yaml` has `model.default == "local-model"` (settings `model_map.default`), keeps the root config's `compression.threshold`, and lists `open-factory` in `plugins.enabled`; the plugin symlink exists and points at `<hermes root>/plugins/open-factory`.
- `test_apply_creates_board_and_scratch_repo`: `("ensure_board", "of-demo", "demo")` is in `board.calls`; `<workspaces>/repos/acme/app/.git` exists; `compiled.repos == {"acme/app": that path}` and `compiled.checkout == ["acme/app"]`.
- `test_repository_path_from_settings_wins`.
- `test_invalid_factory_writes_nothing`: a tree with a schema error returns `(v, None)` with `v.ok` false; `factories/` and `profiles/` do not exist.
- `test_apply_twice_is_stable`: second apply succeeds; same profile set; no duplicate `plugins.enabled` entry.
- `test_removed_worker_profile_is_deleted_on_reapply`: apply with workers foreman and `helper`, delete `workers/helper`, apply again: `("delete_profile", "of-demo-helper")` in `board.calls`.
- `test_existing_foreign_profile_is_refused`: pre-create `<hermes root>/profiles/of-demo-foreman/SOUL.md`; `apply` raises `ApplyRefused` with code `E_PROFILE_EXISTS`; that file is unchanged; no `compiled.json`.
- `test_skills_copied_worker_wins_and_stale_removed`: shared skill `fmt` and worker skill `fmt`: the profile gets the worker's; after deleting the skill from the tree and re-applying, the profile's `skills/fmt` is gone, and a folder `skills/mine` created by hand is still there.
- `test_active_run_blocks_reapply_unless_forced`: insert a `runs` row with status `running`; `apply` raises `E_ACTIVE_RUNS`; with `force=True` it succeeds.
- `test_load_compiled_round_trip_and_unknown`: `load_compiled("demo")` has a non-`None` `resolved`, the same `profiles`; `load_compiled("nope")` raises `KeyError`.
- `test_remove_deletes_profiles_board_and_folder`.
- `test_every_example_applies`: each folder in `helpers.example_dirs()` applies with `allow_unenforced=True` into its own fresh home.

- `test_secret_present_in_environment_is_not_warned_about`: a factory declaring secrets `A_TOKEN` and `B_TOKEN`, applied with `environ={"A_TOKEN": "x"}`: one warning, naming only `B_TOKEN` and saying it is not set in this runtime's environment.

In `test_cli.py`: `test_apply_prints_groups_and_applied_line`, `test_list_empty_and_after_apply`, `test_remove_unknown_exits_2`. `cli` builds its board through a module-level `cli.BOARD_FACTORY` (default `Board`).

- [ ] **Step 2: Run** the tests — Expected: import error for `compile`.
- [ ] **Step 3: Implement** `support.model_for` (and use it inside `_Report.model`), `compile.py`, the three subcommands.
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Add hermes factory apply, list and remove"`

---

### Task 5: Starting a run

**Files:**
- Create: `plugin/open-factory/runtime.py`, `plugin/open-factory/prompts.py`
- Modify: `plugin/open-factory/cli.py`
- Test: `plugin/open-factory/tests/test_runtime_start.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: `engine.*`, `compile.load_compiled`, `Store` helpers, `Board`, `repos.add_worktree`.
- Produces:

```python
# runtime.py
class RunError(Exception): ...     # .code: "unknown_factory" | "unknown_run" | "unknown_stage" | "not_paused" | "no_open_gate" | "finished"
class Runtime:
    def __init__(self, store: Store, board, settings: dict, now: Callable[[], float] = time.time)
    def start_run(self, factory: str, request: str, entry_stage: str | None = None) -> str   # run id
    def materialize(self, run_id: str) -> list[str]      # new task ids
MAX_OUTPUT_CHARS = 20_000

# prompts.py
def task_title(run_id: str, kind: str, stage: str) -> str
def task_body(*, run: Row, factory_name: str, kind: str, stage: Stage | None, options: list[Edge],
              history: list[dict], note: str | None) -> str
```

`start_run`:
1. Resolve the factory (slug, then name); unknown: `RunError("unknown_factory")`.
2. Run id `"r" + secrets.token_hex(4)`; workdir `<workspaces root>/runs/<run id>`, created. For each `compiled.checkout` repository: `add_worktree(repo, workdir/<dirname>, "factory/<run id>")`, where `<dirname>` is the repository `name`, or `<owner>-<name>` when two checked-out repositories share a name.
3. With a blueprint: `engine.initial(bp, entry_stage)` (`IllegalMove` becomes `RunError("unknown_stage")`). One transaction: insert the run (`status="running"`, frames JSON), open a visit for each stage in `step.entered` whose stage is a leaf, insert one `pending` assignment `(kind=step.kind, worker=step.worker, scope, stage)` with `after_task=None`, and an event `run_started`.
4. Without a blueprint: one `pending` assignment `(kind="single", worker=<foreman>, scope="", stage="")`, and `final=1`.
5. `materialize(run_id)`.

`materialize`: for each `pending` assignment of the run, oldest first, whose `after_task` is `None` or `board.show(after_task).status == "done"`: `board.create_task(board, title, body, assignee=<profile of worker>, workdir=run.workdir, key="of:<run id>:<assignment id>", parent=after_task)`, then in a transaction set `task_id` and `state="active"`. It does nothing for a run whose status is `cancelled` or `done`.

Titles: `<run id> · <stage>` for `work`; `<run id> · choose next after <stage>` for `route` (`choose the first stage` when at `start`); `<run id> · <first 60 characters of the request>` for `single`.

Body, in this order (plain Markdown; wording of the connecting sentences is the implementer's):
1. One line: this task is part of Open Factory run `<run id>` of factory `<name>`, and the first thing to do is call the tool `factory_status`.
2. `## Request` — the request, verbatim.
3. `note`, when given, under `## Note`.
4. For `work`: `## Stage: <name>`, then the stage's `inputs` (if any) under `### Inputs`, its prompt, and its `outputs` (if any) under `### Expected outputs`.
5. For `route`: `## Choose the next stage`, a list of every option as `<to>` and its `when` text.
6. `## What has happened so far` — every `done` visit of the run, oldest first: stage, worker, outputs (each cut to `MAX_OUTPUT_CHARS` with `… [truncated]`), and under it each answered gate as `Gate <name>: <answer>`.
7. For `single`: the request only, plus the first line. No stage sections.

CLI: `hermes factory run <factory> "<request>" [--stage <stage>] [--json]` prints `Started run <run id> on board <board>.` (JSON: `{"run": id, "board": board, "tasks": [...]}`), exit 0. Unknown factory or stage: one line on stderr, exit 2. An empty request: `usage` error, exit 2.

- [ ] **Step 1: Write the failing tests** in `test_runtime_start.py` (use `helpers.apply_tree`, `Runtime(store, fake_board, settings)`)
- `test_linear_run_creates_one_task_for_the_foreman`: one task; `assignee == "of-demo-foreman"`; `workdir` ends with the run id; key is `of:<run>:<assignment id>`; title is `<run> · <first stage>`; body contains the request, the first stage's prompt and `factory_status`.
- `test_conditional_start_creates_a_route_task`: body lists both start options with their `when` text.
- `test_first_stage_staffed_by_another_worker_goes_to_that_profile`.
- `test_run_gets_a_worktree_on_its_branch`: `<workdir>/app/.git` exists and the branch is `factory/<run id>`.
- `test_two_repositories_with_one_name_get_owner_prefixed_folders`.
- `test_entry_stage_starts_there_and_unknown_stage_is_refused`.
- `test_blueprintless_factory_gets_one_single_task`: `kind == "single"`, `final == 1`.
- `test_materialize_twice_creates_nothing_new`.
- `test_pending_assignment_waits_for_its_predecessor`: insert a `pending` assignment with `after_task` set to an unfinished fake task: `materialize` returns `[]`; after `fake.finish(...)` it creates the task with that `parent`.
- `test_unknown_factory`.

In `test_cli.py`: `test_run_prints_run_id`, `test_run_unknown_factory_exits_2`.

- [ ] **Step 2: Run** the tests — Expected: import error for `runtime`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Start runs: store a run and queue its first task"`

---

### Task 6: Status, advancing, hand-offs and tasks that end badly

**Files:**
- Modify: `plugin/open-factory/runtime.py`, `plugin/open-factory/prompts.py`
- Test: `plugin/open-factory/tests/test_runtime_advance.py`

**Interfaces:**
- Consumes: Task 5's `Runtime`, `engine.choose`, `engine.finish_work`, `engine.options`.
- Produces:

```python
class Runtime:
    def status(self, task_id: str | None, profile: str | None) -> dict
    def advance(self, task_id: str | None, profile: str | None, *, outputs: str | None = None,
                to: str | None = None, reason: str | None = None, gates: dict | None = None) -> dict
    def task_completed(self, task_id: str, summary: str | None = None) -> None
    def task_blocked(self, task_id: str, reason: str | None = None) -> None
MAX_REQUEUES = 2
```

Every tool-facing method returns a dict and never raises. Rejections are `{"result": "rejected", "error": <code>, "message": <one sentence telling the worker what to do>}`.

Checks shared by `status`, `advance` (and Task 7's `open_gate`, Task 10's `spawn`), in this order:

| Code | When | Message must say |
|---|---|---|
| `not_in_run` | no `task_id`, or no assignment has it | this task is not part of a factory run; ignore the factory tools |
| `wrong_worker` | the assignment's worker's profile is not `profile` | this task belongs to another worker |
| `run_not_active` | run status is `paused`, `cancelled` or `done` | the run is `<status>`; stop work on this task now |
| `not_current` | the assignment's state is `finished` or `abandoned` | this task is no longer the run's current work; stop |

`status` result for a `work` assignment:

```python
{"result": "ok", "run": id, "factory": name, "request": text, "mode": "work",
 "stage": {"name", "prompt", "inputs", "outputs"},
 "gates": [{"name", "when", "prompt", "outputs", "state", "answer"}],      # state: "pending" | "open" | "answered" | "skipped"
 "next": [{"to", "when"}],              # the stage's edges; [] when this worker does not choose
 "you_choose_next": bool,               # True when this worker drives the scope
 "draft": {"outputs", "to", "reason"} | None,
 "history": [{"stage", "worker", "outputs", "gates": {name: answer}}],
 "instructions": text}
```

For `route`: `"mode": "route"`, `"after": <stage or "start">`, `"next"`, `"history"`, `"instructions"`; no `stage`. For `handed_off`: `"mode": "complete"` and instructions to call `kanban_complete` now. For `single`: `"mode": "single"` with the request.

`advance`, after the shared checks:

1. State `handed_off`: return `{"result": "handoff", …}` again (repeat calls are harmless).
2. Kind `single`: rejected `no_blueprint`.
3. Kind `work`:
   - The stage declares `outputs` and `outputs` is empty or whitespace: rejected `outputs_required`.
   - This worker drives the scope (`profile`'s worker equals the top frame's `driver`): `to` is required (`to_required`, message lists the legal targets) and must be legal (`illegal_to`, same list).
   - Otherwise `to` is ignored, and the result carries `"note": "the scope's driving worker chooses the next stage"`.
   - Gates: Task 7 inserts its check here. In this task, a stage with gates is treated as having none.
   - Close the visit (`state="done"`, `outputs`, `chosen_to`, `reason`), then `step = engine.choose(frames, to)` for the driver, `engine.finish_work(frames)` otherwise.
4. Kind `route`: `to` required and legal; record `chosen_to` and `reason` on the latest visit of the stage being left (none when leaving `start`); `step = engine.choose(frames, to)`.
5. Apply the step in the same transaction: save `step.frames`; open a visit for each leaf stage in `step.entered`; for each scope in `step.left`, insert a `done` visit for that nested-scope stage carrying the outputs just recorded (nested scopes have no visit until they finish). Then:
   - `step.kind == "done"`: assignment `state="handed_off"`, `final=1`. Result `{"result": "run_complete", "instructions": …}`: call `kanban_complete` with the final outputs as the summary.
   - `step.worker` is this worker: update the assignment in place (`kind`, `scope`, `stage`). Result `{"result": "continue", "status": <the status dict for the new position>}`.
   - Another worker: assignment `state="handed_off"`; insert a `pending` assignment for `step.worker` with `after_task=<this task>`. Result `{"result": "handoff", "next_worker": name, "instructions": …}`: call `kanban_complete` now, with a one-line summary.

`task_completed(task_id, summary)`:
- No assignment for the task, or it is already `finished` or `abandoned`: return.
- `handed_off`: `state="finished"`. If `final`: run `status="done"`, event `run_done`. Then `materialize`.
- `kind` is `single` or `spawn`: `state="finished"`; a `single` ends the run (`done`).
- `active` (the task was completed without a legal advance, rule 9): `state="abandoned"`. If `attempt <= MAX_REQUEUES`: insert a `pending` assignment with the same `kind`, `worker`, `scope`, `stage`, `attempt + 1`, `after_task=<this task>` and the note `The previous attempt ended without calling factory_advance. Do the work, then call factory_advance before you complete the task.`, and `materialize`. Otherwise run `status="paused"`, `pause_reason="<stage>: finished <n> times without calling factory_advance"`, event `run_paused`.
- `gated` (completed while a gate was open): treated as `active` above.

`task_blocked(task_id, reason)`:
- No assignment, or state `gated`, `finished`, `abandoned`: return. (`gated` means the plugin blocked it itself for a gate; the store is committed before the board is blocked, so this holds in any process.)
- Otherwise run `status="paused"`, `pause_reason="task <id> was blocked: <reason>"`, event `run_paused`. A crash that the board retried and gave up on arrives here (finding 1), so crashes do not use up `MAX_REQUEUES`.

- [ ] **Step 1: Write the failing tests** in `test_runtime_advance.py`. Helper `F = "of-demo-foreman"`; fixtures built with `make_tree`.
- `test_status_shows_stage_prompt_and_edges`.
- `test_inline_next_stage_returns_continue`: linear two-stage foreman blueprint: `advance(to="two", outputs="x")` is `continue` with `status.stage.name == "two"`; the board still has one task; the store has two visits, the first `done` with outputs `x`.
- `test_reaching_end_completes_the_run_only_after_the_task_is_done`: last advance is `run_complete`; run status is still `running`; after `fake.finish` and `task_completed` it is `done`.
- `test_handoff_creates_the_successor_only_after_completion` (rule 8): stage two staffed by `a`: advance is `handoff` and the board still has one task; after `finish` and `task_completed` there are two, the second assigned to `of-demo-a` with `parent` the first, and its body contains the first stage's outputs under "What has happened so far".
- `test_child_worker_does_not_choose_and_driver_gets_a_route_task`: stage `x` (worker `a`) with two conditional edges: `a`'s `status.you_choose_next` is false and `next == []`; `a`'s `advance(outputs="o", to="anything")` is `handoff` with the note; after completion a `route` task goes to the foreman listing both edges and `o`.
- `test_child_stage_with_one_unconditional_edge_skips_the_route` (rule 4): the next task is the next stage's worker's, with no route task in between.
- `test_nested_scope_runs_under_its_own_driver_and_returns` (rule 5).
- `test_loop_creates_a_new_visit_each_time`.
- `test_rejections`: one assertion per code: `not_in_run` (unknown task and `None`), `wrong_worker`, `outputs_required`, `to_required`, `illegal_to` (message contains each legal target), `not_current` (the previous task after a hand-off), `run_not_active` (set the run `paused`). Each leaves `frames` unchanged.
- `test_completion_delivered_twice_creates_one_successor` (Review Focus 4): call `task_completed` twice and `materialize` once more: still two tasks.
- `test_completed_without_advance_is_requeued_twice_then_paused` (Review Focus 1): finish the task without advancing: a new task for the same stage whose body has the note; repeat; the third time the run is `paused` with a reason naming the stage, and no new task exists.
- `test_task_blocked_outside_a_gate_pauses_the_run`.
- `test_advance_after_handoff_is_harmless`.
- `test_cancelled_run_rejects_tools` (Review Focus 5): set status `cancelled`: `status` and `advance` are `run_not_active`.

- [ ] **Step 2: Run** the tests — Expected: failures (`Runtime` has no `status`).
- [ ] **Step 3: Implement.** Instruction texts live in `prompts.py`.
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Advance runs through stages, hand-offs and nested scopes"`

---

### Task 7: Gates and `hermes factory answer`

**Files:**
- Modify: `plugin/open-factory/runtime.py`, `plugin/open-factory/prompts.py`, `plugin/open-factory/cli.py`
- Test: `plugin/open-factory/tests/test_runtime_gates.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: Task 6's `Runtime`; `blueprint.Gate` (`name`, `when`, `prompt`, `outputs`).
- Produces:

```python
class Runtime:
    def open_gate(self, task_id: str | None, profile: str | None, gate: str, question: str | None) -> dict
    def answer(self, run_id: str, text: str) -> str      # the gate name; RunError "unknown_run" | "no_open_gate"
NO_ANSWER = "(unblocked without an answer)"
```

Gate check inside `advance` (kind `work`, after the `outputs`/`to` checks, before the visit is closed). Walk the stage's gates in declared order; the latest `gates` row for this visit and gate name decides:

| Latest row | Gate has `when` | Result |
|---|---|---|
| `answered` or `skipped` | either | settled; next gate |
| none | no | open it |
| none | yes | need `gates[name] == {"holds": bool, "reason": str}`. Missing or malformed: rejected `gate_decision_required`, message names the gate and its `when` text. `holds` false: insert a `skipped` row with `holds=0` and the reason; next gate. `holds` true: open it, storing `holds=1` and the reason |
| `open` | either | rejected `gate_open` (the task should be blocked; tells the worker to stop) |

When every gate is settled the advance proceeds as in Task 6.

Opening a gate, in this order:
1. One transaction: insert the `gates` row (`state="open"`, `question` = the given question, else the gate's `prompt`, else its name; `opened_at`), save the draft on the visit (`draft_outputs`, `draft_to`, `draft_reason`), assignment `state="gated"`, run `status="waiting"`, event `gate_opened`.
2. `board.comment(task, "Gate <name>: <question>")`.
3. `board.block(task, "Gate <name>: <first 200 characters of the question>")`.
4. Return `{"result": "gate_opened", "gate": name, "instructions": …}`: this task is now waiting for a person; stop and call no more tools.

`open_gate` (the `factory_gate` tool): shared checks; kind must be `work` (`no_stage`); `gate` must be declared on the current stage (`unknown_gate`, message lists the declared names); a gate already `open` is `gate_open`. Otherwise open it as above. This is how a worker opens a gate early, and how it asks a follow-up after an answer that does not settle the gate.

`answer(run_id, text)`: the run's single `open` gate row (none: `RunError("no_open_gate")`): set `state="answered"`, `answer=text`, `answered_at`; assignment `state="active"`; run `status="running"`; event `gate_answered`. Then `board.comment(task, "Gate <name> answer: <text>")` and `board.unblock(task)` (finding 4).

Answer from the web UI (Review Focus 2). At the top of `status`, `advance` and `open_gate`, after the shared checks: if the assignment is `gated`, the worker is running, so a person unblocked the task. Read `board.show(task).comments`, take those with `created_at >= opened_at` whose author is not `open-factory`, join their bodies with a blank line, and record that as the answer exactly as `answer` does (without commenting or unblocking again). No such comment: the answer is `NO_ANSWER`.

`status` for a stage with an answered gate includes the answer and the draft, and its instructions say: if the answer gives what the gate's `outputs` asks for, call `factory_advance` again (the choice of `to` may change); if not, call `factory_gate` with a follow-up question.

CLI: `hermes factory answer <run> "<text>"` prints `Answered gate <name> on run <run>.`, exit 0. Unknown run: exit 2. No open gate: `Run <run> has no open gate.` on stderr, exit 1.

- [ ] **Step 1: Write the failing tests** in `test_runtime_gates.py`
- `test_unconditional_gate_blocks_before_advancing`: stage with gate `g` (no `when`): `advance(to=…, outputs="o")` is `gate_opened`; `board.calls` has the comment then the block, in that order, after the store shows the gate `open`; run status `waiting`; frames unchanged; visit still `open` with `draft_outputs == "o"`.
- `test_answer_unblocks_and_advance_then_succeeds`: `answer(run, "customers")` returns `"g"`; the board got `Gate g answer: customers` then `unblock`; `status` shows the gate `answered` with that text and the draft; the second `advance` proceeds; the next task's body history shows `Gate g: customers`.
- `test_conditional_gate_needs_a_decision`: without `gates`: `gate_decision_required` naming the gate; with `holds: False`: the advance proceeds and a `skipped` row holds the reason; with `holds: True`: `gate_opened`.
- `test_gates_are_checked_in_declared_order`: gates `first` (unconditional) and `second` (conditional): the first advance opens `first` without asking about `second`; after its answer, the next advance without a decision is `gate_decision_required` for `second`.
- `test_factory_gate_opens_early_and_reopens_after_an_answer`: `open_gate(…, "g", "Which one?")` blocks with that question; after an answer, `open_gate` again creates a second row; the advance needs the second answer.
- `test_factory_gate_unknown_name_lists_declared_gates`.
- `test_gate_on_a_child_workers_stage`: the stage's own worker settles the gate; the driver's later `route` status history carries the answer.
- `test_web_ui_answer_is_read_from_comments`: open the gate; `fake.human_comment(task, "internal channel", at=opened_at + 5)`; set the fake task `running` (no call to `answer`); `status` shows the gate `answered` with `internal channel` and the run `running`.
- `test_unblocked_without_a_comment_records_no_answer`.
- `test_blocked_hook_for_a_gate_does_not_pause`: after `gate_opened`, `task_blocked(task, "Gate g: …")` leaves the run `waiting`.
- `test_answer_without_open_gate`.
- `test_human_gate_example_end_to_end_with_fake_board`: apply `EXAMPLES / "blueprint-human-gate"`, run it, and walk `prepare` → gate → answer → `write` → `end` with the tools; the run ends `done`.

In `test_cli.py`: `test_answer_prints_gate_name`, `test_answer_without_gate_exits_1`.

- [ ] **Step 2: Run** the tests — Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Enforce human gates and add hermes factory answer"`

---

### Task 8: Tools, hooks and the system-prompt section

**Files:**
- Create: `plugin/open-factory/tools.py`, `plugin/open-factory/hooks.py`
- Modify: `plugin/open-factory/__init__.py`, `plugin/open-factory/plugin.yaml`, `plugin/open-factory/runtime.py`, `plugin/open-factory/prompts.py`
- Test: `plugin/open-factory/tests/test_tools.py`, `plugin/open-factory/tests/test_hooks.py`, `plugin/open-factory/tests/test_runtime_reconcile.py`

**Interfaces:**
- Consumes: `Runtime` (Tasks 5 to 7), `Store`, `Board`, `support.load_settings`.
- Produces:

```python
# runtime.py
def default_runtime() -> Runtime        # Store(), Board(), load_settings(); cached per process
class Runtime:
    def reconcile(self) -> None

# tools.py
TOOLSET = "open_factory"
SCHEMAS: dict[str, dict]                # name -> schema, for factory_status, factory_advance, factory_gate
def handle(name: str, args: dict | None, runtime: Runtime | None = None) -> str   # JSON text; never raises
def register(ctx) -> None

# hooks.py
RECONCILE_EVERY = 60.0                  # seconds
def on_completed(**kw) -> None
def on_blocked(**kw) -> None
def on_tick(**kw) -> None
def prompt_section(info) -> str
def register(ctx) -> None

# prompts.py
SECTION = "…"                           # the text below
```

Tool handlers read the calling task and profile from the environment (finding 9): `os.environ.get("HERMES_KANBAN_TASK")` and `os.environ.get("HERMES_PROFILE")`. Arguments named `task_id` are not accepted.

Tool schemas (JSON Schema `parameters`; descriptions are the implementer's, one or two sentences each, saying when to call it):

| Tool | Parameters |
|---|---|
| `factory_status` | none |
| `factory_advance` | `outputs` string; `to` string; `reason` string; `gates` object whose values are `{"holds": boolean, "reason": string}`. None required by the schema (the runtime explains what is missing) |
| `factory_gate` | `gate` string (required); `question` string |

`handle` catches every exception and returns `{"result": "rejected", "error": "internal", "message": …}`, appending the traceback to `paths.home() / "plugin.log"`.

Hooks registered: `kanban_task_completed` → `on_completed` (calls `runtime.task_completed(kw["task_id"], kw.get("summary"))`), `kanban_task_blocked` → `on_blocked`, `on_kanban_dispatch_tick` → `on_tick`. Each takes keyword arguments only, ignores unknown ones, catches everything and logs to `plugin.log`. Before opening the store, `on_completed` and `on_blocked` return at once when `paths.db_path()` does not exist.

`on_tick` runs `reconcile` in a daemon thread at most once every `RECONCILE_EVERY` seconds across all processes: take a non-blocking `fcntl.flock` on `paths.home() / "reconcile.lock"`; skip when the lock is held or the file's modification time is newer than `RECONCILE_EVERY` ago; otherwise touch it and reconcile.

`reconcile`: for every run with status `running` or `waiting`: `materialize(run)`; then for each assignment in state `active`, `gated` or `handed_off` that has a task: `info = board.show(...)`; `done` → `task_completed(task, info.summary)`; `blocked` and the assignment is not `gated` → `task_blocked(task, "found blocked")`; `archived` → pause the run with `pause_reason="task <id> was archived"`. A `BoardError` for one run is logged and the next run is still processed.

System-prompt section, registered as `ctx.register_system_prompt_section("open-factory.run", hooks.prompt_section)`. `prompt_section` returns `""` unless `HERMES_KANBAN_TASK` is set and belongs to an assignment; then `prompts.SECTION`, exactly:

```text
You are working inside an Open Factory run. The factory's blueprint decides what happens, and
these tools are how you take part:

- factory_status: call this first, and again whenever you are unsure. It tells you which stage
  you are doing, what the stage asks for, and which stages may come next.
- factory_advance: call this when the stage's work is done. Give the stage's outputs in
  `outputs`. If factory_status says you choose the next stage, give it in `to` and say why in
  `reason`.
- factory_gate: call this when a person must decide something the stage declares a gate for.

Rules:
1. Do only the stage factory_status describes. Do not do later stages early.
2. Never complete this task before factory_advance has told you to. If it answers "continue",
   keep working on the stage it describes. If it tells you to complete the task, do that at
   once and stop.
3. If a tool tells you to stop, stop: call no more tools and end your turn.
4. If factory_advance rejects your call, read its message, fix the call and try again.
```

`__init__.register` keeps `factory_ping` and the CLI command, and adds `tools.register(ctx)` and `hooks.register(ctx)`. `plugin.yaml` `provides_tools` lists `factory_ping` and the three new tools (Task 10 adds `factory_spawn`); `version` becomes `0.2.0` (also `cli.VERSION`).

- [ ] **Step 1: Write the failing tests**

`test_tools.py` (set the two environment variables with `unittest.mock.patch.dict`):
- `test_status_uses_task_and_profile_from_environment`: after `start_run`, `json.loads(tools.handle("factory_status", {}, rt))["mode"] == "work"`.
- `test_no_task_in_environment_is_not_in_run`.
- `test_advance_passes_arguments_through`.
- `test_handler_never_raises`: a runtime whose `status` raises gives `error == "internal"` and a line in `plugin.log`.
- `test_register_registers_three_tools_in_the_toolset`: a stub `ctx` records `register_tool` calls; names, `toolset == "open_factory"`, and each schema's `name` matches.

`test_hooks.py`:
- `test_completed_hook_drives_the_handoff`: `hooks.on_completed(task_id=…, summary="s", board="b", run_id=1, assignee="x", profile_name="x", telemetry_schema_version="v")` after a hand-off advance creates the successor (the fake board and store are injected by patching `runtime.default_runtime`).
- `test_hooks_ignore_unknown_tasks_and_missing_store`: no exception, no store file created.
- `test_hook_swallows_errors_and_logs`.
- `test_prompt_section_only_inside_a_run`: `""` with no task, `""` for a task not in the store, `prompts.SECTION` for a run's task; `len(prompts.SECTION) <= 4000`.
- `test_tick_runs_reconcile_at_most_once_per_interval`: two `on_tick` calls in a row call a patched `reconcile` once (join the thread).

`test_runtime_reconcile.py`:
- `test_reconcile_recovers_a_missed_completion`: hand-off advance, `fake.finish`, no hook; `reconcile()` creates the successor.
- `test_reconcile_pauses_on_a_blocked_task_outside_a_gate` and `test_reconcile_leaves_a_gated_task_alone`.
- `test_reconcile_survives_a_board_error_for_one_run`.

- [ ] **Step 2: Run** the tests — Expected: import errors for `tools`, `hooks`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Check the plugin still loads in Hermes**

Run: `docker compose restart hermes && sleep 20 && docker compose exec -T -u hermes hermes hermes factory version && docker compose logs --since 60s hermes 2>&1 | grep -i -E "open-factory|traceback" | head`
Expected: `open-factory 0.2.0`; no traceback, no "already registered" warning.

- [ ] **Step 6: Commit** — `git add plugin/open-factory && git commit -m "Wire the factory tools, board hooks and worker instructions into Hermes"`

---

### Task 9: `status`, `resume`, `cancel`

**Files:**
- Modify: `plugin/open-factory/runtime.py`, `plugin/open-factory/cli.py`, `plugin/open-factory/__init__.py`
- Test: `plugin/open-factory/tests/test_runtime_control.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces:

```python
class Runtime:
    def describe(self, run_id: str | None = None, factory: str | None = None) -> list[dict]
    def resume(self, run_id: str) -> None     # RunError "unknown_run" | "not_paused"
    def cancel(self, run_id: str) -> None     # RunError "unknown_run" | "finished"
```

`describe` returns, per run, newest first: `{"run", "factory", "status", "request", "stage", "waiting_on", "task", "pause_reason", "created_at", "visits": [{"stage", "worker", "outputs", "gates": [{"name", "state", "question", "answer"}]}]}`. `stage` is the top frame's `at` (prefixed `<scope>/` inside a nested scope; `""` when finished or blueprintless). `waiting_on` is `worker <name>` for `running`, `a person: gate <name>` for `waiting`, `""` otherwise. With `run_id`, one run (unknown: `RunError`); `visits` is filled only then.

`resume` (rule 9): the run must be `paused`. If its newest assignment has a task that is `blocked` on the board: set the assignment `active`, run `running`, then comment `Run resumed.` and unblock. Otherwise insert a `pending` copy of the newest assignment with `attempt=1`, `after_task=None` and the note `This stage is being retried after the run was paused.`, set the run `running`, and `materialize`.

`cancel`: any status except `done` and `cancelled` (those raise `finished`). Run `status="cancelled"`; every assignment not `finished` becomes `abandoned`; event `run_cancelled`. Then comment `Run cancelled.` on, and archive, each of those assignments' tasks that the board does not show as `done`. Workers still running are stopped by the tools' `run_not_active` rejection.

CLI:

| Command | Output |
|---|---|
| `hermes factory status [--json]` | `status` runs `reconcile()` first, then prints a table: `RUN  FACTORY  STATUS  STAGE  WAITING ON`; `No runs.` when empty; exit 0 |
| `hermes factory status <run> [--json]` | The request, status (and pause reason), current stage and who it waits on, then each visit as `<n>. <stage> (<worker>): <first line of outputs>` with gate questions and answers indented under it. Unknown run: exit 2 |
| `hermes factory resume <run>` | `Resumed run <run>.`; not paused: `Run <run> is <status>, not paused.` on stderr, exit 1 |
| `hermes factory cancel <run>` | `Cancelled run <run>.`; already finished: stderr, exit 1 |

In chat, `/factory status` prints the same table: `ctx.register_command("factory", handler, description="Show Open Factory runs", args_hint="status")`, where the handler returns the table text for `status` or no argument and a one-line usage note otherwise.

- [ ] **Step 1: Write the failing tests** in `test_runtime_control.py`
- `test_describe_lists_runs_newest_first_with_stage_and_waiter`: a running run shows `worker foreman`; one with an open gate shows `a person: gate g`.
- `test_describe_nested_stage_is_prefixed_with_its_scope`.
- `test_resume_after_requeues_ran_out_queues_the_stage_again`: exhaust `MAX_REQUEUES`; `resume` creates one new task whose body has the retry note; the run is `running`.
- `test_resume_unblocks_a_blocked_task`: pause through `task_blocked` with the fake task `blocked`: `resume` comments, unblocks, and creates no new task.
- `test_resume_requires_a_paused_run`.
- `test_cancel_archives_open_tasks_and_rejects_later_tool_calls` (Review Focus 5).
- `test_cancel_a_finished_run_is_refused`.

In `test_cli.py`: `test_status_table_and_no_runs`, `test_status_one_run_shows_visits_and_gate_answers`, `test_status_unknown_run_exits_2`, `test_resume_and_cancel_messages`.

- [ ] **Step 2: Run** the tests — Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Add hermes factory status, resume and cancel"`

---

### Task 10: Factories without a blueprint and `factory_spawn`

**Files:**
- Modify: `plugin/open-factory/runtime.py`, `plugin/open-factory/tools.py`, `plugin/open-factory/prompts.py`, `plugin/open-factory/plugin.yaml`
- Test: `plugin/open-factory/tests/test_runtime_spawn.py`

**Interfaces:**
- Consumes: Task 5's `single` assignment; `ResolvedWorker.spawnable_by`; `Board.link`.
- Produces: `Runtime.spawn(self, task_id, profile, worker: str, prompt: str) -> dict`; tool `factory_spawn` with required string parameters `worker` and `prompt`.

`spawn`, after the shared checks:
- The factory has a blueprint: rejected `has_blueprint` (the blueprint decides who works when).
- `worker` is not a worker of the factory: rejected `unknown_worker`, message lists the workers this caller may spawn.
- Permission (SPEC §5.2): `spawnable_by is None` → only the foreman may spawn it; `[]` → nobody; a list → only those names. Otherwise rejected `not_spawnable`. A worker may not spawn itself.
- Empty `prompt`: rejected `prompt_required`.
- Insert an `active`-to-be assignment `(kind="spawn", worker, scope="", stage="")`, create its task at once (title `<run id> · <worker>: <first 50 characters of the prompt>`, body: the first line as in Task 5, `## Request` with the run's request, `## Your task` with the prompt), then `board.link(board, parent=<child task>, child=<calling task>)` so the child's result reaches the caller's context.
- Result `{"result": "spawned", "task": <child id>, "worker": name, "instructions": …}`: to wait for the result, call `kanban_block` with kind `dependency`; this task will be run again with the child's result in its context.

`status` for a `single` or `spawn` assignment lists `"can_spawn": [names]`. The run ends when the `single` task completes (Task 6); `spawn` tasks that are still open then are left to finish on the board. A blueprintless run's tasks never need `factory_advance`, so rule 9 does not apply to them.

- [ ] **Step 1: Write the failing tests** in `test_runtime_spawn.py` (fixture: no blueprint; workers `foreman`, `helper` (no `spawnableBy`), `locked` (`spawnableBy: []`), `peer` (`spawnableBy: [helper]`))
- `test_foreman_spawns_a_default_worker`: one new task for `of-demo-helper`; `("link", board, <child>, <foreman task>)` in `board.calls`; result `spawned`.
- `test_spawn_permissions`: foreman → `locked` is `not_spawnable`; foreman → `peer` is `not_spawnable`; `helper` (from its spawned task) → `peer` is `spawned`; `helper` → `helper` is `not_spawnable`.
- `test_unknown_worker_lists_allowed_ones`.
- `test_spawn_is_refused_when_the_factory_has_a_blueprint`.
- `test_single_task_completion_ends_the_run_and_spawned_completion_does_not`.
- `test_status_for_single_lists_spawnable_workers`.

- [ ] **Step 2: Run** the tests — Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** — Expected: `OK`.
- [ ] **Step 5: Commit** — `git add plugin/open-factory && git commit -m "Run factories without a blueprint and add factory_spawn"`

---

### Task 11: End to end in the rig, and the README

**Files:**
- Create: `rig/e2e/lib.sh`, `rig/e2e/01-linear.sh`, `rig/e2e/02-human-gate.sh`, `rig/e2e/03-revision-loop.sh`, `rig/e2e/04-multi-worker.sh`, `rig/e2e/05-spawn.sh`, `rig/e2e/README.md`, `factories/local/spawn-demo/` (a three-file factory: `factory.yaml` with no blueprint, a foreman, and one `helper` worker)
- Modify: `README.md`, `docs/rig-findings.md`, `rig/config/config.yaml` (only if Step 2 says so)

**Interfaces:**
- Consumes: the whole plugin, live. These scripts run on the Mac and call `docker compose exec -T -u hermes hermes …`, like `rig/checks/`.
- Produces: `rig/e2e/lib.sh` with `h` (as in `rig/checks/lib.sh`), `apply <example>` (runs `hermes factory apply /factories/examples-0.1/<example> --allow-unenforced`), `start <factory> <request>` (prints the run id from `--json`), and `wait_run <run> <status…>` (polls `hermes factory status <run> --json` every 10 s up to `$TIMEOUT`, default 1200 s; prints the final status).

Each script prints what it did and ends with `RESULT: pass` or `RESULT: fail`, then removes its factory with `hermes factory remove <factory> --force` unless `KEEP=1`. A failure prints `hermes factory status <run>` and the last 40 lines of `/opt/data/open-factory/plugin.log`.

| Script | Does | Passes when |
|---|---|---|
| `01-linear.sh` | applies and runs `blueprint-linear` with a two-sentence request | the run is `done`; `status <run>` lists `extract` then `handoff`, both with outputs; the board has exactly one task for the run |
| `02-human-gate.sh` | runs `blueprint-human-gate`; waits for `waiting`; `hermes factory answer <run> "The internal incident channel."` | it reached `waiting` with gate `audience-choice`; after the answer it is `done`; `write` has outputs |
| `03-revision-loop.sh` | runs `blueprint-revision-loop` with release facts and no draft | the run is `done`; there is at least one `draft` visit and one `check` visit |
| `04-multi-worker.sh` | runs `product-change-implementation` with a small request against the scratch repository (`Add a file HELLO.md containing one line: hello`); answers any gate that opens with `Approved. Proceed.`, up to 6 times | at least two different profiles each had a task on board `of-product-change-implementation`; the run is `done`, or it is `paused` after `MAX_REQUEUES` (report which); the run's worktree `/workspaces/runs/<run>/webapp` is on branch `factory/<run>` |
| `05-spawn.sh` | applies `/factories/local/spawn-demo`; request tells the foreman to have `helper` produce one word and report it | a `helper` task exists and is `done`; the run is `done` |

The design says how good the local model's answers are is the experiment, not a pass mark. So `04` passing with `paused` is acceptable when the machinery did what rule 9 says; record exactly what happened. `01`, `02`, `03` and `05` must reach `done`.

- [ ] **Step 1: Write `rig/e2e/lib.sh`, the five scripts and `factories/local/spawn-demo/`.** Check the demo factory with `hermes factory validate /factories/local/spawn-demo` (expected: exit 0).

- [ ] **Step 2: Run `01-linear.sh`**

Run: `docker compose up -d && sh rig/e2e/01-linear.sh`
Expected: `RESULT: pass`.

If the run pauses because the worker completes its task without calling `factory_advance` three times: read the worker's log with `hermes kanban --board of-blueprint-linear log <task>`, and fix the cause in `prompts.py` (the section, the task body, or a tool's instructions), with a unit test for any behaviour change. Changing prompts to make a local model follow the protocol is expected work in this step. Do not raise `MAX_REQUEUES`, and do not weaken a check.

- [ ] **Step 3: Run `02`, `03`, `05`, then `04`**, fixing as in Step 2.

Expected: `RESULT: pass` for each.

- [ ] **Step 4: See it in the web UI.** With `KEEP=1 sh rig/e2e/02-human-gate.sh` stopped at the gate (run it up to the answer step, or start a run by hand), ask the owner to open `http://localhost:9121`, switch to board `of-blueprint-human-gate`, and confirm the task shows as blocked with the gate's question. Record their answer verbatim in the findings. Then answer the gate from the web UI (comment, then unblock) and confirm with `hermes factory status <run>` that the answer was recorded.

- [ ] **Step 5: Record the results** in `docs/rig-findings.md` under a new heading `## End-to-end: workers and blueprints`: for each script the command, the result, how long it took, how many requeues happened, and anything the next plans (scorers, cron) need to know.

- [ ] **Step 6: Update `README.md`** with a section "Run a factory": apply, run, status, answer (terminal and web UI), resume, cancel, list, remove; where runs work (`/workspaces/runs/<run>`, branch `factory/<run>`); that the scratch repositories under `/workspaces/repos` are local only; that a model named in a factory is mapped through `model_map`; and the three ways a run stops short (waiting on a gate, paused after repeated failures, cancelled) with what to do about each.

- [ ] **Step 7: Run the unit tests once more and commit**

Run: `docker compose --profile tests run --rm tests 2>&1 | tail -3`
Expected: `OK`.

```bash
git add rig/e2e factories/local README.md docs/rig-findings.md plugin/open-factory rig/config
git commit -m "Prove workers and blueprints end to end in the rig"
```

---

## After the last task

- [ ] `sh rig/verify.sh` still prints 11 `PASS` lines (the rig's isolation is unchanged).
- [ ] `hermes factory list` inside the container prints `No factories applied.` (every end-to-end script cleaned up), and `hermes profile list` shows no `of-` profiles.
- [ ] `git status` is clean.

## Decisions made in this plan (the design left them to the builder)

- Successor tasks are created in the completion hook, with reconcile as a backstop, not in the tool call (rule 8).
- The worker completes its own task when a tool tells it to; the plugin never completes a task itself. The plugin does block a task itself to open a gate (finding 9 proved that stops the worker).
- A run has one working folder shared by all its tasks. Tasks in a run are sequential except children started with `factory_spawn`, which share the folder; that is accepted for this version.
- The worker's own `reason` for a transition is recorded but not required.
- "Declared outputs are present" is checked as "the worker gave a non-empty `outputs`", because the spec's `outputs` is a prose description, not a schema.
- `hermes factory run --stage` exists now; a run aimed at a non-foreman worker with no stage is left to the cron plan.
