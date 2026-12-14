# Cron Automations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A factory's schedule automations start runs on their own: `hermes factory apply` creates one Hermes cron job per schedule trigger, and each time a job fires it starts a run whose request is the automation's body.

**Architecture:** A new module, `automations.py`, turns the factory's automations into a list of wanted jobs (pure, no I/O) and syncs that list with Hermes: it removes every job whose name starts with the factory's prefix, writes one small shell script per automation into Hermes's scripts folder, and creates the jobs in script-only mode. The script runs `hermes factory run <factory> --automation <name>`, which reads the automation from the applied copy of the factory at fire time, so no request text is ever passed through a shell. The runtime gains three things a fired run needs: a single-task run for a non-foreman worker, a per-run model for the target worker's board tasks, and extra repositories to check out.

**Tech Stack:** Python 3.14 in the pinned Hermes image: standard library (`shlex`, `sqlite3`, `re`), and the plugin modules from steps 1 to 3. `unittest`. Hermes v1.0.3's `hermes cron` and `hermes kanban create --model`.

**Spec:** `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md` (the design), sections 7, 8 (rule 10), 9a, 10 and 12. Automation file format: `plugin/open-factory/schemas/automation.schema.json`. `docs/rig-findings.md` records how Hermes v1.0.3 behaves; "finding n" means its section n. `docs/superpowers/plans/2026-12-13-workers-and-blueprints.md` defines run, assignment and visit ("Shared vocabulary"); read that section before starting.

**Scope:** The design's step 4, the last one. Non-schedule triggers, webhooks and integrations stay "not enforced", as `validate` already reports. Automation `runner`, `secrets` and `mcpServers` are already reported as not enforced by `support.py`; this plan does not touch that.

## Global Constraints

- Everything in the step 2 and step 3 plans' Global Constraints still holds: the pinned image, the local model, no contact with the owner's other Hermes project, nothing installed on the Mac, secrets only in `.env`, no domain assumptions in plugin code (no hardcoded worker, stage, automation or schedule names).
- Plugin Python imports only: standard library, `jsonschema`, `referencing`, `ruamel.yaml`, and documented Hermes plugin APIs. No `import yaml`. No Hermes private modules, and no reading of Hermes's own files or databases (`state.db`, `kanban.db`, `cron/jobs.json`).
- `board.py` stays the only module that runs the `hermes` command. That now includes `hermes cron`.
- `judge.py` stays the only module that makes a network call.
- A fired job starts its run with no model call deciding whether to (design §9a): the job is created with `--no-agent --script <file> --timezone UTC --deliver local`.
- Job scripts live in `<Hermes root>/scripts/` (`/opt/data/scripts/` in the rig) and call `hermes factory run`.
- Cron expressions are UTC. Every job is created with `--timezone UTC`.
- `apply` stays safe to repeat: after any successful `apply`, Hermes holds exactly the jobs the factory asks for, with no duplicates, whatever was there before.
- One shared store, `runs.db`; every write is inside a `BEGIN IMMEDIATE` transaction. An existing `runs.db` (schema version 2) must be upgraded in place, keeping its runs and scores.
- Hook callbacks never raise. Scoring never blocks or fails a run.
- Tests use `unittest` and run with `docker compose --profile tests run --rm tests`. Unit tests never call the real `hermes` command or the real model.

## Observed in the rig (2026-12-13, image v1.0.3)

These were checked by hand while writing this plan. Task 6 records them in `docs/rig-findings.md`.

- `hermes cron create --name N --no-agent --script S --timezone UTC --deliver local -- "<schedule>"` prints `Created job: <12 hex digits>` as its first line and exits 0.
- On failure it exits 1 and prints `Failed to create job: …` on **stdout**, not stderr. Seen for: an out-of-range expression (`61 9 * * 1`), a missing script file, and every `@` descriptor (`@daily`, `@every 1h`).
- Accepted schedules: five-field cron expressions, and intervals `every <n>m`, `every <n>h`, `every <n>d`. Rejected: seconds (`every 30s`) and compound durations (`1h30m`).
- Job names are not unique: creating the same name twice makes two jobs. Names may contain dots.
- `hermes cron list --all` has no `--json`. Each job is a line `  <id> [<state>]` followed by indented lines including `    Name:      <name>`. With no jobs it prints `No scheduled jobs in profile 'default'.`
- `hermes cron remove <id>` exits 0; for an unknown id it exits 1.
- `hermes kanban create --model M` is accepted, and `hermes kanban show --json` then has `"model_override": "M"` on the task.

## Decisions made in this plan

The design leaves these open (§13). They are mine; the owner may overrule any of them before execution.

