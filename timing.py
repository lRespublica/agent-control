"""Agents' deadlines: what ran over, what lacks a cause, what a session said while its task ran. Pure."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import assert_never

from reconcile import GRACE, Heard
from state_model import WAITED_ON, Cause, Cut, Estimated, Finished, Own, Running, Task, Timing, Waited, WaitedOn, Waiting


WEEK = timedelta(days=7)         # what a session and the owner are shown totals for
WAIT_LONG = timedelta(minutes=60)   # an own wait open longer is said at the tick: most likely its end was forgotten
WINDOW = timedelta(minutes=120)   # a message's term is looked at in the ticks of the next two hours, then dropped


def minutes(d: timedelta) -> int:
    return round(d.total_seconds() / 60)


def actual(t: Task) -> timedelta | None:
    match t.phase:
        case Finished(started, ended) | Cut(started, ended, _) if started is not None:
            return ended - started
        case _:
            return None


def waited(t: Task, now: datetime) -> dict[WaitedOn, timedelta]:
    """What the task stood still for, and how long; an open wait counts up to now."""
    out: dict[WaitedOn, timedelta] = {}
    for w in t.waited:
        out[w.on] = out.get(w.on, timedelta()) + ((w.end or now) - w.start)
    return out


def _ended_waits(t: Task) -> timedelta:
    return sum((w.end - w.start for w in t.waited if w.end), timedelta())


def worked(t: Task) -> timedelta | None:
    """A finished task's own work: its length without the waits. The estimate is compared with this."""
    a = actual(t)
    return None if a is None else a - _ended_waits(t)


def times_off(estimate: int, fact: int) -> str:
    """How many times longer or shorter the work was, in words: «в 2,5 раза дольше», «в 2 раза быстрее»."""
    if fact < 1:
        return "меньше минуты"
    n = round(max(fact, estimate) / min(fact, estimate), 1)
    if n == 1:
        return "совпало"
    whole = n == int(n)
    word = "раз" if whole and (n % 10 in (0, 1, 5, 6, 7, 8, 9) or 11 <= n % 100 <= 14) else "раза"
    return f"в {int(n) if whole else str(n).replace('.', ',')} {word} {'дольше' if fact > estimate else 'быстрее'}"


def allowed(t: Task) -> int | None:
    """The minutes the task has now: the latest «still going» total, else the estimate."""
    if t.more:
        return t.more[-1].minutes
    return t.estimate.minutes if isinstance(t.estimate, Estimated) else None


def deadline(t: Task) -> datetime | None:
    """The start plus the allowed minutes. A session's own estimate also moves by its waits and stands still in one;
    a task the dispatcher set does not: a session's mark must not silence the check of his task."""
    m = allowed(t)
    if not isinstance(t.phase, Running) or not m:
        return None
    end = t.phase.started + timedelta(minutes=m)
    if not is_own(t):
        return end
    return None if open_wait(t) else end + _ended_waits(t)


def open_wait(t: Task) -> Waited | None:
    return t.waited[-1] if t.waited and t.waited[-1].end is None else None


def deviation(t: Task) -> timedelta | None:
    """Own work minus the estimate given before the start; only for finished tasks with an estimate."""
    a = worked(t)
    if a is None or not isinstance(t.phase, Finished) or not isinstance(t.estimate, Estimated):
        return None
    return a - timedelta(minutes=t.estimate.minutes)


def off(d: timedelta, estimate: int, threshold: float) -> bool:
    """The one rule of a miss: further from the estimate than this share of it, either way."""
    return abs(d) > timedelta(minutes=estimate * threshold)


def missed(t: Task, threshold: float) -> bool:
    d = deviation(t)
    return d is not None and isinstance(t.estimate, Estimated) and off(d, t.estimate.minutes, threshold)


def overrun(tasks: Sequence[Task], now: datetime) -> list[Task]:
    return [t for t in tasks if (dl := deadline(t)) is not None and now > dl]


def is_own(t: Task) -> bool:
    return isinstance(t.order, Own)


def not_started(tasks: Sequence[Task], now: datetime) -> list[Task]:
    """Set over 30 minutes ago and not started while its session runs nothing else: the start went unrecorded."""
    busy = {t.session for t in tasks if isinstance(t.phase, Running)}
    return [t for t in tasks if isinstance(t.phase, Waiting) and now - t.asked > GRACE and t.session not in busy]


def uncaused(tasks: Sequence[Task], threshold: float) -> list[Task]:
    return [t for t in tasks if missed(t, threshold) and not t.cause]


