#!/usr/bin/env bash
# Points <DUCKDNS_DOMAIN>.duckdns.org at this VM's current public IP. Run by email-agent-duckdns.timer.
set -euo pipefail
source /etc/email-agent/duckdns.env
result=$(curl -fsS --max-time 20 "https://www.duckdns.org/update?domains=${DUCKDNS_DOMAIN}&token=${DUCKDNS_TOKEN}&ip=")
[[ "$result" == "OK" ]] || { echo "DuckDNS update failed: $result"; exit 1; }
