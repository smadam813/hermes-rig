#!/bin/sh
# End to end 5: a factory with no blueprint where the foreman spawns a helper (factories/local/spawn-demo).
# Passes when a helper task exists and is done, and the run is done.
. "$(dirname "$0")/lib.sh"
F=spawn-demo; B=of-$F
say "apply $F"; h hermes factory apply /factories/local/spawn-demo --allow-unenforced || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "Use factory_spawn to have the helper worker name one colour of the rainbow in a single word. Wait for its answer, then complete your task with that word as the summary.")
started "$F" "$run"
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
say "board tasks for $run"; tasks=$(run_tasks "$B" "$run"); echo "$tasks"
helper=$(printf '%s\n' "$tasks" | awk '$3 == "of-spawn-demo-helper" && $2 == "done"' | grep -c .)
echo "helper tasks done: $helper"
ok=0; [ "$st" = done ] && [ "$helper" -ge 1 ] && ok=1
finish "$F" "$run" "$ok"