def unreviewed(tm: Timing, now: datetime) -> list[tuple[str, Task]]:
    """Sessions whose latest missed task ended over `review_after` ago with no review of their order since."""
    out = []
    for session in sorted({t.session for t in tm.tasks}):
        missed_ = [t for t in tm.tasks if t.session == session and missed(t, tm.threshold)]
        if not missed_:
            continue
        last = max(missed_, key=lambda t: t.phase.ended if isinstance(t.phase, Finished) else now)
        assert isinstance(last.phase, Finished)
        seen = [r.at for r in tm.reviews if r.session == session]
        if (not seen or max(seen) < last.phase.ended) and now - last.phase.ended > tm.review_after:
            out.append((session, last))
    return out


def unwritten(tasks: Sequence[Task], heard: Sequence[Heard], now: datetime) -> list[Heard]:
    """Messages that name a term while their session had no task open and wrote none within half an hour after."""
    def covered(h: Heard) -> bool:
        return any(t.session == h.who and min(t.asked, start(t) or t.asked) <= h.at + GRACE
                   and (not isinstance(t.phase, Finished | Cut) or t.phase.ended >= h.at) for t in tasks)
    return [h for h in heard if h.term and GRACE < now - h.at <= WINDOW and not covered(h)]


def start(t: Task) -> datetime | None:
    return None if isinstance(t.phase, Waiting) else t.phase.started


@dataclass(frozen=True)
class Total:
    """One session's finished work: counts and minutes, waits apart."""
    session: str
    n: int
    missed: int
    estimate: int
    fact: int
    waits: int


@dataclass(frozen=True)
class Line:
    """One row of the comparison, from a task or from the table kept by hand."""
    at: datetime
    id: str
    session: str
    what: str
    estimate: str
    fact: str
    waits: str
    minutes: tuple[int, int, int] | None   # estimate, own work, waits; None: not countable
    miss: bool
    cause: str


def waits_text(t: Task, now: datetime) -> str:
    return ", ".join(f"{WAITED_ON[k]} {minutes(d)}" for k, d in waited(t, now).items())


def lines(tm: Timing, now: datetime, since: datetime) -> list[Line]:
    """Everything with an estimate since then, newest first."""
    out: list[Line] = []
    for t in tm.tasks:
        if not isinstance(t.estimate, Estimated) or isinstance(t.phase, Waiting):
            continue
        end = now if isinstance(t.phase, Running) else t.phase.ended
        if end < since:
            continue
        est = f"{t.estimate.minutes}" + (f" → {t.more[-1].minutes}" if t.more else "")
        waits = sum(waited(t, now).values(), timedelta())
        match t.phase:
            case Running(started):
                fact, mins = f"идёт {minutes(now - started - waits)}", None
            case Finished(started, ended):
                own = minutes(ended - started - waits)
                fact, mins = str(own), (t.estimate.minutes, own, minutes(waits))
            case Cut():
                fact, mins = "снята", None
            case never:
                assert_never(never)
        out.append(Line(end, t.id, t.session, t.what, est, fact, waits_text(t, now), mins, missed(t, tm.threshold), t.cause or ""))
    for p in tm.past:
        if p.at >= since:
            m = p.minutes
            out.append(Line(p.at, "—", p.session, p.what, p.estimate, p.fact, "", (*m, 0) if m else None,
                            m is not None and off(timedelta(minutes=m[1] - m[0]), m[0], tm.threshold), p.cause or ""))
    return sorted(out, key=lambda x: x.at, reverse=True)


def totals(rows: Sequence[Line]) -> list[Total]:
    out = []
    for s in sorted({r.session for r in rows if r.minutes}):
        got = [(r.minutes, r.miss) for r in rows if r.session == s and r.minutes]
        out.append(Total(s, len(got), sum(m for _, m in got), *(sum(x[k] for x, _ in got) for k in range(3))))
    return out


def table(rows: Sequence[Line]) -> str:
    out = ["| Id | Сессия | Что | Оценка, мин | Своя работа, мин | Ожидание, мин | Во сколько раз | Причина |", "|---|---|---|---|---|---|---|---|"]
    out += ["| " + " | ".join(_cell(c) for c in (
        r.id, r.session, r.what, r.estimate, r.fact, r.waits,
        (times_off(*r.minutes[:2]) + (" ‼" if r.miss else "")) if r.minutes else "", r.cause)) + " |" for r in rows]
    out += ["", "| Итог по сессии | Закончено | Разошлось | Оценка, мин | Своя работа, мин | Ожидание, мин | Во сколько раз |", "|---|---|---|---|---|---|---|"]
    out += [f"| {t.session} | {t.n} | {t.missed} | {t.estimate} | {t.fact} | {t.waits} | {times_off(t.estimate, t.fact)} |" for t in totals(rows)]
    return "\n".join(out)


