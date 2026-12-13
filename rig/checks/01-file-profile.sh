#!/bin/sh
# Check 1: is a profile made by writing SOUL.md + a complete config.yaml listed and dispatchable?
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check
say "write /opt/data/profiles/$P (SOUL.md + copy of the root config.yaml)"
make_profile "$P"
say "hermes profile list"
h hermes profile list 2>&1 | grep -E "$P|Profile" ; listed=$?
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
say "create task on board $B assigned to $P"
id=$(h hermes kanban --board "$B" create "say done" --body "Reply with the word done and complete this task." --assignee "$P" --json \
     | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task id: $id"
say "wait for the dispatcher to run it (timeout ${TIMEOUT:-300}s)"
st=$(wait_status "$B" "$id" done blocked failed); echo "status: $st"
h hermes kanban --board "$B" show "$id" 2>&1 | tail -15
say "cleanup"
h hermes kanban --board "$B" archive "$id" >/dev/null 2>&1
[ "${KEEP:-}" = 1 ] || { h hermes profile delete -y "$P" >/dev/null 2>&1 || h rm -rf "/opt/data/profiles/$P"; }
if [ "$listed" -eq 0 ] && [ "$st" = done ]; then echo "RESULT: yes"
elif [ "$listed" -eq 0 ]; then echo "RESULT: partial"; else echo "RESULT: no"; fi
