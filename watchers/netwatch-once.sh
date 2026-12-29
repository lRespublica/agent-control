#!/bin/sh
# Одноразовый сторож сети: ждёт сбоя/переключения, восстановления API и 2× RUN_STATE_IDLE (потолок 120 с), затем выходит.
exec python3 "$(dirname "$0")/../tools/netwatch.py" --once "$@"
