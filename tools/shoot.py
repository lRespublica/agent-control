#!/usr/bin/env python3
"""Screenshots of the owner page for the advisor: a frozen copy, one headless Firefox at a time, profile deleted after.

Usage: shoot.py OUT_DIR NAME=TAIL ...   where TAIL is what follows «?theme=…», e.g. times=#times  demo='&demo=low#day'
Takes 1280 light and 400 dark of each (the advisor's two sizes); --all-themes adds the other two.
"""
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_interactions as ci  # noqa: E402

args = [a for a in sys.argv[1:] if a != "--all-themes"]
out, views = Path(args[0]).resolve(), [a.split("=", 1) for a in args[1:]]
combos = [("light", 1280), ("dark", 400)] + ([("dark", 1280), ("light", 400)] if "--all-themes" in sys.argv else [])
avail = int(next(x for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable")).split()[1]) // 1024
if avail < 2000:
    sys.exit(f"памяти доступно {avail} МБ, нужно не меньше 2000: снимки не делаю")
for _ in range(30):                      # the service restarts itself after a code change: wait until it answers
    try:
        urllib.request.urlopen(ci.LIVE + "/api/owner", timeout=5).read()
        break
    except OSError:
        time.sleep(2)
else:
    sys.exit("служба страницы не отвечает")
work = Path(tempfile.mkdtemp(prefix="control-shoot-"))
ci.FREEZE = work / "freeze"
srv = ci.freeze()
out.mkdir(parents=True, exist_ok=True)
try:
    for theme, w in combos:
        for name, tail in views:
            prof = tempfile.mkdtemp(prefix="ff-", dir=work)
            Path(prof, "user.js").write_text('user_pref("ui.useOverlayScrollbars", 1);\n'
                                             'user_pref("widget.gtk.overlay-scrollbars.enabled", true);\n')
            try:
                subprocess.run(["firefox", "--headless", "--no-remote", "--profile", prof, "--window-size", f"{w},3200",
                                "--screenshot", str(out / f"{name}-{theme}-{w}.png"), f"{ci.URL}?theme={theme}{tail}"],
                               timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            except subprocess.TimeoutExpired:
                print("не снялся:", name, theme, w)
            finally:
                shutil.rmtree(prof, ignore_errors=True)
finally:
    srv.shutdown()
    shutil.rmtree(work, ignore_errors=True)
print(f"снимков: {len(list(out.glob('*.png')))} в {out}")
