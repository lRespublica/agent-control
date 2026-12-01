"""The decision log as Markdown, for sessions to read (share decision context between sessions)."""
# Pure: state and clock in, text out; ctl writes the file.

from __future__ import annotations

from datetime import datetime, timedelta

from state_model import AREAS, Area, State

WHY_MAX = 140


def _short(text: str) -> str:
    return text if len(text) <= WHY_MAX else text[:WHY_MAX - 1].rstrip() + "…"


def _area_title(a: Area | None) -> str:
    return AREAS[a] if a else "Без категории"


def render(st: State, now: datetime, *, days: int = 7, area: Area | None = None, session: str | None = None) -> str:
    since = now - timedelta(days=days)
    order: list[Area | None] = [*AREAS, None]
    out = [f"# Действующие решения", "",
           f"Сводка журнала страницы владельца за {days} дн. на {now:%d.%m %H:%M}. Пишется сама при каждой записи "
           "решения; не правьте руками. Как читать и писать: DECISIONS-HOWTO.md рядом.", ""]

    def keep(a: Area | None, s: str | None, at: datetime) -> bool:
        return at >= since and (area is None or a == area) and (session is None or s == session)

    rulings = [r for r in st.rulings if keep(r.area, r.session, r.at)]
    # a replaced decision is marked and goes to the end of its section, so the one in force is read first
    out += ["## Решил владелец", ""]
    for a in order:
        rows = sorted((r for r in rulings if r.area == a), key=lambda r: (r.superseded_by is not None, -r.at.timestamp()))
        if rows:
            out += [f"### {_area_title(a)}", ""]
            out += [f"- {r.at:%d.%m} — {r.text}" + (f" **(заменено {r.superseded_by})**" if r.superseded_by else "")
                    + (f" · {r.session}" if r.session else "") + f" · {r.id}" for r in rows]
            out.append("")
    if not rulings:
        out += ["Нет.", ""]

    decisions = [d for d in st.decisions if keep(d.area, d.session, d.at)]
    replaced = {d.id: d.superseded_by for d in st.decisions if d.superseded_by}
    out += ["## Решено без владельца", ""]
    for a in order:
        rows = sorted((d for d in decisions if d.area == a), key=lambda d: (d.id in replaced, -d.at.timestamp()))
        if rows:
            out += [f"### {_area_title(a)}", ""]
            for d in rows:
                who = f"решил {d.by}" if d.by else "решил диспетчер"
                about = f" · {d.session}" if d.session and d.session != d.by else ""
                mark = f" **(заменено {replaced[d.id]})**" if d.id in replaced else ""
                out.append(f"- {d.at:%d.%m} — {d.what}{mark}. Почему: {_short(d.why)} · {who}{about} · {d.id}")
            out.append("")
    if not decisions:
        out += ["Нет.", ""]
    return "\n".join(out)
