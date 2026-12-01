#!/bin/sh
# Polls the weekly limit every 10 minutes with no model call; exits (one notice) at >= threshold or after repeated read failures.
T=${1:-90}; fails=0; C="$(dirname "$0")/../ctl.py"
while :; do
  n=$(python3 "$C" usage-now 2>/dev/null)
  case "$n" in
    ''|*[!0-9]*) fails=$((fails+1)); [ $fails -ge 3 ] && { echo "LIMIT UNREADABLE 3 times"; exit 2; } ;;
    *) fails=0; [ "$n" -ge "$T" ] && { echo "WEEKLY LIMIT $n% (threshold $T%)"; exit 0; } ;;
  esac
  sleep 600
done
