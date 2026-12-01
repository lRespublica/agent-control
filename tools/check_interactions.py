#!/usr/bin/env python3
"""Interaction checks on the live owner page in headless Firefox, and the screenshot set the advisor reviews (Rule 4).

Prints one line per check (PASS/FAIL with observed values); writes screenshots to /tmp/control/shots.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser import Browser  # noqa: E402

LIVE = "http://127.0.0.1:8765"
URL = "http://127.0.0.1:8766/"  # a frozen copy: one data moment for the whole screenshot set
SHOTS = Path("/tmp/control/shots")
FREEZE = Path("/tmp/control/freeze")


def freeze() -> object:
    """Serve the live page with one fixed /api/owner snapshot, so every screenshot shows the same data."""
    import functools
    import http.server
    import shutil
    import threading
    import urllib.request
    shutil.rmtree(FREEZE, ignore_errors=True)
    (FREEZE / "api").mkdir(parents=True)
    (FREEZE / "fonts").mkdir()
    (FREEZE / "index.html").write_bytes(urllib.request.urlopen(LIVE + "/").read())  # page with the snapshot embedded
    page = (FREEZE / "index.html").read_text()
    snap = page.split('id="data">', 1)[1].split("</script>", 1)[0].replace("<\\/", "</")
    (FREEZE / "api" / "owner").write_text(snap)  # the minute refresh returns the same moment
    for f in Path(__file__).resolve().parent.parent.joinpath("fonts").glob("*.woff2"):
        (FREEZE / "fonts" / f.name).write_bytes(f.read_bytes())
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

    handler = functools.partial(Quiet, directory=str(FREEZE))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8766), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

STATE = """
const sc = document.getElementById('scroller');
return {pph: +sc.dataset.pph, from: +sc.dataset.from, to: +sc.dataset.to, left: sc.scrollLeft,
        rows: document.querySelectorAll('#feed li').length, shown: (document.getElementById('shown') || {}).textContent || ''};
"""
WHEEL = """
const sc = document.getElementById('scroller'), r = sc.getBoundingClientRect();
sc.dispatchEvent(new WheelEvent('wheel', Object.assign({bubbles: true, cancelable: true,
  clientX: r.left + r.width / 2, clientY: r.top + r.height / 2}, arguments[0])));
