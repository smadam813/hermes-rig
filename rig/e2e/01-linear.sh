#!/bin/sh
# End to end 1: a two-stage blueprint run by one worker (blueprint-linear).
# Passes when the run is done, its visits are extract then handoff, both with outputs, and the
# board has exactly one task for the run (the foreman carries on inline from stage to stage).
. "$(dirname "$0")/lib.sh"
F=blueprint-linear; B=of-$F
say "apply $F"; apply "$F" || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "Prepare an incident handoff: at 09:10 UTC checkout requests began timing out, and the team rolled back the latest deployment at 09:25 UTC. Checkout recovered at 09:28 UTC; the cause has not been confirmed.")
started "$F" "$run"
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
visits=$(h hermes factory status "$run" --json | py 'print(" ".join(v["stage"] + ("+" if (v["outputs"] or "").strip() else "-") for v in d["visits"]))')
echo "visits (+ has outputs): $visits"
say "board tasks for $run"; tasks=$(run_tasks "$B" "$run"); echo "$tasks"
n=$(printf '%s\n' "$tasks" | grep -c .)
ok=0; [ "$st" = done ] && [ "$visits" = "extract+ handoff+" ] && [ "$n" = 1 ] && ok=1
finish "$F" "$run" "$ok"
