#!/bin/sh
# Check 5: can a script-only cron job call the plugin CLI?
. "$(dirname "$0")/lib.sh"
OUT=/opt/data/open-factory/cron-check.txt
h sh -euc "rm -f $OUT; printf '#!/bin/sh\nhermes factory version > $OUT 2>&1\n' > /opt/data/scripts/of-check.sh; chmod +x /opt/data/scripts/of-check.sh"
when=$(date -u -v+2M '+%M %H' 2>/dev/null || date -u -d '+2 min' '+%M %H')
sched="$(echo "$when" | awk '{print $1+0, $2+0}') * * *"
say "hermes cron create --no-agent --script of-check.sh --timezone UTC --repeat 1 '$sched'"
h hermes cron create --name of-check --no-agent --script of-check.sh --timezone UTC --repeat 1 --deliver local "$sched" 2>&1 | tail -4
h hermes cron list 2>&1 | grep -A3 of-check | head -6
say "wait up to 4 minutes for $OUT"
t=0; while [ $t -lt 240 ]; do h test -s $OUT && break; sleep 10; t=$((t+10)); done
say "contents of $OUT"; got=$(h cat $OUT 2>/dev/null); echo "$got"
say "cleanup"
for id in $(h hermes cron list --all 2>/dev/null | awk '/^  [0-9a-f]+ \[/{id=$1} /Name: +of-check$/{print id}'); do
  h hermes cron remove "$id" 2>&1 | tail -1
done
h rm -f /opt/data/scripts/of-check.sh $OUT
case "$got" in "open-factory 0.1.0"*) echo "RESULT: yes" ;; "") echo "RESULT: no" ;; *) echo "RESULT: partial" ;; esac
