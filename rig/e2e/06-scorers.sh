#!/bin/sh
# End to end 6: a one-stage factory with four scorers (factories/local/scored-demo).
# Passes when the run is done; By Worker, By Stage and Whole Run are then scored good or poor with a
# reason and Never Sampled is skipped; and after `hermes factory score <run>` (exit 0) Never Sampled
# is scored too.
. "$(dirname "$0")/lib.sh"
F=scored-demo
say "apply $F"; h hermes factory apply /factories/local/scored-demo --allow-unenforced || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "What is the capital of France, and on which river does it stand?")
started "$F" "$run"
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
done_at=$(date +%s)
# states: one line per scorer, "<scorer>=<state>:<label>:<has reason>" in a fixed order
states() {
  h hermes factory scores "$run" --json | py '
for d in sorted(d["scores"], key=lambda d: d["scorer"]):
    print(d["scorer"].replace(" ", "_") + "=" + d["state"] + ":" + (d["label"] or "") + ":" + ("y" if (d["reason"] or "").strip() else "n"))'
}
say "waiting for scores"; t=0
while [ "$st" = done ]; do
  s=$(states)
  [ -n "$s" ] && ! printf '%s\n' "$s" | grep -q '=pending:' && break
  [ "$t" -ge 600 ] && break
  sleep 10; t=$((t + 10))
done
echo "last score $(( $(date +%s) - done_at ))s after done"
h hermes factory scores "$run"
echo "$s"
graded() { printf '%s\n' "$s" | grep -Eq "^$1=scored:(good|poor):y$"; }
ok=0
[ "$st" = done ] && graded By_Worker && graded By_Stage && graded Whole_Run \
  && printf '%s\n' "$s" | grep -q '^Never_Sampled=skipped:' && ok=1
say "hermes factory score $run"
h hermes factory score "$run"; rc=$?; echo "score exit: $rc"
s=$(states); echo "$s"
[ "$ok" = 1 ] && [ "$rc" = 0 ] && graded Never_Sampled || ok=0
finish "$F" "$run" "$ok"
