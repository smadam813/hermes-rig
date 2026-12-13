#!/bin/sh
# End to end 4: several workers, gates and a repository (product-change-implementation).
# Answers each gate that opens with "Approved. Proceed." (at most 6 times).
# Passes when at least two profiles had a task on the board, the run is done or paused after
# repeated failures (rule 9; reported), and the run's worktree is on branch factory/<run>.
. "$(dirname "$0")/lib.sh"
F=product-change-implementation; B=of-$F
say "apply $F"; apply "$F" || { echo "RESULT: fail"; exit 1; }
run=$(start "$F" "Add a file HELLO.md containing one line: hello")
started "$F" "$run"
answers=0
while :; do
  st=$(wait_run "$run" waiting done paused cancelled); echo "status: $st ($(field "$run" stage))"
  [ "$st" = waiting ] && [ "$answers" -lt 6 ] || break
  answers=$((answers + 1))
  say "answer gate $answers: $(field "$run" waiting_on)"; h hermes factory answer "$run" "Approved. Proceed."
  sleep 5
done
echo "final status: $st; gates answered: $answers"
[ "$st" = paused ] && echo "pause reason: $(field "$run" pause_reason)"
h hermes factory status "$run"
say "board tasks for $run"; tasks=$(run_tasks "$B" "$run"); echo "$tasks"
profiles=$(printf '%s\n' "$tasks" | awk 'NF {print $3}' | sort -u | grep -c .)
echo "profiles with a task: $profiles"
branch=$(h git -C "/workspaces/runs/$run/webapp" branch --show-current 2>/dev/null)
echo "worktree branch: $branch"
ok=0
case "$st" in done) ok=1 ;; paused) field "$run" pause_reason | grep -q 'without calling factory_advance' && ok=1 ;; esac
[ "$profiles" -ge 2 ] && [ "$branch" = "factory/$run" ] || ok=0
finish "$F" "$run" "$ok"
