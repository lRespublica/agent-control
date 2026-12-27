"""What spends the usage limits and the real time on tasks, from session logs and the counter.

A long collection: raw samples and per-task rows go to an append-only log, so they can be recounted another way later.
"""

from __future__ import annotations

from records import Json
from settings import S as SETTINGS, LimitCounter
import json
import os
import re
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, TypedDict

PROJECTS = Path(os.environ.get("CONTROL_PROJECTS", Path.home() / ".claude/projects"))
LOG = SETTINGS.usage_log
COUNTER_CMD: Final = SETTINGS.usage_cmd

# ASSUMPTION: how the kinds of tokens are added up. Taken from API prices (input 1); the counter's real weights are not
# known. Raw counts are always stored beside any weighted number.
WEIGHTS: Mapping[str, float] = {"input": 1.0, "read": 0.1, "write5m": 1.25, "write1h": 2.0, "output": 5.0}
KINDS = tuple(WEIGHTS)
# How much faster a model spends the common weekly limit than the baseline, from settings; a measurement, not a truth.
# Not a truth: recount with `ctl.py usage-factor`. A model not listed counts 1.
MODEL_FACTOR: Mapping[str, float] = SETTINGS.model_factors


class CounterEntry(TypedDict):
    window: str
    pct: int
    resets: str


def _week_window(name: str) -> str:
    return f"week ({name})"


def window(counter: LimitCounter) -> str:
    """The counter's own weekly line name: e.g. «week (Fable)», «week (all models)», «week (Gemini Models)»."""
    return _week_window(counter)


def week_pct(counters: Sequence[Mapping[str, object]], counter: LimitCounter) -> int | None:
    """The weekly percent of one counter from the counter's lines or a sample; None when it is not there."""
    pct = next((c.get("pct") for c in counters if c.get("window") == window(counter)), None)
    return pct if isinstance(pct, int) and not isinstance(pct, bool) else None


def primary_window(samples: Iterable[Mapping[str, object]], counter: LimitCounter = SETTINGS.limit_counter) -> str:
    """The common weekly window when samples carry «week (all models)», else the configured limit_counter's window."""
    common = window("all models")
    for s in samples:
        cs = s.get("counters")
        if isinstance(cs, list) and any(isinstance(c, dict) and c.get("window") == common for c in cs):
            return common
    return window(counter)
FABLE_SHARE = 0.5   # the plan's own Fable weekly limit is half the common one
WORK = timedelta(minutes=5)    # 98.6 % of pauses between a session's answers are shorter
IDLE = timedelta(minutes=60)   # the cache lives an hour: a longer pause is a cold wake-up


@dataclass(frozen=True)
class Answer:
    at: datetime
    model: str
    sid: str            # the session's log id
    sub: bool           # a helper's answer
    tokens: tuple[int, int, int, int, int]   # in the order of KINDS
    conv: str = ""      # the log file's stem: one conversation, its own cache


def weight(tokens: Sequence[int]) -> float:
    return sum(w * n for w, n in zip(WEIGHTS.values(), tokens))


def model_factor(model: str) -> float:
    return next((f for k, f in MODEL_FACTOR.items() if k in model), 1.0)


def cost(answers: Iterable[Answer]) -> float:
    """Weight against the common limit: kinds of tokens weighted, then each answer by its model's factor."""
    return sum(weight(a.tokens) * model_factor(a.model) for a in answers)


def cost_by_model(by_model: Mapping[str, Mapping[str, int]]) -> float:
    return sum(weight([t.get(k, 0) for k in KINDS]) * model_factor(m) for m, t in by_model.items())


@dataclass(frozen=True)
class Interval:
    """Between two neighbouring samples by time: both counters at each end and the raw spend by model in between."""
    start: datetime
    end: datetime
    before: Mapping[str, int]   # window -> pct
    after: Mapping[str, int]
    by_model: Mapping[str, tuple[int, ...]]


def _pcts(sample: Mapping[str, object]) -> dict[str, int]:
    cs = sample.get("counters")
    return {str(c["window"]): c["pct"] for c in (cs if isinstance(cs, list) else [])
            if isinstance(c, dict) and isinstance(c.get("pct"), int)}


