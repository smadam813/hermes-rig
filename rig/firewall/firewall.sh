#!/bin/sh
# Outbound rules for the network that Hermes shares with this container.
# Allowed: the model server on the Mac (one port) and the public internet.
# Blocked: the home network, every other port on the Mac, other containers.
#
# Only the filter table is touched. Docker's built-in DNS (127.0.0.11) relies
# on rules in the nat table, which must stay as they are.
set -eu

MODEL_HOST=${MODEL_HOST:-host.docker.internal}
MODEL_PORT=${MODEL_PORT:-8000}
READY=/run/firewall-ready
rm -f "$READY"

# Fail closed: nothing leaves until the allow rules below are in place.
iptables -P OUTPUT DROP
iptables -F OUTPUT
ip6tables -P OUTPUT DROP 2>/dev/null || true
ip6tables -F OUTPUT 2>/dev/null || true
ip6tables -A OUTPUT -o lo -j ACCEPT 2>/dev/null || true

iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT

# DNS goes through loopback (allowed above), so the name can be resolved now.
host_ip=$(getent ahostsv4 "$MODEL_HOST" 2>/dev/null | awk 'NR==1{print $1}')
case "$host_ip" in
  *.*.*.*) ;;
  *) echo "firewall: could not find an IPv4 address for $MODEL_HOST; staying closed" >&2; exit 1 ;;
esac

iptables -A OUTPUT -p tcp -d "$host_ip" --dport "$MODEL_PORT" -j ACCEPT

# Private, link-local, carrier-NAT, multicast and reserved ranges.
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 172.16.0.0/12 \
           192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  iptables -A OUTPUT -d "$net" -j REJECT
done

# Everything else is the public internet.
iptables -A OUTPUT -j ACCEPT

touch "$READY"
echo "firewall: ready (model server $host_ip:$MODEL_PORT allowed, private ranges blocked)"
iptables -S OUTPUT

# Stay alive so the network namespace keeps existing; exit promptly on stop.
trap 'exit 0' TERM INT
while :; do sleep 3600 & wait $!; done
