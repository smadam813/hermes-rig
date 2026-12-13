#!/bin/sh
# End to end 2: a stage with a human gate (blueprint-human-gate).
# Passes when the run reaches `waiting` on gate audience-choice, and after `hermes factory answer`
# it is done and `write` has outputs. With KEEP=1 STOP_AT_GATE=1 it stops at the gate and leaves the
# run waiting (to answer it from the web UI by hand).
. "$(dirname "$0")/lib.sh"
F=blueprint-human-gate
say "apply $F"; apply "$F" || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "Write an incident update: the search service returned errors for 12 minutes from 14:02 UTC because the search-indexer component ran out of disk. Disk was expanded and search recovered at 14:14 UTC.")
started "$F" "$run"
st=$(wait_run "$run" waiting done paused cancelled); echo "status: $st"
gate=$(h hermes factory status "$run" --json | py 'print(" ".join(g["name"] for v in d["visits"] for g in v["gates"] if g["state"] == "open"))')
echo "open gate: $gate"
h hermes factory status "$run"
if [ "$st" = waiting ] && [ "${STOP_AT_GATE:-}" = 1 ]; then
  echo "stopped at the gate: answer it on board of-$F, then check with: hermes factory status $run"; exit 0
fi
ok=0
if [ "$st" = waiting ] && [ "$gate" = audience-choice ]; then
  say "answer the gate"; h hermes factory answer "$run" "The internal incident channel."
  st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
  write=$(h hermes factory status "$run" --json | py 'print(sum(1 for v in d["visits"] if v["stage"] == "write" and (v["outputs"] or "").strip()))')
  echo "write visits with outputs: $write"
  [ "$st" = done ] && [ "$write" -ge 1 ] && ok=1
fi
finish "$F" "$run" "$ok"
