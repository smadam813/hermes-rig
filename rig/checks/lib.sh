# Shared helpers for the behaviour checks. Source from a check script run on the Mac.
cd "$(dirname "$0")/../.." || exit 2
h() { docker compose exec -T -u hermes hermes "$@"; }
# drop_board <board>: hard-delete a board the check created, tasks and all (no archive copy is left)
drop_board() { h hermes kanban boards rm --delete "$1" >/dev/null 2>&1 || true; }
say() { printf '%s\n' "--- $*"; }
# wait_status <board> <task id> <status...>: poll `kanban show --json` until one of the statuses (timeout $TIMEOUT s, default 300)
wait_status() {
  board=$1; id=$2; shift 2; t=0
  while [ "$t" -lt "${TIMEOUT:-300}" ]; do
    st=$(h hermes kanban --board "$board" show "$id" --json 2>/dev/null | h /opt/hermes/.venv/bin/python -c 'import json,sys; d=json.load(sys.stdin); print((d.get("task") or d).get("status",""))' 2>/dev/null)
    for want in "$@"; do [ "$st" = "$want" ] && { echo "$st"; return 0; }; done
    sleep 5; t=$((t + 5))
  done
  echo "timeout (last status: ${st:-unknown})"; return 1
}
# make_profile <name>: a profile made only by writing SOUL.md and a complete config.yaml
make_profile() {
  h sh -euc "mkdir -p /opt/data/profiles/$1 && cp /opt/data/config.yaml /opt/data/profiles/$1/config.yaml && printf 'You are a check worker. Do exactly what each task asks, then finish it.\n' > /opt/data/profiles/$1/SOUL.md"
}
