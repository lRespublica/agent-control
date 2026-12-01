#!/usr/bin/env python3
"""The owner's page: http://127.0.0.1:8765. Serves index.html and /api/owner; a thread checks network
reachability, the only outside fact the page shows."""

from __future__ import annotations

from settings import S as SETTINGS
import json
import logging
import os
import subprocess
import threading
from dataclasses import asdict
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

import secret_scan
import sources as src
import owner_data
import usage
from state_model import ParseError, parse_state

HERE = Path(__file__).resolve().parent
STATE = SETTINGS.state
PORT = 8765
INTERVALS = {"network": 60}  # source → seconds between polls
LOG_DIR = Path("/tmp/control")

facts: dict[str, dict[str, object]] = {}
outages_now: list[dict[str, str]] = []   # the page's «network down» list, typed; set with the network fact
lock = threading.Lock()
log = logging.getLogger("control")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sh(*cmd: str, timeout: int = 30) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd="/tmp")
    if r.returncode != 0:
        raise src.SourceError(f"{cmd[0]}: код {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def put(name: str, fn: Callable[[], object]) -> None:
    try:
        entry: dict[str, object] = {"at": now_iso(), "value": fn()}
    except Exception as e:  # process boundary: any source failure becomes a marked fact, never a crash
        log.warning("%s: %s", name, e)
        msg = str(e)[:300]
        entry = {"at": now_iso(), "error": "текст ошибки скрыт: похож на ключ" if secret_scan.hits(msg) else msg}
        with lock:
            old = facts.get(name)
        if old and "value" in old:  # keep last good value with its own age
            entry["value"], entry["value_at"] = old["value"], old.get("value_at", old["at"])
    with lock:
        facts[name] = entry


NET_HOSTS = ("https://api.github.com", "https://api.anthropic.com")
NET_FILE = LOG_DIR / "net-state.json"  # survives a service restart, not a reboot
net: src.NetState | None = None


def probe(url: str) -> src.Probe:
    """Reachability only: any HTTP answer counts; no data sent, generic client name."""
    import urllib.error
    import urllib.request
    host = url.split("//", 1)[1]
    t = time.monotonic()
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "reachability-check"})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            status: int | None = r.status
        err = None
    except urllib.error.HTTPError as e:
        status, err = e.code, None
    except (OSError, ValueError) as e:
        status, err = None, type(e).__name__
    return src.Probe(host, status, round(time.monotonic() - t, 2), err)


def collect_network() -> object:
    global net
    if net is None:
        try:
            d = json.loads(NET_FILE.read_text())
            net = src.NetState(d["fingerprint"], tuple(map(tuple, d["fails"])), tuple(map(tuple, d["first_fail"])),
                               tuple(d["changes"]))
        except (OSError, ValueError, KeyError, TypeError):
            net = None
    fp = src.parse_route(sh("ip", "route", "show", "default"))
    probes = [probe(u) for u in NET_HOSTS]
    net = src.net_step(net, fp, probes, datetime.now().astimezone())
    NET_FILE.write_text(json.dumps(asdict(net)))
    down = [{"host": h, "since": t} for h, t in src.outages(net)]
    with lock:
        outages_now[:] = down
    return {"route": "есть" if fp else "нет маршрута по умолчанию",
            "probes": [asdict(p) for p in probes],
            "outages": down,
            "changes": list(net.changes)}


TASKS: dict[str, Callable[[], object]] = {"network": collect_network}


def collector() -> None:
    last: dict[str, float] = {}
    while True:
        t = time.monotonic()
        for name, fn in TASKS.items():
            if t - last.get(name, -1e9) >= INTERVALS[name]:
                last[name] = t
                put(name, fn)
        time.sleep(15)


FONTS = {f"IBMPlex{n}.woff2" for n in ("Sans-Light", "Sans-Regular", "Sans-SemiBold", "Mono-Regular")}
OWNER_CSS = "owner-carbon.css"  # the owner chose IBM Carbon


def owner_json() -> dict[str, object]:
    st = parse_state(json.loads(STATE.read_text()))
    records_at = datetime.fromtimestamp(STATE.stat().st_mtime).astimezone()
    with lock:
        down = list(outages_now)
    # «Впереди» was removed by the owner; ahead stays [] until the page stops reading it
    return owner_data.build(st, datetime.now().astimezone(), records_at, (), down, usage.page_line())


CODE_AT_START = max(p.stat().st_mtime for p in HERE.glob("*.py"))


class Handler(BaseHTTPRequestHandler):
    def fail(self, code: int, text: str) -> None:
        """An error with its text in the body: the status line is latin-1 only, Russian there crashed the reply."""
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.partition("?")[0]
        if code_changed(CODE_AT_START, [p.stat().st_mtime for p in HERE.glob("*.py")]):
            self.fail(503, "служба перезапускается: её код изменился после запуска")
            logging.warning("code changed since start; exiting so systemd restarts with the new code")
            threading.Timer(0.2, os._exit, (3,)).start()  # Restart=on-failure brings it back in 10 s
            return
        if path == "/":
            try:
                data = json.dumps(owner_json(), ensure_ascii=False).replace("</", "<\\/")
            except (OSError, ValueError, ParseError):
                data = "null"  # the page fetches, fails, and says "don't know"
            page = (HERE / "index.html").read_text().replace('id="data">null</script>', f'id="data">{data}</script>', 1)
            body, ctype = page.encode(), "text/html; charset=utf-8"
        elif path == "/owner.css":
            try:
                body, ctype = (HERE / OWNER_CSS).read_bytes(), "text/css; charset=utf-8"
            except (OSError, ValueError) as e:
                self.fail(500, str(e))
                return
        elif path == "/api/owner":
            try:
                body, ctype = json.dumps(owner_json(), ensure_ascii=False).encode(), "application/json; charset=utf-8"
            except (OSError, ValueError, ParseError) as e:
                self.fail(503, f"записи диспетчера не читаются: {e}")
                return
        elif path.startswith("/fonts/") and path[7:] in FONTS:
            body, ctype = (HERE / "fonts" / path[7:]).read_bytes(), "font/woff2"
        else:
            self.fail(404, "нет такой страницы")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                    "script-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def code_changed(started: float, mtimes: list[float]) -> bool:
    """True when a module changed after the service started: it would parse new state with old rules."""
    return max(mtimes, default=0.0) > started


def main() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "collector.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)  # second start fails here: port taken
    threading.Thread(target=collector, daemon=True).start()
    log.info("listening on 127.0.0.1:%d", PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
