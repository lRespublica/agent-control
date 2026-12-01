"""Agents' deadlines: what ran over, what lacks a cause, what a session said while its task ran. Pure."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from reconcile import GRACE, Heard
from state_model import Cut, Estimated, Finished, Running, Task, Timing, Waiting


def minutes(d: timedelta) -> int:
    return round(d.total_seconds() / 60)


def actual(t: Task) -> timedelta | None:
    match t.phase:
        case Finished(started, ended) | Cut(started, ended, _) if started is not None:
            return ended - started
        case _:
            return None


def allowed(t: Task) -> int | None:
    """The minutes the task has now: the latest «still going» total, else the estimate."""
    if t.more:
        return t.more[-1].minutes
    return t.estimate.minutes if isinstance(t.estimate, Estimated) else None


def deadline(t: Task) -> datetime | None:
    m = allowed(t)
    return t.phase.started + timedelta(minutes=m) if isinstance(t.phase, Running) and m else None


def deviation(t: Task) -> timedelta | None:
    """Actual minus the estimate given before the start; only for finished tasks with an estimate."""
    a = actual(t)
    if a is None or not isinstance(t.phase, Finished) or not isinstance(t.estimate, Estimated):
        return None
    return a - timedelta(minutes=t.estimate.minutes)


def missed(t: Task, threshold: float) -> bool:
    d = deviation(t)
    return d is not None and isinstance(t.estimate, Estimated) and abs(d) > timedelta(minutes=t.estimate.minutes * threshold)


def overrun(tasks: Sequence[Task], now: datetime) -> list[Task]:
    return [t for t in tasks if (dl := deadline(t)) is not None and now > dl]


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


def unheard(heard: Sequence[Heard], tm: Timing) -> list[Heard]:
    """Every message a session sends needs its own mark: a task touch does not answer it."""
    done = {m.id for m in tm.marks}
    return [h for h in heard if h.id not in done]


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
        case Cut(started, ended, why):
            start, end, fact = _hm(started), _hm(ended), f"сорвано: {why}"
    d = deviation(t)
    dev = ""
    if d is not None and isinstance(t.estimate, Estimated):
        dev = f"{_signed(minutes(d))} мин" + (" — разошлось" if missed(t, threshold) else "")
    return [t.id, t.session, t.what, est, start, end, fact, dev, t.cause or ""]


def render(tm: Timing, now: datetime) -> str:
    """The tracker as Markdown: an export of the tool, never edited by hand."""
    cell = lambda s: s.replace("|", "/").replace("\n", " ")  # noqa: E731
    out = ["# Трекер сроков: оценка агента против факта", "",
           f"Выгрузка из инструмента учёта (ctl.py) на {now:%d.%m %H:%M}; пишется сама, руками не править. "
           f"Разошлось — больше {round(tm.threshold * 100)} % оценки в любую сторону. Начало и конец — по часам хоста.",
           "", "## Задачи", "", "| Id | Сессия | Задача | Оценка | Начало | Конец | Факт | Расхождение | Причина |",
           "|---|---|---|---|---|---|---|---|---|"]
    out += ["| " + " | ".join(cell(c) for c in row(t, tm.threshold, now)) + " |"
            for t in sorted(tm.tasks, key=lambda t: t.asked)]
    out += ["", "## Причины расхождений (предъявлять при следующей оценке)", "",
            "| Id | Сессия | Причина | Сколько раз | Последний раз |", "|---|---|---|---|---|"]
    out += [f"| {c.id} | {c.session} | {cell(c.text)} | {c.times} | {c.last.astimezone():%d.%m} |" for c in tm.causes]
    out += ["", "## Мерки сессий (по фактам; предъявлять вместе с причинами)", "", "| Сессия | Работа | Мерка |",
            "|---|---|---|"]
    out += [f"| {m.session} | {cell(m.work)} | {cell(m.measure)} |" for m in tm.measures]
    return "\n".join(out) + "\n"
