#!/bin/sh
# Check 4: after a human comment and unblock, does the new run see the comment, and is it a new session?
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check
make_profile "$P"
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
id=$(h hermes kanban --board "$B" create "colour question" \
  --body "Step 1: if no comment on this task names a colour, block this task with reason: needs input - which colour? Step 2: once a comment names a colour, complete the task with that colour as the summary." \
  --assignee "$P" --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task: $id"; echo "status: $(wait_status "$B" "$id" blocked done failed)"
say "human comment + unblock"
h hermes kanban --board "$B" comment "$id" "Use the colour teal." | tail -1
h hermes kanban --board "$B" unblock "$id" | tail -1
say "hermes kanban context $id"
h hermes kanban --board "$B" context "$id" 2>&1 | tail -20
echo "status: $(wait_status "$B" "$id" done blocked failed)"
say "hermes kanban runs $id --json"
runs=$(h hermes kanban --board "$B" runs "$id" --json)
echo "$runs" | h /opt/hermes/.venv/bin/python -c '
import json,sys
d=json.load(sys.stdin); d=d.get("runs",d) if isinstance(d,dict) else d
for r in d: print({k: r.get(k) for k in ("id","status","outcome","summary","session_id") if k in r})'
show=$(h hermes kanban --board "$B" show "$id" 2>&1)
sessions=$(echo "$show" | sed -n "s/.*owner_admitted.*'session_id': '\([^']*\)'.*/\1/p" | sort -u | wc -l | tr -d ' ')
summary=$(echo "$show" | sed -n "s/.*completed {.*'summary': '\([^']*\)'.*/\1/p" | tail -1)
echo "distinct sessions: $sessions; final summary: $summary"
h hermes kanban --board "$B" archive "$id" >/dev/null 2>&1
[ "${KEEP:-}" = 1 ] || { h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; }
case "$summary" in *[Tt]eal*) seen=1 ;; *) seen=0 ;; esac
if [ "$seen" = 1 ] && [ "$sessions" -ge 2 ]; then echo "RESULT: yes"; elif [ "$seen" = 1 ]; then echo "RESULT: partial"; else echo "RESULT: no"; fi
