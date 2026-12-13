# akeech-infra: a factory rig for Hermes

This repository runs [Hermes Agent](https://github.com/NousResearch/hermes-agent) v1.0.3 in
Docker Compose, sealed off from the Mac, using the local oMLX model server for inference.
It also holds `open-factory`, a Hermes plugin that reads software factories written to the
[Open Factory Spec](https://github.com/warpdotdev/open-factory-spec) v0.1. The point is to find
out whether a "software factory as code" can run entirely on this machine.

Design: `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md`.

## Prerequisites

- Docker Desktop with Compose.
- oMLX running on the Mac on port 8000 and serving `Qwen3.8-Flash-Next-oQ6e-mtp`.
- A `.env` file next to `compose.yaml` (gitignored). Copy `.env.example` to `.env` and set
  `HERMES_DASHBOARD_BASIC_AUTH_USERNAME` and `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD`. These are
  the Webapp sign-in. Secrets go here and nowhere else.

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
  Files the validator did not read (for example `webhooks/x.yml` or a worker folder
  without `worker.md`) are listed here too; symlinks are never followed and are refused.
- **Honoured:** workers, skills, the blueprint, schedule automations and scorers.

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

The container holds no credentials. Because it has open internet access, a worker could
fetch and run anything public, and could send out whatever is inside the container. Do not
put private code or secrets in this rig without revisiting that decision.