def intervals(samples: Iterable[Mapping[str, object]], answers: Sequence[Answer]) -> list[Interval]:
    """Samples ordered by their time, not by line: one entered late sits where it was read; spend recounted from logs."""
    pts = sorted(((datetime.fromisoformat(str(s["at"])), _pcts(s)) for s in samples), key=lambda p: p[0])
    out = []
    for (t1, c1), (t2, c2) in zip(pts, pts[1:]):
        by: dict[str, list[int]] = {}
        for a in answers:
            if t1 < a.at <= t2:
                cur = by.setdefault(a.model, [0] * len(KINDS))
                for k, n in enumerate(a.tokens):
                    cur[k] += n
        out.append(Interval(t1, t2, c1, c2, {m: tuple(v) for m, v in by.items()}))
    return out


def measure_factor(ivs: Sequence[Interval]) -> tuple[float, int] | None:
    """Fable's factor: its own counter gives its share of the common one, the rest is the other models'.

    Summed over intervals where neither counter went back (a reset). Returns the factor and how many intervals it
    rests on, or None when the numbers cannot give one.
    """
    d_all = d_fab = w_fab = w_rest = 0.0
    n = 0
    for iv in ivs:
        pa, pb = iv.before.get(window("all models")), iv.after.get(window("all models"))
        fa, fb = iv.before.get(window("Fable")), iv.after.get(window("Fable"))
        if pa is None or pb is None or fa is None or fb is None or pb < pa or fb < fa:
            continue
        n += 1
        d_all, d_fab = d_all + pb - pa, d_fab + fb - fa
        for m, t in iv.by_model.items():
            if "fable" in m:
                w_fab += weight(t)
            else:
                w_rest += weight(t)
    common_fab = d_fab * FABLE_SHARE
    if not n or w_fab <= 0 or w_rest <= 0 or d_all - common_fab <= 0:
        return None
    return round((common_fab / w_fab) / ((d_all - common_fab) / w_rest), 2), n


def total(answers: Iterable[Answer]) -> tuple[int, ...]:
    out = [0] * len(KINDS)
    for a in answers:
        for i, n in enumerate(a.tokens):
            out[i] += n
    return tuple(out)


def read_answers(files: Iterable[Path], since: datetime, until: datetime | None = None) -> list[Answer]:
    """Every model answer in these logs inside the period: numbers, model and time only; nothing else is kept."""
    seen: dict[str, Answer] = {}
    for f in files:
        sub = "subagents" in f.parts
        sid = f.parts[f.parts.index("subagents") - 1] if sub else f.stem
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                m = r.get("message") if isinstance(r, dict) else None
                if r.get("type") != "assistant" or not isinstance(m, dict) or not isinstance(m.get("usage"), dict) \
                        or not m.get("id") or not isinstance(r.get("timestamp"), str):
                    continue
                at = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
                if at < since or (until is not None and at > until):
                    continue
                u, cc = m["usage"], m["usage"].get("cache_creation") or {}
                a = Answer(at, str(m.get("model") or "?"), sid, sub or bool(r.get("isSidechain")),
                           (int(u.get("input_tokens") or 0), int(u.get("cache_read_input_tokens") or 0),
                            int(cc.get("ephemeral_5m_input_tokens") or 0), int(cc.get("ephemeral_1h_input_tokens") or 0),
                            int(u.get("output_tokens") or 0)), f.stem)
                old = seen.get(m["id"])   # one answer is written once per content block: keep the fullest
                if old is None or a.tokens[4] > old.tokens[4]:
                    seen[m["id"]] = a
    return sorted(seen.values(), key=lambda a: a.at)


def recent_files(since: datetime) -> list[Path]:
    cut = since.timestamp() - 3600
    return [f for f in PROJECTS.rglob("*.jsonl") if f.stat().st_mtime >= cut] if PROJECTS.exists() else []


def session_files(sid: str) -> list[Path]:
    return [*PROJECTS.glob(f"*/{sid}.jsonl"), *PROJECTS.glob(f"*/{sid}/subagents/*.jsonl")]


