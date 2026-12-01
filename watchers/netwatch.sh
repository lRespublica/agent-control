#!/bin/sh
# Prints one line each time the host's default route changes (Wi-Fi switch), with a reachability check.
# Event-driven: `ip monitor` blocks until the kernel reports a route change; nothing is polled.
R=$(python3 "$(dirname "$0")/../ctl.py" setting product_repo)
check() {
  sleep 8  # let DHCP and DNS settle
  gw=$(ip route show default | awk 'NR==1{print $3" "$5}')
  net=$(nmcli -t -f NAME connection show --active 2>/dev/null | head -1)
  [ -z "$gw" ] && { echo "NETWORK DOWN: no default route"; return; }
  git_ok=unchecked
  [ -n "$R" ] && { git_ok=fail; timeout 15 git -C "$R" ls-remote --heads origin >/dev/null 2>&1 && git_ok=ok; }
  api_ok=fail; timeout 8 python3 -c "import socket;socket.create_connection(('api.anthropic.com',443),5)" 2>/dev/null && api_ok=ok
  echo "NETWORK CHANGED: now '$net' via $gw; git-remote=$git_ok model-api=$api_ok"
}
last=$(ip route show default | awk 'NR==1{print $3}')
ip monitor route | while read -r line; do
  case "$line" in *default*) ;; *) continue;; esac
  now=$(ip route show default | awk 'NR==1{print $3}')
  [ "$now" = "$last" ] && continue
  last=$now; check
done
