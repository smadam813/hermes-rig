#!/bin/sh
# Check 2: does the plugin load in a file-made profile through a link, and can a board worker call a plugin tool?
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check
make_profile "$P"
say "link the plugin into the profile and list open-factory in its plugins.enabled (root config already does)"
h sh -euc "mkdir -p /opt/data/profiles/$P/plugins && ln -sfn /opt/data/plugins/open-factory /opt/data/profiles/$P/plugins/open-factory"
h grep -A1 '^plugins:' /opt/data/profiles/$P/config.yaml
say "hermes -p $P plugins list"
h hermes -p "$P" plugins list 2>&1 | grep -i open-factory
say "restart hermes and look for a plugin ownership warning at boot"
docker compose restart hermes >/dev/null 2>&1; sleep 20
docker compose logs --since 40s hermes 2>&1 | grep -i -E "open-factory|owner|ownership" | head -5
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
say "task: call factory_ping and report its result"
id=$(h hermes kanban --board "$B" create "ping the plugin" \
     --body "Call the tool factory_ping exactly once. Then complete this task with its exact JSON result as the summary." \
     --assignee "$P" --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task id: $id"
st=$(wait_status "$B" "$id" done blocked failed); echo "status: $st"
out=$(h hermes kanban --board "$B" show "$id" 2>&1); echo "$out" | tail -12
say "did the tool run? (worker session transcript)"
sid=$(echo "$out" | sed -n "s/.*'session_id': '\([^']*\)'.*/\1/p" | tail -1)
ran=$(h /opt/hermes/.venv/bin/python - "$P" "$sid" <<'PY'
import sqlite3, sys
db = sqlite3.connect(f"/opt/data/profiles/{sys.argv[1]}/state.db")
tables = [r[0] for r in db.execute("select name from sqlite_master where type='table'")]
hits = 0
for t in tables:
    cols = [r[1] for r in db.execute(f"pragma table_info({t})")]
    if "session_id" in cols:
        for row in db.execute(f"select * from {t} where session_id=?", (sys.argv[2],)):
            hits += sum("factory_ping" in str(v) for v in row)
print(hits)
PY
)
echo "rows mentioning factory_ping in session $sid: $ran"
h hermes kanban --board "$B" archive "$id" >/dev/null 2>&1
[ "${KEEP:-}" = 1 ] || { h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; }
if [ "$st" = done ] && [ "${ran:-0}" -gt 0 ]; then echo "RESULT: yes"
elif [ "$st" = done ]; then echo "RESULT: partial"; else echo "RESULT: no"; fi
