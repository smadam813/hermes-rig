# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Docker Compose rig that runs Hermes Agent v1.0.3 (image pinned by digest) sealed off from the Mac,
with all inference on the local oMLX server (port 8000). It also runs `open-factory`, a Hermes plugin
that validates and runs software factories written to the Open Factory Spec v0.1. The plugin is its own
private repository, `smadam813/hermes-open-factory`, checked out here as a git submodule at
`plugin/open-factory` (see "Changing the plugin" below); this file stays its developer guide. `README.md` is the
user guide for every `hermes factory` command; read it before changing behaviour a user sees, and keep
it in step with the code.

## Commands

Nothing is installed on the Mac. There is no host Python environment, linter or build step: Python
runs inside the Hermes image (Python 3.14).

```bash
docker compose up -d --build                      # start the stack
docker compose down                               # stop (add -v to delete Hermes state and workspaces)
sh rig/verify.sh                                  # isolation and reachability checks, PASS/FAIL per line

docker compose --profile tests run --rm tests                       # all plugin unit tests (no network)
docker compose --profile tests run --rm tests -p 'test_engine.py'   # one test file
docker compose --profile tests run --rm tests -k test_store         # tests whose name matches

docker compose exec -u hermes hermes hermes factory validate /factories/examples-0.1/blueprint-linear
sh rig/e2e/01-linear.sh                           # one end-to-end script (stack up, oMLX serving)
sh .claude/skills/generate-factory/prove.sh owner/name /abs/path/commands.txt   # prove setup:/check: lines in the container
```

- The `tests` service's entrypoint is already `unittest discover`, so anything after `tests` is a
  `unittest` option. Unit tests need neither the stack nor the model.
- `rig/e2e/*.sh` and `rig/checks/*.sh` run real tasks against the local model. Run them one at a time
  from the repository root; an e2e run can take 20 minutes. `KEEP=1` skips cleanup, `TIMEOUT=<s>`
  waits longer. See the README in each folder.
- `rig/checks/03-hooks.sh` and `09-tool-context.sh` edit `plugin/open-factory/__init__.py` and restore
  it with `git -C plugin/open-factory checkout`, which throws away uncommitted changes to that file.
- Always pass `-u hermes` to `docker compose exec`; it runs as root otherwise.

### Changing the plugin

`plugin/open-factory` is a submodule: its own repository, pinned here to one commit. A fresh clone or a
new worktree needs `git submodule update --init` first (an empty folder means no plugin in the stack and
no unit tests). To change the plugin:

1. In `plugin/open-factory`, work on a branch (`git -C plugin/open-factory switch -c <branch>`; a
   submodule checkout starts on a detached HEAD), commit there, and push to `hermes-open-factory`.
2. Merge it there, then point this repository at the new commit:
   `git -C plugin/open-factory switch main && git -C plugin/open-factory pull`, then
   `git add plugin/open-factory` and commit here.

A change that spans both (a plugin change with its README section or e2e script) is two pull requests,
the plugin's first. `git diff` here shows a plugin change only as a new submodule commit; read the diff
in the submodule.

### Seeing a change take effect

- `plugin/open-factory` is mounted read-only into the container. A new `hermes factory …` process
  picks up an edit at once, but the gateway and the worker profiles' processes are long-running:
  `docker compose restart hermes` before judging hooks, tools or the dispatch tick.
- A factory edited on the Mac must be applied again (`hermes factory apply`); runs use the compiled
  copy under `/opt/data/open-factory/factories/`.
- `rig/config/` is copied into the data volume at every start. Edit it there, never in the container.
  `verify.sh` compares the copy byte for byte, so a key Hermes appends to its config on first start
  has to be added to `rig/config/config.yaml` too (see the two commented keys at its end).
- The Compose project name is fixed (`factory`), so every checkout of this repository, git worktrees
  under `.claude/worktrees/` included, shares one set of containers and volumes. `docker compose up`
  from one checkout replaces the container that mounts another's plugin. Before trusting behaviour in
  the running stack, check which checkout it mounts
  (`docker inspect factory-hermes-1 --format '{{range .Mounts}}{{.Source}} {{end}}'`). The unit tests
  mount the checkout they are run from, so they are not affected.

## Layout

- `compose.yaml`: four services. `firewall` owns the network namespace and sets the outbound rules
  (model port and public internet allowed, private ranges dropped, fails closed); `hermes` joins it
  with `network_mode: service:firewall`. `config-init` copies `rig/config/` into the volume. `tests`
  is on demand.
- `plugin/open-factory/`: the plugin, a submodule (`smadam813/hermes-open-factory`). Flat modules,
  `tests/` beside them, vendored spec schemas in `schemas/` (copied unmodified; do not edit). Its unit
  tests read the example factories from this repository (`FACTORY_EXAMPLES` in the `tests` service).
- `factories/examples/`: Warp's examples at a pinned commit, unmodified, in Warp's `v1alpha1`
  dialect. `factories/examples-0.1/`: mechanical translations made by
  `factories/translate-v1alpha1.py`, and the unit tests' conformance fixtures. Never edit either by
  hand; re-run the script. `factories/local/`: this rig's own small demo factories, used by the e2e
  scripts.
- `factories/templates/base/`: the base of every generated factory (foreman, implementer, reviewer,
  a repo-guide skeleton). Keep it in step with the plugin; it is proven on the local model by
  `rig/e2e/09-base-template.sh` and validated by `tests/test_template.py`.
- `factories/generated/`: factories written by `/generate-factory`, one folder per repository. The
  skill never commits them; they are the person's to commit or not.
- `rig/hermes/toolchains/`: per-repository install scripts (`<owner>-<name>.sh`), run by the
  Dockerfile at build into `/opt/toolchains/<owner>-<name>/`. Rules in its `README.md`.
