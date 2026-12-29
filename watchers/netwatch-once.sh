#!/bin/sh
# Одноразовый сторож сети: ждёт сбоя/переключения, восстановления API и 2× RUN_STATE_IDLE (потолок 120 с), затем выходит.
SELF=$(readlink -f "$0" 2>/dev/null || printf '%s\n' "$0")
exec python3 "$(dirname "$SELF")/../tools/netwatch.py" --once "$@"
