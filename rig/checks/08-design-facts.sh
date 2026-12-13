#!/bin/sh
# Check 8: are the facts the design took from the main branch true on v1.0.3?
. "$(dirname "$0")/lib.sh"
ok=0
say "register_cli_command signature"
h sh -c 'grep -n -A2 "def register_cli_command" /opt/hermes/hermes_cli/plugins_context.py' && ok=$((ok+1))
say "jsonschema, referencing, ruamel.yaml import"
h /opt/hermes/.venv/bin/python -c "import jsonschema, referencing, ruamel.yaml; print('imports ok')" && ok=$((ok+1))
say "per-profile plugin discovery: a file-made profile sees the plugin only through a link"
make_profile of-check-d
a=$(h hermes -p of-check-d plugins list 2>&1 | grep -c open-factory)
h sh -c 'mkdir -p /opt/data/profiles/of-check-d/plugins && ln -s /opt/data/plugins/open-factory /opt/data/profiles/of-check-d/plugins/open-factory'
b=$(h hermes -p of-check-d plugins list 2>&1 | grep -c open-factory)
echo "without link: $a, with link: $b"; [ "$a" = 0 ] && [ "$b" = 1 ] && ok=$((ok+1))
say "kanban create --json returns id"
h hermes kanban boards create of-check >/dev/null 2>&1 || true
id=$(h hermes kanban --board of-check create probe --json | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "id: $id"; [ -n "$id" ] && ok=$((ok+1))
h hermes kanban --board of-check archive "$id" >/dev/null 2>&1; { h hermes profile delete -y of-check-d >/dev/null 2>&1 || h rm -rf /opt/data/profiles/of-check-d; }
[ $ok -eq 4 ] && echo "RESULT: yes" || echo "RESULT: partial ($ok/4)"
