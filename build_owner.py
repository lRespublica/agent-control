#!/usr/bin/env python3
"""Build index.html from the advisor's mock: live data in place of the demo snapshot, mock-only footer removed.

The look is the advisor's (README rule 1); this only wires data. Run after every new mock.
"""

import re
import sys
from pathlib import Path

OUT = Path(__file__).with_name("index.html")


def build(src: str) -> str:
    s, n = re.subn(r'<script type="application/json" id="data">.*?</script>',
                   '<script type="application/json" id="data">null</script>', src, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("в макете нет встроенного снимка данных (script#data)")
    s, n = re.subn(r'\n\s*<footer class="demo">.*?</footer>', "", s, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("в макете нет подвала class=demo")
    old = "let RAW = EMBED, failed = false, D = null;"
    if old not in s:
        raise SystemExit("в макете нет строки загрузки снимка: проверь сборку вручную")
    return s.replace(old, """// no first snapshot from the server: start empty and stale, so the answer says "don't know" until data arrives
let RAW = EMBED || {now: Date.now(), tz_min: -new Date().getTimezoneOffset(), stale: true, records_at: Date.now(),
  agents: [], events: [], ahead: [], outages: []}, failed = !EMBED, D = null;""")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("нужен путь к макету: build_owner.py <макет.html>")
    mock = Path(sys.argv[1])
    OUT.write_text(build(mock.read_text()))
    print(f"ok: {OUT} из {mock}")
    sys.exit(0)
