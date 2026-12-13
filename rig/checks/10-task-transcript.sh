#!/bin/sh
# Check 10: can a finished task's conversation be read without touching Hermes's database?
#  - the first owner_admitted event of `kanban show --json` names the worker's session
#  - `hermes -p <profile> sessions export` returns that session's messages, tool results included
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check
PY=/opt/hermes/.venv/bin/python
# a deletion record left by an earlier `profile delete` makes Hermes treat the folder as half-deleted and not spawn the profile
h rm -f "/opt/data/profiles/.deleted/$P"
make_profile "$P"
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
id=$(h hermes kanban --board "$B" create "transcript probe" --assignee "$P" --json --body 'Run the terminal command `echo transcript-probe`, then complete this task with the summary done' | h $PY -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task: $id"
st=$(wait_status "$B" "$id" done failed blocked); echo "status: $st"
say "events"
h hermes kanban --board "$B" show "$id" --json | h $PY -c '
import json,sys
for e in json.load(sys.stdin).get("events") or []: print(e.get("kind"), e.get("run_id"), json.dumps(e.get("payload"))[:200])'
sid=$(h hermes kanban --board "$B" show "$id" --json | h $PY -c '
import json,sys
ev=[e for e in json.load(sys.stdin).get("events") or [] if e.get("kind")=="owner_admitted"]
print(ev[0]["payload"]["session_id"] if ev else "")')
echo "session: $sid"
res=no
out=$(mktemp); err=$(mktemp); PYL=${PYL:-python3}   # the export is saved on the Mac and parsed there
if [ -n "$sid" ]; then
  say "export"
  h hermes -p "$P" sessions export --format jsonl --session-id "$sid" - > "$out" 2>"$err"; echo "rc: $?"
  if $PYL -c '
import json,sys
d=json.loads(open(sys.argv[1]).readline())
ms=d["messages"]; print("roles:", [m["role"] for m in ms])
sys.exit(0 if any(m["role"]=="tool" and "transcript-probe" in (m.get("content") or "") for m in ms) else 1)' "$out"; then res=yes; fi
  head -c 300 "$err"
fi
rm -f "$out" "$err"
[ "${KEEP:-}" = 1 ] || { h hermes kanban --board "$B" archive "$id" >/dev/null 2>&1; h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; h rm -f "/opt/data/profiles/.deleted/$P"; }
echo "RESULT: $res"
