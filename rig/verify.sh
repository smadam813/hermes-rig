#!/bin/sh
# Isolation and reachability checks for the factory rig. Run from the Mac:
#   sh rig/verify.sh
# Prints one PASS/FAIL line per check; exits non-zero if any check fails.
set -u

cd "$(dirname "$0")/.." || exit 2

fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1${2:+ ($2)}"; fails=$((fails + 1)); }

inside() { docker compose exec -T -u hermes hermes "$@"; }

# HTTP status from inside the hermes container; "000" means no connection.
code_inside() {
  inside curl -s -o /dev/null -m 5 -w '%{http_code}' "$1" 2>/dev/null
}

# True when a TCP connection from inside to $1 fails.
blocked_inside() {
  c=$(code_inside "$1")
  [ "$c" = "000" ] || [ -z "$c" ]
}

if [ -z "$(docker compose ps -q --status running hermes 2>/dev/null)" ]; then
  echo "FAIL stack-running (the hermes service is not running; start it with: docker compose up -d)"
  exit 1
fi

# Model server
c=$(code_inside http://host.docker.internal:8000/v1/models)
[ "$c" = "200" ] && pass model-reachable || fail model-reachable "status $c"

# Public internet
c=$(code_inside https://example.com)
[ "$c" = "200" ] && pass internet-reachable || fail internet-reachable "status $c"

# Other ports on the Mac
blocked_inside http://host.docker.internal:22 && pass host-port-22-blocked || fail host-port-22-blocked
blocked_inside http://host.docker.internal:9120 && pass host-port-9120-blocked || fail host-port-9120-blocked

# The router
gw=$(route -n get default 2>/dev/null | awk '/gateway:/{print $2}')
if [ -z "$gw" ]; then
  fail router-blocked "default gateway not found"
elif blocked_inside "http://$gw:80" && blocked_inside "https://$gw:443"; then
  pass router-blocked
else
  fail router-blocked "$gw reachable"
fi

# The Mac's own LAN address
iface=$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')
lan=""
[ -n "$iface" ] && lan=$(ipconfig getifaddr "$iface" 2>/dev/null)
if [ -z "$lan" ]; then
  fail mac-lan-address-blocked "LAN address not found"
  fail webapp-not-on-lan "LAN address not found"
else
  blocked_inside "http://$lan:8000/v1/models" && pass mac-lan-address-blocked || fail mac-lan-address-blocked "$lan:8000 reachable"
  c=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://$lan:9121/" 2>/dev/null)
  [ "$c" = "000" ] || [ -z "$c" ] && pass webapp-not-on-lan || fail webapp-not-on-lan "status $c"
fi

# Web UI from the Mac
c=$(curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:9121/ 2>/dev/null)
[ -n "$c" ] && [ "$c" != "000" ] && pass webapp-on-mac || fail webapp-on-mac "no connection"

# Hermes version
v=$(inside hermes --version 2>&1)
case "$v" in
  *v1.0.3*|*1.0.3*) pass hermes-version ;;
  *) fail hermes-version "$(echo "$v" | head -1)" ;;
esac

# Root config copied in unchanged
if inside cat /opt/data/config.yaml 2>/dev/null | cmp -s - rig/config/config.yaml; then
  pass config-in-place
else
  fail config-in-place "/opt/data/config.yaml differs from rig/config/config.yaml"
fi

# Mounts from the Mac are read-only
if inside sh -c 'touch /opt/data/plugins/open-factory/x' 2>/dev/null \
   || inside sh -c 'touch /factories/x' 2>/dev/null; then
  fail nothing-from-mac-writable
else
  pass nothing-from-mac-writable
fi

# The GitHub CLI is in the image (it needs no token)
inside gh --version >/dev/null 2>&1 && pass gh-present || fail gh-present "gh --version failed"

# Per-repository toolchains folder exists in the image (scripts in rig/hermes/toolchains/ fill it)
inside test -d /opt/toolchains && pass toolchains-dir || fail toolchains-dir "/opt/toolchains is missing"

[ "$fails" -eq 0 ] || { echo "$fails check(s) failed"; exit 1; }
echo "all checks passed"
