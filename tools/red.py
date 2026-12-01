#!/usr/bin/env python3
"""Show a guard red: break it in a copy of the tool and run its test there. Usage: red.py FILE OLD NEW TEST_KEY."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

f, old, new, key = sys.argv[1:5]
src = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="control-red-"))
try:
    dst = tmp / "c"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "state.json", "*.lock", "backups", "hamster"))
    text = (dst / f).read_text()
    assert text.count(old) == 1, f"{old!r} found {text.count(old)} times"
    (dst / f).write_text(text.replace(old, new))
    r = subprocess.run(["uv", "run", "--no-project", "--with", "pytest", "python", "-m", "pytest", "-q", "tests", "-k", key],
                       cwd=dst, capture_output=True, text=True, timeout=120)
    print(("КРАСНЫЙ" if r.returncode else "ЗЕЛЁНЫЙ (плохо)") + f" — {key}")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
