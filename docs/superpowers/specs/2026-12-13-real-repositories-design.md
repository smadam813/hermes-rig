# Real repositories and pull requests: design

Date: 2026-12-13. Plugin version this produces: open-factory 0.5.0.

This is the first of two pieces. The second, a Claude Code skill that reads a repository and
generates a factory for it, has its own design later and depends on this one. A Dashboard
wizard and a visual factory editor come after both and are not designed here.

## 1. Intent

Today every repository a factory names is an empty scratch repository inside the container.
Nothing is cloned and nothing is pushed, so a factory cannot do real work on real code. The
owner wants a person to point the rig at their own GitHub repository and watch a run end in a
real pull request. That moment is what should make someone say "I need this on my team".

This reverses two decisions in `2026-12-13-open-factory-hermes-plugin-design.md`: that "open a
pull request" means "commit locally", and that the container holds no credentials. The owner
made both reversals deliberately on 2026-12-13.

## 2. Goals, non-goals, anti-goals

### Goals

- A repository listed in the rig's settings is cloned from GitHub when a factory that names it
  is applied.
- Each run starts from the repository's current default branch.
- When a run finishes, the plugin pushes the run's branch and opens a pull request, once per
  repository the run changed.
- The pull request's address is shown in `hermes factory status <run>` and on the board.
- The `gh` tool is in the image and signed in, so workers can also use it (for example to read
  an issue).
- Repositories not listed in settings behave exactly as today (scratch, local only). The
  example factories and every existing test keep working unchanged.

### Non-goals

- GitHub triggers (issue labeled, comment, webhook). They stay "not enforced".
- Responding to review comments on a pull request, or updating one after it is opened.
- Hosts other than github.com. Forks. More than one token.
- Extra toolchains (Go, Rust, Java and so on) for a repository. That belongs to the skill
  piece, which generates a per-repository image layer.
- The skill, the wizard and the editor.

Carried forward to the skill's design (owner, 2026-12-13): this piece needs no Docker inside
the container. When a repository's own build or tests start containers, the skill may end up
recommending Docker in Docker for that repository. Whether and how the rig offers that is
decided there, not here.

### Anti-goals

- The plugin pushing to any branch other than `factory/<run>`.
- The token appearing in logs, `runs.db`, `compiled.json`, board text, a repository's git
  config, or command output the plugin prints.
- An example factory, or any repository not listed in settings, causing a clone or a push.
- A failed push or pull request losing the run's work or changing the run's result.

## 3. Constraints

- Nothing outside this rig is touched. Nothing installed on the Mac. Secrets only in `.env`.
- Plugin Python imports only the standard library, jsonschema, referencing and ruamel.yaml.
  No Hermes private modules, and no reading of Hermes's own database or files.
- `board.py` is the only module that runs `hermes`. `repos.py` is the only module that runs
  `git`. A new module, `github.py`, is the only one that runs `gh`.
- Every `runs.db` write is inside BEGIN IMMEDIATE. No network call happens inside a
  transaction.
- No hardcoded repository or organisation names in plugin code.
- The Hermes image stays pinned by digest; the rig's image is built on top of that pin.

## 4. Approaches

1. **Plain git plus one GitHub API call made by the plugin.** No change to the image, plugin
   stays on the standard library, but the plugin carries its own GitHub handling.
2. **Install `gh` in the image and have the plugin call it. (Chosen.)** Less code for pull
   requests, and workers get `gh` too. Costs a custom image for everyone and gives workers a
   ready-made tool that can do more on GitHub than the guards intend.
3. **Workers push and open the pull request themselves, guided by a skill.** Dropped: it
   depends on the local model getting it right every time and removes the rule that only the
   plugin pushes.

The owner chose 2: "the gh cli tool is a basic requirement for any agent interacting with gh".

## 5. What the owner decided

- Repositories are cloned from GitHub inside the container, not mounted from the Mac.
- The token can push branches and open pull requests, not only read.
- Guards: a fine-grained token scoped to the one repository with contents and pull-request
  write only; a check that the default branch is protected, with a warning if not; the plugin
  alone pushes and opens the pull request, only from `factory/<run>`; workers are told to
  commit and not push.
