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
