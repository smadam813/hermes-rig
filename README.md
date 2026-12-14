# hermes-rig: a factory rig for Hermes

This repository runs [Hermes Agent](https://github.com/NousResearch/hermes-agent) v1.0.3 in
Docker Compose, sealed off from the Mac, using the local oMLX model server for inference.
It also runs `open-factory`, a Hermes plugin that reads software factories written to the
[Open Factory Spec](https://github.com/warpdotdev/open-factory-spec) v0.1. The plugin lives in its
own private repository, `smadam813/hermes-open-factory`, included here as a git submodule at
`plugin/open-factory`. The point is to find
out whether a "software factory as code" can run entirely on this machine.

Design: `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md`.

## Prerequisites

- Docker Desktop with Compose.
- oMLX running on the Mac on port 8000 and serving `Qwen3.8-Flash-Next-oQ6e-mtp`.
- A `.env` file next to `compose.yaml` (gitignored). Copy `.env.example` to `.env` and set
  `HERMES_DASHBOARD_BASIC_AUTH_USERNAME` and `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD`. These are
  the Webapp sign-in. Secrets go here and nowhere else.
- The plugin's submodule checked out: clone with `git clone --recurse-submodules`, or run
  `git submodule update --init` in a clone made without it. An empty `plugin/open-factory`
  means the stack starts without the plugin.

## Start, stop, reset

```bash
docker compose up -d --build
```

```bash
docker compose down
```

Full reset (deletes Hermes state and the scratch workspaces):

```bash
docker compose down -v
```

The first start downloads the pinned Hermes image, about 1.2 GB. The root Hermes config
lives in `rig/config/` and is copied into the data volume at every start. Edit it there,
not inside the container.

## Verify

```bash
sh rig/verify.sh
```

This prints one `PASS`/`FAIL` line per check: the model and the public internet are
reachable from inside the container, while the router, the Mac's LAN address and other
ports on the Mac are not. It also checks that the Webapp is reachable only from this Mac,
that the Hermes version is right, that the config was copied in unchanged, and that the
plugin and factory folders are read-only.

Plugin unit tests (no network):

```bash
docker compose --profile tests run --rm tests
```

## Web UI

Open <http://localhost:9121> on this Mac and sign in with the values from `.env`. The port
is published on `127.0.0.1` only. Port 9120 on the Mac belongs to another project.

The Webapp's Kanban page (the task board factories run on) is off by default and the switch
is stored in your browser, not in Hermes's config: turn it on once per browser under
Capabilities > Plugins > Kanban.

The behaviour checks behind these notes are in `rig/checks/` and their results in
`docs/rig-findings.md`.

## Validate a factory

Put your own factory trees (Open Factory Spec 0.1) in `factories/`, which appears read-only
inside the container as `/factories`. Then:

```bash
docker compose exec -u hermes hermes hermes factory validate /factories/my-factory
```

The report sorts everything into three groups:

- **Refused:** problems that must be fixed. These are schema violations, broken cross-file
  rules from the spec (one foreman, known runners and stages, reachable `end`, and so on),
  and a restrictive `networkPolicy`, because this rig cannot enforce one.
- **Not enforced:** accepted, but this runtime does not provide it. That covers model
  substitutions (every model is mapped to the local one by `model_map` in
  `rig/config/open-factory.yaml`), harnesses, runners, secrets, MCP servers, integrations,
  cloud providers, webhooks, non-schedule triggers, benchmarks and deferred repositories.
  A repository that is not marked `github: true` in the settings gets a line here too: it is
  a local scratch repository and nothing is cloned from or pushed to GitHub.
  Files the validator did not read (for example `webhooks/x.yml` or a worker folder
  without `worker.md`) are listed here too; symlinks are never followed and are refused.
- **Honoured:** workers, skills, the blueprint, schedule automations that get a cron job, scorers,
  and repositories marked `github: true` (`repository <owner>/<name> cloned from GitHub`). If
  `GH_TOKEN` is not set in the container, such a repository is refused instead
  (`E_GITHUB_TOKEN`).

The last line is `OK: <name> can be applied.` or `FAILED: <N> problem(s) must be fixed.`

Options:

- `--allow-unenforced` accepts a restrictive `networkPolicy` as a warning. Workers then keep
  the rig's open internet access.
- `--json` prints `{"ok": …, "findings": […]}` and nothing else.

Exit codes: `0` the factory can be applied, `1` problems were found, `2` the path is not a
factory (no `factory.yaml`).

### The example factories

`factories/examples/` holds Warp's example factories, unmodified, at a pinned commit. They are
written in Warp's own `v1alpha1` dialect, not Open Factory Spec 0.1, so validating one gives a
single refusal that says so. `factories/examples-0.1/` holds mechanical 0.1 translations made by
`factories/translate-v1alpha1.py`. The plugin's tests use these as conformance fixtures, and they
are the ones to try:

```bash
docker compose exec -u hermes hermes hermes factory validate /factories/examples-0.1/blueprint-human-gate
```

## Run a factory

Every command below runs inside the container; prefix it with
`docker compose exec -u hermes hermes`. A factory you change on the Mac must be applied again.

```bash
hermes factory apply /factories/examples-0.1/blueprint-human-gate --allow-unenforced
hermes factory run blueprint-human-gate "Write an incident update: search failed for 12 minutes."
hermes factory status                  # every run: RUN  FACTORY  STATUS  STAGE  WAITING ON
hermes factory status r1a2b3c4         # one run: request, status, and each stage visit with its outputs
hermes factory answer r1a2b3c4 "The internal incident channel."
hermes factory resume r1a2b3c4
hermes factory cancel r1a2b3c4
hermes factory list
hermes factory remove blueprint-human-gate
```

- **apply** validates the factory, then makes one Hermes profile per worker
  (`of-<factory>-<worker>`), a board `of-<factory>`, and a compiled copy under
  `/opt/data/open-factory/factories/`. It refuses to overwrite a profile it did not make, and
  refuses a factory with active runs unless you add `--force`.
- **run** starts a run and queues its first task on the board. `--stage <name>` starts at a
  stage other than the blueprint's start; `--json` prints the run id and its tasks.
- **status** shows where runs are and who they wait on. `--json` gives `status`, `stage`,
  `waiting_on`, `visits` and `pause_reason`. In chat, `/factory status` prints the table.
- **list** shows the applied factories; **remove** deletes a factory's profiles, board and
  compiled copy (`--force` if it still has active runs).

Workers drive a run themselves with four tools the plugin gives them (`factory_status`,
`factory_advance`, `factory_gate`, `factory_spawn`). Follow along on the web UI's Kanban page,
board `of-<factory>`: each task's title starts with its run id.

**Where runs work.** Each run gets `/workspaces/runs/<run>/`, with a git worktree of each of
the factory's repositories on branch `factory/<run>`. By default the repositories are scratch
repositories under `/workspaces/repos/<owner>/<name>`, made by apply with one empty commit: they
are local only, nothing is cloned from or pushed to GitHub, and a pull request a factory talks
about is not opened. A repository you mark `github: true` is the exception: see "Real
repositories" below. Models named in a factory are not used as written; `model_map` in
`rig/config/open-factory.yaml` maps each one to the local model (validate lists the mapping
under "Not enforced").

**When a run stops short.** `status` says which of these it is:

- **Waiting on a gate** (`waiting`, "a person: gate <name>"): a stage needs a person's
  decision, and the task is blocked with the question. Answer from the terminal with
  `hermes factory answer <run> "<answer>"`, or in the web UI: open the blocked task, add a
  comment with the answer, then unblock it. Either way the answer is recorded and the worker
  carries on.
- **Paused** (`paused`, with a reason): a worker finished its task three times without
  recording its stage with `factory_advance`, or a task was blocked for something other than
  a gate. Read the reason and the task's log
  (`hermes kanban --board of-<factory> log <task>`), then `hermes factory resume <run>` to
  queue the stage again, or cancel.
- **Cancelled**: `hermes factory cancel <run>` stops the run for good, skips any open gate,
  and archives its unfinished tasks. Start a new run to try again.

End-to-end scripts that exercise all of this against the local model are in `rig/e2e/`.

## Real repositories

A repository can be a real GitHub repository instead of a scratch one. Runs then branch from its
current default branch, and a finished run ends in a pull request that the plugin opens.

1. **Make a token.** On GitHub, create a fine-grained personal access token (Settings,
   Developer settings) for **only the repositories you onboard**, with the permissions Contents and Pull
   requests set to read and write, and nothing else. Use a test repository first.
2. **Put it in `.env`** (gitignored, next to `compose.yaml`): `GH_TOKEN=<the token>`. At every
   start the container also writes it as `gh`'s login into `/run/gh`, a memory-only folder only
   the `hermes` user can read, because Hermes removes `GH_TOKEN` from workers' terminals
   (`docs/rig-findings.md`, finding 12). A changed token takes effect after `docker compose up -d`.
3. **List the repository** in `rig/config/open-factory.yaml`:

   ```yaml
   repositories:
     owner/name:
       github: true
   ```

   An optional `path:` key beside `github: true` chooses where the clone lives (default:
   `/workspaces/repos/<owner>/<name>`).

   The factory must name the same repository in its `repositories`. Anything not listed stays a
   scratch repository.
4. **Rebuild and restart:** `docker compose up -d --build` (the image carries the `gh` tool).

**Apply.** `hermes factory apply` clones the repository to `/workspaces/repos/<owner>/<name>`
(or fetches it, if that clone is already there) and prints `Cloned <owner>/<name>, default
branch <branch>, <protected | not protected | protection could not be checked>.` It adds a
warning when the default branch is not protected (anything holding the token could push to it),
when that could not be checked, and when `GH_TOKEN` is not a fine-grained token. Apply is refused
with `E_REPO_CONFLICT`, before anything is changed, if the repository's folder already holds
something else (a scratch repository from an earlier apply, or a clone of another repository;
nothing is deleted: move or remove the folder yourself), with `E_REPO_UNREACHABLE` when
GitHub or git cannot clone, fetch or describe the repository, and with `E_REPO_EMPTY` when the
repository has no commits yet (push a first commit, then apply again). These two are checked
before the factory, its profiles or its board change, so a failed re-apply leaves the factory
as it was. A clone whose `origin` is written
differently (`https://github.com/Owner/Name`, no `.git`) is recognised as the same repository.
An `origin` written as an ssh URL (`git@github.com:owner/name.git`) is recognised too, but
fetches over SSH, and the rig has no SSH key.

**Run.** Each run fetches the repository first and branches `factory/<run>` from the default
branch as it is then (a branch renamed since apply is followed). If the fetch fails the run is
refused with `fetch_failed` and nothing is started. The commit it started from is recorded.

**When the run finishes** (`done`), the plugin pushes `factory/<run>` (never with force, and
never anything else) and opens a pull request into the default branch, or finds the one that is
already open. The title is the request's first line, cut to 72 characters. The body is the request, the final task's summary, and, for a factory with a blueprint, what the last stage recorded as its outputs (under `Final stage`). If the worker
committed nothing, there is nothing to push and the repository is marked skipped. Changes a
worker left uncommitted are never committed for it: the pull request is opened for what was
committed and `status` says that uncommitted changes remain in the worktree. Commits the worker
made on another branch or a detached HEAD are not pushed either: the repository is marked failed
until they are moved onto `factory/<run>` (in the worktree, `git checkout -B factory/<run>`) and
the run is published again. A failed push or
pull request (an expired token, say) leaves the run `done` and its worktree in place.

`hermes factory status <run>` shows one line per repository:

- `Pull request: <address>`, with `(uncommitted changes were left in the worktree)` if they were;
- `Pull request: failed: <reason>. Retry with: hermes factory publish <run>`, the reason on one
  line and never containing the token;
- `Pull request: pending for <owner>/<name>`, while the run is finishing;
- `No changes in <owner>/<name>`, when nothing was committed.

`hermes factory publish <run>` pushes and opens the pull request again for a finished run, for
instance after replacing an expired token (put the new one in `.env` and run `docker compose up -d`).
It finds an existing pull request rather than opening a second one. A run that is not finished is
told to wait, a cancelled run is told it is not published (exit 1), and a run with no GitHub repository
says so. It exits 1 if any pull request is still failed or pending afterwards.

**Upgrading from 0.4.0.** Rebuild the image and restart (`docker compose up -d --build`) so the
long-running processes load 0.5.0; an existing run store is upgraded in place.

**Upgrading from 0.5.0.** Rebuild the image and restart (`docker compose up -d --build`): the image
gains the toolchains step (`/opt/toolchains`, which `rig/verify.sh` checks), and the long-running
processes load 0.5.1. The run store does not change.

## Generate a factory for your repository

In Claude Code, in this repository, `/generate-factory <owner/name>` writes a factory for one of
your GitHub repositories, proves its checks in the container and applies it.

**What it needs.** The stack running from this checkout, and a `GH_TOKEN` in `.env` that covers the
repository (steps 1 and 2 of "Real repositories"). It checks both first and stops if either is
missing. For a private repository it asks before reading anything, because the repository's
contents are sent to Claude.

**What it asks**, one topic at a time: whether its picture of the repository (tools, versions,
setup, what CI runs) is right; which checks the factory requires and which it leaves out (checks
that need containers cannot run here: the rig has no Docker daemon); the conventions workers
should follow; and whether any job deserves a worker of its own (usually none: the factory's
foreman, implementer and reviewer read a repository guide instead). Anything in the repository
addressed to an AI assistant is reported to you, not followed.

**What it writes, and where:**

- `factories/generated/<factory>/`: a copy of `factories/templates/base/` with the repository's guide
  (`skills/repo-guide/SKILL.md`) filled in, any extra workers you agreed, and a `README.md` that
  records the commit it read, the checks proven (with their times), the checks left out and why,
  and any tool version that differs from what the repository pins. `<factory>` is the factory's name: the
  repository name in lower case, with anything other than letters and digits turned into `-`
  (`My.Repo` gives `my-repo`), or `<owner>-<name>` in lower case if that folder already belongs to another owner;
- `rig/hermes/toolchains/<owner>-<name>.sh`, only if the repository needs a tool the image lacks
  (see `rig/hermes/toolchains/README.md`); it shows you the script in full;
- one entry under `repositories:` in `rig/config/open-factory.yaml`; every other line stays.

It never commits, never reads `.env` files, and never prints the token.

**The rebuild question.** A new settings entry needs a restart, and a new or changed toolchain
script a rebuild (`docker compose up -d --build`); when neither changed (a second run, say), it
neither asks nor restarts. It asks first, naming any run that is running, waiting
or paused, and asks again before any further restart. If you say no it stops, with the files
written, and tells you what remains.

**It stops after apply.** It proves every check with
`.claude/skills/generate-factory/prove.sh`, applies the factory, reports what it did, and gives you
the command for the first run, which you start yourself:

```bash
docker compose exec -u hermes hermes hermes factory run <factory> "<what you want changed>"
```

Running it again for the same repository shows what would change (including your own edits to the
generated files) and writes nothing without your yes.

**Removing a generated factory:**

1. `docker compose exec -u hermes hermes hermes factory remove <factory>`;
2. delete `factories/generated/<factory>/`;
3. if it has a toolchain script, delete `rig/hermes/toolchains/<owner>-<name>.sh` and rebuild
   (`docker compose up -d --build`);
4. remove its entry from `repositories:` in `rig/config/open-factory.yaml` and restart
   (`docker compose up -d`, then `docker compose restart hermes`).

## Scores

A factory's scorers grade its finished work. What gets a score depends on the scorer:

- A scorer with `workers` grades each board task finished by one of those workers.
- A scorer with `stages` grades each finished visit of one of those stages.
- A scorer with `scopeMode: task` grades the whole run, once, when it is done.

A task that stopped without recording its stage and was queued again is not graded on its own;
its conversation is still part of what a whole-run scorer reads.

Scoring happens a little after the work, in the background, and never holds a run up. When a
task finishes, the plugin only notes which scores are due, and each scorer's `samplingRate`
(a percent, 100 when the file does not say) decides then whether that piece of work is graded.
Later, the board's dispatch tick starts a scoring pass: a judge model reads the scorer's rubric
and the worker's conversation and picks one of the scorer's labels. The label's `score` is
recorded, and the work passes when that score reaches `passingScore`. A score that fails
(model server down, an unusable reply, no conversation found) is tried again every five
minutes, three times in all, and then shown as failed with the reason.

The judge is the local model: the scorer's own model, put through `model_map`, called on the
model server's endpoint from the Hermes config.

```bash
hermes factory scores                  # every score, then one summary line per scorer
hermes factory scores blueprint-human-gate   # one factory's scores (slug or name)
hermes factory scores r1a2b3c4         # one run's scores, each followed by the judge's reason
hermes factory score r1a2b3c4          # grade a run now, whatever the sampling rate; retries failed scores
```

`scores` reads only. Each line is `RUN  SCORER  SUBJECT  RESULT  SCORE  PASS`: the result is the
label, or `pending`, `not sampled` (the sampling rate left it out; `score` grades it anyway) or
`failed: <reason>`. The summary says, per scorer, how many were scored and passed and the mean
score. `--json` prints `scores` and `summary`. `score <run>` waits for the judge and exits 0
when nothing of that run is left failed or pending, 1 otherwise.

Removing a factory before its scores are made loses them: the conversations go with the worker
profiles. Check that `hermes factory scores <factory>` shows nothing pending first.

## Scheduled runs

A factory's schedule automations start runs on their own. `apply` makes one Hermes cron job for
each `provider: schedule` trigger of an automation that has a body and is not `enabled: false`,
and prints `Scheduled <job> (<schedule>, UTC) for automation '<automation>'.` for each. Other triggers
(GitHub, Slack, webhooks) get no job; validate lists them under "Not enforced".

- **Job names** are `of-<factory>.<automation>`, with `.<schedule name>` added when the trigger's
  schedule has a `name` (all as slugs), for example `of-cron-demo.tick.weekly`. Each job runs a
  script `/opt/data/scripts/of-<factory>.<automation>.sh` with no model call.
- **Schedules are UTC.** Five-field cron expressions are used as written; `@hourly`, `@daily`,
  `@weekly` and the other descriptors are translated to cron expressions, and `@every <n>m|h|d` to
  Hermes's `every <n>m|h|d`. A schedule Hermes cannot express (`@every 90s`, `@every 1h30m`) gets
  no job and a "Not enforced" warning.
- **Re-applying** replaces the factory's jobs: every job whose name starts with
  `of-<factory>.` is removed, then the wanted ones are created, so an `@every` interval starts
  counting again.
- **Fire one by hand** with `hermes factory run <factory> --automation=<name>`, which is what the
  job's script runs. The `=` form is required for a name that starts with `-` and has no space
  (`--automation -nightly` is read as an option); for other names `--automation <name>` works too.
  The run's request is the automation's body, read from the applied factory.
- **One open run per automation.** While the last run an automation started is `running`,
  `waiting` or `paused`, a firing starts nothing: it prints
  `Skipped: run <run> started by automation '<name>' is still <status>.` and exits 0. Skipped
  firings are counted on the run that blocked them, and `hermes factory status <run>` shows them
  as `Skipped firings: <n> (last <time>)`.
- **A failed apply** still rewrites `compiled.json`: its `schedules` then lists exactly the
  `of-<factory>.` jobs Hermes holds (duplicates included), each with the schedule Hermes shows;
  a job whose name is no longer planned has `automation` `""`. If Hermes cannot be listed, the jobs
  this apply created are listed instead.
- **See the jobs** with `hermes cron list` (`--all` includes disabled and completed jobs).
  `hermes factory status <run>` shows `Automation: <name>` for a run an automation started, and
  `status --json` has `automation` on every run.
- **remove** deletes the factory's jobs and scripts.

An automation's `model` is passed to the board (`hermes kanban create --model`) for the target
worker's tasks only when it differs from the model that worker's profile already uses. This rig
maps every model to the one local model, so that has never happened here: it is covered by unit
tests only, not end to end.

```bash
hermes factory apply /factories/local/cron-demo --allow-unenforced   # job of-cron-demo.tick.weekly, Mondays 09:00 UTC
hermes cron list
hermes factory run cron-demo --automation tick
hermes factory remove cron-demo   # refuses while a fired run is still open; add --force then
```

Upgrading from 0.3.0: factories applied with 0.3.0 get no jobs until they are applied again.
Restart the container (`docker compose restart hermes`) so long-running processes load 0.4.0;
the old code cannot read the new `schedules` key in `compiled.json`.

## What the container can and cannot reach

- **Can:** the model server on the Mac (port 8000 only) and the public internet.
- **Cannot:** the home network, the router, any other port on the Mac, or other containers.
  IPv6 is off. The `firewall` service sets these rules before Hermes starts and fails
  closed.
- **Mounts:** only `plugin/open-factory` and `factories/` are mounted, both read-only.
  Hermes state lives in the `hermes-data` volume, scratch repositories in `workspaces`.

## Approvals and what not to put in here

Factory workers run unattended, so in `rig/config/config.yaml` the unattended, cron and
one-shot approval modes are set to `approve`: inside this container, those runs execute
"dangerous" commands without asking. Interactive chat keeps Hermes's `smart` approvals.

The container holds no credentials, with one optional exception: `GH_TOKEN` from `.env`, which is
there only so the plugin and `gh` can work with repositories you mark `github: true`. A worker
can do anything that token can do, and it can read it from `gh`'s login in `/run/gh`. The real limits are
the token's scope (one repository, contents and pull requests only) and the protection of that
repository's default branch, so set both. Listing a private repository is your decision: the
container has open internet access, so a worker could send out anything inside it, a clone
included. Apart from that token, do not put private code or secrets in this rig without revisiting
that decision.

## Licence

MIT; see `LICENSE`. The open-factory plugin (`plugin/open-factory`, its own repository) is MIT
too. Warp's example factories in `factories/examples/` and their translations in
`factories/examples-0.1/` keep their own MIT licence (the `LICENSE` in each folder).
