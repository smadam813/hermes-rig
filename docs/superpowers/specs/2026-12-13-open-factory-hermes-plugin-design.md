# Open Factory Spec runtime for Hermes Agent — design

Date: 2026-12-13
Status: awaiting approval

## 1. Intent

Build a Hermes Agent plugin that runs factories written to the
[Open Factory Spec](https://github.com/warpdotdev/open-factory-spec) v0.1, and a
Docker Compose rig to try it on one Mac.

**Why.** The owner wants to find out whether a "software factory as code" can run on
their own hardware: Hermes as the agent, a local model for inference, nothing in the
cloud. The longer-term picture (not built now) is that a domain team with a Hermes
deployment could write their own factory files and run them with this plugin. So the
plugin must be a general engine; all domain knowledge lives in factory files.

**Who it is for now.** One person, testing the concept on a Mac Studio.

## 2. Goals, non-goals, anti-goals

### Goals

1. `docker compose up` gives an isolated Hermes that uses the host's oMLX server and
   has the plugin loaded. Tearing it down leaves nothing on the Mac outside this
   repository.
2. The plugin loads an unmodified Open Factory Spec tree, validates it, and reports
   clearly what it will and will not honour.
3. A request handed to a factory moves through its blueprint: stages, natural-language
   transitions, nested scopes and human gates, with each spec worker running as its own
   Hermes profile.
4. Work in flight is visible on Hermes's task board in the web UI and from the
   terminal.
5. Finished work can be graded by the factory's scorers.
6. Scheduled (cron) automations start work on their own.

### Non-goals (first version)

- GitHub or any other forge access. The rig is fully local: no credentials in the
  container, work happens in scratch repositories, "open a pull request" means "commit
  to a branch".
  Changed on 2026-12-13 for repositories marked github: true; see 2026-12-13-real-repositories-design.md.
- Event- and webhook-triggered automations, custom webhooks, integrations (Slack,
  Linear, Jira), MCP servers, cloud providers.
- Runners (sandbox OS, image, compute shape) and enforced network policy.
- Benchmarks.
- Non-Hermes harnesses (`harness.type` other than the runtime default).
- A custom dashboard page drawing the blueprint as a graph.
- Packaging for other people's deployments (catalog listing, pip package, Azure).
- Per-factory network rules. The rig has one fixed outbound rule (section 6: public
  internet allowed, private networks blocked); a factory's own `networkPolicy` is still
  not enforced.

### Anti-goals

- **Silently ignoring governance.** A factory that asks for something the runtime cannot
  enforce must say so at validate/apply time, never mid-run and never not at all.
- **Domain assumptions in the plugin.** No hardcoded worker names, stage names or
  workflows. Hermes-specific settings in a factory go under the spec's `x-hermes`
  extension key.
- **Touching the Mac.** Nothing is installed on the host and nothing is written outside
  this repository and Docker volumes.
- **Depending on Hermes internals.** Use documented plugin APIs, tools and CLI. Do not
  import private modules such as `kanban_db` or monkey-patch.

## 3. Constraints and fixed inputs

Decided by the owner:

- Inference: local oMLX server on the host, port 8000 (currently bound to `127.0.0.1`,
  `allow_unauthenticated_inference: true`).
- Model: `Qwen3.8-Flash-Next-oQ6e-mtp` only. Context window 1,048,576 tokens.
- Hermes auto-compaction at 40% of the context window.
- Hermes runs in Docker Compose, isolated from the Mac.
- Fully local first version (no GitHub).
- The Hermes web UI is reachable from the Mac's browser.
- Build on Hermes's task board (approach A below).

From the environment:

- Host: Apple Silicon Mac, Docker Desktop 29.10, Compose v5.8, oMLX 0.8.5 as a brew
  service.
- Hermes official image `nousresearch/hermes-agent` (arm64 available), state under
  `/opt/data`, PID 1 is s6-overlay; do not override the entrypoint.
- Open Factory Spec is v0.1 and may change. Vendor its JSON Schemas at a pinned commit.
- The owner already runs a sealed Hermes on this Mac, in a separate project.
  Its model settings are proven with this model and are reused. Its infrastructure
  pattern is not copied wholesale; the owner asked for a better setup where one exists
  (section 6). This project must not depend on, modify, stop, or share volumes or ports
  with that project.
- Hermes version (owner's decision): the latest stable release, not the version that other
  project runs. Today that is **v1.0.3** (released 2026-12-12; `stable` and `latest` point to
  it), pinned as `nousresearch/hermes-agent:v1.0.3@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761`.
  Not release candidates or `main`. The image is not on this machine yet: the first
  start downloads about 1.2 GB. Upgrading later is a deliberate edit of the pin.
- What was checked where: live checks on 2026-12-13 used the v1.0.1 image that was
  already local; the source read was of the main branch, one day after v1.0.3. Neither
  is v1.0.3 itself, so step 0 repeats the quick checks on the pinned image.
- Python inside the image: no `pip`, the environment is sealed, and a hand-mounted
  plugin's `python_dependencies` are not installed. `jsonschema` 4.26 and Hermes's own
  `hermes_yaml` (ruamel) are importable; `yaml` (PyYAML) is not. The plugin uses only
  the standard library, `jsonschema` and `hermes_yaml`.

## 4. Approaches considered

**A. Build on Hermes's task board (kanban). Chosen.** Applying a factory creates one
Hermes profile per spec worker and one board. A unit of work is a task; stages staffed
by another worker become further tasks; gates are blocked tasks awaiting a human. The
plugin holds the blueprint graph and run state and enforces legal transitions.
Gains: durable across restarts, visible, retries and human blocking already exist,
least code. Costs: the dispatcher polls on a timer, and each worker is its own process,
so concurrency must be capped.

**B. One foreman session delegating to subagents.** Fast and simple, but subagents
inherit the parent's setup (workers are not distinct), nesting is one level, gates need
an open session, nothing survives a restart. Furthest from the spec.

**C. Plugin-owned engine.** The plugin keeps all state and launches worker processes
itself. Exact control, but rebuilds scheduling, retries, blocking and result passing
that the board already provides.

The owner picked A: closest to the spec's shape for the least code; its costs are
tuning knobs.

## 5. Repository layout

My call; the builder may adjust names.

```text
hermes-rig/
├── compose.yaml
├── .env.example                 # web UI sign-in values; .env is gitignored
├── rig/
│   ├── config/                  # root Hermes config.yaml and SOUL.md, copied in at start
│   └── firewall/                # outbound firewall image (Dockerfile, firewall.sh)
├── plugin/open-factory/         # the plugin; self-contained, mountable anywhere
│   ├── plugin.yaml
│   ├── __init__.py              # register(ctx)
│   ├── schemas/                 # vendored spec JSON Schemas, pinned
│   ├── loader.py  validate.py  resolve.py
│   ├── compile.py               # factory -> profiles, board, cron jobs
│   ├── engine.py                # blueprint graph, run state, transitions, gates
│   ├── tools.py  hooks.py  cli.py
│   ├── scorers.py  automations.py
│   └── tests/
├── factories/                   # factory trees to try (mounted read-only)
└── docs/
```

## 6. The Docker Compose rig

One self-contained `compose.yaml`, run with plain `docker compose` commands. Compose
project name `factory`.

### Network: public internet yes, everything private no

Owner's decision: workers keep general internet access, because research is a
legitimate part of factory work (looking things up, reading documentation, fetching
packages). What they must not reach is the home network or the Mac.

This is the rule the owner's other setup already enforces, and its mechanism is reused because
it is proven on this machine and transparent to every tool (no proxy settings that some
programs ignore):

- **`firewall`** — a small container that owns the network and sets outbound packet
  rules, then idles. Allowed: the public internet, and the Mac's model server port
  (8000) only. Blocked: private and link-local address ranges (the home network, the
  router), every other port on the Mac, and other containers. IPv6 is off. It fails
  closed: nothing leaves until the rules are in place, and Hermes does not start until
  the firewall reports healthy.
- **`hermes`** shares the firewall's network. Its model `base_url` is
  `http://host.docker.internal:8000/v1`.
- The web UI is published by the firewall service to this Mac only, on
  `127.0.0.1:9121` (the other project holds 9120).

The firewall's files are copied into this repository (`rig/firewall/`); nothing is
shared with the other project.

What still protects the Mac with open internet: the container holds no credentials,
mounts nothing from the Mac except the plugin and factory folders read-only, and cannot
reach local services. What open internet does allow: a worker can fetch and run
anything public, and could send out whatever is inside the container (the scratch
repositories). That is accepted for this test rig; do not put private code or secrets
in it without revisiting this.

Changed on 2026-12-13 for repositories marked github: true; see 2026-12-13-real-repositories-design.md.

### Other services and storage

- **`config-init`** — one-shot container that copies `rig/config/` (read-only) into the
  data volume at every start. Kept from the other project's design because Hermes rewrites and
  re-owns its config files; copying keeps this repository the source of truth for the
  root config without mounting host files into Hermes.
- **`hermes`** — the pinned image, command `gateway run`, with a health check and a
  memory limit (my call: start at 8g, since each worker profile runs its own gateway
  process; tune after first runs). Bind mounts, read-only: `./plugin/open-factory` at
  `/opt/data/plugins/open-factory`, and `./factories` at `/factories`.
- **Two volumes**, so work can be wiped without wiping Hermes: `hermes-data` at
  `/opt/data` (Hermes state, profiles, run store) and `workspaces` at `/workspaces`
  (the scratch repositories factories work on). `docker compose down -v` resets both.
- **`tests`** — under a Compose profile so it only runs when asked: runs the plugin's
  unit tests inside the same pinned image, with no network. Because the image cannot
  install packages, tests use Python's built-in `unittest`.

The model server must be running on the Mac first.

### Root Hermes config

Model settings follow the owner's proven file:

```yaml
model:
  default: "Qwen3.8-Flash-Next-oQ6e-mtp"
  provider: custom
  base_url: http://host.docker.internal:8000/v1
  api_key: "none"
  context_length: 1000000        # server limit is 1,048,576
fallback_providers: []           # never fall back to a cloud provider
agent:
  reasoning_effort: xhigh        # this model accepts low, medium, xhigh only
compression:
  enabled: true
  threshold: 0.40
auxiliary:                       # every side task pinned to the same local model
  compression: { base_url: ..., model: ..., timeout: 300 }
  # vision, approval, title_generation, mcp, background_review, curator likewise
nous:
  guest: false                   # no anonymous cloud identity
terminal:
  backend: local                 # the container is the sandbox
webapp:
  enabled: true
  host: 0.0.0.0                  # inside the container; published to 127.0.0.1 only
  port: 9120
plugins:
  enabled: [open-factory]
  disabled: [google, qqbot, weixin, hermes-mobile-app-connector]
kanban:
  max_in_progress: 2             # my call: start low
  dispatch_interval_seconds: 10  # my call: default 60 makes hand-offs feel slow
```

Check each key against v1.0.3's config version when the rig first starts.

Approvals: factory workers run unattended, so a setting that denies every "dangerous"
command would stall them. My call: inside this sealed, credential-free container,
unattended runs may execute commands without approval. State this in the README.

**Web UI.** The Webapp (`http://localhost:9121` on the Mac) is Hermes's current UI. It
requires sign-in when bound beyond loopback; username and password come from
`HERMES_DASHBOARD_BASIC_AUTH_USERNAME` / `_PASSWORD` in a gitignored `.env`. The Webapp
ships a Kanban page as a bundled plugin that is off by default; it is switched on under
Capabilities > Plugins (or by config if a key exists; builder to check). The older
`hermes dashboard` (port 9119) also has the board but is deprecated; use it only if the
Webapp's Kanban page turns out to be unusable.

## 7. How a factory maps onto Hermes

| Spec | Hermes | Notes |
|---|---|---|
| Factory (`name`) | One board, plus a compiled copy under `/opt/data/open-factory/<factory>/` | |
| Worker (`workers/<name>/worker.md`) | One profile, `of-<factory>-<worker-slug>` | Body → `SOUL.md`. Names are slugged to Hermes's rule `^[a-z0-9][a-z0-9_-]{0,63}$` (some examples have spaces); a slug collision or over-long name is an error. See "Profiles" below. |
| `workerRole: foreman` | The profile that receives new work | |
| Skills (shared and per-worker) | Copied into each profile's skills | Per-worker wins on name collision (spec §4). |
| `model` / `harness` | Profile model | See "Models" below. |
| `repositories`, `requiredRepos` | Local git repositories inside the container | Plugin config maps `owner/name` to a path; the rig creates a scratch repo for any that are missing. Tasks work in a git worktree on a branch named for the run. |
| Blueprint | Run state in the plugin + tasks on the board | Section 8. |
| Gate | A blocked task (`needs_input`) | Answered from terminal or dashboard. |
| Cron automation | A Hermes cron job that starts a run | Spec cron is UTC. |
| Scorer | A judge call after a task completes | Section 9. |
| `secrets` | Names checked against the container environment | Missing names are warnings. Values never read into files. |

### Profiles

Confirmed in v1.0.1: a profile is any folder under `/opt/data/profiles/<name>/`
containing `SOUL.md` or `config.yaml`, and the board's dispatcher will run tasks for a
profile created purely by writing files. Three things `apply` must do for each one,
because profiles inherit nothing from the root:

- Write a complete `config.yaml`: the root config's model, auxiliary, compression,
  approvals and related blocks, with the worker's model applied. A profile with no
  resolvable model is refused by the dispatcher.
- Make the plugin visible: each profile loads plugins only from its own
  `profiles/<name>/plugins/`. `apply` links the root plugin folder there and lists
  `open-factory` in that profile's `plugins.enabled`.
- Keep `kanban.dispatch_profiles` unset, or include every worker profile in it.

Each worker's turn runs under that profile's own gateway, which Hermes starts on demand.
Plugin hooks for task completion and blocking therefore fire in the worker profile's
process, and claim hooks fire in the root gateway. The plugin's run store must be one
shared location under `/opt/data/open-factory/` (not per-profile plugin data) and must
tolerate several processes writing at once.

### Models

Factory files name models that do not exist locally (the examples use Claude model
ids). The plugin has a `model_map` setting with a `default`. In this rig the default
maps every model to `Qwen3.8-Flash-Next-oQ6e-mtp`, and validation prints which
substitutions were made. An explicit `harness` with a `type` the runtime does not
provide is an error unless the `model_map` default is set, in which case it is a
warning and the harness's `model` is mapped the same way.

### What validation reports

`validate` and `apply` sort every part of a factory into three groups and print them:

- **Honoured:** workers, skills, blueprint, gates, cron automations, scorers,
  inheritance rules.
- **Accepted but not enforced (warning):** runners, `secrets` not present, model
  substitutions, `mcpServers`, `integrations`, `cloudProviders`, non-cron automations,
  webhooks, benchmarks, `deferred` repositories.
- **Refused (error):** schema violations, any cross-file invariant in spec §5, and a
  restrictive `networkPolicy` (for example `{}`, deny all) unless the user passes
  `--allow-unenforced`, because quietly running a deny-all factory with open network
  would be unsafe.

## 8. Running a blueprint on the board

### Run state

The plugin keeps a small store under `/opt/data/open-factory/` (SQLite; builder's call
on schema) recording, per run: factory, original request, the stack of scopes, the
current stage in each, every stage visit with its outputs, gate questions and answers,
and the board task ids involved. The board is the scheduler; this store is the source
of truth for where a run is in the blueprint.

### Tools given to workers

- `factory_status()` — the current stage, its prompt, expected `inputs`/`outputs`,
  open gates, and the legal next edges with their `when` text.
- `factory_advance(to, outputs, reason, gates)` — record the stage's outputs and choose
  the next stage. Rejected unless `to` is a legal edge from the current stage (or
  `end`), the declared `outputs` are present, and every gate on the stage is settled
  (see "Gates are enforced" below).
- `factory_gate(gate, question)` — open a gate declared on the current stage early,
  mid-stage; the task blocks until a human answers.
- `factory_spawn(worker, prompt)` — only for factories without a blueprint: start a
  child run on another worker, allowed per `spawnableBy`.

A system-prompt section tells each worker it is inside a factory run and to use these
tools; the stage prompt itself comes from `factory_status`/`factory_advance`.

### Execution rules

1. `hermes factory run <factory> "<request>"` creates a run and a task for the foreman
   profile, positioned at the root scope's `start` target.
2. **Same worker, next stage:** when the chosen next stage is staffed by the same worker
   that is driving the scope, `factory_advance` returns the next stage's prompt and the
   worker continues in the same session. This is the spec's "inline" case.
3. **Different worker:** the current task completes, and a new task is created for the
   other worker's profile, linked as dependent on the task that just finished. Its body
   carries the stage prompt, the declared `inputs` drawn from run state, and the
   request. When that worker calls `factory_advance(outputs=…)` and completes, control
   returns to the scope's driving worker.
4. **Choosing the transition after another worker's stage** is the driving worker's job
   (spec §5.3). If the stage has exactly one unconditional edge, the plugin follows it
   with no model call. Otherwise it creates a short routing task for the driving worker
   containing the stage's outputs and the legal edges; that worker calls
   `factory_advance`.
5. **Nested scopes** work the same way one level down: the nested scope's worker drives
   its stages, and reaching `end` returns outputs to the parent scope.
6. **Gates are enforced by the plugin, not left to the worker** (my call, following the
   "no silently ignored governance" anti-goal). Gates on a stage are checked in their
   declared order when the worker tries to advance:
   - A gate with no `when` always opens. `factory_advance` is refused until it has a
     human answer; the plugin opens it and blocks the task itself.
   - A gate with a `when` needs a decision. The worker must state for each such gate,
     in the `gates` argument, whether the condition holds and why. An advance that
     omits a conditional gate is refused. If the worker says it holds, the gate opens.
     The worker's stated decision is recorded in run state so it can be audited and
     scored.
   - An open gate blocks the task with the gate's prompt. The human answers with
     `hermes factory answer <run> "<text>"`. The free-text answer is stored under the
     gate name; the worker then resumes, reads it against the gate's declared
     `outputs`, and either advances (edges may refer to the answer by gate name) or
     reopens the gate with a follow-up question if the answer does not settle it.
   - `hermes factory answer` writes the answer as a comment on the task and unblocks
     it. Answering in the web UI (comment, then unblock) works the same way: Hermes has
     no hook for a human unblock, but an unblocked task is re-run as a new session whose
     context includes the comment thread, and the plugin records the answer from the
     comments when that run starts.
7. Reaching `end` in the root scope completes the run.
8. Successor tasks are created only after the current task has completed successfully,
   so a crashed worker does not spawn follow-on work.
9. **A task that ends without a legal advance** (crashed, failed, or finished on the
   board without calling `factory_advance`, which is the likely failure with a local
   model): the plugin re-queues the same stage with a short note saying what was
   missing, at most twice (my call). After that the run is paused at that stage and
   shown as such in `hermes factory status`. `hermes factory resume <run>` re-queues it
   once more; `hermes factory cancel <run>` ends it.
10. **Runs that start at a stage.** A run may enter the blueprint at any stage (used by
    stage-targeted automations). It proceeds normally from there and ends when it
    reaches `end` of that stage's scope; it does not continue into the parent scope.

### Known deviation from the spec

The spec says all stages staffed by one worker share one conversation. Here that holds
only for consecutive stages. Confirmed in Hermes's source: every run of a task is a new
session; an unblocked or retried task does not resume its earlier conversation. So
when control leaves a worker and later returns (a hand-off, a gate, a retry), the
worker starts fresh, and the task body plus run state carry the history: the request,
each stage visited with its outputs, gate answers, and where the run is now.

### Notes for the builder from Hermes v1.0.1

- Create tasks from the plugin's CLI command with `hermes kanban create … --json`
  (returns the task id). From a tool running inside a worker, use the `kanban_create`
  tool via `ctx.dispatch_tool`. Workers can create tasks and comment, can change only
  their own card, and cannot unblock.
- Board tasks have `workflow_template_id` and `current_step_key` fields, and
  `kanban create` has a `--goal` mode that keeps a worker going until a judge agrees
  the card is done. Look at both before building stage tracking and the
  "ended without advancing" retry; reuse them if they fit.
- A completed task's transcript is found through the `owner_admitted` event for its
  run, which names the profile's session store and session id.
- `ctx.register_cli_command(name, help, setup_fn, handler_fn=None, description="")`.
  It is skipped under `plugins.isolation: host`; the default (`in_process`) is fine.

### Factories without a blueprint

New work goes to the foreman as a single task. The foreman may call `factory_spawn` for
workers that allow it. There are no stages or gates.

## 9. Scorers

After a task completes, the plugin finds scorers that target its worker, its stage, or
(for the root task finishing) the whole run (`scopeMode: task`). Subject to
`samplingRate`, it sends the scorer's rubric, labels and the relevant conversation
transcript to the model and records the returned label and score. The judge model
follows `scorerDefaults` through the same `model_map`. Results are stored in the
plugin's store and shown by `hermes factory scores`, with pass/fail against
`passingScore`. Scoring runs after the fact and never blocks a run.

## 9a. Cron automations

Honoured in the first version: automations whose triggers are `provider: schedule`.
An automation with both schedule and non-schedule triggers has its schedule triggers
honoured and the others reported as not enforced.

- The automation's body is the run's request.
- Target `worker` (foreman when omitted): starts a run with that worker. If the factory
  has a blueprint and the target is the foreman, the run starts at the blueprint's
  `start`; a non-foreman worker target is a single task for that worker with no stages.
- Target `stage`: starts a run at that stage (section 8, rule 10).
- Per-run overrides: `model`/`harness` go through `model_map`; `requiredRepos` are added
  to the worker's; `secrets`, `runner` and `mcpServers` follow section 7's "not
  enforced" rules.
- A fired job starts the run deterministically, with no model call deciding whether to
  do so: a Hermes cron job in script-only mode (`hermes cron create --no-agent --script
  … --timezone UTC`). The script must live in `/opt/data/scripts/` and calls
  `hermes factory run`. `--timezone UTC` matters: Hermes otherwise reads cron
  expressions in local time, and the spec says UTC.

## 10. Commands

Terminal (via `docker compose exec hermes …`):

- `hermes factory validate <path>` — check a tree; print the three groups from section 7.
- `hermes factory apply <path> [--allow-unenforced]` — validate, then create or update
  profiles, board and cron jobs. Safe to repeat. Refuses to change a factory that has
  runs in progress unless `--force`.
- `hermes factory list` / `hermes factory remove <factory>`.
- `hermes factory run <factory> "<request>"` — start a run.
- `hermes factory status [<run>]` — where each run is: stage, waiting on whom.
- `hermes factory answer <run> "<text>"` — answer an open gate.
- `hermes factory resume <run>` / `hermes factory cancel <run>` — restart or end a
  paused run.
- `hermes factory scores [<factory>|<run>]`.

In chat: `/factory status`.

## 11. Order of work

**Step 0 — rig.** Stand up the rig and confirm it end to end before any plugin logic.

Confirmed on this machine on 2026-12-13 with the v1.0.1 image; repeat quickly on the
pinned v1.0.3 image:

- A container reaches oMLX at `host.docker.internal:8000` with oMLX still bound to
  `127.0.0.1`, and the Qwen model returns well-formed tool calls. (Independent of the
  Hermes version.)
- A profile made by writing files is listed, accepts board tasks, and is picked up by a
  dispatcher dry run.
- `hermes kanban create --json` returns the task id.
- `jsonschema` and `hermes_yaml` import inside the image.
- The Webapp bundle includes the Kanban plugin.

Confirmed by reading Hermes's source (main branch), so verify quickly in the rig:

- Plugin discovery is per profile; hook payloads and where hooks fire; no session
  resume; cron script-only jobs; CLI registration signature.

Still to check in the rig:

1. The network rules hold on the pinned image: Hermes reaches the model and a public
   website; the home network, the router and other ports on the Mac are refused; the
   Webapp opens at `localhost:9121`.
2. The plugin loads in the root gateway and in a worker profile via a linked plugin
   folder, and a plugin tool is callable by a board worker.
3. A real (not dry-run) task dispatched to a file-made profile runs against oMLX and
   completes.
4. The Webapp's Kanban page can be switched on and shows the board; whether a config
   key can switch it on without clicking.
5. A cron script can call the plugin's CLI command.

If any of 1, 2, 3 or 5 fails with no documented alternative, stop and bring it back to
the owner.

**Step 1 — validator.** Loader, schema validation, cross-file invariants, inheritance
resolution, and `hermes factory validate`. Useful alone.

**Step 2 — workers and blueprints.** `apply`, `run`, the tools, the execution rules,
gates, `status`, `answer`.

**Step 3 — scorers.**

**Step 4 — cron automations.**

## 12. Testing and what "done" looks like

- **Unit tests** for loading, validation, inheritance and the blueprint engine (legal
  edges, nested scopes, gates), using Warp's example factories
  (`warpdotdev/warp-factory-examples`, copied into the repository at a pinned commit) as
  fixtures. Tests run in the `tests` container, not on the host.
- **Conformance:** every example factory in that repository passes `validate` with no
  errors other than the deliberate refusals in section 7.
- **End to end in the rig**, using unmodified examples:
  - `blueprint-linear` runs from request to `end`.
  - `blueprint-human-gate` pauses at its gate and continues after `factory answer`.
  - `blueprint-revision-loop` loops and exits.
  - One multi-worker example (for instance `product-change-implementation`) hands work
    between profiles, visible as separate tasks on the board, against a scratch
    repository.
  - A factory with a scorer produces a recorded score.
  - A cron automation starts a run on schedule.
- The end-to-end checks prove the machinery works. How *good* the local model's output
  is, is the experiment this rig exists to run, not a pass/fail criterion.

## 13. Left to the builder

- Store schema, module boundaries, exact tool schemas and wording of injected prompts.
- How successor tasks are created (in the tool call or in the completion hook), within
  rule 8 of section 8.
- How transcripts are located for scoring.
- Profile naming details beyond the slug rule.
- Image tag to pin, and test tooling.
