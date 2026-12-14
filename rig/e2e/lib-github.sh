# Helpers shared by the end-to-end scripts that run in a real GitHub repository (08, 09).
# Source it after lib.sh. The script defines S (the settings file in the container), SAVED (where the
# settings are saved while edited), CLONE, and the functions fail and final; the helpers below set
# tok, repo, owner, name, armed and ours.

# redact: replace every occurrence of the token with ***. The token reaches awk through ENVIRON, not -v
# (-v interprets backslashes and shows the value in the process list).
redact() { TOK=$tok awk 'BEGIN { t = ENVIRON["TOK"]; n = length(t) } { s = $0; out = ""; while (n > 0 && (i = index(s, t)) > 0) { out = out substr(s, 1, i - 1) "***"; s = substr(s, i + n) } print out s }'; }

# github_env: read GH_TOKEN and OF_E2E_REPO from the container into tok and repo, and split repo into owner
# and name. Without them prints RESULT: SKIPPED and exits 0; a repo not of the form owner/name fails.
github_env() {
  tok=$(h sh -c 'printf %s "${GH_TOKEN:-}"')
  repo=$(h sh -c 'printf %s "${OF_E2E_REPO:-}"')
  if [ -z "$tok" ] || [ -z "$repo" ]; then
    echo "RESULT: SKIPPED (set GH_TOKEN and OF_E2E_REPO in .env)"; exit 0
  fi
  if ! printf '%s\n' "$repo" | grep -Eq '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' || case "$repo" in *..*) true ;; *) false ;; esac; then
    echo "OF_E2E_REPO must be owner/name (letters, digits, . _ -; no ..)"; echo "RESULT: fail"; exit 1
  fi
  owner=${repo%%/*}; name=${repo#*/}
}

# settings_mark_github: save the container's settings to $SAVED and append $repo as `github: true`. Refuses
# (fail + final, which exits) when the settings already have a repositories key. Sets ours=1 when $CLONE is
# not there yet (the script made it, so it may delete it), and armed=1 once the settings are about to change.
settings_mark_github() {
  say "mark $repo as github: true in the container's settings (saved to $SAVED)"
  if h grep -q '^repositories:' "$S"; then
    fail "the settings already have a repositories key (a generated factory's, say); move the repositories: block in rig/config/open-factory.yaml aside, restart (docker compose up -d, then docker compose restart hermes), run this script, then put the block back and restart the same way (or run it on a rig without generated factories)"; final
  fi
  if h test -e "$CLONE"; then echo "$CLONE is already there: it is fetched, and kept afterwards"; else ours=1; fi
  armed=1
  h sh -euc "cp $S $SAVED && printf '\nrepositories:\n  %s:\n    github: true\n' '$repo' >> $S" || { fail "could not edit the settings"; final; }
}

# settings_restore: put the saved settings back and delete the saved copy (nothing to do if there is none)
settings_restore() {
  h sh -c "[ -f '$SAVED' ] && cp '$SAVED' '$S' && rm -f '$SAVED'; :" 2>/dev/null
}
