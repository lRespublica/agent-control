"""What spends the usage limits and the real time on tasks, from session logs and the counter.

A long collection: raw samples and per-task rows go to an append-only log, so they can be recounted another way later.
"""

from __future__ import annotations

from settings import S as SETTINGS, LimitCounter
import json
import os
import re
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

PROJECTS = Path(os.environ.get("CONTROL_PROJECTS", Path.home() / ".claude/projects"))
LOG = SETTINGS.usage_log
COUNTER_CMD = os.environ.get("CONTROL_USAGE_CMD", 'claude -p "/usage" --output-format json')

# ASSUMPTION: how the kinds of tokens are added up. Taken from API prices (input 1); the counter's real weights are not
# known. Raw counts are always stored beside any weighted number.
WEIGHTS: Mapping[str, float] = {"input": 1.0, "read": 0.1, "write5m": 1.25, "write1h": 2.0, "output": 5.0}
KINDS = tuple(WEIGHTS)
# How much faster a model spends the common weekly limit than the baseline, from settings; a measurement, not a truth.
# Not a truth: recount with `ctl.py usage-factor`. A model not listed counts 1.
MODEL_FACTOR: Mapping[str, float] = SETTINGS.model_factors
def window(counter: LimitCounter) -> str:
    """The counter's own line name: «Current week (Fable)» is read as «week (Fable)»."""
    return f"week ({counter})"


def week_pct(counters: Sequence[Mapping[str, object]], counter: LimitCounter) -> int | None:
    """The weekly percent of one counter from the counter's lines or a sample; None when it is not there."""
    pct = next((c.get("pct") for c in counters if c.get("window") == window(counter)), None)
    return pct if isinstance(pct, int) else None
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


def parse_counter(text: str) -> list[dict[str, object]]:
    """Every «Current <window>: N% used · resets …» line the counter prints, whatever windows it has today."""
    return [{"window": m.group(1).strip(), "pct": int(m.group(2)), "resets": (m.group(3) or "").strip()}
            for m in _COUNTER.finditer(text)]


def read_counter() -> list[dict[str, object]]:
    r = subprocess.run(COUNTER_CMD, shell=True, capture_output=True, text=True, timeout=90, cwd=os.environ.get("TMPDIR", "/tmp"))
    try:
        text = str(json.loads(r.stdout)["result"])
    except (json.JSONDecodeError, KeyError, TypeError):
        text = r.stdout
    return parse_counter(text)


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
