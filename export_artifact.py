#!/usr/bin/env python3
"""Build the published copy: page + view.json snapshot, refusing anything secret- or person-shaped."""

from __future__ import annotations

from settings import S as SETTINGS
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

import ctl
import records
import secret_scan

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("CONTROL_EXPORT_DIR", "/tmp/control/artifact"))
OWNER_URL = os.environ.get("CONTROL_OWNER_URL", "http://127.0.0.1:8765/api/owner")
PUBLISHED = SETTINGS.published_dir   # what the last publish carried
SERVICE_HINT = "systemctl --user start control.service"
HOME = re.compile(r"/home/\w+|/Users/\w+")
PERSONAL = re.compile(HOME.pattern + r"|[\w.+-]+@[\w-]+\.[\w.]+")


def _shorten(x: records.Json) -> records.Json:
    if isinstance(x, str):
        return HOME.sub("~", x)
    if isinstance(x, list):
        return [_shorten(v) for v in x]
    if isinstance(x, dict):
        return {k: _shorten(v) for k, v in x.items()}
    return x


def sanitize(owner: dict[str, records.Json]) -> dict[str, records.Json]:
    """Pure: a home folder quoted in any text (the owner's own words too) becomes «~»; anything else is refused later."""
    return {k: _shorten(v) for k, v in owner.items()}


def problems(text: str) -> list[str]:
    return secret_scan.hits(text) + [m.group(0)[:12] + "…" for m in PERSONAL.finditer(text)]


def page() -> str:
    """The owner page as an artifact: fonts as data: URIs, no data inside (it reads owner.json beside it at once)."""
    import base64
    src = (HERE / "index.html").read_text()
    h, b = re.search(r"<head>(.*?)</head>", src, re.S), re.search(r"<body>(.*)</body>", src, re.S)
    if h is None or b is None:
        raise ValueError("index.html без <head> или <body>: шаблон сломан")
    head = re.sub(r"<meta[^>]*>\s*", "", h.group(1))  # the artifact wraps the page in its own skeleton
    body = b.group(1)

    def font(m: re.Match[str]) -> str:
        b64 = base64.b64encode((HERE / "fonts" / m.group(1)).read_bytes()).decode()
        return f'url("data:font/woff2;base64,{b64}")'

    head = re.sub(r'url\("/fonts/([A-Za-z-]+\.woff2)"\)', font, head)
    head = re.sub(r',\s*url\("\.\./\.\./\.\./control/fonts/[^"]+"\)\s*format\("woff2"\)', "", head)
    body = body.replace("fetch('/api/owner'", "fetch('owner.json'", 1)
    return head.strip() + "\n" + body.strip()


def fetch_owner(tries: int = int(os.environ.get("CONTROL_OWNER_TRIES", "15"))) -> dict[str, records.Json]:
    """The service restarts itself when its code changes (503, then up in ~10 s): wait for it instead of failing."""
    import time
    for n in range(tries):
        try:
            data: records.Json = json.load(urllib.request.urlopen(OWNER_URL, timeout=10))
            if not isinstance(data, dict):
                raise ValueError(f"{OWNER_URL}: ответ не объект JSON")
            return data
        except (urllib.error.URLError, ConnectionError) as e:
            if n == tries - 1:
                raise
            print(f"служба не отвечает ({e}); жду", file=sys.stderr)
            time.sleep(2)
    raise AssertionError("unreachable")


def under_old_look(owner: dict[str, records.Json]) -> dict[str, records.Json]:
    """The published look has no «О чём» line: until the new one is accepted, the owner's words carry it in their text."""
    ev = owner.get("events")
    return {**owner, "events": [_words_with_about(e) for e in ev]} if isinstance(ev, list) else owner


def _words_with_about(e: records.Json) -> records.Json:
    if isinstance(e, dict) and (about := e.get("about")):
        return {**e, "x": f"«{e.get('x')}» — {about}"}
    return e


def looked_now(owner: dict[str, records.Json], loose: Sequence[str], now: datetime) -> dict[str, records.Json]:
    """The owner's matters were checked for this publish; what else is not reconciled goes to him by name."""
    ck = owner.get("checked")
    promised = ck.get("next_by") if isinstance(ck, dict) else None
    if not isinstance(ck, dict) or not isinstance(promised, int):
        raise ctl.Refused("служба страницы не отдала время проверки: её данные не сходятся с записями")
    ms = int(now.timestamp() * 1000)
    hour_on = ms + int(timedelta(hours=1).total_seconds() * 1000)
    seen: dict[str, records.Json] = {**ck, "at": ms, "next_by": max(promised, hour_on)}
    return {**owner, "checked": seen, **({"loose": list(loose)} if loose else {})}


