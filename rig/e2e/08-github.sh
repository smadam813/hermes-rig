#!/bin/sh
# End to end 8: a run in a real GitHub repository ends in a pull request (factories/local/github-demo).
# Needs GH_TOKEN and OF_E2E_REPO (owner/name of a test repository) in .env; prints RESULT: SKIPPED without
# them. Marks the repository `github: true` in the container's copy of the settings (restored on exit),
# applies a copy of the demo factory naming that repository, runs it, and checks the pull request on GitHub.
# Cleanup runs on every exit after the settings are edited (unless KEEP=1): the pull request is closed and its
# branch deleted, the factory removed and the settings restored. The clone is deleted only if this script made
# it: one that was already there may belong to your own factory. The token is never printed.
. "$(dirname "$0")/lib.sh"
tok=$(h sh -c 'printf %s "${GH_TOKEN:-}"')
repo=$(h sh -c 'printf %s "${OF_E2E_REPO:-}"')
if [ -z "$tok" ] || [ -z "$repo" ]; then
  echo "RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)"; exit 0
fi
if ! printf '%s\n' "$repo" | grep -Eq '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' || case "$repo" in *..*) true ;; *) false ;; esac; then
  echo "OF_E2E_REPO must be owner/name (letters, digits, . _ -; no ..)"; echo "RESULT: fail"; exit 1
fi
F=github-demo
T=/workspaces/e2e-github-demo           # the factory copy
S=/opt/data/open-factory/settings.yaml
SAVED=/opt/data/open-factory/settings.yaml.e2e08
CLONE=/workspaces/repos/$repo
# redact: replace every occurrence of the token with ***. The token reaches awk through ENVIRON, not -v
# (-v interprets backslashes and shows the value in the process list).
redact() { TOK=$tok awk 'BEGIN { t = ENVIRON["TOK"]; n = length(t) } { s = $0; out = ""; while (n > 0 && (i = index(s, t)) > 0) { out = out substr(s, 1, i - 1) "***"; s = substr(s, i + n) } print out s }'; }
ok=1; run=; url=; armed=; ours=
# cleanup: runs on exit once the settings were edited (armed); deletes the clone only if this script made it (ours)
cleanup() {
  [ -n "$armed" ] || return 0
  if [ "${KEEP:-}" = 1 ]; then echo "KEEP=1: nothing cleaned up"; return; fi
  say "cleanup"
  if [ -n "$url" ]; then h gh pr close "$url" --delete-branch 2>&1 | redact || true; fi
  if [ -n "$run" ]; then
    st=$(field "$run" status)
    case "$st" in done|cancelled|"") ;; *) h hermes factory cancel "$run" >/dev/null 2>&1 ;; esac
  fi
  h hermes factory remove "$F" --force >/dev/null 2>&1
  forget_board "$F"
  # no pull request address: the branch may still have been pushed (publish failed, or the hook ran late)
  if [ -n "$run" ] && [ -z "$url" ]; then
    h gh api -X DELETE "repos/$repo/git/refs/heads/factory/$run" 2>&1 | redact >/dev/null || true
  fi
  h sh -c "[ -f '$SAVED' ] && cp '$SAVED' '$S' && rm -f '$SAVED'; rm -rf '$T' ${ours:+\"$CLONE\"} ${run:+\"/workspaces/runs/$run\"}" 2>/dev/null
  left=$(h sh -c "ls -d '$T' ${ours:+\"$CLONE\"} '$SAVED' 2>/dev/null")
  if [ -n "$run" ] && h gh api "repos/$repo/git/refs/heads/factory/$run" >/dev/null 2>&1; then
    left="$left
remote branch factory/$run on $repo"
  fi
  if [ -n "$left" ]; then echo "left behind:"; echo "$left"; fi
  if [ -n "$url" ]; then
    echo "pull request now: $(h gh pr view "$url" --json state --jq .state 2>&1 | redact)"
  fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "$1"; ok=0; }
