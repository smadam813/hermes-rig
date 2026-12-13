# Shared helpers for the end-to-end scripts. Source from a script run on the Mac.
cd "$(dirname "$0")/../.." || exit 2
h() { docker compose exec -T -u hermes hermes "$@"; }
say() { printf '%s\n' "--- $*"; }
PY=/opt/hermes/.venv/bin/python
# py '<python>': run Python in the container on stdin (json and sys are imported; d is the parsed input)
py() { h "$PY" -c "import json,sys
d=json.load(sys.stdin)
$1"; }
# apply <example>: apply /factories/examples-0.1/<example>
apply() { h hermes factory apply "/factories/examples-0.1/$1" --allow-unenforced; }
# start <factory> <request>: start a run and print its id
start() { h hermes factory run "$1" "$2" --json | py 'print(d["run"])'; }
# forget_board <factory>: after `hermes factory remove` (which archives the board), hard-delete the board's
# tombstone and the archive copies of it made since this script started, so a test run leaves no board behind
forget_board() {
  h hermes kanban boards rm --delete "of-$1" >/dev/null 2>&1
  h sh -c 'for d in /opt/data/kanban/boards/_archived/"$1"-*; do
    n=${d##*/}; ts=${n##*-}
    [ -d "$d" ] && [ "${n%-*}" = "$1" ] || continue
    case "$ts" in ""|*[!0-9]*) continue ;; esac
    [ "$ts" -ge "$2" ] && rm -rf "$d"
  done; :' sh "of-$1" "$CSTART"
}
# started <factory> <run>: stop with a failure (removing the factory) when no run was started
started() {
  [ -n "$2" ] && { echo "run: $2"; return 0; }
  echo "no run was started"; [ "${KEEP:-}" = 1 ] || { h hermes factory remove "$1" --force >/dev/null; forget_board "$1"; }
  echo "RESULT: fail"; exit 1
}
# field <run> <key>: one field of `hermes factory status <run> --json`
field() { h hermes factory status "$1" --json 2>/dev/null | py "print(d.get('$2') or '')" 2>/dev/null; }
# wait_run <run> <status...>: poll the run every 10 s until one of the statuses (timeout $TIMEOUT s, default 1200);
# prints the final status
wait_run() {
  run=$1; shift; t=0
  while :; do
    st=$(field "$run" status)
    for want in "$@"; do [ "$st" = "$want" ] && { echo "$st"; return 0; }; done
    [ "$t" -ge "${TIMEOUT:-1200}" ] && break
    sleep 10; t=$((t + 10))
  done
  echo "${st:-unknown}"; return 1
}
# db <sql> [arg...]: read-only query on the run store; prints one line per row, columns space-separated
db() {
  h "$PY" -c 'import sqlite3,sys
c = sqlite3.connect("file:/opt/data/open-factory/runs.db?mode=ro", uri=True)
for r in c.execute(sys.argv[1], sys.argv[2:]): print(*r)' "$@"
}
# requeues <run>: how many times the run's stages were queued again after ending without factory_advance
requeues() { db "SELECT count(*) FROM events WHERE run_id=? AND kind='task_requeued'" "$1"; }
# run_tasks <board> <run>: the board's tasks for the run (id status assignee title), archived ones included
run_tasks() {
  h hermes kanban --board "$1" list --archived --json | py "
for t in d:
    if (t.get('title') or '').startswith('$2 '): print(t.get('id'), t.get('status'), t.get('assignee'), t.get('title'))"
}
# finish <factory> <run> <ok>: print the outcome (with diagnostics on failure), clean up unless KEEP=1, exit
finish() {
  factory=$1; run=$2; ok=$3
  say "elapsed: $(( $(date +%s) - START ))s, requeues: $(requeues "$run")"
  if [ "$ok" != 1 ]; then
    say "status of $run"; h hermes factory status "$run"
    say "plugin.log (last 40 lines)"; h tail -n 40 /opt/data/open-factory/plugin.log
  fi
  if [ "${KEEP:-}" != 1 ]; then
    st=$(field "$run" status)
    case "$st" in done|cancelled|"") ;; *) h hermes factory cancel "$run" >/dev/null 2>&1 ;; esac
    h hermes factory remove "$factory" --force >/dev/null || echo "could not remove $factory"
    forget_board "$factory"
  fi
  if [ "$ok" = 1 ]; then echo "RESULT: pass"; exit 0; fi
  echo "RESULT: fail"; exit 1
}
START=$(date +%s)
# the container's clock at the start, to tell this run's board archives from older ones
CSTART=$(h date +%s)