1. **Job names.** `of-<factory slug>.<automation slug>`, plus `.<schedule name slug>` when the trigger's schedule has a name. Slugs never contain a dot, so every job of one factory, and no job of another, starts with `of-<factory slug>.`.
2. **`apply` replaces the factory's jobs every time**: it removes every job with the factory's prefix, then creates the wanted ones. It finds jobs by reading `hermes cron list --all`, not by remembering ids, so a job someone deleted or duplicated by hand cannot confuse it. The cost is that an `@every` interval starts counting again at each `apply`.
3. **`hermes factory run <factory> --automation <name>`** is how a job starts its run. It works for any automation in the applied factory, so it is also the way to fire one by hand.
4. **One open run per automation.** If a run this automation started is still `running`, `waiting` or `paused`, a new firing is skipped: it prints why and exits 0. Without this, a paused run (model server down, say) would gain a sibling at every firing.
5. **`enabled: false`** means no job. Validation says so.
6. **Schedules Hermes cannot express** (`@every 90s`, `@every 1h30m`) get no job and a "not enforced" warning. `@hourly`, `@daily` and the other descriptors are translated to cron expressions.
7. **The per-run model applies to the target worker's tasks in that run**, by `hermes kanban create --model`, and only when it differs from the model that worker's profile already uses. In this rig every model maps to the one local model, so the flag is never passed here and that path is covered by unit tests only.
8. **Missed firings** (the Mac asleep, the stack down) follow Hermes's own `cron.catch_up_missed` setting; the plugin passes no `--catch-up`.

## Review Focus

Conditions the design implies but does not spell out. Each has a test in the task named.

1. A schedule fires while the run from its last firing is still open (a slow local model, an unanswered gate, a paused run): no second run; the command says which run is in the way and exits 0 (Tasks 4, 5).
2. `apply` is repeated after an automation was renamed, removed, disabled or had its schedule changed, or after someone deleted or duplicated a job in Hermes: exactly the wanted jobs exist afterwards, and stale scripts are gone (Tasks 2, 3).
3. The cron expression passes the schema but Hermes rejects it (`61 9 * * 1`): `apply` exits 1 with the job name and Hermes's own message; the profiles and board are still applied, and a corrected re-apply succeeds (Tasks 1, 3).
4. A schedule written as a descriptor (`@daily`, `@every 2h`), which Hermes does not accept as written: translated; one it cannot express gets a warning and no job, and the rest of the factory still applies (Task 2).
5. An automation whose folder name has spaces or quotes (the examples have `GitHub PR labeled`): the job script quotes it safely and the run starts (Tasks 2, 5).

## File Structure

```text
plugin/open-factory/
  board.py        cron_jobs, cron_create, cron_remove; create_task(model=) (modify)
  paths.py        scripts_dir() (modify)
  automations.py  wanted jobs, schedule translation, job scripts, sync with Hermes, what a firing starts (new)
  validate.py     add the job-planning findings (modify)
  compile.py      apply syncs jobs, remove clears them; Compiled.schedules (modify)
  store.py        schema version 3: runs.automation, runs.overrides (modify)
  runtime.py      start_run options, fire, per-run model in materialize, automation in describe (modify)
  cli.py          run --automation, apply and status output, version 0.4.0 (modify)
  plugin.yaml     version 0.4.0 (modify)
  tests/          test_automations.py, test_runtime_fire.py (new); test_board.py, test_compile.py,
                  test_store.py, test_cli.py, test_validate.py, helpers.py (modify)
factories/local/cron-demo/   one worker, one schedule automation (new)
rig/e2e/07-cron.sh           a job fires and its run finishes (new)
rig/checks/05-cron-script.sh expects 0.4.0 (modify)
docs/rig-findings.md, README.md, rig/e2e/README.md (modify)
```

---

### Task 1: Hermes cron commands on the board

**Files:**
- Modify: `plugin/open-factory/board.py`, `plugin/open-factory/paths.py`, `plugin/open-factory/tests/helpers.py`
- Test: `plugin/open-factory/tests/test_board.py`

**Interfaces:**
- Produces:
  - `Board.cron_jobs() -> list[tuple[str, str]]`: `(job id, job name)` for every job, paused ones included, in listing order.
  - `Board.cron_create(name: str, schedule: str, script: str) -> str`: returns the job id; raises `BoardError`.
  - `Board.cron_remove(job_id: str) -> None`: raises `BoardError`.
  - `Board.create_task(..., parent=None, model: str | None = None) -> str`.
  - `paths.scripts_dir() -> Path`: `hermes_root() / "scripts"`.
  - `FakeBoard` gains the same three cron methods over `self.crons: dict[str, dict]` (id → `{"name", "schedule", "script"}`, ids `c1`, `c2`, …), each recorded in `self.calls`; `self.cron_fail: dict[str, str]` (schedule → message) makes `cron_create` raise `BoardError(message)` for that schedule; `create_task` accepts `model=None` and stores it as the task's `"model"`.

- [ ] **Step 1: Write the failing tests** in `test_board.py`, using the file's existing fake `Runner` pattern.