def titled_files(name: str) -> list[Path]:
    """Logs whose last title is this name. UNRELIABLE: titles change and roles move between sessions."""
    out: list[Path] = []
    for f in PROJECTS.glob("*/*.jsonl"):
        last = None
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"custom-title"' in line[:40] and (m := re.search(r'"customTitle":"([^"]*)"', line)):
                    last = m.group(1)
        if last == name:
            out += session_files(f.stem)
    return out


def titles() -> dict[str, str]:
    """Log id -> its last title, for every session log. A label for reports only: titles change, roles move."""
    out: dict[str, str] = {}
    for f in PROJECTS.glob("*/*.jsonl"):
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"custom-title"' in line[:40] and (m := re.search(r'"customTitle":"([^"]*)"', line)):
                    out[f.stem] = m.group(1)
    return out


def bands(times: Sequence[datetime]) -> tuple[float, float, float]:
    """Minutes of work (pauses under 5 min), waiting (5–60) and idle (over an hour) between the first and last answer."""
    work = wait = idle = 0.0
    for a, b in zip(times, times[1:]):
        d = b - a
        if d < WORK:
            work += d.total_seconds() / 60
        elif d < IDLE:
            wait += d.total_seconds() / 60
        else:
            idle += d.total_seconds() / 60
    return round(work, 1), round(wait, 1), round(idle, 1)


_COUNTER = re.compile(r"Current ([^:\n]+): (\d+)% used(?: · resets ([^\n]+))?")


def _counter_entry(window_name: str, pct: int, resets: str = "") -> CounterEntry | None:
    name = window_name.strip()
    if not name or isinstance(pct, bool) or not (0 <= pct <= 100):
        return None
    return {"window": name, "pct": pct, "resets": resets.strip()}


def used_pct_from_remaining(remaining_fraction: float) -> int | None:
    """Convert agy's remaining quota fraction in [0.0, 1.0] into whole used percent in 0..100."""
    if isinstance(remaining_fraction, bool):
        return None
    rf = float(remaining_fraction)
    if not (0.0 <= rf <= 1.0):
        return None
    return round((1.0 - rf) * 100)


def _agy_window(bucket_window: str, group_name: str) -> str:
    w = bucket_window.strip()
    return _week_window(group_name) if w == "weekly" else f"{w} ({group_name})"


def _parse_agy_counters(doc: Mapping[str, Json]) -> list[CounterEntry]:
    status = doc.get("status")
    if status is not None and status != "SUCCESS":
        return []
    cmd = doc.get("command")
    if not isinstance(cmd, dict):
        return []
    cmd_name = cmd.get("name")
    if cmd_name is not None and cmd_name != "usage":
        return []
    data = cmd.get("data")
    if not isinstance(data, dict):
        return []
    groups = data.get("groups")
    if not isinstance(groups, list):
        return []
    out: list[CounterEntry] = []
    for group in groups:
        if not isinstance(group, dict):
            return []
        gname = group.get("name")
        buckets = group.get("buckets")
        if not isinstance(gname, str) or not gname.strip() or not isinstance(buckets, list):
            return []
        clean_group = gname.strip()
        for bucket in buckets:
            if not isinstance(bucket, dict):
                return []
            bwin = bucket.get("window")
            rf = bucket.get("remaining_fraction")
            reset_raw = bucket.get("reset_time")
            if not isinstance(bwin, str) or not bwin.strip() or not isinstance(rf, (int, float)):
                return []
            pct = used_pct_from_remaining(rf)
            if pct is None or (reset_raw is not None and not isinstance(reset_raw, str)):
                return []
            entry = _counter_entry(_agy_window(bwin, clean_group), pct, reset_raw or "")
            if entry is None:
                return []
            out.append(entry)
    return out


def _parse_text_counters(text: str) -> list[CounterEntry]:
    out: list[CounterEntry] = []
    for m in _COUNTER.finditer(text):
        entry = _counter_entry(m.group(1), int(m.group(2)), m.group(3) or "")
        if entry is not None:
            out.append(entry)
    return out


