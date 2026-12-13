#!/bin/sh
# Check 9: what does a plugin tool see inside a board worker, and can it drive the board itself?
#  - which HERMES_* variables and keyword arguments the handler gets
#  - whether `hermes kanban comment|create|block` work from inside the handler (own running task)
#  - whether a CLI block fires kanban_task_blocked, and whether the worker stops
#  - whether a plugin system-prompt section reaches a board worker's session
# Temporarily adds a probe tool to the plugin (restored from git at the end).
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check; INIT=plugin/open-factory/__init__.py; OUT=/opt/data/open-factory/probe.jsonl
trap 'git checkout -- "$INIT"' EXIT
cat >> "$INIT" <<'PY'


# --- temporary probe for rig/checks/09-tool-context.sh ---
_PROBE_OUT = "/opt/data/open-factory/probe.jsonl"


def _probe_write(line):
    import json as _json
    with open(_PROBE_OUT, "a") as f:
        f.write(_json.dumps(line) + "\n")


def _probe(args=None, **kwargs):
    import os, subprocess
    env = {k: v for k, v in os.environ.items() if k.startswith("HERMES_KANBAN") or k in ("HERMES_HOME", "HERMES_PROFILE")}
    line = {"what": "tool", "pid": os.getpid(), "env": env, "args": args,
            "kwargs": {k: type(v).__name__ for k, v in kwargs.items()}}
    tid = os.environ.get("HERMES_KANBAN_TASK") or (args or {}).get("task_id")
    board = os.environ.get("HERMES_KANBAN_BOARD") or "of-check"

    def run(*a):
        p = subprocess.run(["hermes", "kanban", "--board", board, *a], capture_output=True, text=True, timeout=180)
        return {"rc": p.returncode, "out": p.stdout[-300:], "err": p.stderr[-300:]}

    first = not any('"what": "tool"' in l for l in (open(_PROBE_OUT).read().splitlines() if os.path.exists(_PROBE_OUT) else []))
    if first:
        line["comment"] = run("comment", tid, "probe comment from the tool")
        mk = ("create", "probe child", "--body", "Reply done and complete this task.", "--assignee",
              os.environ.get("HERMES_PROFILE") or "of-check-a", "--parent", tid, "--idempotency-key", "probe-child-1", "--json")
        line["create"] = run(*mk)
        line["create_again"] = run(*mk)
        line["block"] = run("block", tid, "--kind", "needs_input", "probe gate: which colour?")
        _probe_write(line)
        return json.dumps({"result": "blocked", "instruction": "This task is now blocked for a human. Stop now. Call no more tools."})
    _probe_write(line)
    return json.dumps({"result": "ok"})


def _probe_section(info):
    import os
    _probe_write({"what": "section", "pid": os.getpid(), "info_keys": sorted(info), "task": os.environ.get("HERMES_KANBAN_TASK")})
    return "The probe word is zanzibar."


def _probe_hook(name):
    def cb(**kwargs):
        import os
        _probe_write({"what": name, "pid": os.getpid(), "HERMES_HOME": os.environ.get("HERMES_HOME"),
                      "kwargs": {k: (v if isinstance(v, (str, int, type(None))) else type(v).__name__) for k, v in kwargs.items()}})
    return cb


_register9 = register


def register(ctx):
    _register9(ctx)
    ctx.register_tool(name="factory_probe", toolset="open_factory", handler=_probe, description="Probe.",
                      schema={"name": "factory_probe", "description": "Run the probe.",
                              "parameters": {"type": "object", "properties": {"task_id": {"type": "string"}}}})
    ctx.register_system_prompt_section("open-factory.probe", _probe_section)
    for _h in ("kanban_task_blocked", "kanban_task_completed", "on_kanban_worker_exited", "on_kanban_task_updated"):
        ctx.register_hook(_h, _probe_hook(_h))
PY
make_profile "$P"
h sh -euc "mkdir -p /opt/data/profiles/$P/plugins && ln -sfn /opt/data/plugins/open-factory /opt/data/profiles/$P/plugins/open-factory && rm -f $OUT"
say "restart hermes so the probe loads"
docker compose restart hermes >/dev/null 2>&1; sleep 20
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
id=$(h hermes kanban --board "$B" create "probe" --assignee "$P" --json --body "Call the tool factory_probe exactly once, passing your task id. If its result says blocked, stop immediately and call nothing else. If its result says ok, complete this task with the probe word from your system prompt as the summary." | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task: $id"
echo "after first run: $(wait_status "$B" "$id" blocked done failed)"
sleep 5
say "runs after the block"; h hermes kanban --board "$B" runs "$id"
h hermes kanban --board "$B" comment "$id" "Gate answer: teal." >/dev/null
h hermes kanban --board "$B" unblock "$id" >/dev/null
sleep 3
st=$(wait_status "$B" "$id" done failed); echo "after unblock: $st"
say "task as JSON (keys, status, summary)"
h hermes kanban --board "$B" show "$id" --json | h /opt/hermes/.venv/bin/python -c '
import json,sys
d=json.load(sys.stdin); print("top keys:", sorted(d))
t=d.get("task") or d; print("task keys:", sorted(t)); print("status:", t.get("status"), "| result:", t.get("result"))
for k in ("comments","runs","events"):
    v=d.get(k)
    if isinstance(v,list) and v: print(k, "item keys:", sorted(v[-1])); print(k, "last:", json.dumps(v[-1])[:400])'
say "children"
h hermes kanban --board "$B" list --json | h /opt/hermes/.venv/bin/python -c '
import json,sys
for t in json.load(sys.stdin): print(t.get("id"), t.get("status"), t.get("title"))'
say "probe.jsonl"; h cat "$OUT"
ids=$(h hermes kanban --board "$B" list --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(" ".join(t["id"] for t in json.load(sys.stdin)))')
[ "${KEEP:-}" = 1 ] || { sleep 60; h hermes kanban --board "$B" archive $ids >/dev/null 2>&1; h rm -f "$OUT"; h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; }
git checkout -- "$INIT"; docker compose restart hermes >/dev/null 2>&1
if [ "$st" = done ]; then echo "RESULT: yes"; else echo "RESULT: no"; fi
