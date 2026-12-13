# Rig findings: Hermes v1.0.3 behaviour checks

Date: 2026-12-13. Image `nousresearch/hermes-agent:v1.0.3@sha256:a573bcc2…`, model
`Qwen3.8-Flash-Next-oQ6e-mtp` on oMLX. Scripts are in `rig/checks/` (see its README). Every
check below ran for real in the rig; none was a dry run.

Before the checks: `sh rig/verify.sh` passed all 11 checks, `hermes chat -Q -q "Reply with the
single word: ready"` answered `ready`, and `hermes factory version` printed `open-factory 0.1.0`
inside the container. On first start Hermes appends `_default_plugins_installed` to the root
`config.yaml`, so that key is now kept in `rig/config/config.yaml`. No `Config version` message
appeared, and `_config_version: 58` matches the image's default.

## 1. Is a profile made by writing files listed and dispatchable?

**Result: yes.**
Command: `sh rig/checks/01-file-profile.sh`. It writes `/opt/data/profiles/of-check-a/` (a
`SOUL.md` plus a copy of the root `config.yaml`), then runs `hermes profile list`, creates board
`of-check` and a task assigned to `of-check-a`, and waits for the dispatcher.

Observed: the profile is listed with its model. The task reached `done` within about a minute.
Run 1 crashed with `Kanban owner refused: Gateway inaccessible: profile_parked (only one profile
exists (nothing to multiplex))`. The dispatcher retried automatically, and run 2 completed with
the summary `done`.

For the next plan:
- `apply` can create profiles by writing files.
- The first task for a brand-new profile can fail once while the gateway starts multiplexing.
  The board's own retry (`failure_limit`, default 2) absorbs that. The plugin's "ended without
  a legal advance" counter must not count a crashed run that never reached the worker.
- Remove profiles with `hermes profile delete -y <name>`, not `rm -rf`. A deleted folder came
  back empty once, presumably recreated by that profile's gateway as it shut down.

## 2. Does the plugin load in a file-made profile through a link, and can a board worker call a plugin tool?

**Result: yes.**
Command: `sh rig/checks/02-plugin-in-profile.sh`. It runs `ln -s /opt/data/plugins/open-factory
/opt/data/profiles/of-check-a/plugins/open-factory` (the copied config already lists
`open-factory` in `plugins.enabled`). Then it runs `hermes -p of-check-a plugins list`, restarts
Hermes, and creates a task telling the worker to call `factory_ping`.

Observed: `open-factory 0.1.0` is listed as enabled for the profile (source `user`). The task
completed with the summary `{"ok": true}`, and 11 rows in the worker session's store mention
`factory_ping`. No ownership warning appeared in the boot log after the restart.

For the next plan: link the plugin folder into each worker profile and keep `open-factory` in
its `plugins.enabled`. The `open_factory` toolset is available to board workers without
further configuration.

## 3. What do the kanban task hooks receive, and in which process?

**Result: yes.**
Command: `sh rig/checks/03-hooks.sh`. It temporarily registers tracing for the three hooks
(restored from git afterwards), then runs one task that completes and one that blocks.

Observed (one line per hook call):

| Hook | Process | `HERMES_HOME` | Keyword arguments |
|---|---|---|---|
| `kanban_task_claimed` | root gateway (pid 196) | `/opt/data` | `task_id, run_id, board, assignee, profile_name, telemetry_schema_version` |
| `kanban_task_completed` | worker profile process | `/opt/data/profiles/of-check-a` | the same plus `summary` |
| `kanban_task_blocked` | worker profile process | `/opt/data/profiles/of-check-a` | the same plus `reason` |

All arguments are keyword-only, with no positional arguments and no task object. `run_id` is
an int, and the rest are strings.

For the next plan:
- This confirms the design. Completion and blocking hooks run in the worker's process, so the
  run store must be one shared location (`/opt/data/open-factory/`) that is safe for several
  processes.
- Hooks get ids, not task rows. Anything else must be read through `hermes kanban show <id>
  --json` (no private imports).