```python
LISTING = """
┌──────────────┐
│ Scheduled Jobs (profile: default) │
└──────────────┘

  a980e5122f36 [paused]
    Name:      of-demo.tick.weekly
    Schedule:  0 9 * * 1
    Script:    of-demo.tick.sh

  0d43e4bf0f19 [active]
    Name:      of-demo.tick.weekly
    Schedule:  every 60m

  c187008a8a73 [active]
    Schedule:  every 90m
"""

def test_cron_jobs_reads_ids_and_names(self):
    # runner returns (0, LISTING, ""); argv must be ["hermes", "cron", "list", "--all"]
    self.assertEqual(board.cron_jobs(), [("a980e5122f36", "of-demo.tick.weekly"),
                                         ("0d43e4bf0f19", "of-demo.tick.weekly"),
                                         ("c187008a8a73", "")])

def test_cron_jobs_empty_listing(self):
    # stdout "No scheduled jobs in profile 'default'.\nCreate one with ...\n"
    self.assertEqual(board.cron_jobs(), [])

def test_cron_create_argv_and_id(self):
    # stdout "Created job: d7b9f5755386\n  Name: n\n"
    self.assertEqual(board.cron_create("of-demo.tick", "0 9 * * 1", "of-demo.tick.sh"), "d7b9f5755386")
    self.assertEqual(argv, ["hermes", "cron", "create", "--name", "of-demo.tick", "--no-agent",
                            "--script", "of-demo.tick.sh", "--timezone", "UTC", "--deliver", "local",
                            "--", "0 9 * * 1"])

def test_cron_create_failure_carries_stdout(self):
    # runner returns (1, "Failed to create job: Invalid cron expression '61 9 * * 1': out of range\n", "")
    with self.assertRaises(BoardError) as caught:
        board.cron_create("of-demo.tick", "61 9 * * 1", "of-demo.tick.sh")
    self.assertIn("Invalid cron expression '61 9 * * 1'", str(caught.exception))
    self.assertIn("of-demo.tick", str(caught.exception))

def test_cron_create_without_an_id_is_an_error(self):
    # runner returns (0, "something else\n", "") -> BoardError

def test_cron_remove_argv(self):
    # argv == ["hermes", "cron", "remove", "a980e5122f36"]; exit 1 -> BoardError

def test_create_task_passes_the_model(self):
    # with model="m1": argv contains "--model", "m1" before the "--" that precedes the title
    # without model: "--model" not in argv
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests python -m unittest tests.test_board -v`
Expected: the new tests fail with `AttributeError` or `TypeError`.

- [ ] **Step 3: Implement** the three cron methods and the `model` parameter in `board.py`, `scripts_dir` in `paths.py`, and the `FakeBoard` additions in `tests/helpers.py`.

A job with no `Name:` line has the name `""`. The id line matches `^\s+([0-9a-f]{6,})\s+\[`; the name line matches `^\s+Name:\s+(.*)$` and belongs to the id line before it. `cron_create` and `cron_remove` build their `BoardError` message from stderr, or from stdout when stderr is empty (Hermes prints these failures on stdout), and `cron_create`'s message names the job.

- [ ] **Step 4: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK (423 tests before this task, plus the new ones).

- [ ] **Step 5: Commit** with the message `Add Hermes cron commands and a per-task model to the board`.

---

### Task 2: Wanted jobs, schedule translation and the sync with Hermes

**Files:**
- Create: `plugin/open-factory/automations.py`
- Modify: `plugin/open-factory/validate.py`
- Test: `plugin/open-factory/tests/test_automations.py` (new), `plugin/open-factory/tests/test_validate.py`

**Interfaces:**
- Consumes: Task 1's `Board.cron_jobs`, `cron_create`, `cron_remove`; `resolve.slug`; `findings.error`, `warning`, `info`; `loader.FactoryTree`.
- Produces, all in `automations.py`:

```python
@dataclass(frozen=True)
class Job:
    name: str         # Hermes job name
    automation: str   # automation folder name, verbatim
    schedule: str     # what `hermes cron create` is given
    script: str       # file name inside the scripts folder

def hermes_schedule(cron: str) -> str | None
def plan(tree: FactoryTree, factory_slug: str) -> tuple[list[Job], list[Finding]]
def script_text(factory_slug: str, automation: str) -> str
def clear(factory_slug: str, *, board, scripts_dir: Path) -> None
def sync(jobs: list[Job], *, factory_slug: str, board, scripts_dir: Path) -> None
```

`automations.py` must not import `compile`, `runtime` or `support` at module level in this task (Task 4 adds one function that uses `support`).

**Rules `plan` follows.** For each automation in name order, and each of its triggers whose `provider` is `schedule`, in file order:

| Case | Result |
|---|---|
| `enabled: false` | no job; one `info("I_AUTOMATION_DISABLED", path, "Automation '<name>' is disabled (enabled: false): no job is scheduled.")` per automation |
| body is empty or whitespace | no job; one `warning("W_NOT_ENFORCED", path, "Automation '<name>' has no body, so there is no request to start a run with: no job is scheduled.")` per automation |
| `hermes_schedule(cron)` is `None` | no job; `warning("W_NOT_ENFORCED", path, "Automation '<name>' schedule '<cron>' cannot be expressed as a Hermes cron job: no job is scheduled for it.")` |
| the automation's slug is empty, or the job name is already taken | no job; `error("E_SCHEDULE_JOB_NAME", path, …)` naming the job name and, for a clash, the other automation |
| otherwise | `Job(name, automation, schedule, script)` |

Job name: `of-<factory_slug>.<slug(automation)>`, then `.<slug(schedule.name)>` when the schedule has a name whose slug is not empty. Script: `of-<factory_slug>.<slug(automation)>.sh` (one per automation, shared by its jobs). Triggers that are not dicts, and automations with no schedule trigger, are ignored without a finding. Jobs are returned sorted by name.

**`hermes_schedule`:**