def recurring(tm: Timing, session: str | None = None) -> list[Cause]:
    """The reasons of one session or of all, the most frequent first, then the latest."""
    return sorted((c for c in tm.causes if session in (None, c.session)), key=lambda c: (-c.times, -c.last.timestamp()))


def reminder(tm: Timing, session: str, now: datetime) -> list[str]:
    """What the session is shown at its next estimate: how far it was off lately, and the reasons that come back."""
    out = [f"за неделю: оценено {t.estimate} мин, вышло {t.fact} своей работы ({times_off(t.estimate, t.fact)}) и {t.waits} ожидания"
           for t in totals(lines(tm, now, now - WEEK)) if t.session == session]
    return out + [f"причина {c.id}, раз: {c.times} — {c.text}" for c in recurring(tm, session)[:3]]


def checkin_due(t: Task, every: int) -> list[int]:
    """Steps after which a check-in is held: every `every`-th, and the one before the last."""
    n = len(t.steps)
    return [k for k in range(1, n) if k % every == 0 or k == n - 1]


def step_actual(t: Task, k: int) -> timedelta | None:
    """Step k's actual: from the previous step's end (or the task's start) to its own end."""
    done = t.steps[k - 1].done
    prev = t.steps[k - 2].done if k > 1 else (t.phase.started if isinstance(t.phase, (Running, Finished)) else None)
    return done - prev if done and prev else None


def no_checkin(tm: Timing, now: datetime) -> list[tuple[Task, int]]:
    """A step that wants a check-in ended over 30 minutes ago, and no check-in after it."""
    out = []
    for t in tm.tasks:
        held = {c.step for c in t.checkins}
        for k in checkin_due(t, tm.checkin_every):
            done = t.steps[k - 1].done
            if done and k not in held and now - done > GRACE:
                out.append((t, k))
    return out


def _cell(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ")


def _hm(t: datetime | None) -> str:
    return f"{t.astimezone():%d.%m %H:%M}" if t else ""


def _signed(m: int) -> str:
    return f"+{m}" if m > 0 else f"−{-m}" if m < 0 else "0"


def row(t: Task, threshold: float, now: datetime) -> list[str]:
    est = f"{t.estimate.minutes} мин" if isinstance(t.estimate, Estimated) else "не спрошено"
    if t.more:
        est += f", продлено до {t.more[-1].minutes}"
    match t.phase:
        case Waiting():
            start, end, fact = "", "", "не начата"
        case Running(started):
            start, end, fact = _hm(started), "", f"идёт {minutes(now - started)} мин"
        case Finished(started, ended):
            start, end, fact = _hm(started), _hm(ended), f"{minutes(ended - started)} мин"
            if t.waited:
                fact += f", из них ожидание: {waits_text(t, now)}"
        case Cut(started, ended, why):
            start, end, fact = _hm(started), _hm(ended), f"сорвано: {why}"
    d = deviation(t)
    dev = ""
    if d is not None and isinstance(t.estimate, Estimated):
        dev = f"{_signed(minutes(d))} мин" + (" — разошлось" if missed(t, threshold) else "")
    return [t.id, t.session, t.what, est, start, end, fact, dev, t.cause or ""]


def render(tm: Timing, now: datetime) -> str:
    """The tracker as Markdown: an export of the tool, never edited by hand."""
    out = ["# Трекер сроков: оценка агента против факта", "",
           f"Выгрузка из инструмента учёта (ctl.py) на {now:%d.%m %H:%M}; пишется сама, руками не править. "
           f"Разошлось — больше {round(tm.threshold * 100)} % оценки в любую сторону. Начало и конец — по часам хоста.",
           "", "## Задачи", "", "| Id | Сессия | Задача | Оценка | Начало | Конец | Факт | Расхождение | Причина |",
           "|---|---|---|---|---|---|---|---|---|"]
    out += ["| " + " | ".join(_cell(c) for c in row(t, tm.threshold, now)) + " |"
            for t in sorted(tm.tasks, key=lambda t: t.asked)]
    out += ["", "## Причины расхождений (предъявлять при следующей оценке)", "",
            "| Id | Сессия | Причина | Сколько раз | Последний раз |", "|---|---|---|---|---|"]
    out += [f"| {c.id} | {c.session} | {_cell(c.text)} | {c.times} | {c.last.astimezone():%d.%m} |" for c in tm.causes]
    out += ["", "## Мерки сессий (по фактам; предъявлять вместе с причинами)", "", "| Сессия | Работа | Мерка |",
            "|---|---|---|"]
    out += [f"| {m.session} | {_cell(m.work)} | {_cell(m.measure)} |" for m in tm.measures]
    return "\n".join(out) + "\n"
