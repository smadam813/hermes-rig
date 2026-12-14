#!/bin/sh
# End to end 9: the base template (factories/templates/base) on the local model. A copy of the template, with
# the repo guide filled in from 09-repo-guide.md, is applied for $OF_E2E_REPO (seeded by seed.sh) and given a
# small, clear request; the run must reach done without requeues and end in a pull request that carries the
# change, the final stage's summary and the check left out. Needs GH_TOKEN and OF_E2E_REPO in .env; prints
# RESULT: SKIPPED without them or when the test repository has not been seeded. Marks the repository
# `github: true` in the container's copy of the settings (restored on exit). Cleanup runs on every exit after the
# settings are edited (unless KEEP=1): the pull request is closed and its branch deleted, the factory removed and
# the settings restored. The clone is deleted only if this script made it. The token is never printed.
. "$(dirname "$0")/lib.sh"
. "$(dirname "$0")/lib-github.sh"
github_env
# nothing below this check edits settings, applies a factory or writes to GitHub
if ! h gh api "repos/$repo/contents/.open-factory-seed" >/dev/null 2>&1; then
  echo "RESULT: SKIPPED (seed the test repository: sh rig/e2e/seed.sh)"; exit 0
fi
F=base-e2e
T=/workspaces/e2e-base-template         # the factory copy
S=/opt/data/open-factory/settings.yaml
SAVED=/opt/data/open-factory/settings.yaml.e2e09
CLONE=/workspaces/repos/$repo
GUIDE=$(dirname "$0")/09-repo-guide.md
REQUEST='Add a function farewell(name) to src/greet.js that returns "Goodbye, <name>!" and export it. Add a unit test for it.'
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
  settings_restore
  h sh -c "rm -rf '$T' ${ours:+\"$CLONE\"} ${run:+\"/workspaces/runs/$run\"}" 2>/dev/null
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

settings_mark_github
say "copy the template to $T for $repo, with the repo guide filled in"
# the skill keeps its frontmatter (up to and including the second ---) and takes the guide as its body
h sh -euc 'rm -rf "$1" && cp -r /factories/templates/base "$1"
  sed -i -e "s/owner: OWNER/owner: $2/" -e "s/name: NAME/name: $3/" -e "s/^name: base\$/name: base-e2e/" "$1/factory.yaml"
  grep -qF "owner: $2" "$1/factory.yaml" && grep -qxF "name: base-e2e" "$1/factory.yaml"
  skill=$1/skills/repo-guide/SKILL.md
  awk "{ print } /^---\$/ { c++; if (c == 2) exit }" "$skill" > "$skill.new"
  cat >> "$skill.new"
  mv "$skill.new" "$skill"' sh "$T" "$owner" "$name" < "$GUIDE" \
  || { fail "could not prepare $T"; final; }
h grep -q 'npm test' "$T/skills/repo-guide/SKILL.md" && h grep -qx 'name: repo-guide' "$T/skills/repo-guide/SKILL.md" \
  || { fail "the repo guide was not put into $T/skills/repo-guide/SKILL.md"; final; }
say "hermes factory apply $T"
out=$(h hermes factory apply "$T" 2>&1); rc=$?; printf '%s\n' "$out" | redact
[ "$rc" = 0 ] || { fail "apply exited $rc"; final; }
printf '%s\n' "$out" | grep -Eq "^(Cloned|Fetched) $repo," || { fail "apply did not print 'Cloned $repo' or 'Fetched $repo'"; final; }
say "hermes factory run $F"
run=$(start "$F" "$REQUEST")
[ -n "$run" ] || { fail "no run was started"; final; }
echo "run: $run"
st=$(wait_run "$run" done paused cancelled waiting); echo "final status: $st"
# 1. the run is done
case "$st" in
  done) ;;
  waiting) fail "1: the run is waiting: the scope gate opened on a clear request" ;;
  *) fail "1: the run did not reach done (status $st)" ;;
esac
# 2. no stage was queued again after ending without factory_advance
rq=$(requeues "$run"); echo "requeues: $rq"
[ "$rq" = 0 ] || fail "2: expected 0 requeues, saw $rq"
# 3. every stage has a done visit
stages=$(db "SELECT DISTINCT stage FROM visits WHERE run_id=? AND state='done'" "$run"); echo "stages done: $(echo $stages)"
for s in plan implement review handoff; do
  printf '%s\n' "$stages" | grep -qx "$s" || fail "3: no done visit for stage $s"
done
# 4. a worker read the repo guide: the implement or review outputs name its check
n=$(db "SELECT count(*) FROM visits WHERE run_id=? AND stage IN ('implement','review') AND outputs LIKE '%npm test%'" "$run")
[ "${n:-0}" -ge 1 ] 2>/dev/null || fail "4: no implement or review outputs mention npm test"
# 5. the pull request
t=0; line=
while [ "$t" -le 120 ]; do
  line=$(h hermes factory status "$run" 2>&1 | grep -m1 '^Pull request:')
  case "$line" in "Pull request: pending"*|"") sleep 5; t=$((t + 5)) ;; *) break ;; esac
done
echo "$line" | redact
case "$line" in
  "Pull request: https://"*) url=${line#Pull request: }; url=${url%% *} ;;
  *) fail "5: status shows no pull request address" ;;
esac
if [ -n "$url" ]; then
  echo "pull request: $url"
  say "gh pr view $url"
  view=$(h gh pr view "$url" --json headRefName,baseRefName,state,body 2>&1)
  default=$(h gh repo view "$repo" --json defaultBranchRef --jq .defaultBranchRef.name 2>&1)
  head=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("headRefName",""))' 2>/dev/null)
  base=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("baseRefName",""))' 2>/dev/null)
  state=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("state",""))' 2>/dev/null)
  body=$(printf '%s' "$view" | h "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("body",""))' 2>/dev/null)
  echo "head: $head, base: $base (default branch: $default), state: $state"
  [ "$head" = "factory/$run" ] || fail "5: expected head factory/$run"
  [ -n "$default" ] && [ "$base" = "$default" ] || fail "5: expected base to be the default branch"
  [ "$state" = OPEN ] || fail "5: expected state OPEN"
  # 6. the body carries the final stage's outputs, which name the check left out
  say "pull request body"; printf '%s\n' "$body" | redact
  printf '%s\n' "$body" | grep -qF '## Final stage' || fail "6: the pull request body has no '## Final stage'"
  printf '%s\n' "$body" | grep -qi 'integration' || fail "6: the pull request body does not mention the integration tests"
  # 7. the diff touches the source file and a test
  diff=$(h gh pr diff "$url" 2>&1 | redact)
  printf '%s\n' "$diff" | grep '^diff --git' | redact
  printf '%s\n' "$diff" | grep -Eq '^diff --git a/src/greet\.js ' || fail "7: the pull request does not touch src/greet.js"
  printf '%s\n' "$diff" | grep -Eq '^diff --git a/test/' || fail "7: the pull request touches no file under test/"
fi
say "elapsed: $(( $(date +%s) - START ))s"
echo "board tasks: $(run_tasks "of-$F" "$run" | wc -l | tr -d ' ')"
echo "implement visits: $(db "SELECT count(*) FROM visits WHERE run_id=? AND stage='implement'" "$run")"
final
