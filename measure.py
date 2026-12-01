"""Day measures for comparing ways of working (interaction model, longitudinal). Pure, numbers only."""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from usage import Answer, cost

Source = Literal["session", "owner", "timer"]
SOURCES: Mapping[Source, str] = {"session": "от сессий", "owner": "от владельца", "timer": "от таймеров"}
# Pause before an answer, minutes: the main cache lives an hour, a helper's five minutes.
MAIN_BUCKETS: tuple[tuple[str, float], ...] = (("<5", 5), ("5–58", 58), ("58–62", 62), (">62", float("inf")))
SUB_BUCKETS: tuple[tuple[str, float], ...] = (("<5", 5), ("≥5", float("inf")))


@dataclass(frozen=True)
class Wake:
    at: datetime
    src: Source


def wakeups(lines: Iterable[str]) -> list[Wake]:
    """Turns the dispatcher started: a session's message, the owner's words, or a timer, notice or scheduled prompt."""
    out: list[Wake] = []
    seen: set[str] = set()      # a resumed session's file repeats records: each counts once
    for line in lines:
        if '"user"' not in line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(r, dict) or r.get("type") != "user" or not isinstance(r.get("timestamp"), str):
            continue
        key = str(r.get("uuid") or line)
        if key in seen:
            continue
        seen.add(key)
        content = (r.get("message") or {}).get("content")
        kind = (r.get("origin") or {}).get("kind")
        src: Source | None
        if kind == "peer":
            src = "session"
        elif kind == "human":
            src = "owner"
        elif kind == "task-notification" or (kind is None and r.get("isMeta") and isinstance(content, str)):
            src = "timer"
        else:
            src = None      # a tool result, or a command's expanded text following the owner's own line
        if src:
            out.append(Wake(datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")), src))
    return sorted(out, key=lambda w: w.at)


def pauses(answers: Sequence[Answer], buckets: Sequence[tuple[str, float]]) -> dict[str, tuple[int, float]]:
    """Count and weight of answers by the pause before them in their own conversation; the first has no pause."""
    out: dict[str, tuple[int, float]] = {"первый": (0, 0.0)} | {name: (0, 0.0) for name, _ in buckets}
    last: dict[str, datetime] = {}
    for a in sorted(answers, key=lambda a: a.at):
        prev = last.get(a.conv)
        last[a.conv] = a.at
        key = "первый" if prev is None else next(n for n, top in buckets if (a.at - prev) / timedelta(minutes=1) < top)
        n, w = out[key]
        out[key] = (n + 1, w + cost([a]))
    return out


def answer_minutes(blocking: Sequence[tuple[datetime, str]], sent: Sequence[tuple[datetime, str]]) -> list[float]:
    """From each blocking message to the dispatcher's first message to that session after it; unanswered ones are left out."""
    out = []
    for at, who in blocking:
        first = min((t for t, to in sent if to == who and t >= at), default=None)
        if first is not None:
            out.append(round((first - at) / timedelta(minutes=1), 1))
    return out


def median_max(xs: Sequence[float]) -> tuple[float, float] | None:
    return (statistics.median(xs), max(xs)) if xs else None


def growth(points: Sequence[tuple[datetime, int]]) -> int | None:
    """How much a counter grew over the points in time order; a drop is a reset and adds nothing."""
    pts = sorted(points)
    return sum(max(0, b - a) for (_, a), (_, b) in zip(pts, pts[1:])) if len(pts) >= 2 else None
