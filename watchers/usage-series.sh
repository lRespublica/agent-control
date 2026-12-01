#!/bin/sh
# Silent logger: stores the weekly counters every N minutes (default 10) via ctl; no model call, prints nothing.
C="$(dirname "$0")/../ctl.py"
while :; do
  python3 "$C" usage-sample --note "ряд, каждые ${1:-10} мин" >/dev/null 2>&1
  sleep $(( ${1:-10} * 60 ))
done
