#!/bin/sh
# Runs the network watcher with no time cap and exits on its first event line (one notice).
f=$(mktemp); sh "$(dirname "$0")/netwatch.sh" > "$f" 2>/dev/null & p=$!
while kill -0 $p 2>/dev/null; do [ -s "$f" ] && break; sleep 5; done
cat "$f"; kill $p 2>/dev/null; rm -f "$f"
