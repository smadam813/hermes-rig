# Hermes behaviour checks

Throwaway scripts that answered the questions the design left open about Hermes v1.0.3.
Results are in `docs/rig-findings.md`. Run one from the repository root with the stack up:

```bash
sh rig/checks/01-file-profile.sh
```

Each prints what it did and ends with `RESULT: yes|no|partial`. Each cleans up the profiles,
boards, tasks and cron jobs it created (set `KEEP=1` to keep the `of-check-a` profile for the
next check). Checks 1 to 4 run real tasks against the local model, so they take a minute or
two each; check 5 waits for a cron minute; check 6 asks you a question.

| Script | Question |
|---|---|
| `01-file-profile.sh` | Is a profile made by writing files listed and dispatchable? |
| `02-plugin-in-profile.sh` | Does the plugin load in that profile through a link, and can a board worker call its tool? |
| `03-hooks.sh` | What do the kanban task hooks receive, and in which process? (temporarily edits the plugin; restored from git in its submodule) |
| `04-unblock-context.sh` | After comment + unblock, does the new run see the comment; is it a new session? |
| `05-cron-script.sh` | Can a script-only cron job call the plugin CLI? |
| `06-webapp-kanban.sh` | Does the Webapp show the board; can its Kanban page be enabled by config? |
| `07-step-fields-and-goal.sh` | What are `workflow_template_id` / `current_step_key`; what does `--goal` do? |
| `08-design-facts.sh` | Do the design's facts from the main branch hold on v1.0.3? |
| `09-tool-context.sh` | What does a plugin tool see inside a board worker, and can it comment, create tasks and block its own task? (temporarily edits the plugin; restored from git in its submodule) |
| `10-task-transcript.sh` | Can a finished task's conversation be read with `hermes -p <profile> sessions export`, using the session id in the task's `owner_admitted` event? |
| `11-gh-worker.sh` | Can a worker use `gh` and `git` against github.com through the firewall? Needs `GH_TOKEN` and `OF_E2E_REPO` in `.env`; prints `SKIPPED` without them. |
