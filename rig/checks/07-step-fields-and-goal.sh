#!/bin/sh
# Check 7: what are workflow_template_id / current_step_key, and what does `kanban create --goal` do? (reading only)
. "$(dirname "$0")/lib.sh"
say "kanban create --help (goal)"; h hermes kanban create --help 2>&1 | sed -n '/--goal /,/--goal-max-turns/p'
say "kanban edit --help mentions"; h hermes kanban edit --help 2>&1 | grep -i -E "step|workflow|goal" || echo "(none)"
say "source references"
h sh -c 'cd /opt/hermes; grep -rn -E "workflow_template_id|current_step_key" --include=*.py hermes_cli plugins tools | grep -v -E "_test|tests/" | cut -c1-160'
echo "RESULT: yes"
