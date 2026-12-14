#!/bin/sh
# Seed the test repository: propose the small Node project in rig/e2e/seed/ as a pull request.
# Needs GH_TOKEN and OF_E2E_REPO (owner/name) in .env; prints RESULT: SKIPPED without them.
# If .open-factory-seed is already on the default branch, prints RESULT: already seeded and does nothing.
# Otherwise clones the repository to a temporary folder under /workspaces, commits the seed on a new branch
# open-factory-seed, pushes only that branch (never the default branch, never forced), opens a pull request
# and prints its address. The owner merges it. The temporary clone is deleted on every exit. The token is
# never printed.
. "$(dirname "$0")/lib.sh"
tok=$(h sh -c 'printf %s "${GH_TOKEN:-}"')
repo=$(h sh -c 'printf %s "${OF_E2E_REPO:-}"')
if [ -z "$tok" ] || [ -z "$repo" ]; then
  echo "RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)"; exit 0
fi
if ! printf '%s\n' "$repo" | grep -Eq '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' || case "$repo" in *..*) true ;; *) false ;; esac; then
  echo "OF_E2E_REPO must be owner/name (letters, digits, . _ -; no ..)"; echo "RESULT: fail"; exit 1
fi
BRANCH=open-factory-seed
SRC=/tmp/of-seed-src
CLONE=/workspaces/e2e-seed-clone
# redact: replace every occurrence of the token with ***. The token reaches awk through ENVIRON, not -v
# (-v interprets backslashes and shows the value in the process list).
redact() { TOK=$tok awk 'BEGIN { t = ENVIRON["TOK"]; n = length(t) } { s = $0; out = ""; while (n > 0 && (i = index(s, t)) > 0) { out = out substr(s, 1, i - 1) "***"; s = substr(s, i + n) } print out s }'; }
cleanup() {
  # the copied folder is owned by root (docker compose cp), so it is removed as root
  docker compose exec -T hermes rm -rf "$SRC" >/dev/null 2>&1
  h rm -rf "$CLONE" >/dev/null 2>&1
}
trap cleanup EXIT
trap 'exit 1' INT TERM
die() { echo "$1"; echo "RESULT: fail"; exit 1; }

say "is .open-factory-seed already on the default branch of $repo?"
if h gh api "repos/$repo/contents/.open-factory-seed" >/dev/null 2>&1; then
  echo "RESULT: already seeded"; exit 0
fi
default=$(h gh repo view "$repo" --json defaultBranchRef --jq .defaultBranchRef.name 2>&1 | redact)
[ -n "$default" ] || die "could not read the default branch of $repo"
case "$default" in *[!A-Za-z0-9._/-]*) die "unexpected default branch: $default" ;; esac
echo "default branch: $default"

say "is a seed pull request already open?"
open=$(h gh pr list --repo "$repo" --head "$BRANCH" --state open --json url --jq '.[0].url // ""' 2>&1 | redact)
case "$open" in
  https://*) echo "$open"; echo "RESULT: opened; merge it, then run rig/e2e/09-base-template.sh"; exit 0 ;;
esac

say "copy the seed into the container and clone $repo"
docker compose exec -T hermes rm -rf "$SRC" >/dev/null 2>&1
docker compose cp rig/e2e/seed "hermes:$SRC" >/dev/null 2>&1 || die "could not copy the seed into the container"
h rm -rf "$CLONE"
h gh repo clone "$repo" "$CLONE" 2>&1 | redact
h test -d "$CLONE/.git" || die "could not clone $repo"

say "commit the seed on $BRANCH, from $default"
h sh -euc "cd '$CLONE' && git checkout -q '$default' && git checkout -q -b '$BRANCH' && cp -a '$SRC/.' . \
  && git add -A && git -c user.name='open-factory e2e' -c user.email='open-factory-e2e@users.noreply.github.com' commit -q -m 'Add the open-factory seed project'" 2>&1 | redact
h sh -c "cd '$CLONE' && [ \"\$(git rev-parse --abbrev-ref HEAD)\" = '$BRANCH' ] && git cat-file -e HEAD:.open-factory-seed && git log -1 --format=%s | grep -qx 'Add the open-factory seed project'" >/dev/null 2>&1 \
  || die "the commit was not made on $BRANCH with the seed in it"

say "push $BRANCH (only that branch, not forced)"
h sh -c "cd '$CLONE' && git -c credential.helper='!gh auth git-credential' push origin '$BRANCH'" 2>&1 | redact
# the push's status is lost in the pipe, so compare the remote branch with the local commit instead: a stale
# $BRANCH left by an earlier run makes the push fail (never forced) and the two differ
h sh -c "cd '$CLONE' && [ \"\$(git ls-remote origin 'refs/heads/$BRANCH' | cut -f1)\" = \"\$(git rev-parse HEAD)\" ]" >/dev/null 2>&1 \
  || die "the push did not put this commit on $repo; if a stale branch $BRANCH is there from an earlier run, delete it on GitHub and run this again"

say "open the pull request"
url=$(h gh pr create --repo "$repo" --base "$default" --head "$BRANCH" --title "Add the open-factory seed project" \
  --body "Adds a small Node project (one function, one unit test, a CI workflow) that the open-factory end-to-end scripts use as their test repository. Merge it, then run rig/e2e/09-base-template.sh." 2>&1 | redact | tail -n 1)
case "$url" in
  https://*) echo "$url"; echo "RESULT: opened; merge it, then run rig/e2e/09-base-template.sh" ;;
  *) echo "$url"; die "could not open the pull request (the branch $BRANCH was pushed)" ;;
esac
