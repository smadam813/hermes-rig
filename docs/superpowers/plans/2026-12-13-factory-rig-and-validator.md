# Factory Rig and Validator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sealed Docker Compose rig running Hermes v1.0.3 against the local oMLX model, with an `open-factory` plugin whose `hermes factory validate <path>` checks any Open Factory Spec v0.1 tree and reports what this runtime will honour, not enforce, or refuse.

**Architecture:** Compose stack `factory`: a firewall container owns the network (public internet and the Mac's model port allowed, private ranges blocked), a one-shot container copies config into a volume, and Hermes shares the firewall's network. The plugin is a self-contained folder mounted read-only; this plan builds its loading, validation, inheritance and reporting layers, which later plans (workers and blueprints, scorers, cron) build on.

**Tech Stack:** Docker Compose; `nousresearch/hermes-agent:v1.0.3`; Python 3.14 inside the image, standard library plus `jsonschema` 4.26, `referencing` and `ruamel.yaml` (all already in the image); `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-13-open-factory-hermes-plugin-design.md` (the design). The format being validated is Open Factory Spec `SPEC.md` at commit `a2e08ab586c0c962b19a74cec89781c8bd6f88fa` of `warpdotdev/open-factory-spec`; "SPEC §n" below refers to it. Read both before starting.

**Scope:** This plan covers the design's step 0 (rig and checks) and step 1 (validator). Steps 2 to 4 get their own plans, written after Task 2's findings, because their mechanics depend on what the rig shows.

## Global Constraints

- Hermes image, exactly: `nousresearch/hermes-agent:v1.0.3@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761`. First use downloads about 1.2 GB.
- Model `Qwen3.8-Flash-Next-oQ6e-mtp` at `http://host.docker.internal:8000/v1`; `context_length: 1000000`; `compression.threshold: 0.40`; `agent.reasoning_effort: xhigh`; `fallback_providers: []`.
- Web UI published only as `127.0.0.1:9121` (container port 9120). Port 9120 on the Mac belongs to another project.
- Do not read from at runtime, modify, stop, or share volumes or ports with the owner's other Hermes project on this Mac or its containers. Copying its firewall files once (Task 1) is the only contact.
- Nothing is installed on the Mac. Everything runs in containers. Never change oMLX's settings.
- Plugin Python imports only: standard library, `jsonschema`, `referencing`, `ruamel.yaml`, and documented Hermes plugin APIs. No `import yaml`. No Hermes private modules (for example `hermes_cli.kanban_db`).
- No domain assumptions in plugin code: no hardcoded worker, stage or factory names.
- Tests use `unittest` and run with `docker compose --profile tests run --rm tests` (no network).
- Secrets live only in the gitignored `.env`.
- Pinned inputs: spec schemas from `warpdotdev/open-factory-spec@a2e08ab586c0c962b19a74cec89781c8bd6f88fa`; example factories from `warpdotdev/warp-factory-examples@3d3bc5df1fe23192b90e1429a8bc4e91252711d4`.

## Review Focus

Inputs the design implies but does not spell out. Each has a test in the task named.

1. A path that is missing, is a file, or has no `factory.yaml`: one plain message and exit code 2, no traceback (Task 9).
2. Malformed YAML, a duplicate key, or a Markdown file with no closing `---`: a finding naming the file, and validation continues with the other files (Task 3).
3. Worker and automation folder names with spaces and capitals (the `poteto-factory` example has them): loaded correctly, and two names that slug to the same profile name are an error (Tasks 3, 8).
4. A stage prompt `file:` that points outside the factory root (`../x.md`) or through a symlink: refused (Task 6).
5. A factory that is entirely valid but uses only unsupported features (runners, webhooks, event automations): exit 0 with every one listed as "not enforced", never silently dropped (Task 8).

## File Structure

```text
compose.yaml                       stack definition (firewall, config-init, hermes, tests)
.env.example                       web UI sign-in variable names
README.md                          how to start, stop, reset, verify, validate
rig/firewall/Dockerfile, firewall.sh   outbound rules
rig/config/config.yaml             root Hermes config (copied into the volume each start)
rig/config/SOUL.md                 root persona (one neutral paragraph)
rig/config/open-factory.yaml       plugin settings (model_map)
rig/verify.sh                      isolation and reachability checks, run from the Mac
rig/checks/                        throwaway Hermes behaviour checks (Task 2)
docs/rig-findings.md               results of Task 2
factories/examples/                Warp examples at the pinned commit
plugin/open-factory/
  plugin.yaml  __init__.py         manifest; register(ctx)
  cli.py                           `hermes factory …` argument parsing and dispatch
  findings.py                      Finding type and codes
  loader.py                        files on disk -> FactoryTree
  schema.py                        JSON Schema validation
  invariants.py                    cross-file rules except blueprint
  blueprint.py                     blueprint graph model and its rules
  resolve.py                       inheritance -> ResolvedFactory
  support.py                       honoured / not enforced / refused classification
  schemas/*.schema.json            vendored spec schemas
  tests/                           unittest modules and small fixtures
```

---

### Task 1: The rig

**Files:**
- Create: `compose.yaml`, `.env.example`, `README.md`, `rig/firewall/Dockerfile`, `rig/firewall/firewall.sh`, `rig/config/config.yaml`, `rig/config/SOUL.md`, `rig/config/open-factory.yaml`, `rig/verify.sh`, `plugin/open-factory/.gitkeep`, `factories/.gitkeep`
- Modify: `.gitignore`

**Interfaces:**
- Produces: a running service named `hermes` in Compose project `factory`; volumes `hermes-data` at `/opt/data` and `workspaces` at `/workspaces`; read-only mounts `./plugin/open-factory` → `/opt/data/plugins/open-factory` and `./factories` → `/factories`; `/opt/data/open-factory/settings.yaml` copied from `rig/config/open-factory.yaml`; `rig/verify.sh` exiting 0 when all checks pass.

- [ ] **Step 1: Write `rig/verify.sh` (the failing test)**

POSIX shell, run from the Mac, prints `PASS`/`FAIL` lines, exits non-zero on any FAIL. It runs `curl` inside the `hermes` container with `docker compose exec -T hermes`. Checks, by name:

| Name | Passes when |
|---|---|
| `model-reachable` | `http://host.docker.internal:8000/v1/models` returns 200 from inside |
| `internet-reachable` | `https://example.com` returns 200 from inside |
| `host-port-22-blocked` | `http://host.docker.internal:22` does not connect |
| `host-port-9120-blocked` | `http://host.docker.internal:9120` does not connect |
| `router-blocked` | the Mac's default gateway (from `route -n get default`) ports 80 and 443 do not connect; FAIL if the gateway cannot be found |
| `mac-lan-address-blocked` | the Mac's LAN address, port 8000, does not connect |
| `webapp-on-mac` | `http://127.0.0.1:9121/` from the Mac returns an HTTP status (not connection refused) |
| `webapp-not-on-lan` | `http://<mac LAN address>:9121/` from the Mac does not connect |
| `hermes-version` | `hermes --version` inside prints `v1.0.3` |
| `config-in-place` | `/opt/data/config.yaml` inside is byte-identical to `rig/config/config.yaml` |
| `nothing-from-mac-writable` | writing to `/opt/data/plugins/open-factory/x` and `/factories/x` inside both fail |

- [ ] **Step 2: Run it to see it fail**

Run: `sh rig/verify.sh`
Expected: exits non-zero saying the stack is not running.

- [ ] **Step 3: Create the firewall image**

Copy `Dockerfile` and `firewall.sh` from the firewall folder of the owner's other Hermes project into `rig/firewall/`, then remove every `IMAGE_PORT` line and branch from `firewall.sh` (this rig has no image server). Keep everything else, including fail-closed ordering, the private-range REJECT list and the `/run/firewall-ready` marker.

- [ ] **Step 4: Write `rig/config/`**

`config.yaml`: exactly the block under "Root Hermes config" in the design's section 6, with the `auxiliary` entries written out in full for `vision`, `compression` (with `timeout: 300`), `approval`, `title_generation`, `mcp`, `background_review`, `curator`, each pointing at the same `base_url`, `api_key: "none"` and model. Add approvals so unattended runs are not blocked (design section 6, "Approvals"); find the v1.0.3 key names with `hermes config --help` / the image's `cli-config.yaml.example` and comment the choice.
`SOUL.md`: one paragraph: this Hermes hosts software factories; factory workers get their own personas.
`open-factory.yaml`:

```yaml
model_map:
  default: "Qwen3.8-Flash-Next-oQ6e-mtp"
```

- [ ] **Step 5: Write `compose.yaml`**

Top-level `name: factory`. Services:
- `firewall`: `build: ./rig/firewall`; `cap_drop: [ALL]`, `cap_add: [NET_ADMIN]`; sysctl `net.ipv6.conf.all.disable_ipv6: "1"`; env `MODEL_HOST: host.docker.internal`, `MODEL_PORT: "8000"`; `extra_hosts: ["host.docker.internal:host-gateway"]`; `ports: ["127.0.0.1:9121:9120"]`; healthcheck `test -f /run/firewall-ready && iptables -S OUTPUT | grep -q -- '-P OUTPUT DROP'`; `restart: unless-stopped`.
- `config-init`: `alpine:3`, `network_mode: none`, mounts `./rig/config:/src:ro` and `hermes-data:/opt/data`; copies `config.yaml` and `SOUL.md` to `/opt/data/`, `open-factory.yaml` to `/opt/data/open-factory/settings.yaml`, creates `/opt/data/scripts`, chowns what it wrote to `10000:10000`, `chmod 600 config.yaml`.
- `hermes`: the pinned image; `command: ["gateway", "run"]`; `network_mode: "service:firewall"`; `depends_on` firewall `service_healthy` (with `restart: true`) and config-init `service_completed_successfully`; volumes `hermes-data:/opt/data`, `workspaces:/workspaces`, `./plugin/open-factory:/opt/data/plugins/open-factory:ro`, `./factories:/factories:ro`; `env_file: .env`; `cap_drop: [NET_RAW]`; `mem_limit: 8g`; `restart: unless-stopped`. Do not set `entrypoint`.
- `tests`: `profiles: ["tests"]`; the pinned image; `network_mode: none`; `entrypoint: ["/opt/hermes/.venv/bin/python", "-m", "unittest", "discover", "-s", "/plugin/tests", "-t", "/plugin", "-v"]`; mounts `./plugin/open-factory:/plugin:ro`, `./factories:/factories:ro`; env `FACTORY_EXAMPLES=/factories/examples`, `PYTHONDONTWRITEBYTECODE=1`.

Volumes: `hermes-data`, `workspaces`.

`.env.example` lists `HERMES_DASHBOARD_BASIC_AUTH_USERNAME=` and `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=` with a comment that the owner fills in `.env`. Add `.env` to `.gitignore` (already there; confirm).

- [ ] **Step 6: Ask the owner to create `.env`, then start**

The executor must not invent or type the password. Tell the owner: copy `.env.example` to `.env` and set both values. Then:

Run: `docker compose up -d --build` (downloads the 1.2 GB image on first run)
Expected: `docker compose ps` shows `firewall` healthy, `config-init` exited 0, `hermes` running.

- [ ] **Step 7: Run the verification**

Run: `sh rig/verify.sh`
Expected: every line `PASS`, exit 0. Also `docker ps` still shows the other project's containers running, untouched.

- [ ] **Step 8: Confirm a model round trip through Hermes**

Run: `docker compose exec hermes hermes chat -q "Reply with the single word: ready"` (use the one-shot flag `hermes chat --help` documents in v1.0.3)
Expected: a reply containing `ready`. In the start-up log, note any `Config version` message and set `_config_version` in `rig/config/config.yaml` to match.

- [ ] **Step 9: Write `README.md`**

Sections: what this is (three sentences); prerequisites (oMLX running, `.env`); start, stop, full reset (`docker compose down -v`); verify; web UI address and sign-in; what the container can and cannot reach; the approvals difference and the "no private code or secrets" caution from the design's section 6.

- [ ] **Step 10: Commit**

```bash
git add compose.yaml .env.example .gitignore README.md rig plugin factories docs
git commit -m "Add sealed Hermes v1.0.3 rig"
```

---

### Task 2: Plugin skeleton and Hermes behaviour checks

**Files:**
- Create: `plugin/open-factory/plugin.yaml`, `plugin/open-factory/__init__.py`, `plugin/open-factory/cli.py`, `plugin/open-factory/tests/__init__.py`, `plugin/open-factory/tests/test_cli.py`, `rig/checks/README.md`, `rig/checks/*.sh`, `docs/rig-findings.md`
- Modify: `rig/config/config.yaml` (only if a check shows a key is needed), `README.md`

**Interfaces:**
- Produces: plugin name `open-factory`; CLI group `hermes factory` with subcommand `version` printing `open-factory 0.1.0`; `cli.register_cli(subparser) -> None` and `cli.dispatch(args) -> int` (the `setup_fn` / `handler_fn` pair for `ctx.register_cli_command(name="factory", help=…, setup_fn=…, handler_fn=…)`); `cli.main(argv: list[str]) -> int` usable without Hermes for tests; tool `factory_ping` (toolset `open_factory`, no arguments, returns the JSON string `{"ok": true}`).
- Produces for later plans: `docs/rig-findings.md`.

- [ ] **Step 1: Write the failing test** in `tests/test_cli.py`

```python
class VersionCommand(unittest.TestCase):
    def test_version_prints_name_and_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "open-factory 0.1.0")

    def test_unknown_subcommand_exits_2(self):
        with self.assertRaises(SystemExit) as cm:
            cli.main(["nonsense"])
        self.assertEqual(cm.exception.code, 2)
```

Tests import plugin modules as top-level modules (`import cli`); `tests/__init__.py` inserts the plugin folder on `sys.path`.

- [ ] **Step 2: Run to see it fail**

Run: `docker compose --profile tests run --rm tests`
Expected: FAIL, `No module named 'cli'`.

- [ ] **Step 3: Implement** `plugin.yaml` (`name: open-factory`, `version: 0.1.0`, `provides_tools: [factory_ping]`), `__init__.py` with `register(ctx)`, and `cli.py` per the Interfaces block. Inside Hermes the plugin is imported as a package, so `__init__.py` uses relative imports; `cli.py` must work both ways.

- [ ] **Step 4: Run tests**

Run: `docker compose --profile tests run --rm tests`
Expected: 2 tests, OK.

- [ ] **Step 5: Check it loads in Hermes**

Run: `docker compose restart hermes && docker compose exec hermes hermes factory version`
Expected: `open-factory 0.1.0`. If the command is unknown, read `docker compose exec hermes hermes plugins list` and fix enablement before continuing.

- [ ] **Step 6: Run the behaviour checks and record each in `docs/rig-findings.md`**

One script per check in `rig/checks/`, each printing what it did and a final `RESULT: yes|no|partial`. Every check cleans up what it created (profiles, boards, cron jobs). Findings file: one heading per check with the question, the command, the observed result, and what it means for the next plan.

| # | Question | How |
|---|---|---|
| 1 | Is a profile made by writing `SOUL.md` + a complete `config.yaml` listed and dispatchable? | Write `/opt/data/profiles/of-check-a/`, `hermes profile list`, `hermes kanban boards create of-check`, `hermes kanban --board of-check create "say done" --assignee of-check-a --json`, wait for the dispatcher, `hermes kanban --board of-check show <id> --json` until status `done` (timeout 5 min). |
| 2 | Does the plugin load in that profile through a link, and can a board worker call a plugin tool? | `ln -s /opt/data/plugins/open-factory /opt/data/profiles/of-check-a/plugins/open-factory`, add `open-factory` to that profile's `plugins.enabled`, create a task whose body says to call `factory_ping` and report its result, confirm from `hermes kanban … log <id>` that the tool ran. Also record the boot-time ownership warning, if any, after `docker compose restart hermes`. |
| 3 | What do `kanban_task_claimed` / `_completed` / `_blocked` hooks receive, and in which process? | Temporarily register the three hooks to append `{hook, pid, HERMES_HOME, kwargs keys}` as JSON lines to `/opt/data/open-factory/hook-trace.jsonl`; run a task that completes and one that blocks; paste the lines. Remove the tracing afterwards. |
| 4 | After a human comment and unblock, does the new run see the comment, and is it a new session? | Block a task (`needs_input`), `hermes kanban comment`, `hermes kanban unblock`, then `hermes kanban context <id>` and `hermes kanban runs <id> --json`. |
| 5 | Can a script-only cron job call the plugin CLI? | Put `/opt/data/scripts/of-check.sh` running `hermes factory version > /opt/data/open-factory/cron-check.txt`; `hermes cron create` with `--no-agent --script of-check.sh --timezone UTC` and a schedule one or two minutes ahead (flags per `hermes cron create --help`); confirm the file appears. |
| 6 | Does the Webapp show the board? Can it be enabled by config? | Search the image for the Webapp kanban plugin's enable setting (`grep -rn "defaultEnabled" /opt/hermes/apps/desktop/src/plugins/kanban`, and config keys containing `plugins` under `webapp`/`desktop`). Then ask the owner to sign in at `http://localhost:9121`, enable Kanban under Capabilities > Plugins, and say whether the `of-check` board appears. Record their answer verbatim. |
| 7 | What are `workflow_template_id` / `current_step_key` on tasks, and what does `kanban create --goal` do in practice? | Read `hermes kanban create --help`, `hermes kanban edit --help`, and the image source for those names. Summarise in five lines each; no experiment required. |
| 8 | Are the facts the design took from the main branch true on v1.0.3? | Confirm in the image: `register_cli_command` signature; per-profile plugin discovery; `jsonschema`, `referencing`, `ruamel.yaml` import; `hermes kanban create --json` returns `id`. |

- [ ] **Step 7: Stop conditions**

If check 1, 2 or 5 is `no` and no documented alternative works, write what failed in `docs/rig-findings.md`, commit, then stop and report to the owner: the design's approach depends on them. Tasks 3 to 9 (the validator) do not depend on those checks, but wait for the owner's answer before continuing.

- [ ] **Step 8: Commit**

```bash
git add plugin rig/checks docs/rig-findings.md README.md rig/config
git commit -m "Add open-factory plugin skeleton and record Hermes v1.0.3 behaviour checks"
```

---

### Task 3: Loader

**Files:**
- Create: `plugin/open-factory/findings.py`, `plugin/open-factory/loader.py`, `plugin/open-factory/tests/test_loader.py`, `plugin/open-factory/tests/helpers.py`, `factories/examples/**` (vendored)

**Interfaces:**
- Produces, in `findings.py`:

```python
@dataclass(frozen=True)
class Finding:
    severity: str   # "error" | "warning" | "info"
    code: str       # e.g. "E_YAML"
    path: str       # file path relative to the factory root, "" when not file-specific
    message: str    # one sentence, plain words
```

- Produces, in `loader.py`:

```python
@dataclass
class Doc:
    path: str            # relative to root, POSIX separators
    data: dict           # parsed YAML mapping (frontmatter for .md)
    body: str            # Markdown body, "" for .yaml files

@dataclass
class FactoryTree:
    root: Path
    factory: Doc | None
    workers: dict[str, Doc]                  # key = folder name, verbatim
    automations: dict[str, Doc]
    runners: dict[str, Doc]                  # key = file stem
    webhooks: dict[str, Doc]
    scorers: dict[str, Doc]                  # key = slug folder name
    suites: dict[str, Doc]                   # key = suite slug
    tasks: dict[str, dict[str, Doc]]         # suite slug -> task slug -> Doc
    shared_skills: list[str]                 # skill folder names under skills/
    worker_skills: dict[str, list[str]]      # worker name -> skill folder names
    stage_files: list[str]                   # relative paths under stages/

class NotAFactory(Exception): ...            # root missing, not a directory, or no factory.yaml

def load_tree(root: Path) -> tuple[FactoryTree, list[Finding]]
```

- Produces, in `tests/helpers.py`: `make_tree(tmp: Path, files: dict[str, str] | None = None) -> Path` which writes a minimal valid factory (a `factory.yaml` with `schemaVersion: "0.1"`, `name: demo`, one repository `acme/app`, `workerDefaults: {model: m1}`; and `workers/foreman/worker.md` with `workerRole: foreman`), then overlays `files` (relative path → content; a value of `None` deletes that file). Also `MINIMAL_FACTORY` (the exact `factory.yaml` text `make_tree` writes, ending in a newline), `EXAMPLES = Path(os.environ["FACTORY_EXAMPLES"])`, and `example_dirs() -> list[Path]` (sorted subfolders of `EXAMPLES` containing `factory.yaml`).

- [ ] **Step 1: Vendor the examples**

On the Mac: shallow-fetch `warpdotdev/warp-factory-examples` at `3d3bc5df1fe23192b90e1429a8bc4e91252711d4` into a scratch directory, copy its `examples/` folder to `factories/examples/`, and add `factories/examples/SOURCE.md` naming the repository, commit and its MIT licence (copy `LICENSE` too).

- [ ] **Step 2: Write the failing tests** in `tests/test_loader.py`

```python
def test_minimal_tree_loads(self):
    tree, findings = load_tree(make_tree(self.tmp))
    self.assertEqual(findings, [])
    self.assertEqual(tree.factory.data["name"], "demo")
    self.assertEqual(list(tree.workers), ["foreman"])
    self.assertEqual(tree.workers["foreman"].path, "workers/foreman/worker.md")

def test_not_a_factory(self):
    for bad in (self.tmp / "nope", make_tree(self.tmp, {"factory.yaml": None})):
        with self.assertRaises(NotAFactory):
            load_tree(bad)

def test_frontmatter_and_body_split_with_crlf(self):
    root = make_tree(self.tmp, {"workers/w/worker.md": "---\r\ndescription: d\r\n---\r\nLine one\r\nLine two\r\n"})
    tree, findings = load_tree(root)
    self.assertEqual(tree.workers["w"].data, {"description": "d"})
    self.assertEqual(tree.workers["w"].body, "Line one\nLine two\n")

def test_empty_frontmatter_is_empty_mapping(self):
    root = make_tree(self.tmp, {"workers/w/worker.md": "---\n---\nbody\n"})
    self.assertEqual(load_tree(root)[0].workers["w"].data, {})

def test_broken_files_become_findings_and_loading_continues(self):
    root = make_tree(self.tmp, {
        "workers/a/worker.md": "no fence at all\n",
        "workers/b/worker.md": "---\ndescription: d\nbody never closes\n",
        "runners/r.yaml": "platform: {os: linux\n",
        "runners/dup.yaml": "description: a\ndescription: b\n",
        "webhooks/list.yaml": "- not\n- a mapping\n",
    })
    tree, findings = load_tree(root)
    self.assertEqual(sorted((f.code, f.path) for f in findings), [
        ("E_FRONTMATTER", "workers/a/worker.md"),
        ("E_FRONTMATTER", "workers/b/worker.md"),
        ("E_NOT_MAPPING", "webhooks/list.yaml"),
        ("E_YAML", "runners/dup.yaml"),
        ("E_YAML", "runners/r.yaml"),
    ])
    self.assertIn("foreman", tree.workers)      # the good file still loaded
    self.assertNotIn("a", tree.workers)

def test_names_with_spaces_are_kept_verbatim(self):
    tree, _ = load_tree(EXAMPLES / "poteto-factory")
    self.assertIn("Poteto Factory Foreman", tree.workers)
    self.assertIn("GitHub PR labeled", tree.automations)

def test_skills_and_stage_files_listed(self):
    tree, _ = load_tree(EXAMPLES / "product-change-implementation")
    self.assertEqual(tree.worker_skills["spec"], ["spec-format"])

def test_symlinks_are_not_followed(self):
    root = make_tree(self.tmp)
    (root / "workers" / "linked").symlink_to(root / "workers" / "foreman")
    self.assertEqual(list(load_tree(root)[0].workers), ["foreman"])

def test_every_example_loads_without_findings(self):
    self.assertGreaterEqual(len(example_dirs()), 20)
    for d in example_dirs():
        with self.subTest(d.name):
            self.assertEqual(load_tree(d)[1], [])
```

- [ ] **Step 3: Run to see them fail**

Run: `docker compose --profile tests run --rm tests`
Expected: FAIL, `No module named 'loader'`.

- [ ] **Step 4: Implement `findings.py` and `loader.py`**

Parse YAML with `ruamel.yaml` `YAML(typ="safe")` (it rejects duplicate keys by default; convert results to plain `dict`/`list`). A skill is any direct or nested folder under a `skills/` directory that contains `SKILL.md`; record its folder name. Unknown top-level files and folders are ignored.

- [ ] **Step 5: Run tests**

Run: `docker compose --profile tests run --rm tests`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add plugin/open-factory factories/examples
git commit -m "Add factory tree loader and vendored example factories"
```

---

### Task 4: Schema validation

**Files:**
- Create: `plugin/open-factory/schemas/*.schema.json` (nine files), `plugin/open-factory/schemas/SOURCE.md`, `plugin/open-factory/schema.py`, `plugin/open-factory/tests/test_schema.py`

**Interfaces:**
- Consumes: `FactoryTree`, `Doc`, `Finding`, `make_tree`, `EXAMPLES`.
- Produces: `validate_schemas(tree: FactoryTree) -> list[Finding]`. Every violation is `Finding("error", "E_SCHEMA", doc.path, "<json pointer>: <validator message>")`, sorted by path then pointer.

- [ ] **Step 1: Vendor the schemas** from `warpdotdev/open-factory-spec@a2e08ab586c0c962b19a74cec89781c8bd6f88fa`, folder `schemas/`, unmodified, with `SOURCE.md` (repository, commit, MIT).

- [ ] **Step 2: Write the failing tests**

```python
def test_minimal_tree_is_schema_valid(self):
    self.assertEqual(validate_schemas(load_tree(make_tree(self.tmp))[0]), [])

def test_unknown_key_rejected_but_x_extension_allowed(self):
    root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY + "bogus: 1\nx-hermes: {anything: true}\n"})
    f = validate_schemas(load_tree(root)[0])
    self.assertEqual([(x.code, x.path) for x in f], [("E_SCHEMA", "factory.yaml")])
    self.assertIn("bogus", f[0].message)

def test_wrong_schema_version(self):
    root = make_tree(self.tmp, {"factory.yaml": MINIMAL_FACTORY.replace('"0.1"', '"9.9"')})
    self.assertTrue(any(x.path == "factory.yaml" for x in validate_schemas(load_tree(root)[0])))

def test_each_file_kind_uses_its_own_schema(self):
    root = make_tree(self.tmp, {"runners/r.yaml": "platform: {os: plan9}\n",
                                "scorers/s/scorer.md": "---\nname: 5\n---\nrubric\n"})
    paths = {x.path for x in validate_schemas(load_tree(root)[0])}
    self.assertEqual(paths, {"runners/r.yaml", "scorers/s/scorer.md"})

def test_every_example_is_schema_valid(self):
    for d in example_dirs():
        with self.subTest(d.name):
            self.assertEqual(validate_schemas(load_tree(d)[0]), [])
```

`MINIMAL_FACTORY` is exported from `helpers.py` (the text `make_tree` writes).

- [ ] **Step 3: Run to see them fail.** Expected: `No module named 'schema'`.

- [ ] **Step 4: Implement `schema.py`**

`jsonschema.Draft202012Validator` with a `referencing.Registry`. The schemas have no `$id` and refer to each other by bare file name (`common.schema.json#/$defs/…`), so register every vendored file under its file name and give each validator that file name as its base URI. File kind → schema: `factory.yaml` → `factory`; `worker.md` → `worker`; `automation.md` → `automation`; runners → `runner`; webhooks → `webhook`; `scorer.md` → `scorer`; `suite.yaml` → `benchmark-suite`; tasks → `benchmark-task`. If an example fails, the example and schema commits are pinned to match; investigate rather than loosening.

- [ ] **Step 5: Run tests.** Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add plugin/open-factory
git commit -m "Validate factory files against the vendored spec schemas"
```

---

### Task 5: Cross-file rules for factory, workers and automations

**Files:**
- Create: `plugin/open-factory/invariants.py`, `plugin/open-factory/tests/test_invariants_core.py`

**Interfaces:**
- Consumes: `FactoryTree`, `Finding`, `make_tree`.
- Produces: `check_core(tree: FactoryTree) -> list[Finding]`, and `foreman_name(tree) -> str | None` (the single worker with `workerRole: foreman`, else `None`).

Rules (SPEC §4, §5.1, §5.2, §5.4), all severity `error`, `path` = the offending file:

| Code | Condition |
|---|---|
| `E_NO_WORKERS` | no workers loaded |
| `E_FOREMAN_COUNT` | number of workers with `workerRole: foreman` is not exactly 1 |
| `E_RUNNER_UNKNOWN` | a `runner` named in `workerDefaults`, `scorerDefaults`, a worker, an automation or a scorer has no `runners/<name>.yaml` |
| `E_SPAWNABLE_UNKNOWN` | a `spawnableBy` entry is not a worker folder name |
| `E_SPAWNABLE_WITH_BLUEPRINT` | any worker declares `spawnableBy` while `factory.yaml` has `blueprint` |
| `E_REPO_UNKNOWN` | a `requiredRepos` entry (worker or automation) matches no entry in `repositories` |
| `E_CODEFORGE_REQUIRED` | `codeForges` has more than one entry and a repository omits `codeForge`; or a `requiredRepos` entry omits it while the same `owner`/`name` exists on several forges |
| `E_AUTOMATION_WORKER_UNKNOWN` | automation `worker` is not a worker folder name |
| `E_AUTOMATION_STAGE_NO_BLUEPRINT` | automation targets `stage` and there is no blueprint |
| `E_AUTOMATION_STAGE_OVERRIDES` | automation targets `stage` and declares any of `model`, `harness`, `runner`, `secrets`, `mcpServers`, `requiredRepos` |
| `E_SCHEDULE_CRON_MISSING` | trigger with `provider: schedule` lacks `schedule.cron` |
| `E_SCHEDULE_ON_OTHER_TRIGGER` | a non-schedule trigger declares `schedule` |
| `E_SCHEDULE_UNNAMED` | more than one schedule trigger in one automation omits `schedule.name` |

(`E_AUTOMATION_STAGE_UNKNOWN` belongs to Task 6, which knows stage names. Rules the schemas already enforce, such as model/harness exclusivity, are not repeated; if Step 1's tests show the schema misses one listed in SPEC §5, add it here with a code in the same style.)

- [ ] **Step 1: Write the failing tests.** One test per row: build the smallest tree that breaks only that rule with `make_tree`, and assert `[(f.code, f.path) for f in check_core(tree)] == [(<code>, <path>)]`. Plus:

```python
def test_minimal_tree_has_no_findings(self): ...
def test_every_example_has_no_findings(self): ...   # subTest per example
def test_foreman_name(self):
    self.assertEqual(foreman_name(load_tree(make_tree(self.tmp))[0]), "foreman")
```

- [ ] **Step 2: Run to see them fail.** Expected: `No module named 'invariants'`.
- [ ] **Step 3: Implement `check_core` and `foreman_name`.** A missing or wrongly typed field is the schema's job: read defensively (`dict.get`, type checks) and skip the rule, never raise.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory
git commit -m "Check cross-file rules for factory, workers and automations"
```

---

### Task 6: Blueprint graph and its rules

**Files:**
- Create: `plugin/open-factory/blueprint.py`, `plugin/open-factory/tests/test_blueprint.py`

**Interfaces:**
- Consumes: `FactoryTree`, `Finding`, `foreman_name`, `make_tree`.
- Produces (the engine in the next plan uses this model):

```python
@dataclass(frozen=True)
class Edge:
    to: str                      # stage name or "end"
    when: str | None             # None = unconditional

@dataclass(frozen=True)
class Gate:
    name: str
    when: str | None
    prompt: str | None
    outputs: str | None

@dataclass
class Stage:
    name: str
    worker: str                  # resolved: own `worker`, else the enclosing scope's
    scope: str                   # name of the enclosing scope; "" for the root
    prompt: str | None           # resolved text for a leaf stage; None for a nested scope
    inputs: str | None
    outputs: str | None
    gates: list[Gate]            # declared order
    edges: list[Edge]            # declared order
    start: list[Edge] | None     # set only when this stage is a nested scope
    children: list[str]          # stage names in the nested scope, else []

@dataclass
class Blueprint:
    worker: str
    start: list[Edge]
    stages: dict[str, Stage]     # every stage at every depth, by globally unique name

def parse_blueprint(tree: FactoryTree) -> tuple[Blueprint | None, list[Finding]]
```

`None` with no findings means the factory has no blueprint. `to: x` (a bare string) is one unconditional `Edge`. A prompt given as `{file: p}` is read from disk into `Stage.prompt`.

Rules (SPEC §5.3), severity `error`, `path` = `factory.yaml` unless noted:

| Code | Condition |
|---|---|
| `E_BP_WORKER_NOT_FOREMAN` | `blueprint.worker` is not the foreman |
| `E_BP_STAGE_NAME` | a stage name is empty, contains `/`, is `start`, `end` or `foreman`, or appears twice anywhere in the blueprint |
| `E_BP_STAGE_WORKER_UNKNOWN` | a stage's `worker` is not a worker folder name |
| `E_BP_STAGE_SHAPE` | a stage has both `prompt` and nested `stages`, or neither |
| `E_BP_PROMPT_FILE` | `prompt.file` does not exist, is not a regular file, is reached through a symlink, or resolves outside the factory root |
| `E_BP_EDGE_TARGET` | a `to` or `start.to` target is not a sibling stage in the same scope (or `end` for `to`); `start.to` naming `end` |
| `E_BP_END_UNREACHABLE` | in some scope, `end` cannot be reached from `start` |
| `E_BP_CONTAINMENT_CYCLE` | a worker directly or indirectly staffs a scope nested inside a scope it staffs |
| `E_BP_FOREMAN_NESTED` | the foreman staffs a nested scope or a stage inside one |
| `E_AUTOMATION_STAGE_UNKNOWN` | an automation's `stage` is not a blueprint stage (`path` = the automation file) |

Stages not reachable from `start` are allowed (SPEC §5.3).

- [ ] **Step 1: Write the failing tests.** One per row, as in Task 5, using a `bp(yaml_text)` helper that overlays a blueprint onto `make_tree`. For `E_BP_PROMPT_FILE` cover all four causes, including `prompt: {file: ../outside.md}` and a symlinked `stages/s.md`. Plus:

```python
def test_no_blueprint(self):
    self.assertEqual(parse_blueprint(load_tree(make_tree(self.tmp))[0]), (None, []))

def test_human_gate_example_model(self):
    bp, findings = parse_blueprint(load_tree(EXAMPLES / "blueprint-human-gate")[0])
    self.assertEqual(findings, [])
    gated = [s for s in bp.stages.values() if s.gates]
    self.assertTrue(gated)
    self.assertTrue(all(s.worker for s in bp.stages.values()))

def test_string_to_is_one_unconditional_edge(self): ...     # Edge(to="b", when=None)
def test_conditional_edges_keep_declared_order(self): ...
def test_nested_scope_children_and_scope_names(self): ...   # children listed; child.scope == parent name
def test_stage_inherits_scope_worker(self): ...
def test_unreachable_stage_is_allowed(self): ...
def test_every_example_parses_clean(self): ...             # subTest per example
```

- [ ] **Step 2: Run to see them fail.** Expected: `No module named 'blueprint'`.
- [ ] **Step 3: Implement `blueprint.py`.** Return as much of the model as can be built alongside findings; never raise on malformed input.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory
git commit -m "Model blueprints and check their graph rules"
```

---

### Task 7: Cross-file rules for runners, webhooks, scorers and benchmarks

**Files:**
- Modify: `plugin/open-factory/invariants.py`
- Create: `plugin/open-factory/tests/test_invariants_other.py`

**Interfaces:**
- Consumes: `FactoryTree`, `Finding`, `Blueprint`.
- Produces: `check_other(tree: FactoryTree, blueprint: Blueprint | None) -> list[Finding]`.

Rules (SPEC §5.5 to §5.8), severity `error`:

| Code | Condition |
|---|---|
| `E_RUNNER_PLATFORM` | linux runner (including default `os`) lacks `platform.linux.dockerImage` or declares `platform.mac`; mac runner declares `platform.linux`; windows runner declares `platform.linux` or `platform.mac` |
| `E_WEBHOOK_SIGNATURE` | `signatureScheme` missing when `authMode: signature`, or present otherwise |
| `E_WEBHOOK_HEADER` | `deliveryIdHeader` is not a valid HTTP header name, or is `Authorization`, `Proxy-Authorization`, `Cookie` or `Set-Cookie` (case-insensitive) |
| `E_SCORER_BODY` | scorer body is empty or whitespace |
| `E_SCORER_TARGET` | not exactly one of `workers`, `stages`, `scopeMode: task` |
| `E_SCORER_TARGET_UNKNOWN` | a named worker does not exist; a named stage does not exist or there is no blueprint |
| `E_SCORER_NAME_DUP` | two scorers share a `name` (reported on the later path) |
| `E_SCORER_LABELS` | fewer than 2 labels, duplicate `value`, no label with `score >= passingScore`, or none with `score < passingScore` |
| `E_SUITE_TARGET` | suite does not target exactly one of `worker`, `stage`, `scopeMode: task`; or the worker/stage does not exist |
| `E_SUITE_NAME_DUP` | two suites share a `name` |
| `E_SUITE_TASKS` | a slug in `tasks` has no task file, a task file is not listed, or a slug is listed twice |
| `E_SUITE_CONFIG` | duplicate configuration name, or a configuration references an unknown worker |

- [ ] **Step 1: Write the failing tests**, one per row as in Task 5, plus `test_every_example_has_no_findings` (the `poteto-factory` example exercises scorers).
- [ ] **Step 2: Run to see them fail.** Expected: `cannot import name 'check_other'`.
- [ ] **Step 3: Implement `check_other`.**
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add plugin/open-factory
git commit -m "Check cross-file rules for runners, webhooks, scorers and benchmarks"
```

---

### Task 8: Inheritance and the support report

**Files:**
- Create: `plugin/open-factory/resolve.py`, `plugin/open-factory/support.py`, `plugin/open-factory/tests/test_resolve.py`, `plugin/open-factory/tests/test_support.py`

**Interfaces:**
- Consumes: `FactoryTree`, `Blueprint`, `Finding`, `foreman_name`.
- Produces, in `resolve.py`:

```python
@dataclass
class Exec:                       # effective execution settings
    model: str | None             # exactly one of model / harness is set
    harness: dict | None          # {"type", "model", "reasoningLevel"?, "auth"?}
    runner: str | None
    secrets: list[str]
    mcp_servers: dict
    network_policy: dict | None   # None = no policy applies
    required_repos: list[dict]

@dataclass
class ResolvedWorker:
    name: str                     # folder name, verbatim
    profile: str                  # "of-<factory slug>-<worker slug>"
    role: str                     # "foreman" | "custom" | other declared role
    prompt: str
    exec: Exec
    skills: list[tuple[str, str]] # (skill name, path relative to root); worker-level wins on name clash
    spawnable_by: list[str] | None

@dataclass
class ResolvedFactory:
    name: str
    workers: dict[str, ResolvedWorker]
    automations: dict[str, tuple[Exec | None, dict, str]]   # name -> (exec or None when stage-targeted, frontmatter, body)
    scorer_exec: dict[str, Exec]                            # scorer slug -> effective settings

def slug(text: str) -> str
def resolve(tree: FactoryTree) -> tuple[ResolvedFactory, list[Finding]]
```

`slug`: lowercase; every run of characters outside `a-z0-9` becomes one `-`; strip leading and trailing `-`. Profile names must match `^[a-z0-9][a-z0-9_-]{0,63}$`. Findings from `resolve`: `E_PROFILE_NAME` (profile name empty after slugging or longer than 64 characters) and `E_PROFILE_COLLISION` (two workers produce the same profile name), both on the worker file.

Inheritance rules, exactly SPEC §4: omitted inherits; `null` inherits for `model`, `runner`, `networkPolicy`, `harness.type`; `null` clears for `harness.reasoningLevel`, `harness.auth`; `secrets` and `mcpServers` declared at a lower level replace entirely, and `[]`/`{}` clears; an automation's `requiredRepos` are added to its worker's; setting `model` at a lower level removes an inherited `harness` and the reverse; scorers inherit only from `scorerDefaults`.

- Produces, in `support.py`:

```python
def load_settings(path: Path | None = None) -> dict
# reads YAML at `path`, default $OPEN_FACTORY_HOME/settings.yaml with OPEN_FACTORY_HOME defaulting to /opt/data/open-factory; missing file -> {}

def classify(tree, blueprint, resolved, *, settings: dict, allow_unenforced: bool) -> list[Finding]
```

`classify` output, one finding per item:

| Severity / code | When |
|---|---|
| `info` `I_HONOURED` | one line each for: workers (count), skills (count), blueprint (stage and gate counts) if present, schedule automations (count) if any, scorers (count) if any |
| `warning` `W_MODEL_MAPPED` | a worker, automation or scorer's model (or harness model) differs from what `settings["model_map"]` maps it to (`model_map[<id>]`, else `model_map["default"]`); message names both |
| `error` `E_MODEL_UNMAPPED` | a model has no mapping and there is no `model_map.default` |
| `warning` `W_HARNESS_IGNORED` | an explicit `harness` is present (its model is mapped; the harness type is not provided by this runtime) |
| `warning` `W_NOT_ENFORCED` | one each, naming the item, for: every runner file; `secrets`; `mcpServers`; `integrations`; `cloudProviders`; every webhook; every non-schedule trigger; every benchmark suite; every `deferred: true` repository |
| `error` `E_NETWORK_POLICY` | a `networkPolicy` that is a mapping (at factory, defaults, worker or automation level) when `allow_unenforced` is false |
| `warning` `W_NETWORK_POLICY` | the same condition when `allow_unenforced` is true |

- [ ] **Step 1: Write the failing tests** for `resolve`:

```python
def test_slug(self):
    self.assertEqual(slug("Poteto Factory Foreman"), "poteto-factory-foreman")
    self.assertEqual(slug("--A__b  c--"), "a-b-c")

def test_profile_names(self): ...            # demo + "foreman" -> "of-demo-foreman"
def test_profile_collision(self): ...        # workers "My Worker" and "my-worker" -> E_PROFILE_COLLISION
def test_profile_name_too_long(self): ...    # 70-char worker name -> E_PROFILE_NAME
def test_worker_inherits_defaults(self): ...
def test_null_model_inherits_and_null_reasoning_clears(self): ...
def test_secrets_replace_and_empty_list_clears(self): ...
def test_mcp_servers_replace_not_merge(self): ...
def test_lower_model_displaces_inherited_harness(self): ...
def test_automation_required_repos_are_additive(self): ...
def test_stage_targeted_automation_has_no_exec(self): ...
def test_scorer_does_not_inherit_worker_model(self): ...
def test_worker_skill_wins_over_shared_skill_of_same_name(self): ...
def test_every_example_resolves_clean(self): ...
```

Each asserts concrete values on the returned `Exec` / `ResolvedWorker`, built from a `make_tree` overlay.

- [ ] **Step 2: Write the failing tests** for `support`:

```python
def test_model_mapped_warning_names_both_models(self): ...
def test_unmapped_model_without_default_is_error(self): ...
def test_deny_all_network_policy_refused_then_allowed_with_flag(self):
    # networkPolicy: {} -> one E_NETWORK_POLICY; with allow_unenforced=True -> one W_NETWORK_POLICY, no errors
def test_every_unsupported_feature_is_listed(self):
    # tree with a runner, a webhook, a github-triggered automation, a benchmark suite, secrets, mcpServers,
    # integrations and a deferred repo -> W_NOT_ENFORCED messages name each one; no errors
def test_honoured_summary_counts(self): ...
def test_load_settings_missing_file_is_empty(self): ...
```

- [ ] **Step 3: Run to see them fail.** Expected: `No module named 'resolve'`.
- [ ] **Step 4: Implement `resolve.py` and `support.py`.**
- [ ] **Step 5: Run tests.** Expected: all pass.
- [ ] **Step 6: Commit**

```bash
git add plugin/open-factory
git commit -m "Resolve inheritance and classify what the runtime supports"
```

---

### Task 9: `hermes factory validate`

**Files:**
- Modify: `plugin/open-factory/cli.py`, `README.md`
- Create: `plugin/open-factory/validate.py`, `plugin/open-factory/tests/test_validate.py`

**Interfaces:**
- Consumes: everything above.
- Produces:

```python
@dataclass
class Validation:
    tree: FactoryTree
    blueprint: Blueprint | None
    resolved: ResolvedFactory | None    # None when errors made resolving meaningless
    findings: list[Finding]

    @property
    def ok(self) -> bool                # no finding with severity "error"

def validate_path(path: Path, *, settings: dict, allow_unenforced: bool = False) -> Validation
```

`validate_path` runs loader → schema → `check_core` → `parse_blueprint` → `check_other` → `resolve` → `classify`, skipping `resolve` and `classify` when schema validation produced errors. It raises `NotAFactory` unchanged. Later plans call this from `apply`.

CLI: `hermes factory validate <path> [--allow-unenforced] [--json]`.
- Text output, in this order, omitting empty groups: `Refused (N)`, `Not enforced (N)`, `Honoured`, then a last line `OK: <name> can be applied.` or `FAILED: <N> problem(s) must be fixed.` Each finding prints as `  <path>: <message>` (or just the message when `path` is empty).
- `--json` prints `{"ok": bool, "findings": [{"severity", "code", "path", "message"}, …]}` and nothing else.
- Exit codes: 0 ok; 1 errors found; 2 not a factory (message `Not a factory: <path> (no factory.yaml found)` on stderr).

- [ ] **Step 1: Write the failing tests**

```python
def test_minimal_tree_ok(self):                 # exit 0; last line "OK: demo can be applied."
def test_errors_exit_1_and_are_grouped(self):   # two foremen -> exit 1; "Refused (1)" block; last line starts "FAILED: 1 problem"
def test_not_a_factory_exits_2(self):
    for p in (str(self.tmp / "missing"), str(some_file), str(empty_dir)):
        code, out, err = run_cli(["validate", p])
        self.assertEqual(code, 2)
        self.assertIn("Not a factory:", err)
        self.assertNotIn("Traceback", err)
def test_json_output_shape(self): ...
def test_schema_errors_skip_resolution(self):   # bogus key -> only E_SCHEMA findings, no I_HONOURED
def test_allow_unenforced_flag(self):           # networkPolicy {} -> exit 1 without the flag, 0 with it
def test_all_examples_validate(self):
    settings = {"model_map": {"default": "local-model"}}
    for d in example_dirs():
        with self.subTest(d.name):
            v = validate_path(d, settings=settings, allow_unenforced=True)
            self.assertEqual([f for f in v.findings if f.severity == "error"], [])
def test_examples_without_flag_fail_only_on_network_policy(self):
    for d in example_dirs():
        with self.subTest(d.name):
            v = validate_path(d, settings={"model_map": {"default": "m"}})
            self.assertLessEqual({f.code for f in v.findings if f.severity == "error"}, {"E_NETWORK_POLICY"})
```

`run_cli(argv) -> (code, stdout, stderr)` goes in `helpers.py` and passes settings through an `OPEN_FACTORY_HOME` temp directory.

- [ ] **Step 2: Run to see them fail.** Expected: `No module named 'validate'`.
- [ ] **Step 3: Implement `validate.py` and the `validate` subcommand.**
- [ ] **Step 4: Run tests.** Expected: all pass.

- [ ] **Step 5: Run it for real in the rig**

Run: `docker compose restart hermes && docker compose exec hermes hermes factory validate /factories/examples/blueprint-human-gate`
Expected: exit 0; a `Not enforced` group that includes a line saying the factory's model was mapped to `Qwen3.8-Flash-Next-oQ6e-mtp`; last line `OK: … can be applied.`

Run: `docker compose exec hermes hermes factory validate /factories/examples/cve-remediation`
Expected: `Not enforced` lists its runner, webhook and non-schedule automations by name.

Run: `docker compose exec hermes hermes factory validate /tmp`
Expected: exit 2, `Not a factory: /tmp (no factory.yaml found)`.

- [ ] **Step 6: Document** `hermes factory validate` in `README.md`: the three groups, the flag, the exit codes, and that the user's own factories go in `factories/`.

- [ ] **Step 7: Commit**

```bash
git add plugin/open-factory README.md
git commit -m "Add hermes factory validate"
```

---

## After this plan

Write the next plan (workers and blueprints: `apply`, `run`, tools, gates, `status`, `answer`, `resume`, `cancel`) from the design's sections 7 and 8 and from `docs/rig-findings.md`. It builds on `validate_path`, `Blueprint`, `ResolvedFactory` and `load_settings` exactly as defined here.
