"""Work that fell behind the main version and collides with it: what blocks, in plain words. Pure."""

from __future__ import annotations

from datetime import datetime

from reconcile import GRACE
from state_model import NoCode, Running, State, Worktree, orders


def working(st: State) -> list[str]:
    """Sessions with a card and a task the dispatcher set, started and not ended; a session's own time record is not one."""
    names = {s.name for s in st.sessions}
    return sorted({t.session for t in orders(st.timing.tasks if st.timing else ()) if isinstance(t.phase, Running)} & names)


def fired(st: State, session: str) -> bool:
    f = st.behind.get(session)
    return f is not None and (not f.clean or bool(f.files))


def changed_files(n: int) -> str:
    """«1 файл», «3 файла», «12 файлов»."""
    few = n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14)
    return f"{n} файл" + ("" if n % 10 == 1 and n % 100 != 11 else "а" if few else "ов")


def in_files(n: int) -> str:
    """«в 1 файле», «в 21 файле», «в 5 файлах»."""
    return f"в {n} файл" + ("е" if n % 10 == 1 and n % 100 != 11 else "ах")


def line(st: State, session: str) -> str | None:
    """The owner's line for the card: only when it fired. The number is where a merge really collides."""
    f = st.behind.get(session)
    if f is None or not fired(st, session):
        return None
    # the owner must see at once that this is not his to fix
    whose = (" От вас ничего не нужно: агенту сказано свести работу." if f.told
             else " От вас ничего не нужно: диспетчер скажет агенту свести работу.")
    if not f.clean:
        return ("работа отстала от основной версии и расходится с ней" + (f" {in_files(len(f.collide))}" if f.collide else "")
                + "." + whose)
    return f"работа отстала от основной версии; та изменила {changed_files(len(f.files))} из тех, что меняет работа." + whose


def fact(st: State, session: str) -> str:
    """The same fact for the dispatcher and the sessions: without the owner's «nothing needed from you»."""
    return (line(st, session) or "").split(". От вас")[0].rstrip(".")


def must_merge(st: State, session: str) -> str | None:
    """Why this session may not start, check in or hand over now; None when it may."""
    f = st.behind.get(session)
    if f is None or not fired(st, session) or f.told:
        return None
    return f"{session}: {fact(st, session)} — сначала свести работу с основной версией (ctl.py behind покажет файлы)"


def holes(st: State, now: datetime) -> list[str]:
    out = []
    by_name = {s.name: s for s in st.sessions}
    for name in working(st):
        code = by_name[name].code
        if code is None:
            out.append(f"{name}: идёт задача, а рабочая папка не названа — ctl.py session {name} --worktree ПУТЬ | --no-code ПОЧЕМУ")
        elif isinstance(code, NoCode):
            continue
        elif isinstance(code, Worktree):
            f = st.behind.get(name)
            if f is None or now - f.at > GRACE:
                out.append(f"{name}: отставание от основной версии не проверялось больше 30 минут — ctl.py behind")
            elif fired(st, name) and not f.told:
                out.append(f"{name}: {fact(st, name)} — скажи ей свести работу и отметь ctl.py behind-told {name} --msg N")
    return out
