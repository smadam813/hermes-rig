#!/bin/sh
# Check 11: can a board worker use gh and git against github.com, through the firewall?
# A worker runs, in its own terminal, `gh auth status`, `gh repo view $OF_E2E_REPO` and
# `git ls-remote https://github.com/$OF_E2E_REPO.git HEAD`, and writes each exit status to a file.
# Needs GH_TOKEN and OF_E2E_REPO in .env (a fine-grained token for one test repository);
# prints RESULT: SKIPPED without them. The token is never printed: output is redacted.
. "$(dirname "$0")/lib.sh"
P=of-check-a; B=of-check; D=/opt/data/check11
tok=$(h sh -c 'printf %s "${GH_TOKEN:-}"')
repo=$(h sh -c 'printf %s "${OF_E2E_REPO:-}"')
if [ -z "$tok" ] || [ -z "$repo" ]; then
  echo "RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)"; exit 0
fi
# redact: replace every occurrence of the token with ***
redact() { TOK=$tok awk 'BEGIN { t = ENVIRON["TOK"]; n = length(t) } { s = $0; out = ""; while (n > 0 && (i = index(s, t)) > 0) { out = out substr(s, 1, i - 1) "***"; s = substr(s, i + n) } print out s }'; }
make_profile "$P"
h hermes kanban boards create "$B" >/dev/null 2>&1 || true
h sh -euc "rm -rf $D && mkdir -p $D"
body="Run these three commands one at a time in your terminal tool, from the folder $D. After each, write its exit status (just the number) to the file named, using: echo \$? > FILE
1. gh auth status        -> $D/auth.rc
2. gh repo view $repo --json defaultBranchRef    -> $D/view.rc
3. git ls-remote https://github.com/$repo.git HEAD    -> $D/lsremote.rc
Also redirect each command's output (stdout and stderr) to a file next to its .rc file with the extension .out. Do not change anything else. Then finish this task."
id=$(h hermes kanban --board "$B" create "gh from a worker" --assignee "$P" --json --body "$body" | h /opt/hermes/.venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "task: $id"
st=$(wait_status "$B" "$id" done blocked failed); echo "task status: $st"
ok=yes
for n in auth view lsremote; do
  rc=$(h cat "$D/$n.rc" 2>/dev/null | tr -d '[:space:]')
  echo "$n exit status: ${rc:-missing}"
  if [ "$rc" != 0 ]; then ok=no; say "$n output"; h cat "$D/$n.out" 2>&1 | redact; fi
done
[ "${KEEP:-}" = 1 ] || { drop_board "$B"; drop_profile "$P"; h rm -rf "$D"; }
echo "RESULT: $ok"
