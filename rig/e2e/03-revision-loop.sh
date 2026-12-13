#!/bin/sh
# End to end 3: a loop between two stages (blueprint-revision-loop), started with facts and no draft.
# Passes when the run is done with at least one `draft` visit and one `check` visit.
. "$(dirname "$0")/lib.sh"
F=blueprint-revision-loop
say "apply $F"; apply "$F" || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "Write a release note from these facts (there is no draft yet): version 2.4 adds CSV export to the reports page. Exports are limited to 10,000 rows.")
started "$F" "$run"
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
visits=$(h hermes factory status "$run" --json | py 'print(" ".join(v["stage"] for v in d["visits"]))')
echo "visits: $visits"
ok=0
[ "$st" = done ] && echo " $visits " | grep -q ' draft ' && echo " $visits " | grep -q ' check ' && ok=1
finish "$F" "$run" "$ok"
