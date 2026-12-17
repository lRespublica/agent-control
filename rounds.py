"""Rounds of random questions: how many sessions were asked, which questions give findings. Pure."""

from __future__ import annotations

import random

import difflib
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from state_model import Cut, Draw, Finished, Rounds, Running, State, Waiting

DRAW_OPEN_MAX = timedelta(minutes=45)
RECENT = timedelta(hours=1)   # a task that started, ended or closed a step this recently still counts as work


def to_ask(st: State, now: datetime, wrote: Iterable[tuple[str, datetime]] = ()) -> list[str]:
    """Every session with a card and an open task, a task that moved, or a message to the dispatcher within the last hour."""
    names = {s.name for s in st.sessions}
    who: set[str] = {n for n, at in wrote if timedelta(0) <= now - at <= RECENT}
    for t in st.timing.tasks if st.timing else ():
        match t.phase:
            case Waiting() | Running():
                moved = [now]
            case Finished(started=a, ended=b):
                moved = [a, b]
            case Cut(started=a, ended=b):
                moved = [b] + ([a] if a else [])
        moved += [x.done for x in t.steps if x.done]
        if any(now - m <= RECENT for m in moved):
            who.add(t.session)
    return sorted(who & names)


def asked(r: Rounds) -> int:
    """Sessions asked, running total: a session counts once in each round it was asked in."""
    return sum(len(x.sessions) for x in r.items)


def due(r: Rounds) -> bool:
    return asked(r) >= r.goal and r.result is None


def per_question(r: Rounds) -> dict[str, tuple[int, int]]:
    """Question id -> (times asked, times it gave a finding)."""
    out: dict[str, tuple[int, int]] = {}
    for x in r.items:
        for q in x.questions:
            a, f = out.get(q, (0, 0))
            out[q] = (a + len(x.sessions), f + (1 if q in x.found_on else 0))
    return out


def summary(r: Rounds) -> dict[str, object]:
    answers = sum(x.findings + x.empty for x in r.items)
    findings = sum(x.findings for x in r.items)
    return {"rounds": len(r.items), "asked": asked(r), "goal": r.goal, "findings": findings,
            "actions": sum(x.actions for x in r.items), "answers": answers,
            "share": round(100 * findings / answers) if answers else 0, "result": r.result[1] if r.result else "",
            **(_then(r, r.result[0]) if r.result else {})}


def _then(r: Rounds, at: datetime) -> dict[str, object]:
    """The counts when the result was written: the page shows them beside the result's words, not today's."""
    old = Rounds(tuple(x for x in r.items if x.at <= at), r.goal)
    s = summary(old)
    return {"result_at": int(at.timestamp() * 1000),
            "then": {"rounds": s["rounds"], "asked": s["asked"], "answers": s["answers"]}}


def render(r: Rounds) -> str:
    s = summary(r)
    out = [f"Кругов: {s['rounds']}; спрошено сессий: {s['asked']} из {s['goal']}; ответов с находкой: {s['findings']} из "
           f"{s['answers']} ({s['share']} %); действий: {s['actions']}"]
    out += [f"  {q}: задан {a} раз, находок {f}" for q, (a, f) in sorted(per_question(r).items(), key=lambda kv: -kv[1][1])]
    out.append(f"Итог: {r.result[1]}" if r.result else ("Пора подвести итог: ctl.py round-result --text …" if due(r) else "Итог ещё не подводится."))
    return "\n".join(out)


def not_asked(r: Rounds, d: Draw) -> list[str]:
    """Sessions of the draw with neither a round that asked all its questions nor a skip."""
    n = next(i for i, x in enumerate(r.draws) if x is d)
    done = {s for x in r.items if (x.draw == n if x.draw is not None else x.at >= d.at and set(d.questions) <= set(x.questions))
            for s in x.sessions}
    return [s for s in d.sessions if s not in done and s not in {k for k, _ in d.skips}]


def draw[T](live: Sequence[T], rng: random.Random) -> list[T]:
    """Three different questions by lot (fewer if fewer are in force); the generator comes from the caller."""
    return rng.sample(list(live), min(3, len(live)))


def open_draw(r: Rounds) -> Draw | None:
    return r.draws[-1] if r.draws and not_asked(r, r.draws[-1]) else None


def draw_hole(r: Rounds, now: datetime) -> str | None:
    d = open_draw(r)
    if d is None or now - d.at <= DRAW_OPEN_MAX:
        return None
    return (f"жребий вопросов от {d.at.astimezone():%H:%M} ({', '.join(d.questions)}) не закрыт больше 45 минут; не спрошены: "
            f"{', '.join(not_asked(r, d))} — ctl.py round … или ctl.py round-skip СЕССИЯ --why …")


HEAD = "Круг случайных вопросов, три, все обязательны."


def message(texts: Sequence[str]) -> str:
    """What the dispatcher sends to a session: the fixed head and the drawn questions word for word."""
    return "\n".join([HEAD, *(f"{n}. {t}" for n, t in enumerate(texts, 1))])


def _flat(s: str) -> str:
    return " ".join(s.split())


def reworded(texts: Sequence[str], sent: str) -> list[tuple[str, str]]:
    """Questions that are not in the sent message word for word,
    each with the message line closest to it."""
    lines = [_flat(x) for x in sent.splitlines() if x.strip()]
    return [(t, (difflib.get_close_matches(_flat(t), lines, 1, 0.0) or ["—"])[0]) for t in texts if _flat(t) not in _flat(sent)]