| Input (surrounding space ignored) | Output |
|---|---|
| five whitespace-separated fields | the fields joined by single spaces |
| `@hourly` | `0 * * * *` |
| `@daily`, `@midnight` | `0 0 * * *` |
| `@weekly` | `0 0 * * 0` |
| `@monthly` | `0 0 1 * *` |
| `@yearly`, `@annually` | `0 0 1 1 *` |
| `@every <n><u>`, `n` a positive integer, `u` one of `m`, `h`, `d` | `every <n><u>` |
| anything else | `None` |

**`script_text`** returns exactly, with both values passed through `shlex.quote`:

```sh
#!/bin/sh
# Written by `hermes factory apply` for factory <factory_slug>. Changes are lost on the next apply.
exec hermes factory run <quoted factory_slug> --automation <quoted automation>
```

**`clear`** removes every job from `board.cron_jobs()` whose name starts with `of-<factory_slug>.`, then deletes every file in `scripts_dir` matching `of-<factory_slug>.*.sh`. A missing `scripts_dir` is not an error. **`sync`** calls `clear`, creates `scripts_dir` if needed, writes each distinct script with mode `0o755`, then calls `board.cron_create(job.name, job.schedule, job.script)` for each job in order. `BoardError` propagates from both.

- [ ] **Step 1: Write the failing tests** in `test_automations.py`. Build trees with `helpers.make_tree` and load them with `loader.load_tree`; use `helpers.FakeBoard` and a temporary scripts folder.

```python
def test_hermes_schedule(self):
    for given, want in [("0 9 * * 1", "0 9 * * 1"), ("  */5   * * * *  ", "*/5 * * * *"),
                        ("@hourly", "0 * * * *"), ("@daily", "0 0 * * *"), ("@midnight", "0 0 * * *"),
                        ("@weekly", "0 0 * * 0"), ("@monthly", "0 0 1 * *"), ("@yearly", "0 0 1 1 *"),
                        ("@annually", "0 0 1 1 *"), ("@every 2h", "every 2h"), ("@every 45m", "every 45m"),
                        ("@every 1d", "every 1d"), ("@every 90s", None), ("@every 1h30m", None),
                        ("@every 0h", None), ("@reboot", None), ("0 9 * *", None)]:
        self.assertEqual(automations.hermes_schedule(given), want, given)

def test_plan_names_jobs_by_factory_automation_and_schedule(self):
    # automations "nightly" (schedule name "main", cron "0 2 * * *"; second trigger unnamed, "@daily")
    # and "GitHub PR labeled" (one github trigger, one schedule trigger named "Sweep 1", cron "0 9 * * 1")
    jobs, findings = automations.plan(tree, "demo")
    self.assertEqual([(j.name, j.automation, j.schedule, j.script) for j in jobs], [
        ("of-demo.github-pr-labeled.sweep-1", "GitHub PR labeled", "0 9 * * 1", "of-demo.github-pr-labeled.sh"),
        ("of-demo.nightly", "nightly", "0 0 * * *", "of-demo.nightly.sh"),
        ("of-demo.nightly.main", "nightly", "0 2 * * *", "of-demo.nightly.sh")])
    self.assertEqual(findings, [])

def test_plan_skips_disabled_empty_and_inexpressible(self):
    # "off": enabled: false; "blank": body "  \n"; "fast": cron "@every 90s"; "ok": cron "@hourly"
    # jobs == only of-demo.ok; finding codes sorted ==
    #   ["I_AUTOMATION_DISABLED", "W_NOT_ENFORCED", "W_NOT_ENFORCED"]; each message names its automation

def test_plan_refuses_clashing_job_names(self):
    # automations "Night Run" and "night-run", each with one unnamed schedule trigger
    # -> one job (the first by name), one E_SCHEDULE_JOB_NAME error naming "of-demo.night-run" and the other automation

def test_plan_ignores_automations_without_schedule_triggers(self):
    # only a github trigger -> ([], [])

def test_script_text_quotes_names(self):
    text = automations.script_text("demo", "it's a PR sweep")
    self.assertEqual(text.splitlines()[0], "#!/bin/sh")
    self.assertEqual(shlex.split(text.splitlines()[-1]),
                     ["exec", "hermes", "factory", "run", "demo", "--automation", "it's a PR sweep"])

def test_sync_replaces_the_factorys_jobs_and_scripts(self):
    # before: board has jobs "of-demo.old", "of-demo.nightly" twice (a duplicate), "of-demo2.keep", "other";
    #         scripts folder has of-demo.old.sh, of-demo2.keep.sh, notes.txt
    # sync([of-demo.nightly, of-demo.nightly.main], factory_slug="demo", ...)
    # after: sorted job names == ["of-demo.nightly", "of-demo.nightly.main", "of-demo2.keep", "other"];
    #        scripts folder == {"of-demo.nightly.sh", "of-demo2.keep.sh", "notes.txt"};
    #        of-demo.nightly.sh is executable and equals script_text("demo", "nightly")

def test_sync_with_no_jobs_only_clears(self):
def test_clear_without_a_scripts_folder(self):
    # scripts_dir does not exist -> no error, jobs with the prefix removed

def test_sync_stops_at_the_job_hermes_refuses(self):
    # board.cron_fail = {"61 9 * * 1": "Invalid cron expression"} -> BoardError;
    # the jobs created before it are still on the board
```

In `test_validate.py`:

