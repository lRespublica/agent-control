"""Rounds of random questions: how many sessions were asked, which questions give findings. Pure."""

from __future__ import annotations

import random

import difflib
from collections.abc import Iterable, Sequence, Set
from datetime import datetime, timedelta
from typing import Final

import timing
from reconcile import GRACE, Heard, Sent
from state_model import Cut, Draw, Finished, OnOwner, Rounds, Running, State, Waiting

DRAW_OPEN_MAX = timedelta(minutes=45)
ROUND_FROM: Final = 3   # the same words to this many sessions are a round, not a decision about one
RECENT = timedelta(hours=1)   # a task that started, ended or closed a step this recently still counts as work


def to_ask(st: State, now: datetime, *, wrote: Iterable[tuple[str, datetime]]) -> list[str]:
    """Every session with a card and an open task, a task that moved, or a message to the dispatcher within the last hour,
    except those that handed their work in and wait for the owner."""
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
    return sorted(who & names - set(handed_in(st)))


def handed_in(st: State) -> list[str]:
    """Sessions that stand waiting for the owner's word, by the card; a task begun after that ends it (owner: only working ones)."""
    out: list[str] = []
    for s in st.sessions:
        since = [w.since for w in s.waits if isinstance(w.on, OnOwner) and w.mode == "blocked"]
        begun = [b for t in (st.timing.tasks if st.timing else ()) if t.session == s.name and (b := timing.start(t))]
        if since and not any(b >= max(since) for b in begun):
            out.append(s.name)
    return out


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


def recorded(r: Rounds, d: Draw) -> set[str]:
    """Sessions with a round that asked all the draw's questions, named in the draw or not."""
    n = next(i for i, x in enumerate(r.draws) if x is d)
    return {s for x in r.items if (x.draw == n if x.draw is not None else x.at >= d.at and set(d.questions) <= set(x.questions))
            for s in x.sessions}


def not_asked(r: Rounds, d: Draw) -> list[str]:
    """Sessions of the draw with neither a round that asked all its questions nor a skip."""
    done = recorded(r, d)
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


def _missing(texts: Sequence[str], sent: str) -> list[str]:
    """Questions that are not in the sent message word for word."""
    flat = _flat(sent)
    return [t for t in texts if _flat(t) not in flat]


def of_round(m: Sent, sent: Sequence[Sent], draws: Sequence[Draw]) -> bool:
    """A message of a round: the same words to three sessions or more within GRACE, or a draw's questions."""
    to = {x.to for x in sent if x.text == m.text and abs(x.at - m.at) <= GRACE}
    return len(to) >= ROUND_FROM or any(_asked(d, m) for d in draws)


def _asked(d: Draw, s: Sent) -> bool:
    """Whether this message put the draw's questions to a session."""
    return bool(d.texts) and s.at >= d.at and not _missing(d.texts, s.text)


def replied(heard: Sequence[Heard], sent: Sequence[Sent], reconciled: Set[str], rs: Rounds | None) -> set[str]:
    """Messages answered in time: a reconciled message went back to that session within the grace, and it is no round."""
    draws = rs.draws if rs is not None else ()
    return {h.id for h in heard if any(
        s.to == h.who and h.at < s.at <= h.at + GRACE and s.id in reconciled and not of_round(s, sent, draws)
        for s in sent)}


def round_answers(heard: Sequence[Heard], sent: Sequence[Sent], rs: Rounds | None) -> set[str]:
    """For each recorded round, each asked session's first message between the questions and the record of the round."""
    out: set[str] = set()
    for r in rs.items if rs is not None else ():
        if rs is None or r.draw is None:
            continue
        for who in r.sessions:
            asked = min((s.at for s in sent if s.to == who and _asked(rs.draws[r.draw], s)), default=None)
            if asked is None:
                continue
            after = min((h for h in heard if h.who == who and h.at > asked), key=lambda h: h.at, default=None)
            if after is not None and after.at < r.at + timedelta(minutes=1):   # the record keeps the minute
                out.add(after.id)
    return out


def reworded(texts: Sequence[str], sent: str) -> list[tuple[str, str]]:
    """Questions that are not in the sent message word for word,
    each with the message line closest to it."""
    lines = [_flat(x) for x in sent.splitlines() if x.strip()]
    return [(t, (difflib.get_close_matches(_flat(t), lines, 1, 0.0) or ["—"])[0]) for t in _missing(texts, sent)]