def parse_counter(text: str) -> list[CounterEntry]:
    """Parse counter readings from agy JSON, Claude Code JSON («result»), or plain «Current <window>: N% used» lines."""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            doc: Json = json.loads(stripped)
        except json.JSONDecodeError:
            doc = None
        if isinstance(doc, dict):
            if isinstance(doc.get("command"), dict):
                return _parse_agy_counters(doc)
            result = doc.get("result")
            if isinstance(result, str):
                return _parse_text_counters(result)
            return []
    return _parse_text_counters(text)


def _env_with_local_bin(env: Mapping[str, str], local_bin: Path) -> dict[str, str]:
    cur = env.get("PATH", "")
    entry = str(local_bin)
    parts = cur.split(os.pathsep) if cur else []
    if entry in parts:
        return dict(env)
    return {**env, "PATH": os.pathsep.join([entry, *parts]) if parts else entry}


def read_counter(cmd: str = COUNTER_CMD) -> list[CounterEntry]:
    run_env = _env_with_local_bin(os.environ, Path.home() / ".local" / "bin")
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=90,
                           cwd=os.environ.get("TMPDIR", "/tmp"), env=run_env, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    return parse_counter(r.stdout)


def append(record: Mapping[str, object]) -> None:
    """Append-only; an hourly copy goes to backups/ beside the state's."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    snap = LOG.parent / "backups" / f"usage-log-{datetime.now():%Y%m%d-%H}.jsonl"
    snap.parent.mkdir(exist_ok=True)
    snap.write_bytes(LOG.read_bytes())


def records(kind: str | None = None) -> list[dict[str, object]]:
    if not LOG.exists():
        return []
    out = [json.loads(x) for x in LOG.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in out if kind is None or r.get("kind") == kind]


def spent(answers: Sequence[Answer]) -> dict[str, object]:
    """Raw sums of a set of answers: by kind, by model, helpers apart; the weighted figure is derived, never alone."""
    by_model: dict[str, list[int]] = {}
    for a in answers:
        cur = by_model.setdefault(a.model, [0] * len(KINDS))
        for i, n in enumerate(a.tokens):
            cur[i] += n
    sub = [a for a in answers if a.sub]
    return {"answers": len(answers), "sub_answers": len(sub), "tokens": dict(zip(KINDS, total(answers))),
            "sub_tokens": dict(zip(KINDS, total(sub))), "by_model": {m: dict(zip(KINDS, v)) for m, v in by_model.items()}}


def pct_per_hour(samples: Sequence[Mapping[str, object]], window: str) -> float | None:
    """The counter's own speed between the last two samples where it grew: no weights involved."""
    pts: list[tuple[datetime, int]] = []
    for s in samples:
        cs = s.get("counters")
        for c in cs if isinstance(cs, list) else []:
            if isinstance(c, dict) and c.get("window") == window and isinstance(c.get("pct"), int):
                pts.append((datetime.fromisoformat(str(s["at"])), c["pct"]))
    for (t1, p1), (t2, p2) in zip(reversed(pts[:-1]), reversed(pts[1:])):
        if p2 > p1 and t2 > t1:
            return round((p2 - p1) / ((t2 - t1).total_seconds() / 3600), 1)
    return None


def page_line() -> dict[str, object] | None:
    """For the owner's one line: the last sample's counters and when it was taken. No speed, no threshold, no forecast."""
    samples = records("sample")
    if not samples:
        return None
    last = samples[-1]
    return {"at": last["at"], "counters": last.get("counters", [])}   # facts of the measurement only


def sample(now: datetime, counters: Sequence[Mapping[str, object]], source: str, note: str | None = None) -> dict[str, object]:
    """One measurement: the counters as read, and the raw spend from the logs since the previous sample (or 24 hours)."""
    prev = [datetime.fromisoformat(str(r["at"])) for r in records("sample") if datetime.fromisoformat(str(r["at"])) < now]
    since = max(prev) if prev else now - timedelta(hours=24)
    rec: dict[str, object] = {"kind": "sample", "at": now.isoformat(timespec="seconds"), "source": source,
                              "counters": list(counters), "since": since.isoformat(timespec="seconds"),
                              "spent": spent(read_answers(recent_files(since), since, now)), "weights": dict(WEIGHTS)}
    if note:
        rec["note"] = note
    append(rec)
    return rec
