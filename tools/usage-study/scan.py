"""Stream every session log of the last days; keep only usage numbers, model, time, file. No content is read out."""
import json, os, sys, time
from pathlib import Path
from collections import defaultdict
ROOT = Path.home() / ".claude/projects"
since = time.time() - 9 * 86400
seen = {}
n_lines = n_files = 0
for f in ROOT.rglob("*.jsonl"):
    try:
        if f.stat().st_mtime < since:
            continue
    except OSError:
        continue
    n_files += 1
    proj = f.relative_to(ROOT).parts[0]
    sub = "subagents" in f.parts
    sess = f.relative_to(ROOT).parts[1].removesuffix(".jsonl")
    with open(f, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("type") != "assistant":
                continue
            m = r.get("message") or {}
            u = m.get("usage")
            if not isinstance(u, dict) or not m.get("id"):
                continue
            n_lines += 1
            cc = u.get("cache_creation") or {}
            rec = (r.get("timestamp"), m.get("model"), proj, sess, sub or bool(r.get("isSidechain")),
                   u.get("input_tokens", 0), u.get("cache_read_input_tokens", 0),
                   cc.get("ephemeral_5m_input_tokens", 0), cc.get("ephemeral_1h_input_tokens", 0),
                   u.get("cache_creation_input_tokens", 0), u.get("output_tokens", 0))
            old = seen.get(m["id"])
            if old is None or rec[10] > old[10]:      # the same answer is written once per content block
                seen[m["id"]] = rec
json.dump(list(seen.values()), open("/tmp/usage-study/records.json", "w"))
print("files", n_files, "usage lines", n_lines, "distinct answers", len(seen))
