#!/bin/sh
# End to end 7: a schedule automation fires from a Hermes cron job (factories/local/cron-demo).
# Applies a copy whose cron expression is the minute two minutes from now (UTC, every day), waits up to
# 300 s for the job to start a run, checks that firing by hand is skipped while that run is open, and
# follows the run to `done`. Then (unless KEEP=1) removes the factory and checks that no `of-cron-demo.`
# job and no `of-cron-demo.*.sh` script is left.
. "$(dirname "$0")/lib.sh"
F=cron-demo
JOB=of-cron-demo.tick.weekly
now_s=$(date -u +%s)
sched_at=$(( (now_s / 60 + 2) * 60 ))
when=$(date -u -r "$sched_at" '+%M %H' 2>/dev/null || date -u -d "@$sched_at" '+%M %H')
sched="$(echo "$when" | awk '{print $1+0, $2+0}') * * *"
say "copy the factory to /tmp/$F with schedule '$sched' (UTC)"
h sh -euc "rm -rf /tmp/$F && cp -r /factories/local/$F /tmp/$F && sed -i 's/cron: \"0 9 \* \* 1\"/cron: \"$sched\"/' /tmp/$F/automations/tick/automation.md && grep -qF 'cron: \"$sched\"' /tmp/$F/automations/tick/automation.md" \
  || { echo "could not prepare /tmp/$F"; h rm -rf "/tmp/$F"; echo "RESULT: fail"; exit 1; }
# fail_early <why>: clean up and fail before a run exists
fail_early() {
  echo "$1"
  [ "${KEEP:-}" = 1 ] || { h hermes factory remove "$F" --force >/dev/null 2>&1; forget_board "$F"; }
  h rm -rf "/tmp/$F"; echo "RESULT: fail"; exit 1
}
say "hermes factory apply /tmp/$F --allow-unenforced"
out=$(h hermes factory apply "/tmp/$F" --allow-unenforced 2>&1); rc=$?; echo "$out"
[ "$rc" = 0 ] || fail_early "apply exited $rc"
printf '%s\n' "$out" | grep -q "Scheduled $JOB" || fail_early "apply did not print 'Scheduled $JOB'"
say "hermes cron list"
jobs=$(h hermes cron list 2>&1); echo "$jobs"
printf '%s\n' "$jobs" | grep -Eq "Name: +$JOB$" || fail_early "hermes cron list does not show $JOB"
say "wait up to 300 s for the job to start a run"
# fired: the newest run of this factory started by automation tick since the script began
fired() {
  h hermes factory status --json | py "
for r in d:
    if r.get('factory') == '$F' and r.get('automation') == 'tick' and r.get('created_at', 0) >= $START:
        print(r['run'], int(r['created_at'])); break"
}
t=0; run=
while [ "$t" -le 300 ]; do
  got=$(fired); [ -n "$got" ] && { run=${got% *}; created=${got#* }; break; }
  sleep 5; t=$((t + 5))
done
[ -n "$run" ] || { say "plugin.log (last 40 lines)"; h tail -n 40 /opt/data/open-factory/plugin.log; fail_early "no run was started by the job"; }
echo "run: $run, started $((created - sched_at))s after the scheduled minute ($sched UTC)"
say "hermes factory run $F --automation tick (while $run is open)"
again=$(h hermes factory run "$F" --automation tick 2>&1); rc=$?; echo "$again"; echo "exit: $rc"
ok=1
case "$again" in "Skipped: run $run"*) ;; *) echo "expected 'Skipped: run $run'"; ok=0 ;; esac
[ "$rc" = 0 ] || ok=0
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
echo "run took $(( $(date +%s) - created ))s from start to $st"
[ "$st" = done ] || ok=0
say "elapsed: $(( $(date +%s) - START ))s, requeues: $(requeues "$run")"
if [ "${KEEP:-}" != 1 ]; then
  st=$(field "$run" status)
  case "$st" in done|cancelled|"") ;; *) h hermes factory cancel "$run" >/dev/null 2>&1 ;; esac
  say "hermes factory remove $F --force"
  h hermes factory remove "$F" --force || { echo "could not remove $F"; ok=0; }
  forget_board "$F"
  if listing=$(h hermes cron list --all 2>&1); then
    printf '%s\n' "$listing" | grep -Eq "^No scheduled jobs|Name: " || { echo "unrecognised cron listing after remove: $listing"; ok=0; }
  else
    echo "hermes cron list --all failed after remove: $listing"; ok=0
  fi
  left=$(printf '%s\n' "$listing" | grep -E "Name: +of-$F\.")
  [ -z "$left" ] || { echo "jobs left after remove:"; echo "$left"; ok=0; }
  scripts=$(h sh -c "ls -1 /opt/data/scripts/ 2>&1") || { echo "could not list /opt/data/scripts: $scripts"; ok=0; }
  left_scripts=$(printf '%s\n' "$scripts" | grep -E "^of-$F\..*\.sh$")
  [ -z "$left_scripts" ] || { echo "scripts left after remove: $left_scripts"; ok=0; }
  [ "$ok" = 1 ] && echo "no of-$F. job or script left"
fi
if [ "$ok" != 1 ]; then
  say "status of $run"; h hermes factory status "$run"
  say "plugin.log (last 40 lines)"; h tail -n 40 /opt/data/open-factory/plugin.log
fi
h rm -rf "/tmp/$F"
if [ "$ok" = 1 ]; then echo "RESULT: pass"; exit 0; fi
echo "RESULT: fail"; exit 1
