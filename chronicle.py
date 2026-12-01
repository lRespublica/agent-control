"""One timeline of everything recorded: the owner's words, requests and answers, decisions, steps, tasks. Pure.

Two views of the same rows: plain (owner's language) and full (with the dispatcher's detail, for itself).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import timing
from state_model import FIX_KINDS, FEATURES, WHENS, AskDone, Cut, Estimated, Finished, Running, State, Undoable


def rows(st: State) -> list[tuple[datetime, str, str | None]]:
    """(when, plain line, detail) for every recorded event."""
    out: list[tuple[datetime, str, str | None]] = []
    for r in st.rulings:
        out.append((r.at, f"Владелец решил: «{r.text}»" + (f" (заменено {r.superseded_by})" if r.superseded_by else "")
                    + f" · {r.id}", r.detail))
    for a in st.owner_asks:
        out.append((a.since, f"Запрос владельцу от {a.source}: {a.what} · {a.id}", a.detail))
        if isinstance(a.status, AskDone):
            out.append((a.status.closed, f"Владелец ответил на {a.id}: {a.status.answer or 'закрыто'}", None))
    for d in st.decisions:
        who = d.by or "диспетчер"
        undo = f" Отменить: {d.undo.how}." if isinstance(d.undo, Undoable) and d.undo.how else ""
        out.append((d.at, f"Решено без владельца ({who}): {d.what}. Почему: {d.why}.{undo}"
                    + (f" (заменено {d.superseded_by})" if d.superseded_by else "") + f" · {d.id}", d.detail))
    for m in st.milestones:
        out.append((m.at, f"Шаг {m.session}: {m.text}", m.detail))
    if st.timing:
        for t in st.timing.tasks:
            est = (f"оценка {t.estimate.minutes} мин ({t.estimate.basis})" if isinstance(t.estimate, Estimated)
                   else f"без оценки: {t.estimate.why}")
            out.append((t.asked, f"Задача {t.session}: {t.what}, {est} · {t.id}", t.detail))
            for mo in t.more:
                out.append((mo.at, f"{t.id} продлена до {mo.minutes} мин: {mo.why}", None))
            match t.phase:
                case Running(started) | Finished(started, _):
                    out.append((started, f"{t.id} начата", None))
                case Cut(started, _, _) if started:
                    out.append((started, f"{t.id} начата", None))
                case _:
                    pass
            match t.phase:
                case Finished(_, ended):
                    d = timing.deviation(t)
                    dev = f", расхождение {timing.minutes(d):+d} мин" if d is not None else ""
                    out.append((ended, f"{t.id} закончена за {timing.minutes(timing.actual(t) or timedelta())} мин{dev}"
                                + (f". Причина: {t.cause}" if t.cause else ""), None))
                case Cut(_, ended, why):
                    out.append((ended, f"{t.id} сорвана: {why}", None))
                case _:
                    pass
        for rv in st.timing.reviews:
            out.append((rv.at, f"Разбор порядка действий ({rv.session}): {rv.found}; взято ускорений: {rv.taken}"
                        + (f" · {rv.decision}" if rv.decision else ""), rv.detail))
    for d in st.later.items if st.later else ():
        out.append((d.at, f"Отложено ({d.who}) до «{WHENS[d.when]}: {d.text}»: {d.what} · {d.id}", d.detail))
        for n in d.notes:
            out.append((n.at, f"{d.id} ещё ждёт: {n.why}", None))
        if d.closed:
            out.append((d.closed.at, f"{d.id} " + (f"снято: {d.closed.dropped}" if d.closed.dropped else "сделано"), None))
    for h in st.later.happened if st.later else ():
        out.append((h.at, f"Наступило: {WHENS[h.kind]} — {h.text}", None))
    for rp in st.reports:
        name = FEATURES[rp.feature]
        for k, rd in enumerate(rp.rounds, 1):
            out.append((rd.read, f"Отчёт {rp.id} ({name}, {rp.session}): круг {k} прочитан", rd.returned))
            if rd.accepted:
                out.append((rd.accepted, f"Отчёт {rp.id} принят к показу", rd.fixed))
        for h in rp.hamster:
            words = {"ok": "нормально", "not_ok": "не нормально", "not_applicable": "не применимо"}[h.verdict]
            out.append((h.at, f"Отчёт {rp.id}: проверка глазами пользователя — {words}"
                        + (f": «{h.main}»" if h.main else f" ({h.why_na})"), h.detail))
        if rp.shown:
            out.append((rp.shown, f"Отчёт {rp.id} ({name}) показан владельцу", None))
        if rp.answer and rp.shown:
            out.append((rp.approved or rp.shown, f"Владелец об отчёте {rp.id}: «{rp.answer}»"
                        + (" — одобрено" if rp.approved else ""), None))
    for c in st.corrections:
        where = f"сказанному в переписке ({c.ref})" if c.on == "chat" else c.ref
        out.append((c.at, f"Поправка к {where}: было «{c.was}», на деле «{c.is_}». Откуда: {c.source}", c.detail))
    for n, rd in enumerate(st.rounds.items if st.rounds else (), 1):
        out.append((rd.at, f"Круг случайных вопросов {n}: сессий {len(rd.sessions)}, вопросы {', '.join(rd.questions)}; "
                    f"находок {rd.findings}, действий {rd.actions}, пустых {rd.empty}", rd.detail))
    if st.rounds and st.rounds.result:
        out.append((st.rounds.result[0], f"Итог кругов случайных вопросов: {st.rounds.result[1]}", None))
    for sl in st.slips:
        out.append((sl.at, f"Промах ({sl.who}): {sl.what}. Владелец: «{sl.said}». Чем грозило: {sl.cost}. Сделано: {sl.fix} "
                    f"({FIX_KINDS[sl.fix_kind]})" + (f"; повтор {sl.repeat}" if sl.repeat else "") + f" · {sl.id}", sl.detail))
    return sorted(out, key=lambda r: r[0])


def render(st: State, now: datetime, *, full: bool, days: int = 7) -> str:
    since = now - timedelta(days=days)
    title = "Хронология, подробная (для диспетчера)" if full else "Хронология"
    out = [f"# {title}", "", f"За {days} дн. на {now:%d.%m %H:%M}; пишется сама из записей инструмента.", ""]
    day = ""
    for at, line, detail in rows(st):
        if at < since:
            continue
        local = at.astimezone(now.tzinfo)
        if f"{local:%d.%m}" != day:
            day = f"{local:%d.%m}"
            out += ["", f"## {day}", ""]
        out.append(f"- {local:%H:%M} {line}")
        if full and detail:
            out += [f"  > {x}" for x in detail.splitlines()]
    return "\n".join(out) + "\n"
