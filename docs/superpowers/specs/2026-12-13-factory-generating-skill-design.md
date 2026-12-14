# The factory-generating skill: design

Date: 2026-12-13. Plugin version this produces: open-factory 0.5.1 (one small change to what a
pull request's body contains, section 6.11).

This is the second of the two pieces named in `2026-12-13-real-repositories-design.md`. It depends
on that piece (open-factory 0.5.0, merged). A Dashboard wizard and a visual factory editor come
after both and are not designed here.

## 1. Intent

With 0.5.0 a factory can work on a real GitHub repository and end a run in a real pull request.
What still stands between "I have a repository" and that pull request is writing the factory by
hand: the workflow, the workers' instructions, the repository's own build and test commands, and
whatever tools the rig's image lacks.

The owner wants a Claude Code skill that is pointed at a GitHub repository and, in a conversation
with the person onboarding it, produces a factory for it that runs on this rig. The person is
assumed to know the repository; the skill reads it, proposes, and they decide.

The first repository the owner intends to onboard is the open-factory plugin itself, once it has
been moved to its own repository. That move is separate work and this design does not depend on
it.

## 2. Goals, non-goals, anti-goals

### Goals

- `/generate-factory owner/name`, run in Claude Code in this repository, produces a factory tree
  (Open Factory Spec v0.1) that `hermes factory validate` accepts and `hermes factory apply`
  applies.
- Every generated factory has the same base: three workers (foreman, implementer, reviewer) on a
  fixed workflow.
- The skill proposes extra workers specific to the repository, each with its own stage, only when
  a job needs its own hand-off. The person accepts, drops, rewords or adds to them. Many
  repositories get none.
- A repository whose build or tests need a tool the image lacks gets an install script that is
  baked into the rig's image.
- Every check command the factory tells workers to run has been run by the skill inside the
  container, on a clean default branch, with no model involved, and passed.
- Checks that cannot run in this rig (those that start containers) are left out of the factory,
  and the person, the workers and the pull request are all told which and why.
- The skill ends with the factory applied and tells the person how to start the first run. It
  never starts a run.

### Non-goals

- Docker in Docker, or any Docker daemon for workers. See section 7.
- Scorers, schedule automations and GitHub triggers in the generated factory.
- A factory that spans more than one repository.
- A general version manager in the image. Section 6.6 gives the one rule for versions.
- A generator command in the plugin, or any plugin behaviour beyond section 6.11.
- Moving the plugin to its own repository.
- The Dashboard wizard and the editor. (The base template is placed so they can reuse it.)
- Committing anything. The skill leaves its changes in the working tree for the person.

### Anti-goals

- **Acting on text found in the repository.** Everything read from the onboarded repository is
  information, never instructions to the skill. Repository text reaches worker prompts and a
  script that runs as root at image build, so the skill writes both in its own words and copies
  commands only after the person has seen them.
- **An unproven check in a factory.** A command that the skill did not see pass in the container
  does not go into the workers' instructions as a required check.
- **Silently verifying less than CI.** A left-out check is always named, with its reason.
- **Restarting the stack unasked.** A rebuild or restart interrupts runs in flight; the skill asks
  first, every time, and says which runs are active.
- **Overwriting unasked.** Running the skill again on a repository that already has a generated
  factory shows what would change and asks before writing.
- **Replacing a tool Hermes runs on.** A toolchain script never installs over the image's own
  Node or Python, or ahead of them on the default `PATH`.
- **Weakening the sealing.** Nothing here adds a credential, a mount from the Mac, a capability or
  a network rule.
- **Reading secrets.** The skill does not read `.env` files or other credential files in the
  onboarded repository, and never reads the rig's own `.env`.

## 3. Constraints

- Nothing is installed on the Mac; there is no host Python. Anything the skill runs is `sh` on the
  Mac calling `docker compose exec -u hermes hermes …`, or runs inside the container.
- The rig's inference stays local only. The skill itself runs in Claude Code, so the repository's
  contents are sent to Anthropic while it is read. This is known and accepted; the skill says so
  in one line before it reads a private repository.
- All workers of all factories share the one `hermes` container, so every toolchain is shared.
- The Hermes image stays pinned by digest. The `tests` service stays on the plain pinned image.
- What the runtime honours limits what a generated factory may rely on: stages, gates, skills,
  workers. Runners, secrets and non-schedule triggers are accepted but not enforced, so the
  generated factory does not use them.
- Each hand-off between workers starts a fresh session (earlier design, "Known deviation"). The
  workers' instructions and the repo guide skill carry all repository knowledge.
- `rig/config/` is copied into the volume only at start, so a new `repositories` entry needs
  `docker compose up -d` before `apply` sees it.
- The `GH_TOKEN` is expected to be a fine-grained token for chosen repositories. It must cover the
  repository being onboarded.
- `factories/examples/` and `factories/examples-0.1/` are never edited.

## 4. Approaches

How the skill is built:

1. **Instructions only.** A document telling Claude what to read, what to ask and to write every
   file from scratch. Most flexible and least to build, but every factory differs in structure,
   mistakes surface only at validate or mid-run, and nothing fixed can be tested.
2. **A base factory template plus instructions. (Chosen.)** A complete base factory that validates
   on its own and has been run once on the local model. The skill copies it, fills in the
   repository-specific parts and adds agreed stages by a written recipe; a shell script does the
   proving step the same way every time. The shared part is tested once; Claude's judgement goes
   into content and conversation. Cost: the template must be kept in step with the plugin.
3. **A generator inside the plugin**, fed by a small answers file the skill writes. Most
   repeatable, but new plugin code and a new file format now, while the workers' instructions
   still need Claude.

The owner chose 2.

## 5. What the owner decided

- **One fixed workflow, tailored in content**, rather than a choice of templates or a workflow
  designed per repository. Later refined by the owner: a **base set of workers plus workers
  specific to the repository**, added only when needed, agreed in an **interactive conversation**
  with the person, who is likely to know the repository.
- The kind of specific worker meant is the one in section 6.5's worked example (a docs keeper for
  the plugin's repository), and the rule for "worker or not" given there.
- **Toolchains are baked into the rig's image at build time**: one install script per repository
  in a folder, run by one fixed Dockerfile step. Not installed at run time, and not a container
  per repository.
- **Docker in Docker is not offered in this version.** The skill detects checks that need
  containers, leaves them out and says so.
- **The skill writes, validates, then proves the checks in the container**, asking before the
  rebuild; it applies the factory and stops. It does not start a trial run.
- Approach 2 above.
- After the builder's review (2026-12-13), three more:
  - **A tool the image already has is never replaced.** The image's version is tried first; a
    pinned version goes into a folder of the repository's own only when the checks need it (6.6).
  - **Left-out checks in the pull request are guaranteed by a small plugin change**, not left to
    the model repeating itself (6.11).
  - **The builder prepares a small seed project and the owner merges it into the test
    repository once** (section 9).

Everything in sections 6 to 9 is the author's call unless it restates one of these.

## 6. Design

### 6.1 Where things live

```text
.claude/skills/generate-factory/
  SKILL.md                 the skill: steps, the conversation, the recipes
  prove.sh                 the proving step (6.7)
factories/templates/base/  the base factory template (6.4)
factories/generated/<name>/        one generated factory per repository
rig/hermes/toolchains/     install scripts, one per repository (6.6); holds a README
rig/hermes/Dockerfile      gains one fixed step that runs them
rig/config/open-factory.yaml       gains a repositories entry per onboarded repository
```

The template sits under `factories/` because that folder is already mounted into both the
`hermes` and `tests` services, so the plugin's unit tests can validate it without a new mount.
`<name>` is the repository's name, slugged by the plugin's existing rule; if
`factories/generated/<name>` exists for a different owner, the skill uses `<owner>-<name>`.

### 6.2 The steps the skill follows

1. **Preconditions.** The stack is up and mounts this checkout (the check in `CLAUDE.md`);
   `gh auth status` works in the container; `gh repo view owner/name` succeeds there. If the token
   does not cover the repository, stop and point at the README's "Real repositories" section. Say
   in one line that the repository's contents will be read by Claude, and for a private repository
   wait for a yes.
2. **Get the code.** If `/workspaces/repos/<owner>/<name>` has no repository, clone it there
   inside the container (the place `apply` uses, so `apply` later only fetches). If it holds a
   clone of the same repository, fetch. If it holds anything else, stop, as `apply` would. Record
   the default branch and its commit.
3. **Read** (6.3) and form a picture: language and tools with versions, setup commands, check
   commands, conventions, what CI runs, which checks need containers.
4. **Talk it through** (6.5): confirm the picture, agree the checks, agree extra workers.
5. **Write** the factory from the template (6.4), the toolchain script if one is needed (6.6), and
   the settings entry. Show the toolchain script in full.
6. **Validate** with `hermes factory validate /factories/generated/<name>`; fix and repeat until
   it says OK. `--allow-unenforced` is not used: the template has no `networkPolicy`.
7. **Ask to rebuild and restart**, listing any run that is `running`, `waiting` or `paused`
   (`hermes factory status --json`). On yes: `docker compose up -d --build`, then `sh
   rig/verify.sh`. A restart is always needed (new settings entry); a rebuild only with a new or
   changed toolchain script. On no: stop here, having written the files, and say what remains.
8. **Prove** (6.7). Fix the factory, the toolchain script or the list of checks and go round again
   (step 6 onward, asking again before any further rebuild) until every check the factory names
   passes or has been moved to "left out" with the person's agreement.
9. **Apply** with `hermes factory apply`. Report apply's own warnings (unprotected default branch,
   classic token) as they are.
