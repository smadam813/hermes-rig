FROM alpine:3
RUN apk add --no-cache iptables ip6tables
COPY firewall.sh /firewall.sh
RUN chmod +x /firewall.sh
ENTRYPOINT ["/firewall.sh"]