```python
def test_schedule_findings_are_part_of_validation(self):
    # a tree with a disabled schedule automation and one whose cron is "@every 90s":
    # validate_path(...).ok is True; codes include "I_AUTOMATION_DISABLED" and a W_NOT_ENFORCED whose
    # message contains "cannot be expressed"

def test_clashing_job_names_fail_validation(self):
    # automations "Night Run" and "night-run": .ok is False, "E_SCHEDULE_JOB_NAME" in codes
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests python -m unittest tests.test_automations tests.test_validate -v`
Expected: `ModuleNotFoundError: automations`, and the two validation tests fail.

- [ ] **Step 3: Implement `automations.py`**, with the same `try: from . import … / except ImportError: import …` import pattern as the other modules.

- [ ] **Step 4: Wire it into `validate.validate_path`**: where `classify` is called, also add `automations.plan(tree, slug(resolved.name))[1]` to the findings.

- [ ] **Step 5: Run the whole suite**

Run: `docker compose --profile tests run --rm tests`
Expected: OK. The conformance tests over `factories/examples` still pass: no example gains an error.

- [ ] **Step 6: Commit** with the message `Plan a factory's cron jobs and sync them with Hermes`.

---

### Task 3: `apply` creates the jobs, `remove` clears them

**Files:**
- Modify: `plugin/open-factory/compile.py`, `plugin/open-factory/cli.py`
- Test: `plugin/open-factory/tests/test_compile.py`, `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: `automations.plan`, `automations.sync`, `automations.clear`, `paths.scripts_dir`.
- Produces: `Compiled.schedules: list[dict]`, default `[]`, each `{"job": str, "automation": str, "schedule": str}`, written to `compiled.json`. A `compiled.json` from before this task has no such key and still loads.

Order inside `_apply`: everything it does today, then write `compiled.json` (with `schedules` filled from `plan`), then `automations.sync`. So when Hermes refuses a job, `BoardError` leaves the factory applied and listed, and `cli._apply` prints `Failed: …` and exits 1 as it already does for `BoardError`. `remove` calls `automations.clear` first, before deleting profiles.

After `Applied <name>: …`, `cli._apply` prints one line per schedule: `Scheduled <job> (<schedule>, UTC) for automation '<automation>'.`

- [ ] **Step 1: Write the failing tests.** In `test_compile.py`, with `helpers.apply_tree`:

```python
def test_apply_creates_the_schedule_jobs(self):
    # tree with automation "nightly" (schedule name "main", cron "0 2 * * *")
    # board.crons values == [{"name": "of-<slug>.nightly.main", "schedule": "0 2 * * *", "script": "of-<slug>.nightly.sh"}]
    # (hermes_root / "scripts" / "of-<slug>.nightly.sh") exists
    # compiled.schedules == [{"job": "of-<slug>.nightly.main", "automation": "nightly", "schedule": "0 2 * * *"}]
    # compiled.json on disk has the same "schedules"

def test_reapply_leaves_exactly_the_wanted_jobs(self):
    # apply; add a hand-made duplicate of the job to board.crons; rename the automation folder to "weekly"; apply again
    # job names == ["of-<slug>.weekly.main"]; the nightly script is gone

def test_apply_with_a_refused_schedule_keeps_the_factory(self):
    # board.cron_fail = {"0 2 * * *": "Invalid cron expression"}; compiler.apply raises BoardError;
    # compiler.list_compiled() still lists the factory; clearing cron_fail and applying again succeeds with one job

def test_remove_clears_jobs_and_scripts(self):
    # after compiler.remove: no job name starts with "of-<slug>."; no of-<slug>.*.sh in the scripts folder

def test_old_compiled_json_without_schedules_loads(self):
    # delete the "schedules" key from compiled.json; load_compiled(slug).schedules == []
```

In `test_cli.py`:

```python
def test_apply_prints_scheduled_jobs(self):
    # stdout contains "Scheduled of-<slug>.nightly.main (0 2 * * *, UTC) for automation 'nightly'."
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests python -m unittest tests.test_compile tests.test_cli -v`
Expected: the new tests fail.

- [ ] **Step 3: Implement** the changes in `compile.py` and `cli.py` described above.

- [ ] **Step 4: Run the whole suite.** Expected: OK.

- [ ] **Step 5: Commit** with the message `Create a factory's cron jobs on apply and clear them on remove`.

---

### Task 4: What a firing starts

**Files:**
- Modify: `plugin/open-factory/store.py`, `plugin/open-factory/automations.py`, `plugin/open-factory/runtime.py`
- Test: `plugin/open-factory/tests/test_runtime_fire.py` (new), `plugin/open-factory/tests/test_store.py`, `plugin/open-factory/tests/test_automations.py`

**Interfaces:**
- Consumes: `Board.create_task(model=)`; `Compiled.resolved.automations[name] -> (Exec | None, frontmatter, body)`, `Compiled.models`, `Compiled.repos`, `Compiled.checkout`; `support.model_for`, `support.model_id`.
- Produces:

