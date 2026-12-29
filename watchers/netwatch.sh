#!/bin/sh
# Следит за сетью (ip monitor route link + TCP-проба API модели каждые 30 с) и печатает строку после восстановления.
exec python3 "$(dirname "$0")/../tools/netwatch.py" "$@"
