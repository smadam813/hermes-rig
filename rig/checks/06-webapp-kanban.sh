#!/bin/sh
# Check 6: does the Webapp show the board, and can its Kanban page be enabled by config?
. "$(dirname "$0")/lib.sh"
B=of-check
say "where the Webapp decides whether its Kanban plugin is on"
h sh -c 'grep -n "defaultEnabled" /opt/hermes/apps/desktop/src/plugins/kanban/plugin.tsx; grep -n -E "DECISIONS_KEY|localStorage" /opt/hermes/apps/desktop/src/contrib/plugins-store.ts | head -5'
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
id=$(h hermes kanban --board "$B" create "of-check: visible in the Webapp?" --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "Now sign in at http://localhost:9121, enable Kanban under Capabilities > Plugins,"
echo "switch to board '$B' and look for the card '$id'. Answer y/n:"
read -r ans
h hermes kanban --board "$B" archive "$id" >/dev/null 2>&1
case "$ans" in y*|Y*) echo "RESULT: partial (board visible; enabling needs a click, no config key)" ;; *) echo "RESULT: no" ;; esac
