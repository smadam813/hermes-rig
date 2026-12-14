# End-to-end scripts

Each script applies a factory, starts a run against the local model, follows it to the end and
checks the result. Results are in `docs/rig-findings.md` under "End-to-end: workers and
blueprints", "End-to-end: scorers" and "End-to-end: cron automations" and "End-to-end: real repositories". Run one from the
repository root with the stack up, one at a time:

```bash
docker compose up -d && sh rig/e2e/01-linear.sh
```

Each prints what it did and ends with `RESULT: pass` or `RESULT: fail`. A failure also prints
`hermes factory status <run>` and the last 40 lines of `/opt/data/open-factory/plugin.log`.
Each cancels its run if it is still open and removes its factory
(`hermes factory remove <factory> --force`) unless `KEEP=1`. `remove` only archives the factory's
board, so the script then hard-deletes that board and the archive copy its own run made
(`forget_board` in `lib.sh`), leaving no board behind. A run can take up to 20 minutes;
set `TIMEOUT=<seconds>` to wait longer for each status (default 1200).

| Script | Runs | Passes when |
|---|---|---|
| `01-linear.sh` | `blueprint-linear` with two sentences of incident notes | the run is `done`; its visits are `extract` then `handoff`, both with outputs; the board has one task for the run |
| `02-human-gate.sh` | `blueprint-human-gate`; answers the gate with `hermes factory answer` | the run waited on gate `audience-choice`, then reached `done` with `write` outputs |
| `03-revision-loop.sh` | `blueprint-revision-loop` with release facts and no draft | the run is `done` with at least one `draft` and one `check` visit |
| `04-multi-worker.sh` | `product-change-implementation` against the scratch repository; answers up to 6 gates with `Approved. Proceed.` | two or more profiles had a task; the run is `done`, or `paused` after repeated missing `factory_advance` calls; the worktree is on branch `factory/<run>` |
| `05-spawn.sh` | `factories/local/spawn-demo`: the foreman spawns `helper` | a `helper` task is `done` and the run is `done` |
| `06-scorers.sh` | `factories/local/scored-demo` (one stage, four scorers) with a one-line question; waits up to 600 s after `done` for the scores, then runs `hermes factory score <run>` | the run is `done`; `By Worker`, `By Stage` and `Whole Run` are scored `good` or `poor` with a reason and `Never Sampled` (`samplingRate: 0`) is not sampled; after `score` (exit 0) `Never Sampled` is scored too |
| `07-cron.sh` | a copy of `factories/local/cron-demo` in `/tmp`, its schedule set to the minute two minutes ahead (UTC); waits up to 300 s for the cron job to start a run, then fires `hermes factory run cron-demo --automation tick` by hand | apply prints `Scheduled of-cron-demo.tick.weekly` and `hermes cron list` shows it; the job starts a run with automation `tick`; the hand firing prints `Skipped: run <that run>`; the run is `done`; after `remove` no `of-cron-demo.` job or script is left |
| `08-github.sh` | a copy of `factories/local/github-demo` naming `$OF_E2E_REPO`, marked `github: true` in the container's copy of the settings (restored afterwards); needs `GH_TOKEN` and `OF_E2E_REPO` (`owner/name` of a test repository) in `.env`, and prints `RESULT: SKIPPED` without them | `status` prints `Pull request: <address>`; `gh pr view` shows head `factory/<run>`, the default branch as base and state `OPEN`; `hermes factory publish <run>` exits 0 and prints the same address. Cleanup closes the pull request and deletes its branch, removes the factory, and restores the settings; it deletes the clone only if the script made it, and does nothing if the script stopped before editing the settings |
| `09-base-template.sh` | a copy of `factories/templates/base` (as factory `base-e2e`) with `09-repo-guide.md` as its repo guide, applied for `$OF_E2E_REPO` (marked `github: true` as in `08`), run with a small clear request (add `farewell(name)` to `src/greet.js` with a test); needs the seeded test repository (`seed.sh`) and prints `RESULT: SKIPPED (seed the test repository: sh rig/e2e/seed.sh)` until `.open-factory-seed` is on its default branch | the run is `done` (not `waiting`) with no requeues; `plan`, `implement`, `review` and `handoff` each have a `done` visit; an implement or review output names `npm test`; the pull request is `OPEN` with head `factory/<run>` and the default branch as base; its body has `## Final stage` and mentions the integration tests; its diff touches `src/greet.js` and a file under `test/`. Prints elapsed time, board tasks and `implement` visits. Cleanup as `08` |

`KEEP=1 STOP_AT_GATE=1 sh rig/e2e/02-human-gate.sh` stops with the run waiting at its gate, so you
can answer it from the web UI (comment on the blocked task, then unblock it). Afterwards remove
the factory with `hermes factory remove blueprint-human-gate --force`.

`seed.sh` is not a test. It prepares the test repository (`$OF_E2E_REPO`) for the template's end-to-end
script: it proposes the small Node project in `rig/e2e/seed/` (one function, one unit test, a CI workflow
with a `postgres` service, and a `.open-factory-seed` marker file) as a pull request. Without `GH_TOKEN`
and `OF_E2E_REPO` it prints `RESULT: SKIPPED`. If `.open-factory-seed` is already on the default branch it
prints `RESULT: already seeded` and does nothing. Otherwise it clones the repository to a temporary folder,
commits the seed on a branch `open-factory-seed`, pushes only that branch (never the default branch, never
forced), opens the pull request and prints its address and `RESULT: opened`; you merge it. The temporary
clone is deleted on every exit and the token is never printed. Run `sh rig/e2e/seed.sh` once, merge the
pull request, and run it again to see `RESULT: already seeded`.

`08` and `09` refuse to start when the settings already have a `repositories:` key, which they do once you
have a generated factory: they never write over your entries. Move the `repositories:` block in
`rig/config/open-factory.yaml` aside, restart (`docker compose up -d`, then `docker compose restart hermes`), run
the script, then put the block back and restart the same way (or run them on a rig without generated factories).

`lib-github.sh` holds the helpers `08` and `09` share (`redact`, `github_env`, `settings_mark_github`, `settings_restore`). It is sourced after `lib.sh`, not run.