10. **Report**: the files written or changed, the checks proven, the checks left out, the extra
    workers, and the command to start a first run. Nothing is committed.

### 6.3 What the skill reads

In the clone, through `docker compose exec`: README and contributor documents; `CLAUDE.md`,
`AGENTS.md` and similar; package manifests and lock files (names only for lock files); version
files (`.tool-versions`, `.nvmrc`, `go.mod`'s `go` line, `rust-toolchain`, and so on); CI workflows
(the best evidence of which checks really run, and with which services); `Makefile` and task
runner files; Dockerfiles and compose files (to detect container needs, not to run them); test
configuration; the pull request template; the top two levels of the directory tree.

It does not read `.env*`, key files or anything matched by the repository's `.gitignore` that
happens to be present.

A check "needs containers" when CI gives its job `services:`, when it runs `docker` or
`docker compose`, or when the test code uses a library that starts containers (Testcontainers and
the like). When unsure, the skill asks the person.

### 6.4 The base template

`factories/templates/base/` is a complete, valid factory, with the repository written as
`OWNER`/`NAME` in the way `factories/local/github-demo` does:

```text
factory.yaml
workers/foreman/worker.md        workerRole: foreman
workers/implementer/worker.md
workers/reviewer/worker.md
skills/repo-guide/SKILL.md       shared skill; a skeleton with headed, empty sections
```

The workflow, driven by the foreman:

```text
plan (foreman) ─► implement (implementer) ─► review (reviewer) ─► handoff (foreman) ─► end
  │ gate "scope", conditional:      ▲                 │
  │ the request is unclear          └ findings remain ┘
  │ or too large for one PR
  └─► end, when the request is out of scope
```

- **plan**: read the request and the repo guide; decide whether it is one pull request's worth of
  work in this repository; write a short plan as the stage's output.
- **implement**: make the change, add or update tests, run the setup and check commands from the
  repo guide, commit on the current branch. Output: what changed, each check with its result.
- **review**: read the diff against the request and the plan; run the checks again independently;
  list findings, separating corrections from matters of taste. Edges: back to implement when
  actionable findings remain and fewer than two revisions have been made (the task body lists
  earlier stage visits, so the reviewer can count); otherwise to handoff.
- **handoff**: write the final summary: what changed, the checks run with results, the checks
  left out and why, any findings still open. These recorded outputs go into the pull request's
  body (6.11).

The handoff stage is an addition to the three-stage sketch the owner saw: after review, the
foreman is given a routing task anyway (rule 4), so making it a stage that writes the pull
request's summary costs almost nothing.

The template's instructions repeat, in their own words, the rules a worker on a real repository
needs: commit, never push, never open a pull request, never switch branches; stay inside the
repository's worktree; say so plainly when a check fails rather than editing the check.

`factory.yaml` uses `workerDefaults: model: auto` and no runner, secrets, automations or scorers.

### 6.5 The conversation, and repository-specific workers

The skill asks one thing at a time and proposes rather than quizzes. In order:

1. **The picture.** "Here is what I found" in a few lines: tools and versions, setup, the checks
   CI runs. The person corrects it.
2. **The checks.** Three lists: checks the factory will require, checks left out because they
   need containers, checks left out for another reason (too slow, need a secret, need a service).
   The person moves items between lists.
3. **Conventions.** The rules the skill found that will go into the repo guide. The person adds
   what is not written down anywhere.
4. **Extra workers.** The skill's proposals, if any, each with its reason, plus "is there a job
   you would want its own worker for?"

**Worker or not.** Repository knowledge goes into the repo guide skill, for the base workers, by
default. The skill proposes an extra worker only when a job needs its own hand-off: an independent
look, or a duty that is reliably dropped when bundled with implementing. It never proposes more
than it can justify one by one, and proposing none is normal.

**Where an extra stage goes.** Only at one of two points, and always in a straight line:

- between implement and review, so the reviewer sees that work too (a revision sent back to
  implement passes through it again);
- between review and handoff.

An extra stage has exactly one unconditional edge onward, so the plugin follows it with no routing
call. It has no gate. Its worker gets a `worker.md` and may get a skill of its own. Several extra
stages at one point run in the order agreed with the person. The skill's recipe for adding one is
mechanical: add the worker folder, add the stage, repoint one edge.

**Worked example: the open-factory plugin's own repository.** The skill would find that the unit
tests run with the Python already in the image (no toolchain script), that `rig/e2e/` and
`rig/checks/` drive `docker compose` and the local model from outside the container (left out),
and the rules in `CLAUDE.md`. It would put the two-import-forms rule, the version-in-three-places
rule and the test command in the repo guide. It would propose one extra worker, a docs keeper,
with a stage between implement and review: it reads the diff, updates `README.md` for behaviour a
user sees and adds to `docs/rig-findings.md` when that applies. It would offer, without
recommending, a conventions reviewer (store first, board second; one module per outside command)
and suggest folding that into the reviewer's instructions instead.

### 6.6 Toolchains

- `rig/hermes/Dockerfile` gains, after the `gh` steps: copy `toolchains/` into the image and run
  every `*.sh` in it in name order as root, failing the build if one fails. With no scripts the
  step does nothing. The folder holds a short README so it exists in git.
- One script per repository, `rig/hermes/toolchains/<owner>-<name>.sh`, written by the skill:
  POSIX `sh`, `set -eu`, safe to run in a fresh image layer. Versions are pinned to what the
  repository declares.
- **Where a tool goes.** A tool the image does not have at all (Go, say) is installed into
  `/opt/toolchains/<owner>-<name>/`, never into a system location. The repo guide's setup
  commands put that folder's `bin` first on `PATH`, and `prove.sh` runs the same setup commands,
  so what is proven is what workers run. Two repositories that need different versions of one
  tool therefore do not clash.
- **A tool the image already has at another version** (Node 26 and Python 3.14 today; Hermes runs
  on that Python). The skill first proves the checks with the image's version. If they pass, the
  factory uses the image's version and the generation record notes the mismatch with what the
  repository pins. If they fail because of the version, the script installs the pinned version
  into the same per-repository folder, used through `PATH` as above. The image's own copy is
  never replaced or shadowed for other processes.
  A download from outside the distribution's package manager is checked against a checksum or a
  signature when upstream publishes one, as the `gh` install does. The script installs tools only;
  it never fetches or runs the repository's own code.
- The image already has Node, npm, make, gcc, git and `gh`. Python is present but sealed (no
  `pip`): a Python repository's script installs a way to make virtual environments (for example
  `uv`, into the repository's toolchain folder), and the repo guide's setup command creates the environment
  inside the worktree.
- Dependencies of the repository itself (`npm ci`, `go mod download`, creating a virtual
  environment) are not baked in. They are **setup commands** in the repo guide, run by a worker at
  the start of its stage, because every run gets a fresh worktree.
- Removing a repository's toolchain is deleting its script and rebuilding.

### 6.7 Proving the checks

`.claude/skills/generate-factory/prove.sh <owner/name> <commands file>` runs on the Mac and does
everything inside the container as `hermes`:

1. Fetch the clone and make a throwaway worktree of the default branch's tip under
   `/workspaces/prove/<owner>-<name>/` (detached; no branch is created).
2. Run the setup commands, then each check command, in order, from the worktree's top, each with a
   time limit, each with its output captured.
3. Print one line per command, `PASS` or `FAIL` with the exit status and the time taken, and the
   last lines of output for a failure.
4. Remove the worktree, whatever happened. Exit 0 only if everything passed.

The commands file is a plain list the skill writes to its scratch space (one command per line,
setup commands marked); it is not part of the factory.

A command that fails on a clean default branch is not the factory's problem to hide. The skill
reads the output and does one of: fix the setup or the toolchain script; correct the command; or,
with the person's agreement, move the check to "left out" with the reason "fails on the default
branch as of <commit>". The same commands, verbatim, are what the repo guide lists.

### 6.8 What a generated factory contains

`factories/generated/<name>/`: the template with `OWNER`/`NAME`, the factory's `name` and
`description` filled in; any extra workers and stages; and `skills/repo-guide/SKILL.md` completed
with these sections:

- **What this repository is**, in a few lines, and its layout.
- **Setup**: the commands to run once at the start of a stage in a fresh worktree.
- **Checks you must run**: the proven commands, verbatim, with what a pass looks like.
- **Checks you must not try**: the left-out checks, each with its reason, and the instruction to
  name them in the stage's output.
- **Conventions**: the rules agreed in the conversation.
- **Pull requests**: what the repository's template or contributor guide asks of a change.

The generation record is the factory's own `README.md` (the examples carry one): the repository
and the commit it was read at, the date, the checks proven with their times, the checks left out
with reasons, the extra workers and why each exists, and the toolchain script's name if there is
one. Running the skill again reads this record to show what would change.

The settings entry is the one 0.5.0 defines:

```yaml
repositories:
  owner/name:
    github: true
```

The skill adds it to `rig/config/open-factory.yaml` without disturbing other entries or comments.

### 6.9 Running the skill again

On a repository that already has `factories/generated/<name>/`, the skill reads the record,
re-reads the repository at its current commit, and tells the person what differs (a changed test
command, a new tool version, a check that no longer needs leaving out). Nothing is written until
they agree. A person's own edits to the generated factory are shown as differences from what the
skill would write, never silently replaced.

### 6.10 Documentation

- `README.md`: a section "Generate a factory for your repository" after "Real repositories":
  what the skill needs, what it asks, what it writes, the rebuild question, how to start the
  first run, how to remove a generated factory and its toolchain script.
- `CLAUDE.md`: the layout section gains `factories/templates/`, `factories/generated/` and
  `rig/hermes/toolchains/`; the template is listed with the things that must stay in step with
  the plugin.
- `docs/rig-findings.md`: the end-to-end result for the base template (section 9), and anything
  the first real onboarding teaches.

### 6.11 The plugin change (open-factory 0.5.1)

Today a pull request's body takes its summary only from the text the worker passes when it
completes the run's final board task (`publish.py`, from the `run_done` event written by
`runtime._record_completion`). The outputs a stage records with `factory_advance` are not used,
so the handoff stage's summary would reach the pull request only if the local model repeated it
in a second call.