- Approach 2 above.

Known and accepted: workers run in the same container as the plugin, so anything the token can
do, a worker can do. "Only the plugin pushes" is a convention. The real limits are the token's
scope and branch protection.

## 6. Design (the author's calls unless section 5 says otherwise)

### 6.1 Image and sign-in

- `rig/hermes/Dockerfile` starts from the pinned Hermes image and installs `gh` from GitHub's
  own apt repository at a pinned version. `compose.yaml` builds the `hermes` service from it.
  The `tests` service keeps the plain pinned image; unit tests never run `gh` or reach the
  network.
- The token is `GH_TOKEN` in `.env`, documented in `.env.example` with an empty value. `gh`
  reads it from the environment, so there is no sign-in step and nothing is stored in the
  volume.
- Git gets its credentials from `gh` (`gh auth git-credential`) through git configuration for
  the `hermes` user, set up when the container starts, never through a remote URL that
  contains the token and never in a repository's own config.
- `rig/verify.sh` gains a check that `gh` is present. It does not require a token.

### 6.2 Switching a repository on

`rig/config/open-factory.yaml`, key `repositories`, already maps `owner/name` to a local path
(a string). A value may now also be a mapping:

```yaml
repositories:
  acme/api-service:
    github: true          # clone from github.com/acme/api-service
    # path: /workspaces/repos/acme/api-service   (optional; this is the default)
```

A string value, or no entry, means a local scratch repository as today.

### 6.3 Validate

`hermes factory validate` does not touch the network. For each repository the factory names it
reports, under "Honoured", either "cloned from GitHub" or, under "Not enforced" as today's
behaviour implies, that the repository is a local scratch repository. A repository marked
`github: true` with no `GH_TOKEN` in the environment is a refusal.

### 6.4 Apply

For each `github: true` repository the factory checks out:

1. If the path has no repository, clone it.
2. If it has a repository whose `origin` is that GitHub repository, fetch.
3. If it has anything else (for example a scratch repository from an earlier apply), refuse
   with a message naming the path. The plugin never deletes a repository to make room.
4. Read the default branch name and whether it is protected, and store both in
   `compiled.json`. If it is not protected, apply prints a warning and continues.
5. If the token looks like a classic token (it does not start with `github_pat_`), apply
   prints a warning that a fine-grained token scoped to this repository is expected.

A clone or fetch failure fails apply with `gh`'s or git's own message, with the token removed
if it appears. Apply's existing guarantees about partial failure stay as they are.

### 6.5 Starting a run

Before the run's worktrees are made, the plugin fetches each GitHub repository and creates
`factory/<run>` from `origin/<default branch>`. If the fetch fails the run does not start, and
the error says why. A run never silently starts from old code. This applies to every way a run
starts, including `--worker` and `--automation`.

Workers' instructions gain a short standing paragraph for runs with a GitHub repository:
commit your work on the current branch; do not push; do not open a pull request; the factory
does both when the run finishes.

### 6.6 Finishing a run: publish

When a run becomes `done` (not `cancelled`), after the transaction that records it, the plugin
publishes each GitHub repository in the run:

1. If `factory/<run>` has no commits beyond where it started, skip the repository.
2. Push `factory/<run>` to `origin`. Never force.
3. If a pull request for that branch already exists, record its address. Otherwise open one
   against the default branch.
   - Title: the first line of the run's request, cut to a sensible length.
   - Body: the full request, the run id, the factory's name, the final task's summary, and a
     line saying it was opened by open-factory.
   - Not a draft.
4. Record the result: a new table in `runs.db` (schema version 5) with one row per run and
   repository holding the branch, the pull request's address, a state (`opened`, `skipped`,
   `failed`) and an error message. Also an event (`pr_opened`, `pr_skipped`, `pr_failed`).
5. Add a comment with the address to the run's final task on the board.

Changes a worker left uncommitted are not committed by the plugin. If a worktree has
uncommitted changes at publish time, the row and `status` say so.