- `.claude/skills/generate-factory/`: the `/generate-factory` skill (`SKILL.md`) and `prove.sh`,
  which runs a repository's setup and check commands in a throwaway worktree in the container.
- `docs/superpowers/specs/` and `plans/`: designs and implementation plans.
  `docs/rig-findings.md`: how Hermes v1.0.3 was actually seen to behave in this rig, and e2e results.
  Check it before assuming how Hermes behaves, and add to it when a check or e2e run teaches
  something new.

## Plugin architecture

A factory goes through three steps, each building on the one before.

**Validate** (`validate.py` runs them in order): `loader` reads the tree from disk and never follows
symlinks; `schema` checks each file against the vendored JSON Schemas; `invariants` applies the
spec's cross-file rules; `blueprint` parses the stage graph; `resolve` works out inheritance (the
effective settings of each worker, automation and scorer); `support` sorts everything into what this
runtime honours, accepts without enforcing, or refuses. Every check returns `Finding`s, and the
severity is the report group: `error` = Refused, `warning` = Not enforced, `info` = Honoured. These
modules read defensively and report problems as findings; they do not raise on malformed input.

**Apply** (`compile.py`): one Hermes profile per worker (`of-<factory>-<worker>`), one board
(`of-<factory>`), a compiled copy of the factory, a clone of each repository marked `github: true`
in settings (`github.py` asks GitHub about it) and a scratch git repository for every other one, and,
through `automations.py`, one Hermes cron job per schedule trigger. A finished run's branch is pushed
and its pull request opened by `publish.py`.

**Run** (`runtime.py`, class `Runtime`): the Hermes Kanban board is the scheduler, and the plugin's
SQLite store (`store.py`, `/opt/data/open-factory/runs.db`) is the truth about where a run is.

- `engine.py` is the blueprint state machine and is pure: no I/O, store or board. A run's position
  is a stack of frames, one per nested scope.
- Workers move a run with four tools (`tools.py`: `factory_status`, `factory_advance`,
  `factory_gate`, `factory_spawn`), thin handlers over `Runtime`. `prompts.py` holds every piece of
  text a worker reads.
- **Store first, board second.** A change is committed to the store, then the board is told. A crash
  between the two is repaired by `Runtime.reconcile`, which `hooks.py` starts from the board's
  dispatch tick. Code that touches both must keep that order and be safe to repeat.
- Board hooks (`hooks.py`) fire in whichever process commits the board change: the root gateway, a
  worker profile's gateway, or the plugin's own `hermes kanban` subprocess. So the store is one
  shared file written by several processes: every write goes through `store.tx()`
  (`BEGIN IMMEDIATE`), and no `hermes` or `git` call happens inside a transaction.
- Hook callbacks and tool handlers never raise; failures go to `plugin.log` in the plugin home
  (`runtime.log_exception`).
- Scoring (`scorers.py`, `judge.py`) happens after the work, in a background pass, and never holds
  up a run.

### Conventions the code depends on

- **Two import forms in every module.** Hermes imports the plugin as a package; the tests import the
  modules flat (`tests/__init__.py` puts the plugin folder on `sys.path`). Each module therefore has
  `try: from .x import y` / `except ImportError: from x import y`. A new import must be added to
  both branches. `compile.py` shadows a builtin, so it is imported as `compiler`.
- **One module per outside command.** `board.py` is the only module that runs `hermes` (kanban,
  profile, cron), `repos.py` the only one that runs `git` and `github.py` the only one that runs `gh`.
  Tests swap them for fakes (`FakeBoard`, `FakeGitHub` and friends in `tests/helpers.py`) and never run the real `hermes` or reach the network.
- **Dependencies:** the standard library, `jsonschema`, `referencing` and `ruamel.yaml` only (all
  already in the Hermes image). No `import yaml`, no Hermes private modules, no reading Hermes's own
  database or files.
- **Paths** come from `paths.py`, which honours `OPEN_FACTORY_HOME` and `OPEN_FACTORY_HERMES_ROOT`;
  tests point these at temporary folders with `helpers.plugin_env`. Do not hardcode `/opt/data`.
- **Store schema changes** are a new `(version, statements)` entry appended to `SCHEMAS` in
  `store.py`; an existing `runs.db` is upgraded in place on open.
- **The version** lives in `cli.py` (`VERSION`) and `plugin.yaml`, and `rig/checks/05-cron-script.sh`
  expects it. Change all three together.
- **References in comments:** "rule N" is an execution rule in section 8 of
  `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md`; "finding N" is a numbered
  section of `docs/rig-findings.md`; "SPEC §N" is the Open Factory Spec.
- No hardcoded repository, organisation, worker or stage names in plugin code.

## Standing constraints

- Inference is local only. The root config sets `fallback_providers: []` and pins every auxiliary
  task to the local model; never add a cloud provider or fallback. Models named in factories are
  mapped to the local one by `model_map` in `rig/config/open-factory.yaml`.
- Secrets go in `.env` (gitignored) and nowhere else. The container has open internet access and holds
  one credential, `GH_TOKEN`, for repositories marked `github: true`. Those may be private (the owner
  decided so on 2026-12-13): a worker could send out anything in a clone, so keep the token fine-grained
  to the listed repositories. No other private code or secrets go into the rig. Hermes strips
  `GH_TOKEN` from tool subprocesses, so at start `rig/hermes/03-gh-config` writes it as `gh`'s login
  into the tmpfs `/run/gh` (`GH_CONFIG_DIR`); plugin code finds the token through `github.token()`,
  never by reading `GH_TOKEN` directly.
- The Hermes image stays pinned by digest; the `hermes` service is built from `rig/hermes/Dockerfile`
  on that pin (it adds `gh`).
