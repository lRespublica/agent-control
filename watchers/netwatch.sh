#!/bin/sh
# Следит за сетью (ip monitor route link + TCP-проба API модели каждые 30 с) и печатает строку после восстановления.
SELF=$(readlink -f "$0" 2>/dev/null || printf '%s\n' "$0")
exec python3 "$(dirname "$SELF")/../tools/netwatch.py" "$@"