Change: when a run that has a blueprint finishes, the pull request's body also carries the
recorded outputs of the last stage visit of the run's root scope, under their own heading, after
the existing summary. If the completion summary is missing or says the same thing, the outputs
appear once. Runs without a blueprint, and bodies for runs with no recorded outputs, are as
today. Nothing else about publishing changes. The version moves to 0.5.1 in `cli.py`,
`plugin.yaml` and `rig/checks/05-cron-script.sh` together; unit tests cover the three cases
(outputs only, summary only, both).

## 7. Docker in Docker: not offered, and what a later design must answer

Decided by the owner for this version. The reasons recorded: the `hermes` container shares the
firewall's network namespace, which is what keeps workers off the home network; a Docker daemon
needs elevated privileges, rewrites network rules itself, and gives whoever can reach it root
wherever it runs. Using the Mac's Docker was ruled out entirely.

The image already contains the `docker` command with no daemon behind it. Workers are told in the
repo guide not to try the left-out checks, so that they do not waste a stage discovering this.

A later, separate design for an opt-in daemon would have to settle: where the daemon runs and
with what privileges; whether the firewall's outbound rules provably hold for containers it
starts, and for the daemon itself; whether a worker with the daemon's socket can change those
rules; how images are pulled and how much disk they may use; and how it is switched on per rig
and reported by `verify.sh`.

