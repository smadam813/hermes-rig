#!/bin/sh
# prove.sh <owner/name> <commands-file>
#
# Runs a repository's setup and check commands in the Hermes container, each in a fresh `sh -c`, from the top
# of a detached worktree of origin's default branch, so the result does not depend on anything a worker left
# in the clone. Run it from the repository root (it changes to the root itself, found from its own path).
#
# Commands file: one command per line, `setup: <command>` or `check: <command>`. Blank lines and lines
# starting with # are ignored; any other line is a usage error. Setup lines run first, in file order, then
# check lines. A failed setup command stops the run (the rest are SKIP). Each command gets
# `timeout ${PROVE_TIMEOUT:-900}` seconds.
#
# Exit status: 0 all passed, 1 a command failed, 2 usage error, stack down, or no clone.

usage() {
  echo "usage: sh .claude/skills/generate-factory/prove.sh <owner/name> <commands-file>" >&2
  echo "  commands file: lines 'setup: <command>' or 'check: <command>'; blank lines and # comments are ignored" >&2
  echo "  PROVE_TIMEOUT=<seconds> (default 900) limits each command" >&2
}

[ "$#" -eq 2 ] || { usage; exit 2; }
repo=$1; file=$2
case "$repo" in
  */*/* | /* | */ | "") usage; exit 2 ;;
  */*) ;;
  *) usage; exit 2 ;;
esac
case "/$repo/" in */./* | */../*) usage; exit 2 ;; esac   # no . or .. path component (the clone path is built from it)
case "$file" in /*) ;; *) file=$PWD/$file ;; esac          # relative to where it was called, before the cd below
[ -f "$file" ] || { echo "no commands file: $file" >&2; usage; exit 2; }

cd "$(dirname "$0")/../../.." || exit 2
h() { docker compose exec -T -u hermes hermes "$@"; }
limit=${PROVE_TIMEOUT:-900}
case "$limit" in "" | *[!0-9]*) echo "PROVE_TIMEOUT must be a number of seconds" >&2; exit 2 ;; esac

# slug: <owner>-<name> lower-cased, characters outside a-z0-9._- replaced by -
slug=$(printf '%s' "$repo" | tr 'A-Z' 'a-z' | sed 's/[^a-z0-9._-]/-/g')
case "$slug" in "" | . | ..) echo "unusable repository name: $repo" >&2; exit 2 ;; esac
clone=/workspaces/repos/$repo
wt=/workspaces/prove/$slug

mark=prove-$$-$(date +%s)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/prove.XXXXXX") || exit 2
made=
pid=
cleanup() {
  trap '' INT TERM
  if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; fi
  if [ -n "$made" ]; then
    # kill everything the commands started: each one runs with PROVE_MARK=$mark in its environment, which its
    # descendants inherit wherever they cd to (matched exactly, so nothing else in the container is touched)
    h sh -c 'for round in 1 2 3; do
        for p in /proc/[0-9]*; do
          tr "\\0" "\\n" <"$p/environ" 2>/dev/null | grep -qxF "PROVE_MARK=$3" && kill -KILL "${p#/proc/}" 2>/dev/null
        done
      done
      git -C "$1" worktree remove --force "$2" >/dev/null 2>&1
      rm -rf "$2"
      git -C "$1" worktree prune >/dev/null 2>&1
      :' sh "$clone" "$wt" "$mark" </dev/null >/dev/null 2>&1
  fi
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Parse the commands file into $tmp/setup and $tmp/check (one command per line)
: >"$tmp/setup"; : >"$tmp/check"
n=0
while IFS= read -r line || [ -n "$line" ]; do
  n=$((n + 1))
  line=${line%"$(printf '\r')"}
  case "$line" in
    *[![:space:]]*) ;;
    *) continue ;;
  esac
  case "$line" in
    "#"*) continue ;;
  esac
  case "$line" in
    setup:*) kind=setup; cmd=${line#setup:} ;;
    check:*) kind=check; cmd=${line#check:} ;;
    *) echo "$file:$n: not 'setup: <command>' or 'check: <command>': $line" >&2; usage; exit 2 ;;
  esac
  cmd=${cmd#"${cmd%%[![:space:]]*}"}   # strip leading whitespace
  [ -n "$cmd" ] || { echo "$file:$n: empty command: $line" >&2; usage; exit 2; }
  printf '%s\n' "$cmd" >>"$tmp/$kind"
done <"$file"
if [ ! -s "$tmp/setup" ] && [ ! -s "$tmp/check" ]; then echo "$file: no commands" >&2; usage; exit 2; fi

h true </dev/null >/dev/null 2>&1 || { echo "the stack is not up (docker compose up -d)" >&2; exit 2; }
h test -d "$clone/.git" </dev/null || { echo "no clone at $clone in the container" >&2; exit 2; }

# The token comes from the container; redact keeps it out of everything printed. It reaches awk through
# ENVIRON, not -v (-v interprets backslashes and shows the value in the process list).
tok=$(h sh -c 'printf %s "${GH_TOKEN:-}"' </dev/null 2>/dev/null)
redact() { TOK=$tok awk 'BEGIN { t = ENVIRON["TOK"]; n = length(t) } { s = $0; out = ""; while (n > 0 && (i = index(s, t)) > 0) { out = out substr(s, 1, i - 1) "***"; s = substr(s, i + n) } print out s }'; }

# Default branch of origin, then a detached worktree of it. A leftover worktree from a killed run is replaced.
# Fetch like the plugin does (same lock, --prune, then re-read origin's HEAD); a failed fetch stops the run
# rather than proving a stale commit.
if ! out=$(h sh -c 'flock "$1/.git/open-factory-fetch.lock" sh -c '"'"'git -C "$1" fetch --prune origin && git -C "$1" remote set-head origin --auto'"'"' sh "$1"' sh "$clone" </dev/null 2>&1); then
  printf '%s\n' "$out" | redact >&2
  echo "could not fetch origin for $repo" >&2
  exit 2
fi
branch=$(h sh -c 'b=$(git -C "$1" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null)
  if [ -z "$b" ]; then
    b=$(git -C "$1" ls-remote --symref origin HEAD 2>/dev/null | sed -n "s|^ref: refs/heads/\\(.*\\)[[:space:]]HEAD\$|origin/\\1|p")
  fi
  printf %s "${b#origin/}"' sh "$clone" </dev/null 2>/dev/null)
[ -n "$branch" ] || { echo "cannot find the default branch of $repo's origin" >&2; exit 2; }
made=1   # from here on cleanup removes the worktree, even if creating it fails half way
if ! out=$(h sh -c 'git -C "$1" worktree remove --force "$2" >/dev/null 2>&1; rm -rf "$2"; git -C "$1" worktree prune
  mkdir -p /workspaces/prove && git -C "$1" worktree add --detach "$2" "origin/$3" 2>&1 && git -C "$2" rev-parse --short HEAD' sh "$clone" "$wt" "$branch" </dev/null 2>&1); then
  printf '%s\n' "$out" | redact >&2
  echo "could not make the worktree $wt" >&2
  exit 2
fi
short=$(printf '%s\n' "$out" | tail -n 1)

echo "Proving $repo at $branch $short"

failed=0
# run_list <file> <stop_on_fail>: run each command; a failure with stop_on_fail=1 skips everything after it
run_list() {
  list=$1; stop_on_fail=$2
  while IFS= read -r cmd || [ -n "$cmd" ]; do
    if [ "$failed" = 1 ] && [ "$skip_rest" = 1 ]; then echo "SKIP  $cmd"; continue; fi
    t0=$(date +%s)
    # The command is one argument of docker compose exec, never part of another shell string. It runs in the
    # background so a signal reaches the trap at once instead of after the command. It runs without GH_TOKEN and
    # GITHUB_TOKEN, as in a worker's terminal (Hermes strips them), so a check that needs the token fails here too.
    docker compose exec -T -u hermes -w "$wt" -e "PROVE_MARK=$mark" hermes env -u GH_TOKEN -u GITHUB_TOKEN timeout -k 5 "$limit" sh -c "$cmd" </dev/null >"$tmp/out" 2>&1 &
    pid=$!
    wait "$pid"; rc=$?
    pid=
    secs=$(( $(date +%s) - t0 ))
    if [ "$rc" = 0 ]; then
      echo "PASS  $secs s  $cmd"
    else
      echo "FAIL($rc)  $secs s  $cmd"
      tail -n 30 "$tmp/out" | redact | sed 's/^/  /'
      failed=1
      [ "$stop_on_fail" = 1 ] && skip_rest=1
    fi
  done <"$list"
}
skip_rest=0
run_list "$tmp/setup" 1
run_list "$tmp/check" 0

if [ "$failed" = 0 ]; then echo "RESULT: pass"; exit 0; fi
echo "RESULT: fail"; exit 1