final() {
  if [ "$ok" = 1 ]; then echo "RESULT: pass"; exit 0; fi
  if [ -n "$run" ]; then
    say "status of $run"; h hermes factory status "$run" 2>&1 | redact
    say "plugin.log (last 40 lines)"; h tail -n 40 /opt/data/open-factory/plugin.log 2>&1 | redact
  fi
  echo "RESULT: fail"; exit 1
}

say "mark $repo as github: true in the container's settings (saved to $SAVED)"
if h grep -q '^repositories:' "$S"; then
  fail "the settings already have a repositories key; remove it from rig/config/open-factory.yaml and restart"; final
fi
if h test -e "$CLONE"; then echo "$CLONE is already there: it is fetched, and kept afterwards"; else ours=1; fi
armed=1
h sh -euc "cp $S $SAVED && printf '\nrepositories:\n  %s:\n    github: true\n' '$repo' >> $S" || { fail "could not edit the settings"; final; }
owner=${repo%%/*}; name=${repo#*/}
say "copy the factory to $T for $repo"
h sh -euc "rm -rf $T && cp -r /factories/local/$F $T && sed -i -e 's/owner: OWNER/owner: $owner/' -e 's/name: NAME/name: $name/' $T/factory.yaml && grep -qF 'owner: $owner' $T/factory.yaml" \
  || { fail "could not prepare $T"; final; }
say "hermes factory apply $T --allow-unenforced"
out=$(h hermes factory apply "$T" --allow-unenforced 2>&1); rc=$?; printf '%s\n' "$out" | redact
[ "$rc" = 0 ] || { fail "apply exited $rc"; final; }
printf '%s\n' "$out" | grep -Eq "^(Cloned|Fetched) $repo," || { fail "apply did not print 'Cloned $repo' or 'Fetched $repo'"; final; }
say "hermes factory run $F"
run=$(start "$F" "open-factory end-to-end check $(date -u +%Y-%m-%dT%H:%M:%SZ)")
[ -n "$run" ] || { fail "no run was started"; final; }
echo "run: $run"
st=$(wait_run "$run" done paused cancelled); echo "final status: $st"
[ "$st" = done ] || { fail "the run did not reach done"; final; }
# the pull request is opened by the completion hook; give it a moment to be recorded
t=0; line=
while [ "$t" -le 120 ]; do
  line=$(h hermes factory status "$run" 2>&1 | grep -m1 '^Pull request:')
  case "$line" in "Pull request: pending"*|"") sleep 5; t=$((t + 5)) ;; *) break ;; esac
done
echo "$line" | redact
case "$line" in
  "Pull request: https://"*) url=${line#Pull request: }; url=${url%% *} ;;
  *) fail "status shows no pull request address"; final ;;
esac
echo "pull request: $url"
say "gh pr view $url"
view=$(h gh pr view "$url" --json headRefName,baseRefName,state 2>&1); echo "$view" | redact
default=$(h gh repo view "$repo" --json defaultBranchRef --jq .defaultBranchRef.name 2>&1)
head=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("headRefName",""))' 2>/dev/null)
base=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("baseRefName",""))' 2>/dev/null)
state=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("state",""))' 2>/dev/null)
echo "head: $head, base: $base (default branch: $default), state: $state"
[ "$head" = "factory/$run" ] || fail "expected head factory/$run"
[ -n "$default" ] && [ "$base" = "$default" ] || fail "expected base to be the default branch"
[ "$state" = OPEN ] || fail "expected state OPEN"
say "hermes factory publish $run"
pub=$(h hermes factory publish "$run" 2>&1); rc=$?; printf '%s\n' "$pub" | redact; echo "exit: $rc"
[ "$rc" = 0 ] || fail "publish exited $rc"
printf '%s\n' "$pub" | grep -qF "$url" || fail "publish did not print $url"
final