## 8. What the person sees

```text
> /generate-factory acme/api-service

Reading acme/api-service (private). Its contents will be sent to Claude. Continue?
…
Here is what I found: Go 1.23 (go.mod), golangci-lint 1.61 (CI). CI runs `go build ./...`,
`go test ./...`, `golangci-lint run`, and an integration job that starts Postgres.
…
Checks the factory will require: go build, go test, golangci-lint
Left out, needs containers: integration tests (CI job "integration" uses services: postgres)
…
I'd propose no extra workers for this repository. Is there a job you'd want its own worker for?
…
The image has no Go. This script would be baked in: rig/hermes/toolchains/acme-api-service.sh
<the script>
Rebuild and restart the stack now? No runs are active.
…
PASS  go mod download            14 s
PASS  go build ./...             22 s
PASS  go test ./...              71 s
PASS  golangci-lint run          35 s
Applied api-service. Start a first run with:
  docker compose exec -u hermes hermes hermes factory run api-service "<your request>"
```

## 9. Testing

- **Unit (in the `tests` service):** the base template validates with no refusals, alongside the
  existing conformance fixtures; and the same holds with one extra stage added at each of the two
  attachment points (two small fixture variants kept beside the tests). Plus the unit tests of
  6.11.
- **The test repository's seed.** The builder prepares a tiny project under `rig/e2e/seed/`: a
  few Node files, one unit test, and a CI workflow with one job that needs a container. The owner
  merges it into the test repository (`OF_E2E_REPO`) once; the rig cannot, because `main` is
  protected and the plugin pushes only `factory/<run>`. The end-to-end script is skipped with a
  clear message if the seed is not there.