def published_page(out: Path) -> str | None:
    """The page as last published: the copy kept at --published, or the export folder's while it still matches."""
    want = PUBLISHED / "template.sha"
    if not want.exists():
        return None
    for f in (PUBLISHED / "index.html", out / "index.html"):
        if f.exists() and hashlib.sha256(f.read_bytes()).hexdigest()[:16] == want.read_text().strip():
            return f.read_text()
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Выгрузить страницу владельца для артефакта")
    ap.add_argument("--out", type=Path, default=OUT, help=f"папка выгрузки; по умолчанию {OUT}")
    ap.add_argument("--published", action="store_true", help="публикация прошла: запомнить выгруженное как опубликованное")
    args = ap.parse_args(argv)
    out: Path = args.out
    if args.published:
        PUBLISHED.mkdir(parents=True, exist_ok=True)
        for f in ("records.txt", "template.sha", "index.html"):
            (PUBLISHED / f).write_bytes((out / f).read_bytes())
        print(f"ok: опубликованное запомнено ({PUBLISHED})")
        return 0
    try:  # the page may not be published while the dispatcher's own decisions are unaccounted for
        st = json.loads(ctl.STATE.read_text())
        loose = ctl.before_publish(st)
        hold = ctl.page_unaccepted(st)   # a new look nobody accepted yet: the data goes out under the published one
        old_page = published_page(out) if hold else None
        if hold and old_page is None:
            raise ctl.Refused(f"{hold}; опубликованного шаблона рядом нет — выгружать не подо что")
    except ctl.Refused as e:
        print(f"ОТКАЗ: {e}", file=sys.stderr)
        return 2
    try:   # a sample of the counters at every publication (collect over a long time)
        import usage
        counters = usage.read_counter()
        if counters:
            usage.sample(datetime.now().astimezone(), counters, "counter", "при публикации")
    except Exception as e:  # noqa: BLE001 - the publication must not fail on a measurement
        print(f"замер расхода не записан: {e}", file=sys.stderr)
    try:
        owner = fetch_owner()
    except OSError:   # URLError and a dropped connection: the page service is down, not a bug in the export
        print(f"ОТКАЗ: служба страницы не отвечает — {SERVICE_HINT}", file=sys.stderr)
        return 2
    if hold:
        owner = under_old_look(owner)
    try:
        owner = sanitize(looked_now(owner, loose, datetime.now().astimezone()))
    except ctl.Refused as e:
        print(f"ОТКАЗ: {e}", file=sys.stderr)
        return 2
    ls = records.lines(owner)
    if records.rebuild(ls) != owner:
        print("ОТКАЗ: записи сводки не покрывают данные страницы", file=sys.stderr)
        return 2
    data = json.dumps(records.rebuild(ls), ensure_ascii=False)   # owner.json is built from the very lines summarised
    bad = problems(data)
    if bad:
        print("ОТКАЗ: в снимке похожее на ключ или личные данные: " + ", ".join(bad), file=sys.stderr)
        return 2
    html = old_page if old_page is not None else page()
    prev = (PUBLISHED / "records.txt").read_text().splitlines() if (PUBLISHED / "records.txt").exists() else []
    delta = records.changes(prev, ls)
    if not records.covers(prev, delta, ls):
        print("ОТКАЗ: сводка изменений не покрывает новые данные", file=sys.stderr)
        return 2
    ch = records.render(delta)
    sha = hashlib.sha256(html.encode()).hexdigest()[:16]
    same = (PUBLISHED / "template.sha").exists() and (PUBLISHED / "template.sha").read_text().strip() == sha
    out.mkdir(parents=True, exist_ok=True)
    (out / "owner.json").write_text(data)
    (out / "index.html").write_text(html)
    (out / "records.txt").write_text("\n".join(ls) + "\n")
    (out / "template.sha").write_text(sha + "\n")
    (out / "changes.txt").write_text("\n".join(ch) + "\n")
    n = {c: sum(x.startswith(c) for x in ch) for c in "+~−="}
    print(f"ok: {out}; прочти {out}/changes.txt — {len(ch)} строк (+{n['+']} ~{n['~']} −{n['−']} ={n['=']})"
          + ("" if prev else ", первая сводка: весь файл"))
    print(f"шаблон ждёт приёмки вида: index.html — прежний опубликованный, не читать ({hold})" if hold
          else "шаблон тот же: index.html не читать, он побайтно прежний" if same
          else f"шаблон новый: прочти и {out}/index.html ({len(html)} байт)")
    print(f"после публикации: python3 {HERE}/export_artifact.py --published --out {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
