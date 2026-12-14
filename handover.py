"""One page for a fresh dispatcher: what to read first, which watchers to raise, who waits for what. Pure."""
import re

from settings import S as SETTINGS
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import assert_never

from state_model import (AskOpen, Finished, Cut, OnDispatcher, OnNetwork, OnOwner, OnPr, OnSession, OnStand, State, Target,
                         Watcher)

CTL = f"python3 {Path(__file__).resolve().with_name('ctl.py')}"
MEMORY = SETTINGS.memory_index or "не задан (memory_index в настройках)"


def target(t: Target) -> str:
    match t:
        case OnOwner(ask):
            return f"ответа владельца ({ask})"
        case OnDispatcher():
            return "решения диспетчера"
        case OnStand():
            return "очереди на стенд"
        case OnSession(name):
            return f"сессии {name}"
        case OnPr(number):
            return f"работы {number}"
        case OnNetwork():
            return "связи"
        case _:
            assert_never(t)


LIMIT_WATCH = re.compile(r"(limit-watch\.sh)(\s+\d+)?\s*$")


def watcher_line(w: Watcher, cap: int | None) -> str:
    """The limit watcher takes the owner's cap from settings; its stored threshold goes stale when he moves it."""
    if cap is not None and LIMIT_WATCH.search(w.cmd):
        return (f"- {w.name}: стоп всех сессий при {cap} % недельного лимита {SETTINGS.limit_counter} (предел владельца, limit_cap и limit_counter в настройках)"
                f"\n    {LIMIT_WATCH.sub(rf'\g<1> {cap}', w.cmd)}")
    return f"- {w.name}: {w.why}\n    {w.cmd}"


def render(st: State, now: datetime, owner_left: Sequence[str] = (), later_due: Sequence[str] = (),
           cap: int | None = SETTINGS.limit_cap) -> str:
    tasks = st.timing.tasks if st.timing else ()
    live = [t for t in tasks if not isinstance(t.phase, (Finished, Cut))]
    unaccepted = [t for t in tasks if isinstance(t.phase, Finished) and t.accepted is None]
    asks = [a for a in st.owner_asks if isinstance(a.status, AskOpen)]
    later = [d for d in (st.later.items if st.later else ()) if d.closed is None]
    asked = len(st.rounds.items) if st.rounds else 0
    behind = [n for n, b in st.behind.items() if b.commits and b.told is None]
    repeats = sum(1 for s in st.slips if s.repeat)
    out = [f"Передача дел диспетчеру, {now.astimezone():%d.%m %H:%M}", "", "Читать первым, в этом порядке:",
           f"1. Хронология — {CTL} chronicle --full",
           f"2. Задачи: в работе {len(live)}, сдано и не принято {len(unaccepted)} — {CTL} tracker",
           f"3. Запросы владельцу: открыто {len(asks)} — {CTL} asks",
           f"4. Отложенное: открыто {len(later)} — {CTL} deferred",
           f"5. Круги вопросов: кругов {asked} — {CTL} rounds",
           f"6. Отставание от основной версии: не сказано сессиям {len(behind)}"
           + (f" ({', '.join(sorted(behind))})" if behind else "") + f" — {CTL} behind",
           f"7. Промахи: всего {len(st.slips)}, повторов {repeats} — {CTL} slips",
           f"8. Чего не хватает до публикации — {CTL} check",
           f"9. Память диспетчера — {MEMORY} (заметок сессий о продолжении инструмент не знает: спроси у каждой)",
           "", f"Слова владельца без отметки ({len(owner_left)}) — {CTL} unanswered:"]
    out += [f"- {x}" for x in owner_left] or ["- все его сообщения разнесены"]
    out += ["", f"Отложенное, условие которого уже наступило: {len(later_due)}"] + [f"- {x}" for x in later_due]
    word = [d for d in later if d.when == "owner_word"]
    out += ["", f"Отложенное по слову владельца ({len(word)}) — инструмент его не проверит, перечитай:"]
    out += [f"- {d.id} {d.who}: {d.what} — ждёт: {d.text}" for d in word] or ["- нет"]
    out += ["", "Фоновые сторожа, поднять заново:"]
    out += [watcher_line(w, cap) for w in st.watchers] or ["- в списке нет ни одного (ctl.py watcher add ИМЯ --cmd … --why …)"]
    out += ["", "Кто чего ждёт:"]
    waits = [f"- {s.name} ждёт {target(w.on)} с {w.since.astimezone():%d.%m %H:%M}"
             f" ({'стоит' if w.mode == 'blocked' else 'работает над другим'}): {w.why}" for s in st.sessions for w in s.waits]
    out += waits or ["- никто ничего не ждёт"]
    out += ["", "Задачи в работе:"] + ([f"- {t.id} {t.session}: {t.what}" for t in live] or ["- нет"])
    return "\n".join(out)