- `summary` is the worker's completion summary.

## 4. After a human comment and unblock, does the new run see the comment, and is it a new session?

**Result: yes.**
Command: `sh rig/checks/04-unblock-context.sh`. A task tells the worker to block until a
comment names a colour. The script then runs `hermes kanban comment <id> "Use the colour teal."`,
then `hermes kanban unblock <id>`, `hermes kanban context <id>` and `hermes kanban runs <id>
--json`.

Observed: `context` shows the body, a "Prior attempts" section (attempt 1 blocked: `needs input
- which colour?`), the worker's recent tasks, and the comment thread. Run 2 completed with the
summary `teal`. The two runs had two distinct session ids.

For the next plan: `hermes factory answer` can be a comment followed by an unblock. The resumed
worker starts a new session that already sees the answer in its context. A comment made from
the CLI is attributed to "worker `default`", so the plugin should prefix the answer text itself
(for example `Gate <name> answer: …`) to make it recognisable.

## 5. Can a script-only cron job call the plugin CLI?

**Result: yes.**
Command: `sh rig/checks/05-cron-script.sh`. It writes `/opt/data/scripts/of-check.sh`, which runs
`hermes factory version > /opt/data/open-factory/cron-check.txt`, then runs `hermes cron create
--name of-check --no-agent --script of-check.sh --timezone UTC --repeat 1 --deliver local "<M H>
* * *"`, two minutes ahead.

Observed: the job ran on time (`Dispatch: on time`, `Last run: … ok`), and the file contains
`open-factory 0.1.0`. `hermes cron list` has no `--json`. The cleanup step reads the job id from
the text listing and runs `hermes cron remove <id>`.

For the next plan: cron automations work as designed. Use `--deliver local` so that script
output goes nowhere external. To find jobs for `apply` and `remove`, parse `hermes cron list
--all` or keep the job ids in the plugin's store, which is simpler.

## 6. Does the Webapp show the board, and can its Kanban page be enabled by config?

**Result: partial.** The board shows, but the page can only be switched on in the browser.
Command: `sh rig/checks/06-webapp-kanban.sh` (it greps the image, creates a card, and asks the
owner).

Observed in the image: `apps/desktop/src/plugins/kanban/plugin.tsx` declares `defaultEnabled:
false`. Webapp plugin on/off choices are stored only in the browser's `localStorage`
(`apps/desktop/src/contrib/plugins-store.ts`), and no server-side config key exists.

Owner's answer, verbatim, after signing in at `http://localhost:9121`, enabling Kanban under
Capabilities > Plugins and switching to board `of-check`: "Yes, card visible".

For the next plan: the Webapp's Kanban page is usable, so the deprecated dashboard is not
needed. The README must tell users to enable Kanban once per browser.

## 7. What are `workflow_template_id` / `current_step_key`, and what does `kanban create --goal` do?

**Result: yes** (reading only; `sh rig/checks/07-step-fields-and-goal.sh`).

`workflow_template_id` / `current_step_key`:
1. They are nullable text columns on `tasks`. `current_step_key` is copied into each run's
   `task_runs.step_key` when the run is claimed or finished.
2. They are read-only from outside: `kanban create` and `kanban edit` have no flags to set
   them.
3. `kanban list` can filter on them (`--workflow-template-id`, `--step-key`), and so can the
   dashboard board endpoint.
4. In v1.0.3 nothing in the CLI or bundled plugins writes them; they are a hook for a future
   workflow feature.
5. Without a documented way to set them, the plugin cannot use them for stage tracking. Keep
   the stage in the plugin's own store, and the stage name in the task title or body.

`--goal`:
1. The worker runs in a goal loop. After each turn a judge checks the response against the
   card's title and body.
2. If the judge says the card is not done, the worker continues in the same session.
3. The loop ends when the judge agrees, or when `--goal-max-turns` (default 20) runs out, which
   blocks the card for review.