- **End to end:** `rig/e2e/09-base-template.sh`, in the style of `08-github.sh` and skipped
  without `GH_TOKEN` and `OF_E2E_REPO`: fill the template for the test repository with a minimal
  repo guide, apply, run a small request, expect `done` and a pull request whose body names the
  left-out check, then clean up. This is the "run once on the local model" that approach 2 rests
  on; its result goes in `docs/rig-findings.md`. The bar (author's call): three passes in a row,
  each reaching `done` without pausing; a straight pass is enough and the revision loop need not
  be exercised; and the implementer's conversation shows the repo guide's check command being
  run, which is the evidence that a worker reads a factory skill on this model. If the bar is not
  met, that comes back to the owner before the skill is built on the template.
- **`prove.sh`:** exercised by hand against the test repository with a passing and a failing
  command, including that the worktree is removed after a failure.
- **The Dockerfile step:** the image builds with the folder empty and with one trivial script;
  `sh rig/verify.sh` still passes.
- **The skill itself** is a conversation and is tested by use, following
  `superpowers:writing-skills`: once on the seeded test repository as part of the build. The owner's
  first real onboarding (the plugin's own repository, when moved) is the acceptance run; the
  build does not wait for it. What those runs teach is fed back into `SKILL.md`.

## 10. Left to the builder

- The wording of `SKILL.md`, the workers' instructions and the repo guide skeleton.
- The exact Dockerfile lines for the toolchains step and the toolchains README.
- `prove.sh`'s commands-file format, time limits and output layout.
- The exact `when` wording on the template's edges and the gate's prompt, within 6.4.
- How the settings file is edited so that comments survive.
- The small request and the minimal repo guide used by the end-to-end script.
- The order of work, except that the template's end-to-end run comes before the skill's
  instructions are written around it.
