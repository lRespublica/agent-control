#!/bin/sh
# Polls the weekly limit every 10 minutes with no model call; exits (one notice) at >= threshold or after repeated read failures.
# With --once or --status, prints current usage against the threshold once and exits.
PATH="$HOME/.local/bin:$PATH"; export PATH
C="$(dirname "$0")/../ctl.py"
mode=watch; arg_t=""
for a in "$@"; do
  case "$a" in
    --once|--status) mode=once ;;
    ''|*[!0-9]*) echo "usage: $0 [--once|--status] [THRESHOLD_PCT]" >&2; exit 2 ;;
    *) arg_t="$a" ;;
  esac
done
T=${arg_t:-$(python3 "$C" setting limit_cap 2>/dev/null)}; T=${T:-90}
read_now() {
  out=$(python3 "$C" usage-now 2>/dev/null) || return 1
  n=$(printf '%s\n' "$out" | sed -n '1p')
  detail=$(printf '%s\n' "$out" | sed -n '2p')
  case "$n" in ''|*[!0-9]*) return 1 ;; esac
  return 0
}
if [ "$mode" = once ]; then
  if ! read_now; then echo "LIMIT UNREADABLE"; exit 2; fi
  if [ "$n" -ge "$T" ]; then echo "WEEKLY LIMIT $n% (threshold $T%)"; else echo "OK: $n% used < $T% threshold"; fi
  [ -n "$detail" ] && printf '%s\n' "$detail"
  exit 0
fi
fails=0
while :; do
  if ! read_now; then
    fails=$((fails+1))
    [ "$fails" -ge 3 ] && { echo "LIMIT UNREADABLE 3 times"; exit 2; }
  else
    fails=0
    if [ "$n" -ge "$T" ]; then
      echo "WEEKLY LIMIT $n% (threshold $T%)"
      [ -n "$detail" ] && printf '%s\n' "$detail"
      exit 0
    fi
  fi
  sleep 600
done