4. The judge is the `goal_judge` auxiliary model. The root config does not pin it yet, so pin
   it to the local model before using `--goal`.
5. It could serve as the "keep going until `factory_advance` was called" nudge. But it judges
   the card text, not whether the plugin saw a legal advance. The plugin's own re-queue rule
   (design §8 rule 9) is still needed; `--goal` is an optional extra.

## 8. Do the facts the design took from the main branch hold on v1.0.3?

**Result: yes** (`sh rig/checks/08-design-facts.sh`).

- `ctx.register_cli_command(self, name, help, setup_fn, handler_fn=None, description="")`
  matches the design. The handler's return value is not used as the exit status, so the
  plugin's `cli.handle` raises `SystemExit` for a non-zero code.
- Plugin discovery is per profile. A file-made profile lists `open-factory` only after the link
  is added (0 without, 1 with).
- `jsonschema` 4.26, `referencing` and `ruamel.yaml` import in the image's Python 3.14.9.
- `hermes kanban create … --json` returns an object with `id`.

## 9. What does a plugin tool see inside a board worker, and can it drive the board itself?

**Result: yes.** (Added while planning step 2.)
Command: `sh rig/checks/09-tool-context.sh`. It temporarily adds a probe tool, a system-prompt
section and hook tracing to the plugin. One task calls the probe, which comments on its own
task, creates a child task twice with the same idempotency key, then blocks its own task. The
script then comments, unblocks and waits for the second run.

Observed:
- The handler runs in the worker's own process (one process per run) with `HERMES_HOME` set to
  the profile folder and `HERMES_PROFILE`, `HERMES_KANBAN_TASK`, `HERMES_KANBAN_BOARD`,
  `HERMES_KANBAN_RUN_ID` and `HERMES_KANBAN_WORKSPACE` set. Keyword arguments: `task_id`,
  `session_id`, `conversation_id`, `user_task`.
- From inside the handler, `hermes kanban --board <b> comment|create|block` all exit 0 on the
  worker's own running task. Creating twice with one `--idempotency-key` gave one task.
- After the tool blocked the task and told the worker to stop, run 1 ended as `blocked` after
  12 seconds. `kanban_task_blocked` fired in the `hermes kanban block` subprocess, not in the
  worker (a different pid, same `HERMES_HOME`). Hooks fire in whichever process commits.
- After a comment and unblock, run 2 completed. The child task created with `--parent` stayed
  out of the queue until its parent was done, then ran.
- A section registered with `ctx.register_system_prompt_section(id, callable)` reached the
  worker's session (the worker reported the word only the section contained). The callable
  gets `client, client_version, conversation_id, cwd, model, platform, profile_name, provider,
  session_id`, and `HERMES_KANBAN_TASK` is set when it runs.
- `hermes kanban show <id> --json` returns `task, comments, events, runs, parents, children,
  latest_summary`. A comment has `author, body, created_at` (Unix seconds). A run has `id,
  profile, status, outcome, summary, error, metadata, started_at, ended_at`. The task's `result`
  was null; the completion summary is in `latest_summary` and on the run.

For the next plan: plugin tools can find their task from the environment, open a gate by
blocking their own task, and queue follow-on tasks with `--parent` and `--idempotency-key`. Hook
callbacks must work in any process, including the plugin's own `hermes kanban` subprocesses.

## Other notes for the next plan

- In v1.0.3, unattended approvals are `approvals.unattended_mode`, `cron_mode` and
  `single_query_mode` (`deny` | `approve`). The rig sets all three to `approve` (README:
  "Approvals").
- `docker compose exec` runs as root by default. Hermes drops privileges and left no root-owned
  files, but the rig scripts use `-u hermes` anyway.
- Hermes auxiliary tasks not yet pinned to the local model include `goal_judge`,
  `kanban_decomposer`, `triage_specifier`, `review` and `profile_describer`. Before relying on
  any of them, add them to the root config and to every worker profile's config.
- Stop conditions: none hit. Checks 1, 2 and 5 are all yes.