```python
# store.py: schema version 3
#   ALTER TABLE runs ADD COLUMN automation TEXT;   -- the automation that started the run, else NULL
#   ALTER TABLE runs ADD COLUMN overrides TEXT;    -- JSON {"worker": str, "model": str}, else NULL

# automations.py
@dataclass(frozen=True)
class Launch:
    request: str                    # the automation's body, stripped
    worker: str | None              # a non-foreman target; None for the factory's normal start
    entry_stage: str | None         # a stage target
    model: str | None               # a per-run model that differs from the target worker's applied model
    model_worker: str | None        # the worker `model` applies to; None when model is None
    extra_repos: tuple[str, ...]    # "owner/name" keys to check out besides compiled.checkout

def launch(compiled, name: str, settings: dict) -> Launch    # KeyError(name): no such automation; ValueError: empty body

# runtime.py
def start_run(self, factory, request, entry_stage=None, *, worker: str | None = None, automation: str | None = None,
              model: str | None = None, model_worker: str | None = None, extra_repos=()) -> str
def fire(self, factory: str, automation: str) -> str    # the new run's id
# RunError codes from fire: "unknown_factory", "unknown_automation", "empty_automation",
# "automation_active" (the exception also has .run = the open run's id and .status = its status)
```

**`launch` rules.** Stage-targeted (`"stage"` in the frontmatter): `entry_stage` is the stage; everything else `None` or empty. Otherwise the target is the frontmatter's `worker`, or the foreman: `worker` is the target only when it is not the foreman. `model` is `model_for(model_id(exec), settings)` when the frontmatter has `model` or `harness` and that value differs from `compiled.models[target]`, else `None`; `model_worker` is the target when `model` is set. `extra_repos` are the keys `owner/name` from `exec.required_repos` that are in `compiled.repos` and not in `compiled.checkout`, in order, without repeats. `launch` imports `support` inside the function.

**`start_run` rules.** `worker` given: one `single` assignment for that worker with `final=1`, `frames="[]"`, `entry_stage=None`, whether or not the factory has a blueprint; `worker` together with `entry_stage` is a `RunError("unknown_stage", …)`; an unknown worker is `RunError("unknown_worker", …)`. `extra_repos` get worktrees the same way `compiled.checkout` entries do. The run row stores `automation`, and `overrides` as JSON when `model` is set.

**`materialize`:** passes `model=<overrides.model>` to `create_task` for an assignment whose worker equals `overrides.worker`, and `model=None` otherwise. That covers a stage queued again after a missing `factory_advance`.

**`fire`:** loads the factory, calls `launch` (`KeyError` → `unknown_automation`, `ValueError` → `empty_automation`). Then, if a run of this factory with the same `automation` has status `running`, `waiting` or `paused`, raises `automation_active` for the newest such run. Otherwise calls `start_run`. The check and the insert are not one transaction; two firings in the same instant could both start. That needs duplicate jobs, which `apply` removes, so it is accepted.

**`describe`:** each run gains `"automation": <name or "">`.

- [ ] **Step 1: Write the failing tests.** In `test_store.py`:

```python
def test_version_2_store_gains_the_automation_columns(self):
    # build a store at user_version 2 with one run and one score (apply SCHEMA and SCHEMA_2 by hand, set user_version = 2)
    # Store(path): user_version == 3; the run and the score are still there;
    # the run's automation and overrides are NULL
```

In `test_automations.py`, building a compiled factory with `helpers.apply_tree` (`settings` `model_map: {"default": "local-model", "big": "other-model"}`); the factory has repositories `acme/api` and `acme/docs` (`deferred: true`), a foreman `lead`, a worker `auditor`, and a blueprint:

```python
def test_launch_for_the_foreman(self):
    # automation "sweep": no worker, body "\nRun the sweep.\n"
    # == Launch("Run the sweep.", None, None, None, None, ())

def test_launch_for_another_worker_with_overrides(self):
    # automation "audit": worker auditor, model big, requiredRepos [acme/docs]
    # == Launch(<body>, "auditor", None, "other-model", "auditor", ("acme/docs",))

def test_launch_model_equal_to_the_profiles_is_not_an_override(self):
    # automation with model "anything-unmapped" (maps to "local-model", the worker's model): model is None, model_worker is None

def test_launch_foreman_model_override_keeps_the_normal_start(self):
    # no worker, model big: worker is None, model == "other-model", model_worker == "lead"

def test_launch_for_a_stage(self):
    # stage: review -> Launch(<body>, None, "review", None, None, ())

def test_launch_unknown_and_empty(self):
    # launch(compiled, "nope", settings) raises KeyError; an automation with a blank body raises ValueError
```

In `test_runtime_fire.py`, with a `Runtime(store, FakeBoard, settings)` over the same factory:

