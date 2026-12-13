#!/bin/sh
# Check 3: what do kanban_task_claimed / _completed / _blocked hooks receive, and in which process?
# Temporarily adds tracing to the plugin (restored from git at the end).
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check; INIT=plugin/open-factory/__init__.py
trap 'git checkout -- "$INIT"' EXIT
cat >> "$INIT" <<'PY'


# --- temporary hook tracing for rig/checks/03-hooks.sh ---
def _trace(hook):
    def cb(*args, **kwargs):
        import os as _os, json as _json
        line = {"hook": hook, "pid": _os.getpid(), "HERMES_HOME": _os.environ.get("HERMES_HOME"),
                "args": len(args), "kwargs": sorted(kwargs),
                "types": {k: type(v).__name__ for k, v in kwargs.items()}}
        task = kwargs.get("task")
        if task is not None:
            line["task_fields"] = sorted(getattr(task, "__dict__", None) or (task if isinstance(task, dict) else {}))
        with open("/opt/data/open-factory/hook-trace.jsonl", "a") as f:
            f.write(_json.dumps(line) + "\n")
    return cb


_register = register


def register(ctx):
    _register(ctx)
    for _h in ("kanban_task_claimed", "kanban_task_completed", "kanban_task_blocked"):
        ctx.register_hook(_h, _trace(_h))
PY
make_profile "$P"
h sh -euc "mkdir -p /opt/data/profiles/$P/plugins && ln -sfn /opt/data/plugins/open-factory /opt/data/profiles/$P/plugins/open-factory && rm -f /opt/data/open-factory/hook-trace.jsonl"
say "restart hermes so the root gateway loads the tracing"
docker compose restart hermes >/dev/null 2>&1; sleep 20
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
new() { h hermes kanban --board "$B" create "$1" --body "$2" --assignee "$P" --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }
a=$(new "complete me" "Reply done and complete this task."); echo "completing task: $a"
echo "status: $(wait_status "$B" "$a" done blocked failed)"
b=$(new "block me" "Do no work. Block this task with the reason: needs input - which colour should be used?"); echo "blocking task: $b"
echo "status: $(wait_status "$B" "$b" blocked done failed)"
sleep 3
say "root gateway pid(s): $(h sh -c 'cat /opt/data/gateway.pid' 2>/dev/null)"
say "hook-trace.jsonl"
h cat /opt/data/open-factory/hook-trace.jsonl
n=$(h sh -c 'grep -c . /opt/data/open-factory/hook-trace.jsonl' 2>/dev/null)
h hermes kanban --board "$B" archive "$a" "$b" >/dev/null 2>&1
h rm -f /opt/data/open-factory/hook-trace.jsonl
[ "${KEEP:-}" = 1 ] || { h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; }
git checkout -- "$INIT"; docker compose restart hermes >/dev/null 2>&1
for k in claimed completed blocked; do :; done
if [ "${n:-0}" -ge 3 ]; then echo "RESULT: yes"; elif [ "${n:-0}" -gt 0 ]; then echo "RESULT: partial"; else echo "RESULT: no"; fi