A failure at any step leaves the run `done`, records `failed` with the reason, and stops for
that repository only. `hermes factory publish <run>` runs the same steps again and is safe to
repeat. Scoring is unaffected and does not wait for publishing.

### 6.7 What the person sees

- `hermes factory apply`: one line per GitHub repository ("Cloned acme/api-service, default
  branch main, protected"), plus any warnings.
- `hermes factory status <run>`: `Pull request: <address>` per repository, or `Pull request:
  failed: <reason>. Retry with: hermes factory publish <run>`, or nothing for a skipped
  repository beyond `No changes in <owner/name>`.
- The board: a comment on the run's final task with the address.
- `hermes factory remove`: leaves the clone in place, as it leaves scratch repositories today.

### 6.8 Documentation

- `README.md`: a "Real repositories" section (creating the fine-grained token, the settings
  entry, what happens at apply, run start and run end, `publish`), and a rewrite of "Approvals
  and what not to put in here" to say that the container now may hold one credential, what a
  worker could do with it, and that listing a private repository is the owner's decision.
- `docs/rig-findings.md`: a new behaviour check that `gh` works inside the container through
  the firewall, with its result.
- The earlier design's two reversed statements get a one-line note pointing here.

### 6.9 Testing

- Unit tests use a fake for `gh` and for the network side of git, in the style of the existing
  `FakeBoard`. They cover: settings parsing; validate's three outcomes; apply's clone, fetch
  and refuse paths; the unprotected-branch and classic-token warnings; run start with a failed
  fetch; publish for changed, unchanged, already-open and failing cases; `publish` being safe
  to repeat; the token never appearing in output, the store or `compiled.json`.
- One end-to-end script, `rig/e2e/08-github.sh`, runs only when `GH_TOKEN` and a test
  repository name are set in the environment, and is skipped with a clear message otherwise.
  It applies a small local factory against that repository, runs it, checks that a pull
  request exists, then closes the pull request and deletes the branch it made.

### 6.10 Settled after review (the author's calls)

These refine the sections above and win where they differ.

1. **Publishing is queued, then attempted.** The table in 6.6 gets its row per run and GitHub
   repository when the run starts, holding the commit the branch started from. The transaction
   that marks a run `done`, on every path that does so (including resume), sets those rows to
   `pending`. Publishing is then attempted straight after the commit in the same process, the
   way scores are queued today, with a time limit on each `git` and `gh` command. `reconcile`
   retries rows still `pending`, and `hermes factory publish <run>` retries `pending` and
   `failed` rows. States: `pending`, `opened`, `skipped`, `failed`. When the run has no final
   summary, the pull request's body leaves that part out.
2. **Apply clones every `github: true` repository the factory names**, deferred or not, so any
   repository a run can check out is already there.
3. **Branch protection has three results:** protected, not protected, and could not check.
   The plugin looks at the branch's own protected flag and at the rules that apply to the
   branch. "Could not check" gets its own warning, worded differently from "not protected",
   and all three are stored in `compiled.json`.
4. **Uncommitted work.** The plugin never commits for a worker and never deletes a worktree at
   publish. Commits plus uncommitted changes: push and open the pull request, and say in
   `status` and in the pull request's body that uncommitted changes were left behind.
   Uncommitted changes and no commits: `failed`, with the reason "work was left uncommitted in
   <path>"; after someone commits it, `publish` succeeds.
5. **"Changed" means commits after the stored starting commit**, not a comparison with the
   default branch at publish time.
6. **The default branch is resolved again at each run start**, from the fetch the run already
   makes. The name stored at apply is only what apply printed.
7. **Workers using `gh` is a requirement.** The plan's first task is a rig check that a
   worker's own terminal can run `gh auth status` and reach the repository with git. If it
   cannot, that is fixed in the rig before anything else is built, and the result goes in
   `docs/rig-findings.md`.

## 7. Left to the builder

- The pinned `gh` version and the exact apt steps.
- How git is pointed at `gh` for credentials, provided the anti-goals in section 2 hold.
- Function and table names, the exact wording of messages, and the title length limit.
- How the standing "commit, do not push" paragraph is worded and where in the existing prompt
  assembly it goes.
- The small local factory used by the end-to-end script.