```python
def test_fire_for_the_foreman_starts_at_the_blueprints_start(self):
    # run row: automation == "sweep", request == "Run the sweep.", entry_stage is None, overrides is None;
    # the first task is assigned to lead's profile; its "model" is None

def test_fire_for_another_worker_is_one_task_with_no_stages(self):
    # one assignment: kind "single", worker "auditor", final 1; no visits; the task's "model" == "other-model";
    # the run's workdir has a worktree folder for acme/docs
    # runtime.task_completed(task) -> the run is "done"

def test_fire_for_a_stage_ends_at_that_stages_scope(self):
    # entry_stage == "review"; the first assignment's stage == "review"

def test_only_the_target_workers_tasks_get_the_model(self):
    # fire the foreman-with-model automation; drive the run until a task for another worker exists:
    # lead's tasks have "model" == "other-model", the other worker's has None

def test_a_requeued_task_keeps_the_model(self):
    # fire the foreman-with-model automation; finish its first task on the board without factory_advance and call
    # runtime.task_completed: the task queued again for lead has "model" == "other-model"

def test_fire_skips_while_a_run_of_the_automation_is_open(self):
    first = runtime.fire(slug, "sweep")
    with self.assertRaises(RunError) as caught:
        runtime.fire(slug, "sweep")
    self.assertEqual((caught.exception.code, caught.exception.run, caught.exception.status),
                     ("automation_active", first, "running"))
    # still exactly one run with automation "sweep"

def test_fire_skips_while_the_last_run_is_paused_and_starts_after_cancel(self):
    # pause the first run (runtime._pause in a transaction): fire raises automation_active with status "paused";
    # runtime.cancel(first); fire returns a new run id

def test_another_automation_and_a_hand_started_run_do_not_block(self):
    # an open run from "audit" and one from start_run(slug, "by hand") do not stop fire(slug, "sweep")

def test_fire_unknown_automation_and_factory(self):
    # codes "unknown_automation" and "unknown_factory"; no run row is written

def test_start_run_with_an_unknown_worker(self):
    # start_run(slug, "x", worker="nobody") raises RunError "unknown_worker"; no run row, no workdir left behind

def test_describe_names_the_automation(self):
    # runtime.describe(run)[0]["automation"] == "sweep"; a hand-started run has ""
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests python -m unittest tests.test_store tests.test_automations tests.test_runtime_fire -v`
Expected: the new tests fail.

- [ ] **Step 3: Add schema version 3** to `store.SCHEMAS` (two `ALTER TABLE` statements).

- [ ] **Step 4: Implement `Launch` and `launch`** in `automations.py`.

- [ ] **Step 5: Implement the `runtime.py` changes**: `start_run`'s new options (check `worker` before making the workdir), `fire`, the model in `materialize`, `automation` in `_describe`. `RunError` gains optional `run` and `status` attributes, default `None`.

- [ ] **Step 6: Run the whole suite.** Expected: OK.

- [ ] **Step 7: Commit** with the message `Start runs from automations: worker and stage targets, per-run model and repositories`.

---

### Task 5: `hermes factory run --automation`, and version 0.4.0

**Files:**
- Modify: `plugin/open-factory/cli.py`, `plugin/open-factory/plugin.yaml`, `rig/checks/05-cron-script.sh`
- Test: `plugin/open-factory/tests/test_cli.py`

**Interfaces:**
- Consumes: `Runtime.fire`, `RunError.run`, `RunError.status`, `describe()["automation"]`.
- Produces: the command line the job scripts call, `hermes factory run <factory> --automation <name> [--json]`.

`request` becomes optional (`nargs="?"`). Behaviour of `run`:

| Arguments | Result |
|---|---|
| a request, no `--automation` | as today |
| `--automation NAME`, no request, no `--stage` | `fire`; prints `Started run <id> on board <board> (automation '<NAME>').`; exit 0. With `--json`: today's object plus `"automation": "<NAME>"` |
| … and a run of that automation is open | stdout `Skipped: run <id> started by automation '<NAME>' is still <status>.`; exit 0. With `--json`: `{"run": null, "skipped": "<id>", "status": "<status>"}` |
| `--automation` with a request, or with `--stage` | stderr `usage: hermes factory run <factory> "<request>" [--stage S], or: hermes factory run <factory> --automation <name>`; exit 2 |
| neither a request nor `--automation`, or a blank request | today's empty-request message; exit 2 |
| unknown factory or automation, or an automation with no body | the `RunError` message on stderr; exit 2 |

`hermes factory status <run>` prints `Automation: <name>` on the line after `Request:` when the run has one. The table from `status` without a run is unchanged. `VERSION` and `plugin.yaml` become `0.4.0`, and `rig/checks/05-cron-script.sh` expects `open-factory 0.4.0`.

- [ ] **Step 1: Write the failing tests** in `test_cli.py`, sharing one `home` and one `FakeBoard` across `run_cli` calls as the file's existing run tests do. The factory has a schedule automation `sweep` and one in a folder named `GitHub PR labeled`.

```python
def test_run_automation_starts_a_run(self):
    # code 0; stdout matches r"^Started run r[0-9a-f]{8} on board of-\S+ \(automation 'sweep'\)\.$"

def test_run_automation_json(self):
    # json.loads(stdout) has "run", "board", "tasks" and "automation" == "sweep"

def test_run_automation_is_skipped_while_one_is_open(self):
    # second call: code 0; stdout == f"Skipped: run {first} started by automation 'sweep' is still running.\n"
    # with --json: {"run": None, "skipped": first, "status": "running"}

def test_run_automation_with_spaces_in_its_name(self):
    # run_cli(["run", slug, "--automation", "GitHub PR labeled"]) -> code 0

def test_the_job_script_starts_a_run(self):
    # read the script apply wrote for "GitHub PR labeled"; shlex.split its last line, drop "exec", "hermes", "factory";
    # run_cli(<the rest>) -> code 0 and stdout starts with "Started run"

def test_run_automation_usage_errors(self):
    # ["run", slug, "do it", "--automation", "sweep"] -> 2
    # ["run", slug, "--automation", "sweep", "--stage", "review"] -> 2
    # ["run", slug] -> 2
    # ["run", slug, "--automation", "nope"] -> 2, stderr names 'nope'
    # in each case no run row is written

def test_status_shows_the_automation(self):
    # "Automation: sweep" is the line after "Request: …" in `status <run>`; absent for a hand-started run
    # `status <run> --json` has "automation": "sweep"

def test_version(self):
    # "open-factory 0.4.0" (update the existing assertion)
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker compose --profile tests run --rm tests python -m unittest tests.test_cli -v`
Expected: the new tests fail.