"""
results: list[bool] = []


def check(name: str, ok: bool, detail: object) -> None:
    results.append(ok)
    print(("PASS" if ok else "FAIL") + f"  {name}: {json.dumps(detail, ensure_ascii=False)}")


def interactions(b: Browser) -> None:
    for sel, what in ((".mark:not(.cluster)", "одиночное событие"), (".mark.cluster", "группу событий")):
        b.go(URL + "?theme=light#day")
        s0 = b.js(STATE)
        clicked = b.js(f"const m = document.querySelector('#canvas {sel}'); if (m) m.click(); return !!m;")
        s1 = b.js(STATE)
        if clicked:
            check(f"нажатие на {what} не меняет масштаб", s1["pph"] == s0["pph"], {"масштаб": [s0["pph"], s1["pph"]]})
    b.go(URL + "?theme=light#day")
    b.js("document.getElementById('scroller').scrollLeft = 0;")
    s0 = b.js(STATE)
    b.js(WHEEL, {"deltaX": 300})
    s1 = b.js(STATE)
    check("горизонтальный жест сдвигает окно времени, масштаб тот же", s1["left"] != s0["left"] and s1["pph"] == s0["pph"],
          {"сдвиг": [s0["left"], s1["left"]], "масштаб": [s0["pph"], s1["pph"]]})
    s0 = b.js(STATE)
    b.js(WHEEL, {"deltaY": -200, "ctrlKey": True})
    s1 = b.js(STATE)
    check("сведение пальцев (колесо с Ctrl) меняет масштаб", s1["pph"] != s0["pph"], {"масштаб": [s0["pph"], s1["pph"]]})
    s0 = b.js(STATE)
    b.js(WHEEL, {"deltaY": 200})
    s1 = b.js(STATE)
    check("вертикальный жест ряд не трогает", s1["pph"] == s0["pph"] and s1["left"] == s0["left"],
          {"масштаб": [s0["pph"], s1["pph"]], "сдвиг": [s0["left"], s1["left"]]})
    b.go(URL + "?theme=light#day")  # the owner's point 4: a click opens the row in place, the list stays
    b.js("const m = document.querySelector('#canvas .mark.cluster'); if (m) m.click();")
    g0 = b.js("return {n: document.querySelectorAll('#caption .glist > li').length, "
              "pph: +document.getElementById('scroller').dataset.pph};")
    b.js("const r = document.querySelector('#caption .glist > li > button'); if (r) r.click();")
    g1 = b.js("return {n: document.querySelectorAll('#caption .glist > li').length, "
              "open: document.querySelectorAll('#caption .glist > li.open').length, "
              "pph: +document.getElementById('scroller').dataset.pph};")
    check("нажатие на строку под рядом раскрывает её на месте, список остаётся",
          g0["n"] > 1 and g1["n"] == g0["n"] and g1["open"] == 1 and g1["pph"] == g0["pph"],
          {"строк до": g0["n"], "строк после": g1["n"], "раскрыто": g1["open"], "масштаб": [g0["pph"], g1["pph"]]})
    b.go(URL + "?theme=light#day")
    all_rows = b.js(STATE)["rows"]
    b.go(URL + "?theme=light#day?who=alpha&kind=auto")
    f = b.js(STATE)
    check("фильтры по агенту и виду складываются", 0 < f["rows"] < all_rows and "alpha" in f["shown"],
          {"строк всего": all_rows, "строк с фильтром": f["rows"], "подпись": f["shown"].strip()[:80]})


def cli_shot(name: str, width: int, url: str) -> None:
    """Narrow shots: Marionette will not size a window below ~500 px; the command-line screenshot honours 400."""
    import shutil
    import subprocess
    import tempfile
    prof = tempfile.mkdtemp(prefix="ffs-", dir="/tmp/control")
    # overlay scrollbars take no width, so the page lays out in the full 400 px (review round 3)
    Path(prof, "user.js").write_text('user_pref("ui.useOverlayScrollbars", 1);\n'
                                     'user_pref("widget.gtk.overlay-scrollbars.enabled", true);\n')
    try:
        subprocess.run(["firefox", "--headless", "--no-remote", "--profile", prof, "--window-size", f"{width},3200",
                        "--screenshot", str(SHOTS / f"{name}.png"), url], timeout=90,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def shots(b: Browser) -> None:
    """Rule 4 set: both tab levels, 1280 and 400, both themes, need on/off, stale, opened events, a filter on.

    1280: whole page (Marionette, full=True). 400: the command-line screenshot, 3200 px tall.
    """
    plan = [("day-{t}-{w}", "#day", ""), ("day-{t}-{w}-ask", "#day", "demo=ask"), ("agents-{t}-{w}", "#agents", "")]
    for theme in ("light", "dark"):
        for name, hash_, extra in plan:
            url = f"{URL}?theme={theme}{'&' + extra if extra else ''}{hash_}"
            b.go(url)
            b.shot(str(SHOTS / (name.format(t=theme, w=1280) + ".png")), full=True)
    for theme in ("light", "dark"):  # no open request at all: nothing yellow anywhere
        b.go(URL + f"?theme={theme}&demo=calm#day")
        b.shot(str(SHOTS / f"day-{theme}-1280-calm.png"), full=True)
    b.go(URL + "?theme=dark&demo=stale#day")
    b.shot(str(SHOTS / "day-dark-1280-stale.png"), full=True)
    b.go(URL + "?theme=light#day?who=alpha&kind=auto")
    b.shot(str(SHOTS / "day-light-1280-filter.png"), full=True)
    for theme in ("dark", "light"):  # the owner's own view: three events opened in the feed
        b.go(URL + f"?theme={theme}#day")
        opened = b.js("const rs = [...document.querySelectorAll('#feed [aria-expanded=\"false\"]')].slice(0, 3);"
                      " rs.forEach(r => r.click()); const f = rs[0]; if (f) f.scrollIntoView({block: 'start'}); return rs.length;")
        b.shot(str(SHOTS / f"feed-{theme}-1280-three-open.png"), full=False)
        check(f"в ленте раскрыто три события ({theme})", opened == 3, {"раскрыто": opened})
    cli_shot("day-dark-400-calm", 400, URL + "?theme=dark&demo=calm#day")
    for theme in ("light", "dark"):
        for name, hash_, extra in plan:
            cli_shot(name.format(t=theme, w=400), 400, f"{URL}?theme={theme}{'&' + extra if extra else ''}{hash_}")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    for p in SHOTS.glob("*.png"):
        if not p.name.startswith("owner-"):  # keep the owner's own screenshots
            p.unlink()
    srv = freeze()
    try:
        with Browser(1280, 1100) as b:
            interactions(b)
            shots(b)
    finally:
        srv.shutdown()
    print(f"снимков: {len(list(SHOTS.glob('*.png')))} в {SHOTS}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