- [ ] **Step 3: Implement** the `run` changes, the `Automation:` line in `_run_text`, and the three version changes. Update the `run` subcommand's `description` to mention `--automation` and that a skipped firing exits 0.

- [ ] **Step 4: Run the whole suite.** Expected: OK.

- [ ] **Step 5: Commit** with the message `Add hermes factory run --automation and bump the plugin to 0.4.0`.

---

### Task 6: End to end in the rig, and the documents

**Files:**
- Create: `factories/local/cron-demo/` (`factory.yaml`, `workers/clerk/worker.md`, `automations/tick/automation.md`), `rig/e2e/07-cron.sh`
- Modify: `docs/rig-findings.md`, `README.md`, `rig/e2e/README.md`, `rig/checks/README.md`

**Interfaces:**
- Consumes: everything above, through the real `hermes` command in the rig.

`factories/local/cron-demo`: model it on `factories/local/spawn-demo` (same spec version and layout). Factory name `cron-demo`; no blueprint; one worker `clerk` with `workerRole: foreman`; one automation `tick` with a single trigger `provider: schedule`, `event: cron_fired`, `schedule: {name: weekly, cron: "0 9 * * 1"}` and the body `Reply with the single word: tock. Then finish the task.`

`rig/e2e/07-cron.sh`, in the style of `06-scorers.sh` and using `rig/e2e/lib.sh`:

1. Copy `/factories/local/cron-demo` to `/tmp/cron-demo` inside the container and replace the cron expression with the minute two minutes from now, UTC, every day (`<M> <H> * * *`, computed the way `rig/checks/05-cron-script.sh` computes it).
2. `hermes factory apply /tmp/cron-demo --allow-unenforced`. Its output must contain `Scheduled of-cron-demo.tick.weekly`, and `hermes cron list` must show that name.
3. Wait up to 300 s for a run to appear in `hermes factory status --json` with `factory == "cron-demo"` and `automation == "tick"`. No run: fail.
4. At once run `hermes factory run cron-demo --automation tick`. Its output must start with `Skipped: run <that run>`.
5. `wait_run <run> done paused cancelled`; it must be `done`.
6. Unless `KEEP=1`: `hermes factory remove cron-demo --force`, then `hermes cron list --all` must show no name starting with `of-cron-demo.` and `/opt/data/scripts` must hold no `of-cron-demo.*.sh`. Remove `/tmp/cron-demo` either way.
7. Print `RESULT: pass` or `RESULT: fail`, with the same failure diagnostics as `finish` in `lib.sh`.

- [ ] **Step 1: Write the demo factory and check it**

Run: `docker compose exec -T -u hermes hermes hermes factory validate /factories/local/cron-demo`
Expected: `OK: cron-demo can be applied.`, with `1 schedule automation: tick` under Honoured.

- [ ] **Step 2: Write `rig/e2e/07-cron.sh` and run it**

Run: `docker compose up -d && sh rig/e2e/07-cron.sh`
Expected: `RESULT: pass` within about ten minutes. If it fails because of plugin behaviour, stop and report with the script's output; do not weaken the script to make it pass.

- [ ] **Step 3: Run the earlier checks that this plan touched**

Run: `sh rig/checks/05-cron-script.sh` and `sh rig/e2e/01-linear.sh`
Expected: `RESULT: yes` and `RESULT: pass`. Then `hermes factory list` prints `No factories applied.` and `hermes cron list --all` shows no job whose name starts with `of-`.

- [ ] **Step 4: Update the documents**

- `docs/rig-findings.md`: a new numbered section, "How do `hermes cron` commands behave for script-only jobs?", holding the facts under "Observed in the rig" above; and an "End-to-end: cron automations" section with what `07-cron.sh` printed (the job name, how long after the scheduled minute the run appeared, how long the run took) and anything unexpected.
- `README.md`: a "Scheduled runs" section after "Scores": which automations get a job, the job name pattern, that schedules are UTC, how to fire one by hand (`hermes factory run <factory> --automation <name>`), that a firing is skipped while the last run it started is open, how to see the jobs (`hermes cron list`), and that `remove` deletes them. State plainly that a per-run model is passed to the board only when it differs from the worker's, and that this rig has one model, so that has not been run end to end.
- `rig/e2e/README.md`: a table row for `07-cron.sh`.
- `rig/checks/README.md`: check 05 now expects 0.4.0, if the file states a version.

- [ ] **Step 5: Run the unit suite once more.** Expected: OK.

- [ ] **Step 6: Commit** with the message `Add the cron end-to-end check and record its results`.

---

## After the last task

- `docker compose --profile tests run --rm tests` passes.
- `sh rig/verify.sh` prints `all checks passed`.
- `sh rig/e2e/07-cron.sh` printed `RESULT: pass`, which is the design's last end-to-end criterion (§12: "A cron automation starts a run on schedule").
- No factory is left applied and no `of-` cron job is left in Hermes.
