#!/usr/bin/env python3
"""Update state.json. Every write is checked by state_model.parse_state and replaces the file atomically."""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import copy
import dataclasses
import fcntl
import json
import os
import random
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Container, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import chronicle
import digest
import reconcile
import timing
import usage
import handover
import hashlib
import redchecks
import state_model
import behind
import deferred
import questions
import rounds
import similar
import protocol
import measure
from state_model import FIX_KIND_KEYS, FIX_KINDS, State, Worktree, URGENCIES, URGENCY_WORDS, GATED, FEATURES, WHENS, AREAS, SECTIONS, VERSION, ParseError, empty_state, parse_state, target_from_cli, target_to_json

from settings import S as SETTINGS  # noqa: E402

STATE = SETTINGS.state
Raw = dict[str, object]


class Refused(Exception):
    pass


# Text the owner reads must not drift back to PR talk (design: no numbers, PR, CI, main, branch, conflict).
_TECH = re.compile(r"#\d|\bPR\b|\bCI\b|\bmain\b|(?i:\bветк|\bконфликт)")
OWNER_FIELDS = ("about", "where", "spec", "todo", "text", "what", "why", "undo_how", "action", "blocks", "reply",
                "answer", "basis", "cut", "new_cause", "work", "measure", "not_asked", "found", "slow_spots",
                "slow_spots_none", "cause", "who", "was", "is_", "source", "if_not", "advice", "cost", "fix")


def plain(text: str | None, field: str) -> None:
    if text is not None and _TECH.search(text):
        raise Refused(f"{field}: текст для владельца без номеров, «PR», «CI», «main», «ветка», «конфликт»: {text!r}")


# An owner item must read whole from the page.
_OFF_PAGE = re.compile(r"(?i)из сообщени|из чата|в чате выше|см\.?\s*выше|как я писал|диспетчер писал|писал выше")
_LINK_WORD = re.compile(r"(?i)по ссылке")
_COMMANDS = re.compile(r"(?i)команд|в терминал|вставит")


def whole_on_page(item: Raw) -> None:
    """Refuse an owner item that points outside the page, or names commands without giving them in reply."""
    for f in ("what", "action", "blocks"):
        text = cast(str, item.get(f) or "")
        if _OFF_PAGE.search(text) or (_LINK_WORD.search(text) and "http" not in text):
            raise Refused(f"{f}: запрос должен читаться целиком со страницы, без ссылок на сообщения и чат: {text!r}")
    if _COMMANDS.search(cast(str, item.get("action") or "")) and not item.get("reply"):
        raise Refused("action говорит о командах, а готового текста нет: положи сами команды в --reply")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="minutes")


def when(s: str | None) -> str:
    """None → now; HH:MM → today local; else ISO with offset."""
    if s is None:
        return now_iso()
    try:
        hm = datetime.strptime(s, "%H:%M")
        return datetime.now().astimezone().replace(hour=hm.hour, minute=hm.minute, second=0,
                                                   microsecond=0).isoformat(timespec="minutes")
    except ValueError:
        pass
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        raise Refused(f"время {s!r}: нужно ЧЧ:ММ или ISO") from None
    return (t if t.tzinfo else t.astimezone()).isoformat(timespec="minutes")


def lst(st: Raw, key: str) -> list[Raw]:
    return cast(list[Raw], st[key])


def sessions(st: Raw) -> dict[str, Raw]:
    return cast(dict[str, Raw], st["sessions"])


def card(st: Raw, name: str) -> Raw:
    c = sessions(st).get(name)
    if c is None:
        raise Refused(f"сессии {name!r} нет")
    return c


def find(items: list[Raw], key: str, val: str, what: str) -> Raw:
    for x in items:
        if x.get(key) == val:
            return x
    raise Refused(f"{what} {val!r} не найден")


# ---------- commands: each mutates the raw dict ----------

def with_detail(item: Raw, a: argparse.Namespace) -> Raw:
    """The dispatcher's own reasons and history: kept, never shown on his page."""
    if getattr(a, "detail", None):
        item["detail"] = a.detail
    return item


DETAIL = {"decision": ("decisions", "id"), "ask": ("owner_asks", "id"), "ruling": ("rulings", "id"),
          "milestone": ("milestones", "text"), "task": ("tasks", "id")}


def c_detail(st: Raw, a: argparse.Namespace) -> None:
    """Add detail to an existing record; earlier detail stays, the new text goes after it."""
    section, key = DETAIL[a.kind]
    items = lst(timing_raw(st), section) if a.kind == "task" else lst(st, section)
    x = find(items, key, a.ref, "запись")
    x["detail"] = f"{x['detail']}\n{a.text}" if x.get("detail") else a.text


def c_session(st: Raw, a: argparse.Namespace) -> None:
    c = sessions(st).get(a.name)
    if c is None:
        if not (a.about and a.where):
            raise Refused(f"сессии {a.name!r} нет; для новой нужны --about и --where")
        c = sessions(st)[a.name] = {"about": a.about, "where": a.where, "todo": [], "waits": []}
    if a.worktree and a.no_code:
        raise Refused("либо --worktree, либо --no-code")
    if a.worktree:
        if not Path(a.worktree).is_dir():
            raise Refused(f"папки нет: {a.worktree}")
        c.pop("no_code", None)
        c["worktree"] = str(Path(a.worktree).resolve())
    if a.no_code:
        c.pop("worktree", None)
        c["no_code"] = a.no_code
    for f in ("about", "where", "spec"):
        v = getattr(a, f)
        if v is not None:
            if not v.strip():
                raise Refused(f"--{f}: пустой текст")
            c[f] = v
    todo = cast(list[str], c["todo"])
    todo.extend(t.lstrip("+ ").strip() for t in a.todo or [])
    for old, new in a.todo_reword or []:
        if old not in todo:
            raise Refused(f"в «ещё надо» нет пункта {old!r}")
        plain(new, "todo")
        if not new.strip():
            raise Refused("--todo-reword: пустой новый текст")
        todo[todo.index(old)] = new
    for t in a.todo_done or []:
        hit = todo[int(t) - 1] if t.isdigit() and 0 < int(t) <= len(todo) else next((x for x in todo if x == t), None)
        if hit is None:
            raise Refused(f"в «ещё надо» нет пункта {t!r} (можно номер с 1)")
        todo.remove(hit)
        ms = lst(st, "milestones")                                                # a done step is a milestone
        ms.append({"id": next_id(ms, "M"), "at": when(a.at), "session": a.name, "text": hit})
    c["updated"] = now_iso()


def drop_waits_on(st: Raw, target: Raw) -> None:
    for c in sessions(st).values():
        c["waits"] = [w for w in cast(list[Raw], c["waits"]) if w["on"] != target]


def c_session_end(st: Raw, a: argparse.Namespace) -> None:
    if sessions(st).pop(a.name, None) is None:
        raise Refused(f"сессии {a.name!r} нет")
    drop_waits_on(st, {"kind": "session", "name": a.name})


def c_rename(st: Raw, a: argparse.Namespace) -> None:
    ss = sessions(st)
    if a.old not in ss:
        raise Refused(f"сессии {a.old!r} нет")
    if a.new in ss:
        raise Refused(f"сессия {a.new!r} уже есть")
    st["sessions"] = {(a.new if k == a.old else k): v for k, v in ss.items()}
    for x in lst(st, "owner_asks"):
        if x["from"] == a.old:
            x["from"] = a.new
    for sec in ("decisions", "milestones", "rulings"):
        for x in lst(st, sec):
            if x.get("session") == a.old:
                x["session"] = a.new
    old_t, new_t = {"kind": "session", "name": a.old}, {"kind": "session", "name": a.new}
    for c in sessions(st).values():
        for w in cast(list[Raw], c["waits"]):
            if w["on"] == old_t:
                w["on"] = new_t


def c_wait(st: Raw, a: argparse.Namespace) -> None:
    c = card(st, a.who)
    on = target_to_json(target_from_cli(a.on))
    c["waits"] = [w for w in cast(list[Raw], c["waits"]) if w["on"] != on] + [
        {"on": on, "why": a.why, "since": when(a.at), "mode": a.mode}]
    c["updated"] = now_iso()


def c_unwait(st: Raw, a: argparse.Namespace) -> None:
    c = card(st, a.who)
    waits = cast(list[Raw], c["waits"])
    keep = [] if a.all else [w for w in waits if w["on"] != target_to_json(target_from_cli(a.on))]
    if len(keep) == len(waits):
        raise Refused(f"{a.who} этого не ждёт")
    c["waits"] = keep
    c["updated"] = now_iso()


ASK_WHAT_MAX = 160   # clear questions on the page ran to 110 characters, the unreadable ones from 250


def ask_reads_in_a_minute(item: Raw, *, what: bool, blocks: bool) -> None:
    """The owner reads the page for a minute: a short question, and for an urgent one what really stands."""
    text = cast(str, item["what"])
    if what and len(text) > ASK_WHAT_MAX:
        raise Refused(f"--what: вопрос владельцу не длиннее {ASK_WHAT_MAX} знаков, а здесь {len(text)}; подробности — в --detail, "
                      "его владелец не видит")
    if blocks and item.get("urgency") in ("blocking", "soon") and not item.get("blocks"):
        raise Refused("срочному запросу (blocking, soon) нужно --blocks: что на деле стоит без ответа. Если не стоит ничего — "
                      "это --urgency whenever с --if-not и --advice")


# Options named by a bare letter or number make the owner look up what «Б» was: name them in words.
_LETTERED = re.compile(r"(?i:вариант\w*)\s+(?:\d+|[A-Za-zА-Яа-яЁё])(?!\w)"
                       r"|(?<![\w«])[A-DА-Г]\)[^)]*(?<![\w«])[A-DА-Г]\)"
                       r"|(?<!\w)[A-DА-Г]\s*(?:/|,|или)\s*[A-DА-Г](?!\w)")


def options_in_words(item: Raw, fields: tuple[str, ...] = ("what", "action", "advice")) -> None:
    for f in fields:
        m = _LETTERED.search(cast(str, item.get(f) or ""))
        if m:
            raise Refused(f"--{f}: варианты названы буквой или номером («{m.group(0)}») — назови каждый словами, "
                          "чтобы ответ читался без возврата к списку")


def whenever_complete(item: Raw) -> None:
    if item.get("urgency") == "whenever" and not (item.get("if_not") and item.get("advice")):
        raise Refused("несрочному запросу нужны --if-not «что будет, если не решать» и --advice «рекомендация диспетчера»: "
                      "владелец должен мочь ответить «да», не раскрывая")


LIMIT_RAISE = re.compile(r"(подн\w*|повы[сш]\w*)\W+(\w+\W+){0,3}?(предел|лимит|потол)|предел\w*\W+(\w+\W+){0,2}?выше"
                         r"|нов\w+\s+предел|нужно\s+ещё\s+\d+\s*(пункт|%)|если\s+(подним|повыс)", re.IGNORECASE)
NO_RAISE = ("владелец, 14.12: «Никогда не спрашивай у меня о повышении лимита, я сам распределю как им лучше "
            "пользоваться» — назови замер (процент, ход, когда остановка) и что успеет до неё, без просьбы о пределе")


# An order or a «lifted», not a mention: «возобновление — только по его слову» is no order (22 Dec).
RESUME = re.compile(r"\b(продолжа(й|йте)|продолжи(те)?|возобнов(и|ите|ляй|ляйте))\b"
                    r"|\b(продолжа(ем|ть)|возобнов(?!лени)\w*|снят[оаы]?)\b(?![ —–-]+((можно|работу)[ —–-]+){0,2}только\s+((по|после)\s+)?"
                    r"(((его|прям\w+)\s+){1,3}слов[оуа]\b|слов[оуа]\s+владельца))", re.IGNORECASE)
STOP_AT = re.compile(r"\b(остан(?:ов|авл)\w*|стоп\w*|прекрат\w*|stop\w*)\W+(?:\w+\W+){0,3}?(?:на|при|at|on)\s+(\d{1,3})\s*%",
                     re.IGNORECASE)   # a threshold names where to stop («на 35 %»); a bare reading («Fable 73 %») is not one
SPARE = re.compile(r"\b(береги|берегите|бережн|эконом|сбереги)\w*\W+(\w+\W+){0,2}?(расход|лимит|токен)", re.IGNORECASE)
NEGATED = re.compile(r"(?<!\w)(не|not|never|нельзя|don't)[\s«\"]+$", re.IGNORECASE)   # right before: «не продолжай», «do not stop»


def unnegated(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    """Matches not cancelled by a negation directly before them; «не экономь, остановись на 35 %» keeps the second."""
    return [m for m in pattern.finditer(text) if not NEGATED.search(text[:m.start()])]


def session_breach(s: State, text: str, at: datetime, cap: int | None) -> str | None:
    """What an order in the message breaks, or None. Owner 17 Dec: no resuming after a stop without his word recorded
    later; no stop threshold below the cap, no thrift."""
    pauses = s.later.pause if s.later else ()
    stops = [x for x in (s.work_stopped, *(p.at for p in pauses if p.on)) if x and x < at]
    words = [*(r.at for r in s.rulings), *(p.at for p in pauses if not p.on)]   # a ruling, or his lift of the pause
    if stops and unnegated(RESUME, text) and not any(max(stops) < w <= at for w in words):
        return (f"работа остановлена в {max(stops).astimezone():%d.%m %H:%M}: «продолжай» сессии — только по его "
                "прямому слову, записанному позже (ctl.py ruling …)")
    if cap is not None and (low := [n for m in unnegated(STOP_AT, text) if (n := int(m.group(2))) < cap]):
        return f"порог остановки {low[0]} % ниже предела владельца {cap} %: останавливаются ровно на пределе, сторож — диспетчера"
    if unnegated(SPARE, text):
        return "просьба беречь расход: владелец не велел экономить — единственная остановка на его пределе"
    return None


# An order to stop all work: the forms the dispatcher used up to 22 Dec. A stop of one task, for memory or for the key is none.
HALT = re.compile(r"\b(?:нового|новых\s+(?:задач|шагов|работ))\s+(?:пока\s+|сейчас\s+)?не\s+начина(?:й|йте|ть|ешь|ете)\b"
                  r"|\bне\s+начина(?:й|йте|ть)\s+(?:ничего\s+)?нового\b"
                  r"|(?:^|(?<=[.!?—]\s))останов(?:ись|итесь)(?:\s*[.!]|\s+на\s+целом\s+месте\b)"
                  r"|(?:^|(?<=[.!?—]\s))останов(?:ись|итесь)\s+сейчас\b(?!\s+на\s+#)|\bостанавливай(?:ся|тесь)\s+сейчас\b(?!\s+на\s+#)"
                  r"|\bостанови(?:те)?\s+(?:всё|работу)(?:\s+сейчас\b(?!\s+на\s+#)|\s+и\s|\s*[.:;])"
                  r"|^[*\s]*стоп\b(?!-|\s+снят|[\s|]*(?:память|ключ|стенд|#\d|T-\d))"
                  r"(?=[\s.!*]*$|[.!]\s|\s+всем\b|[^\n]*(?:лимит|предел|\d\s*%))", re.IGNORECASE | re.MULTILINE)
QUOTED = re.compile(r"«[^«»]*»")   # «по моей строке «СТОП»», «моё «нового не начинай» снимаю» name an order and give none


def orders_halt(text: str) -> bool:
    return HALT.search(QUOTED.sub("", text)) is not None


def on_hold(s: State) -> bool:
    """The owner put all work on hold and has not lifted it."""
    return bool(s.later and s.later.pause and s.later.pause[-1].on)


def early_halt(cap: int, reading: str, pct: int | None) -> str | None:
    """Why an order to stop all work may not go out yet, or None at the cap (dispatcher 15 and 22 Dec: stopped below it)."""
    if pct is not None and pct >= cap:
        return None
    return (f"остановка раньше предела владельца: {reading}, предел {cap} %. До предела работают все. Если владелец сам "
            "сказал остановить всё сейчас — сначала запиши: ctl.py pause on --said «его слова»")


def to_session_gate(s: State, text: str, at: datetime, cap: int | None) -> None:
    if why := session_breach(s, text, at, cap):
        raise Refused(why)


def no_limit_raise(*texts: str | None) -> None:
    if any(t and LIMIT_RAISE.search(t) for t in texts):
        raise Refused(NO_RAISE)


def c_ask(st: Raw, a: argparse.Namespace) -> None:
    no_limit_raise(a.what, a.action, a.blocks, a.reply, a.if_not, a.advice, a.caveat)
    item: Raw = {"id": a.id, "what": a.what, "from": a.source, "since": when(a.at), "action": a.action, "state": "open"}
    for f in ("blocks", "reply", "paste_to", "minutes", "if_not", "advice", "observed", "caveat"):
        if getattr(a, f):
            item[f] = getattr(a, f)
    item["urgency"] = a.urgency
    try:
        state_model.observed(item, a.id)
    except state_model.ParseError as e:
        raise Refused(str(e)) from e
    ask_reads_in_a_minute(item, what=True, blocks=True)
    whenever_complete(item)
    whole_on_page(item)
    options_in_words(item)
    with_detail(item, a)
    not_asked_before(st, a.what, a.seen or [])
    lst(st, "owner_asks").insert(0, item)


def not_asked_before(st: Raw, what: str, seen: list[str]) -> None:
    """A request like one he already answered is written only once his rulings on it were read (--seen R-N …)."""
    rulings = {r.id: r for r in parse_state(st).rulings}
    if unknown := [x for x in seen if x not in rulings]:
        raise Refused(f"--seen: таких решений нет: {', '.join(unknown)}")
    found = similar.similar(what, [(r.id, f"{r.text} {r.about or ''}") for r in rulings.values()])
    if unread := [x for x in found if x not in seen]:
        raise Refused("похоже, владелец уже отвечал на это:\n"
                      + "\n".join(f"  {x} {rulings[x].at.astimezone():%d.%m}: «{rulings[x].text}» — {rulings[x].about or 'о чём не записано'}"
                                   for x in unread)
                      + f"\nесли прочёл и вопрос не тот же: --seen {' '.join(unread)}")


def c_close(st: Raw, a: argparse.Namespace) -> None:
    x = find(lst(st, "owner_asks"), "id", a.id, "пункт для владельца")
    if x["state"] == "done":
        raise Refused(f"{a.id} уже закрыт")
    if x.get("detail") and not a.read:
        raise Refused(f"у {a.id} есть подробности — прочти и закрой с --read:\n{x['detail']}")
    x["state"], x["closed"] = "done", when(a.at)
    if a.answer:
        x["answer"] = a.answer
    drop_waits_on(st, {"kind": "owner", "ask": a.id})


def c_decide(st: Raw, a: argparse.Namespace) -> None:
    slips_read_gate(st)
    if USER_CHECK_WORDS.search(f"{a.what} {a.why}"):
        raise Refused(USER_CHECK_OFF)
    no_overdue_tick(st)
    if a.id is not None and not re.fullmatch(r"D-[1-9][0-9]*", a.id):
        raise Refused(f"id решения вида D-число, получено {a.id!r}; лучше не указывать — инструмент выдаст сам")
    if a.id is None:  # the tool hands out the number under the lock: two sessions never pick the same one
        a.id = f"D-{max((int(cast(str, x['id'])[2:]) for x in lst(st, 'decisions') if cast(str, x['id'])[2:].isdigit()), default=0) + 1}"
        a.handed = True
    item: Raw = {"id": a.id, "what": a.what, "why": a.why, "at": when(a.at), "undo": a.undo, "area": a.area}
    if not a.by:   # the dispatcher's own decision asks itself the plain questions first
        if a.can_stop_work is None:
            raise Refused("нужно --can-stop-work yes|no: может ли это решение остановить работу всех сессий")
        if a.can_stop_work == "yes":
            raise Refused("решение, которое может остановить работу, — решение владельца: оформи запросом (ctl.py ask), "
                          "а не решением без него")
        given = answers_from(a)
        qs = [q for q in parse_state(st).questions if q.decide and q.retired is None]
        barred = [g["q"] for g in given if "na" in g and g["q"] in {q.id for q in qs if q.decide_no_na}]
        if barred:
            raise Refused(f"на {', '.join(map(str, barred))} «не применимо» у решения не принимается")
        left = [q for q in qs if q.id not in {g["q"] for g in given}]
        if left:
            raise Refused("решение без ответов себе на " + "; ".join(f"{q.id} «{q.text}»" for q in left)
                          + ". Ответ --answer Q-N «…» или --na Q-N «не применимо: …»")
        item["can_stop_work"] = "no"
        if qs:
            item["answers"] = given
    if a.day:
        if a.area == "product" or a.pr is not None or OWN_RECORD.search(f"{a.what} {a.why}"):
            raise Refused("--day — только о раздаче работы и пересылках; слова владельца, слияние, выпуск и продукт "
                          "записываются отдельным решением")
        if d := days_decision(parse_state(st).decisions, datetime.fromisoformat(cast(str, item["at"]))):
            raise Refused(f"решение на этот день уже есть: {d.id}")
        item["covers"] = "day"
    if a.area == "product":   # repeat of S-44: what a page means is answered by its owner under AC-9..12, never guessed
        if a.page_meaning is None:
            raise Refused("решение о продукте: --page-meaning yes|no — о том ли оно, что значит страница "
                          "(чтение страницы, сопоставление полей)")
        if a.page_meaning == "no":
            item["page_meaning"] = "no"
        else:
            if a.owner_of_question is None or not a.owner_why:
                raise Refused("о смысле страницы: --owner-of-question code|model|route и --owner-why «почему по правилам "
                              "проекта (AC-9..12, без антенн) на это отвечает он»")
            seen = (a.reproduced or "").removeprefix(state_model.REPRODUCED).strip()
            if a.reproduced is None or seen == a.reproduced.strip() or not seen:   # 17 Dec: cause named before checked
                raise Refused(f"о смысле страницы: --reproduced «{state_model.REPRODUCED}где и что видели» — сначала "
                              "воспроизведи причину на сохранённом шаге")
            raw: Raw = {"owner": a.owner_of_question, "why": a.owner_why, "reproduced": seen,
                        **({"structural": a.structural_only} if a.structural_only else {})}
            try:
                state_model.page_meaning(raw, "решение", datetime.fromisoformat(str(item["at"])))
            except state_model.ParseError as e:
                raise Refused(str(e)) from e
            item["page_meaning"] = raw
    elif a.page_meaning is not None:
        raise Refused("--page-meaning — только у решений --area product")
    if a.reproduced is not None and item.get("page_meaning") in (None, "no"):
        raise Refused("--reproduced — только у решений --page-meaning yes")
    if a.area == "product":   # 11 Dec: compare with the version that worked before changing behaviour
        if bool(a.last_good) == bool(a.no_last_good):
            raise Refused("решение о продукте: --last-good «версия, которая дошла до конца на настоящей вакансии, и где это "
                          "видели» или --no-last-good «почему такой версии нет»")
        item["last_good"] = {"version": a.last_good} if a.last_good else {"none": a.no_last_good}
    if a.pr is not None:   # 11 Dec: local checks of the touched place before work moves to review or merge
        if not a.local_run:
            raise Refused("решение о работе --pr: --local-run «какие местные проверки и тесты затронутого места прошли "
                          "и на каком коммите»")
        item["local_run"] = a.local_run
    if a.area == "acceptance" and MERGE_WORD.search(a.what):
        if a.pr is None:
            raise Refused("решение о слиянии: --pr N — какая работа вливается")
        merge_gate(st, a.pr)
        item["pr"] = a.pr
    stand_deferral_gate(st, a)
    if a.pr is not None:
        item["pr"] = a.pr
    if a.undo_how:
        item["undo_how"] = a.undo_how
    if a.by:
        card(st, a.by)
        item["by"] = a.by
    if a.session or a.by:
        card(st, a.session or a.by)
        item["session"] = a.session or a.by
    if any(x.get("id") == a.id for x in lst(st, "decisions")):
        raise Refused(f"решение {a.id} уже есть: новое — другой id, отмена старого — ctl.py supersede")
    with_detail(until(item, a), a)
    lst(st, "decisions").insert(0, item)
    if getattr(a, "handed", False):   # printed only once recorded: a refusal shows no number to mistake for one given
        print(a.id)


MERGE_WORD = re.compile(r"слия|\bсл(?:ить|ива|е[йи])|сольё|\bвл(?:ив|ит|е[йи])|\bс?мер[жд]ж?|\bmerg", re.IGNORECASE)
INTEGRATION = re.compile(r"(^|/)tests/integration/")
FULL_LABEL = "ci:full"


def gh_read(*args: str) -> object:
    """A code-host reply as JSON; a failure to reach it refuses (nothing is decided on a guess)."""
    try:
        r = subprocess.run([GH, *args], cwd=REPO, capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        raise Refused(f"хост кода не ответил на «{' '.join(args[:3])}»: {e}") from e


def pr_head(pr: int, fields: str) -> Raw:
    d = gh_read("pr", "view", str(pr), "--json", fields)
    if not isinstance(d, dict) or not isinstance(d.get("headRefOid"), str):
        raise Refused(f"работа {pr}: хост кода не назвал её голову")
    return cast(Raw, d)


def c_full_run(st: Raw, a: argparse.Namespace) -> None:
    d = pr_head(a.pr, "headRefOid,labels")
    if FULL_LABEL not in [cast(Raw, x).get("name") for x in cast(list[object], d.get("labels") or [])]:
        raise Refused(f"на работе {a.pr} нет метки {FULL_LABEL}: полный набор на ней не запускался")
    checks = gh_read("pr", "checks", str(a.pr), "--json", "name,bucket")   # exits non-zero while any is red or running
    if not isinstance(checks, list) or not checks:
        raise Refused(f"работа {a.pr}: проверок на голове нет")
    bad = [f"{c.get('name')}: {c.get('bucket')}" for c in cast(list[Raw], checks) if c.get("bucket") not in ("pass", "skipping")]
    if bad:
        raise Refused(f"работа {a.pr}: не прошло {len(bad)} — " + "; ".join(bad[:5]))
    cast(list[Raw], st.setdefault("full_runs", [])).append({"pr": a.pr, "sha": d["headRefOid"], "at": now_iso(), "checks": len(checks)})


def merge_gate(st: Raw, pr: int) -> None:
    """A merge of work that changes integration tests waits for the full set green on its present head."""
    d = pr_head(pr, "headRefOid,files")
    files = [cast(str, cast(Raw, f).get("path", "")) for f in cast(list[object], d.get("files") or [])]
    if not any(INTEGRATION.search(f) for f in files):
        return
    runs = [r for r in parse_state(st).full_runs if r.pr == pr]
    if not runs:
        raise Refused(f"работа {pr} меняет интеграционные тесты, а итога полного набора нет: метка {FULL_LABEL}, "
                      f"зелёный прогон, затем ctl.py full-run {pr}")
    if runs[-1].sha != d["headRefOid"]:
        raise Refused(f"полный набор работы {pr} прошёл на {runs[-1].sha[:9]}, а голова теперь "
                      f"{cast(str, d['headRefOid'])[:9]}: нужен прогон на нынешней голове")


STAND_WORD = re.compile(r"стенд", re.IGNORECASE)
DEFER_WORD = re.compile(r"отлож|отклад|сня|снят|сним|не выда|перенос|позже|подожд", re.IGNORECASE)
CHECKS_WORD = re.compile(r"провер|тест|\bCI\b|красн", re.IGNORECASE)
STAND_WAIT_MAX = timedelta(hours=1)


def stand_deferral_gate(st: Raw, a: argparse.Namespace) -> None:
    """A stand window is not put off over red checks unless the session said the server fails on that path."""
    text = f"{a.what} {a.why}"
    if not (STAND_WORD.search(text) and DEFER_WORD.search(text) and CHECKS_WORD.search(a.why)):
        return
    if a.pr is None:
        raise Refused("окно стенда откладывается из-за проверок: --pr N — на какой работе красное")
    rc = [r for r in parse_state(st).red_causes if r.pr == a.pr]
    if not rc:
        raise Refused(f"по работе {a.pr} нет ответа сессии «падает сервер на этом пути или только тесты»: спроси её, "
                      f"затем ctl.py red-cause {a.pr} --msg ЧЧ:ММ --server | --tests-only")
    if rc[-1].verdict == "tests":
        raise Refused(f"на работе {a.pr} красное только в тестах ({rc[-1].who}, {rc[-1].at.astimezone():%H:%M}): "
                      "проход на настоящем продукте из-за этого не откладывается")


def c_red_cause(st: Raw, a: argparse.Namespace) -> None:
    if a.server == a.tests_only:
        raise Refused("одно из двух: --server (падает сервер на этом пути) или --tests-only (падают только тесты)")
    heard = messages(st)[1]
    hit = [h for h in heard if at_ref(a.msg, h.at)]
    if len(hit) != 1:
        raise Refused(f"--msg {a.msg}: сообщений сессий в это время {len(hit)}, нужно ровно одно (ЧЧ:ММ:СС из ctl.py untracked)")
    h = hit[0]
    cast(list[Raw], st.setdefault("red_causes", [])).append(
        {"pr": a.pr, "verdict": "server" if a.server else "tests", "msg": h.id, "who": h.who, "at": now_iso()})


STAND_WHY_FLAGS: Mapping[str, state_model.StandWhy] = {"memory": "memory", "server": "server", "owner-word": "owner_word"}


def stand_holes(s: State) -> list[str]:
    """A session's stand task running over an hour with no window and no recorded reason within the hour."""
    if s.timing is None:
        return []
    now = datetime.now().astimezone()
    out = []
    for t in state_model.orders(s.timing.tasks):
        if not isinstance(t.phase, timing.Running) or not STAND_WORD.search(t.what):
            continue
        if any(w.session == t.session and w.at >= t.phase.started for w in s.stand_windows):
            continue
        last = max([t.phase.started, *(w.at for w in s.stand_waits if w.task == t.id)])
        if now - last > STAND_WAIT_MAX:
            out.append(f"{t.id} ({t.session}) ждёт окна стенда {timing.minutes(now - t.phase.started)} мин: выдай окно "
                       f"или ctl.py stand-wait {t.id} --why {' | '.join(STAND_WHY_FLAGS)}")
    return out


RUN_WORD = re.compile(r"прогон", re.I)
RUN_UNRECORDED = timedelta(minutes=30)


def run_findings(st: Raw, s: State) -> list[tuple[state_model.Run, reconcile.Heard]]:
    """Findings from the run's session, or naming its task, while it ran, with no ruling recorded on them."""
    now, kinds, heard = datetime.now().astimezone(), heard_kinds(st), dispatcher_found(st).heard
    out = []
    for r in s.runs:
        ruled = {c.msg for c in r.checks}
        for h in reconcile.heard_since(heard, r.at):
            if h.at <= (r.end.at if r.end else now) and h.id not in ruled and heard_kind(h, kinds) == "finding" \
                    and (h.who == r.session or re.search(rf"\b{r.task}\b", h.head)):
                out.append((r, h))
    return out


def finding_holes(st: Raw, s: State) -> list[str]:
    return [f"находка во время прогона {r.task} ({r.session}): {h.at.astimezone():%H:%M} «{one_line(h.head)}» — "
           f"ctl.py run-check {r.task} --msg {h.at.astimezone():%H:%M} --still-valid «почему» | --stopped"
           for r, h in run_findings(st, s)]


def run_holes(st: Raw, s: State) -> list[str]:
    now = datetime.now().astimezone()
    out = finding_holes(st, s)
    recorded = {r.task for r in s.runs}
    for t in state_model.orders(s.timing.tasks if s.timing else ()):
        if isinstance(t.phase, timing.Running) and RUN_WORD.search(t.what) \
                and t.id not in recorded and now - t.phase.started > RUN_UNRECORDED:
            out.append(f"{t.id} ({t.session}) идёт прогоном {timing.minutes(now - t.phase.started)} мин без записи — "
                       f"ctl.py run-start {t.session} --task {t.id} --what … --commit SHA --until ЧЧ:ММ")
    return out


def open_run(st: Raw, task: str) -> Raw:
    r = next((x for x in cast(list[Raw], st.get("runs") or []) if x["task"] == task and "end" not in x), None)
    if r is None:
        raise Refused(f"прогон {task} не идёт")
    return r


def heard_at(st: Raw, hm: str, since: datetime) -> list[reconcile.Heard]:
    return [h for h in reconcile.heard_since(dispatcher_found(st).heard, since) if f"{h.at.astimezone():%H:%M}" == hm]


KEY_FRESH = timedelta(minutes=15)
KEY_FLOOR = 1.0   # dollars: below this a live-model run does not start


def c_key_budget(st: Raw, a: argparse.Namespace) -> None:
    """Ask the provider for the key's budget and keep only the numbers."""
    if SETTINGS.key_budget_cmd is None:
        raise Refused("команда остатка ключа не задана: key_budget_cmd в настройках")
    try:
        r = subprocess.run(SETTINGS.key_budget_cmd, shell=True, capture_output=True, text=True, timeout=30)
        d = cast(Raw, cast(Raw, json.loads(r.stdout))["data"])
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as e:
        raise Refused(f"поставщик не ответил остатком: {type(e).__name__}") from e
    raw: Raw = {"at": now_iso(), "limit": d.get("limit"), "remaining": d.get("limit_remaining"),
                "usage_daily": d.get("usage_daily"), "reset": d.get("limit_reset"),
                "resets": [cast(Raw, b).get("resets_at") for b in cast(list[object], d.get("budgets") or [])
                           if isinstance(b, dict) and cast(Raw, b).get("resets_at")]}
    try:
        kb = state_model.key_budget(raw)
    except state_model.ParseError as e:
        raise Refused(f"ответ поставщика не разобран: {e}") from e
    st["key_budget"] = raw
    print(key_line(kb))
    see_key(st, kb)


def see_key(st: Raw, kb: state_model.KeyBudget) -> None:
    """Money is on the key again: work and pauses waiting for it are marked as come, at the reading, once."""
    lt = parse_state(st).later
    if lt is None or kb.remaining is not None and kb.remaining <= 0:
        return
    waiting = [d.id for d in lt.items if d.closed is None and d.when == "key" and deferred.met_at(d, lt, kb.at) is None]
    if waiting:
        c_happened(st, argparse.Namespace(at=kb.at.isoformat(timespec="minutes"), kind="key", text=key_line(kb)))
        print(f"у ключа модели снова есть остаток — ждали его: {', '.join(waiting)}")


def key_holes(st: Raw) -> list[str]:
    """The tick asks the key itself; a reading older than the open tick is a hole."""
    s = parse_state(st)
    if SETTINGS.key_budget_cmd is None or s.tick is None or s.key_budget is not None and s.key_budget.at >= s.tick.at:
        return []
    return ["остаток ключа модели спрошен до тика — ctl.py key-budget"]


def key_line(kb: state_model.KeyBudget) -> str:
    left = "без предела" if kb.remaining is None else f"{kb.remaining:.2f} из {kb.limit:g}" if kb.limit is not None \
        else f"{kb.remaining:.2f}"
    return (f"остаток ключа: {left} $, за сутки потрачено {kb.usage_daily:.2f} $, сброс {kb.reset or '—'}"
            + (f" ({', '.join(kb.resets)})" if kb.resets else "") + f"; спрошено {kb.at.astimezone():%H:%M}")


def live_model_gate(s: State) -> None:
    kb = s.key_budget
    if kb is None or datetime.now().astimezone() - kb.at > KEY_FRESH:
        raise Refused("прогон с живой моделью — по остатку ключа моложе 15 минут: сначала ctl.py key-budget")
    if kb.remaining is not None and kb.remaining < KEY_FLOOR:
        raise Refused(f"остаток ключа {kb.remaining:.2f} $ — меньше доллара; сброс {kb.reset or '—'}"
                      + (f": {', '.join(kb.resets)}" if kb.resets else ""))


def c_run_start(st: Raw, a: argparse.Namespace) -> None:
    x = task_raw(st, a.task)
    if x["session"] != a.session:
        raise Refused(f"{a.task} — задача сессии {x['session']}, не {a.session}")
    if any(r["task"] == a.task and "end" not in r for r in cast(list[Raw], st.get("runs") or [])):
        raise Refused(f"прогон {a.task} уже идёт: сначала run-end")
    if a.live_model:
        live_model_gate(parse_state(st))
    item: Raw = {"task": a.task, "session": a.session, "what": a.what, "commit": a.commit, "at": when(a.at),
                 "until": when(a.until), "checks": []}
    if a.condition:
        item["condition"] = a.condition
    cast(list[Raw], st.setdefault("runs", [])).append(item)


def c_run_check(st: Raw, a: argparse.Namespace) -> None:
    r = open_run(st, a.task)
    run = next(x for x in parse_state(st).runs if x.task == a.task and x.end is None)
    hs = [h for x, h in run_findings(st, parse_state(st)) if x == run and f"{h.at.astimezone():%H:%M}" == a.msg]
    if not hs:
        if any(c.msg in {h.id for h in heard_at(st, a.msg, run.at)} for c in run.checks):
            raise Refused(f"о сообщении в {a.msg} решение уже записано")
        raise Refused(f"в {a.msg} во время прогона {a.task} не находка от {run.session} и не о {a.task}")
    check: Raw = {"msg": hs[0].id, "at": now_iso()}
    if a.still_valid:
        check["why"] = a.still_valid
    lst(r, "checks").append(check)
    if a.stopped:
        r["end"] = {"at": now_iso(), "msg": hs[0].id}


def c_run_end(st: Raw, a: argparse.Namespace) -> None:
    r = open_run(st, a.task)
    end: Raw = {"at": when(a.at)}
    if "condition" in r:
        if not (a.met or a.unmet):
            raise Refused(f"у прогона условие «{r['condition']}»: выполнено ли — --met | --unmet, и --msg ЧЧ:ММ сессии")
        if a.msg is None:
            raise Refused("отметка условия — по сообщению сессии: --msg ЧЧ:ММ")
        hs = [h for h in heard_at(st, a.msg, datetime.fromisoformat(cast(str, r["at"]))) if h.who == r["session"]]
        if not hs:
            raise Refused(f"сообщения {r['session']} в {a.msg} во время прогона нет")
        end |= {"met": "met" if a.met else "unmet", "msg": hs[0].id}
    r["end"] = end


def c_stand_wait(st: Raw, a: argparse.Namespace) -> None:
    x = task_raw(st, a.task)
    why = STAND_WHY_FLAGS[a.why]
    if (why == "owner_word") != (a.ruling is not None):
        raise Refused("--ruling R-N — только и обязательно при --why owner-word")
    if why == "owner_word":
        live_ruling(st, cast(str, a.ruling))
    if why == "server" and not any(r.who == x["session"] and r.verdict == "server" for r in parse_state(st).red_causes):
        raise Refused(f"«сервер»: от {x['session']} нет записанного ответа, что падает сервер — ctl.py red-cause N --msg … --server")
    item: Raw = {"task": a.task, "why": why, "at": now_iso()}
    if a.ruling:
        item["ruling"] = a.ruling
    cast(list[Raw], st.setdefault("stand_waits", [])).append(item)


def c_forget(st: Raw, a: argparse.Namespace) -> None:
    """Remove a decision or a milestone recorded by mistake; refused while a reconciliation or another record points at it."""
    if any(x.get("superseded_by") == a.id for sec in ("decisions", "rulings", "milestones") for x in lst(st, sec)):
        raise Refused(f"{a.id}: им заменена другая запись — сначала сними замену")
    if a.id.startswith("M-"):
        find(lst(st, "milestones"), "id", a.id, "веха")
        st["milestones"] = [x for x in lst(st, "milestones") if x["id"] != a.id]
        return
    find(lst(st, "decisions"), "id", a.id, "решение")
    if any(x.get("superseded_by") == a.id for x in lst(st, "decisions")):
        raise Refused(f"{a.id}: им заменено другое решение — сначала сними замену")
    rec = st.get("reconciled")
    if isinstance(rec, dict) and any(x.get("decision") == a.id for x in lst(cast(Raw, rec), "items")):
        raise Refused(f"{a.id}: на него ссылается сверка — сначала переотметь сообщение")
    st["decisions"] = [x for x in lst(st, "decisions") if x["id"] != a.id]


SECTION_OF = {"D-": "decisions", "R-": "rulings", "M-": "milestones"}


def c_supersede(st: Raw, a: argparse.Namespace) -> None:
    """Replaced (--by) or taken back with no replacement (--why): marked, never removed. A milestone may be replaced by any."""
    if (a.by is None) == (a.why is None):
        raise Refused("нужно одно: --by ID (чем заменено) или --why «почему снято без замены»")
    sec = SECTION_OF.get(a.id[:2])
    if sec is None:
        raise Refused(f"{a.id}: заменяются решения (D-), слова владельца (R-) и вехи (M-)")
    x = find(lst(st, sec), "id", a.id, "запись")
    if a.why is not None:
        x.pop("superseded_by", None)
        x["withdrawn"] = a.why
        return
    if a.id == a.by:
        raise Refused("запись не заменяет саму себя")
    if a.id[:2] != "M-" and a.id[:2] != a.by[:2]:
        raise Refused("решение заменяет решение того же ряда: D-… на D-…, R-… (владельца) на R-…")
    by_sec = SECTION_OF.get(a.by[:2])
    if by_sec is None:
        raise Refused(f"{a.by}: заменить можно решением (D-), словом владельца (R-) или вехой (M-)")
    find(lst(st, by_sec), "id", a.by, "запись")
    x.pop("withdrawn", None)
    x["superseded_by"] = a.by


def until(item: Raw, a: argparse.Namespace) -> Raw:
    if getattr(a, "until", None):
        item["until"] = when(a.until)
    return item


def c_milestone(st: Raw, a: argparse.Namespace) -> None:
    card(st, a.session)["updated"] = now_iso()  # a step is a change of the card
    ms = lst(st, "milestones")
    mid = next_id(ms, "M")
    ms.append(until(with_detail({"id": mid, "at": when(a.at), "session": a.session, "text": a.text}, a), a))
    print(mid)


_WORD = re.compile(r"\w+")
ABOUT_MIN_WORDS = 4   # «отмена задач» says nothing; a subject plus the question it answers needs at least this


def ruling_about(text: str, about: str | None) -> str:
    """What his words are about: required, a few words at least, and not his words again."""
    if not about:
        raise Refused("решение владельца без --about «о чём»: предмет, вопрос, на который он отвечал, что из этого следует "
                      "(или --ask A-N — о чём возьмётся из запроса)")
    plain(about, "about")
    words = _WORD.findall(about.lower())
    if len(words) < ABOUT_MIN_WORDS:
        raise Refused(f"--about из {len(words)} слов: нужно хотя бы {ABOUT_MIN_WORDS} — предмет и вопрос: {about!r}")
    if set(words) <= set(_WORD.findall(text.lower())):
        raise Refused(f"--about повторяет его слова и не говорит, о чём они: {about!r}")
    return about


def c_ruling(st: Raw, a: argparse.Namespace) -> None:
    n = max((int(cast(str, x["id"])[2:]) for x in lst(st, "rulings")), default=0) + 1
    about = a.about or (cast(str, find(lst(st, "owner_asks"), "id", a.ask, "пункт для владельца")["what"]) if a.ask else None)
    item: Raw = {"id": f"R-{n}", "at": when(a.at), "text": a.text, "about": ruling_about(a.text, about), "area": a.area}
    if a.session:
        card(st, a.session)
        item["session"] = a.session
    lst(st, "rulings").append(with_detail(until(item, a), a))
    if a.ask:   # his answer closes the request it answers: one word of his, one command
        c_close(st, argparse.Namespace(id=a.ask, answer=a.text, read=a.read, at=a.at))
    if a.msg:   # and marks his message as recorded by this ruling
        c_owner_reconcile(st, argparse.Namespace(ref=a.msg, ruling=item["id"], ask=None, decision=None, none=False,
                                                 slip=a.slip, no_slip=a.no_slip))
    elif a.slip or a.no_slip:
        raise Refused("--slip/--no-slip — с --msg: к какому его сообщению")


DISPATCHER_LOG = SETTINGS.dispatcher_log
DISPATCHER_NAME = SETTINGS.dispatcher_name   # the dispatcher session's title: how a newer file of it is recognised
DISPATCHER_STALE = timedelta(minutes=15)


def log_session_id(path: Path) -> str:
    """The session UUID for either a Claude Code `<uuid>.jsonl` or an Antigravity `brain/<uuid>/.system_generated/logs/transcript*.jsonl`."""
    if path.name in ("transcript.jsonl", "transcript_full.jsonl") and path.parent.name == "logs" \
            and path.parent.parent.name == ".system_generated":
        return path.parent.parent.parent.name
    return path.stem


def agy_transcript_for(session_id: str) -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "brain" / session_id / ".system_generated" / "logs" / "transcript_full.jsonl"


def dispatcher_sids(st: State) -> frozenset[str]:
    """The dispatcher's own log ids: never a session's, whoever ran the command."""
    return frozenset(log_session_id(Path(p)) for p in st.dispatcher_logs)


def sid_names(st: State) -> dict[str, str]:
    """Log id → the session it belongs to: the dispatcher's logs by its name, others by the tasks that recorded them."""
    disp = dispatcher_sids(st)
    out = {sid: t.session for t in (st.timing.tasks if st.timing else ()) for sid in t.sids if sid not in disp}
    return out | {sid: DISPATCHER_NAME for sid in disp}


def dispatcher_paths(logs: Sequence[str]) -> list[Path]:
    """The listed files of the dispatcher's record, or the one default before any is listed."""
    return [Path(x) for x in logs] or ([DISPATCHER_LOG] if DISPATCHER_LOG else [])


def dispatcher_files(st: Raw) -> list[Path]:
    return dispatcher_paths(cast(list[str], st.get("dispatcher_logs") or []))


FOUND_CACHE = STATE.with_name("dispatcher-cache.json")   # what was read from each record file, and up to where
FOUND_V = 7   # what an entry holds; an entry of another version is read again from the start
TAIL = 4096   # bytes before the kept offset that must still match, or the file was replaced and is read again
_found: dict[tuple[str, int, int, int], reconcile.Found] = {}   # within one call: each file is read once


def record_found(f: Path, cache: dict[str, Raw]) -> reconcile.Found:
    """What one record file holds: the cached part if the file still starts with the bytes it was read from, plus the rest."""
    try:
        stt = f.stat()
        key = (str(f), stt.st_ino, stt.st_size, stt.st_mtime_ns)
        if key in _found:
            return _found[key]
        with f.open("rb") as h:
            c = cache.get(str(f))
            off, old = 0, reconcile.Found()
            if isinstance(c, dict) and c.get("v") == FOUND_V and c.get("ino") == stt.st_ino and isinstance(c.get("offset"), int) \
                    and 0 < cast(int, c["offset"]) <= stt.st_size:
                o = cast(int, c["offset"])
                h.seek(max(0, o - TAIL))
                if hashlib.sha1(h.read(o - max(0, o - TAIL))).hexdigest() == c.get("tail"):
                    off, old = o, reconcile.found_from_json(cast(dict[str, list[list[Any]]], c["found"]))
            h.seek(off)
            new = h.read()
    except OSError as e:
        raise Refused(f"запись сессии диспетчера недоступна ({f}): {e.strerror}") from e
    end = new.rfind(b"\n") + 1   # a line still being written waits for the next call
    got = old + reconcile.scan(new[:end].decode("utf-8", errors="replace").splitlines(), old.turn)
    if end == 0 and off > 0:   # nothing new: the cached entry stands as it is
        _found[key] = got
        return got
    off += end
    with f.open("rb") as h:
        h.seek(max(0, off - TAIL))
        tail = hashlib.sha1(h.read(off - max(0, off - TAIL))).hexdigest()
    cache[str(f)] = {"v": FOUND_V, "ino": stt.st_ino, "offset": off, "tail": tail, "found": reconcile.found_to_json(got)}
    _found[key] = got
    return got


SLIPS_READ = STATE.with_name("slips-read")   # touched by slips and handover
HANDOVER_READ = STATE.with_name("handover-read")   # touched by handover


def dispatcher_id_file() -> Path | None:
    """Where the after-compaction hook reads the dispatcher's session id: beside its stamp."""
    return SETTINGS.compacted_at.with_name("dispatcher-session-id") if SETTINGS.compacted_at is not None else None


def recorded_id(named: Path) -> str:
    return named.read_text(encoding="utf-8").strip() if named.exists() else ""


def current_session_id() -> str:
    """Current CLI session id: Claude Code's session id, or Antigravity's conversation id."""
    return (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()


def mark_read(*marks: Path) -> None:
    """Only the dispatcher's own session marks a reading: another session's look does not open its gate (22 Dec)."""
    named = dispatcher_id_file()
    want = recorded_id(named) if named is not None else ""
    if want and current_session_id() == want:
        for m in marks:
            m.touch()
        return
    why = f"команду запустила не сессия диспетчера (её номер — в {named})" if want else f"номер сессии диспетчера не записан ({named})"
    print(f"отметка о прочтении не поставлена: {why}", file=sys.stderr)


def compacted_at(st: Raw) -> datetime | None:
    """The last compaction: from the record, or the time the after-compaction hook wrote, whichever is later."""
    try:
        seen = list(dispatcher_found(st).compacts)
    except Refused:   # no readable record
        seen = []
    f = SETTINGS.compacted_at
    if f is not None and f.exists():
        try:
            seen.append(datetime.fromisoformat(f.read_text(encoding="utf-8").strip()).astimezone())
        except ValueError:   # an unreadable stamp still says it happened: its file time
            seen.append(datetime.fromtimestamp(f.stat().st_mtime).astimezone())
    return max(seen, default=None)


def slips_read_gate(st: Raw) -> None:
    """11 Dec, 17 Dec: after the last compaction handover and the slips are read before anything is decided or sent."""
    last = compacted_at(st)
    if last is None:
        return
    if unread := [c for c, m in (("handover", HANDOVER_READ), ("slips", SLIPS_READ))
                  if not m.exists() or m.stat().st_mtime < last.timestamp()]:
        raise Refused(f"разговор сжат в {last.astimezone():%H:%M}, после этого не прочитано: "
                      + ", ".join(f"ctl.py {c}" for c in unread))


def slips_block(s: State, now: datetime) -> str:
    """What handover opens with: slips nothing holds yet, and all of the last three days, whole."""
    ss = state_model.slip_states(s.slips)
    xs = [x for x in s.slips if ss[x.id] in ("open", "broken") or now - x.at <= timedelta(days=3)]
    return "\n".join(["ПРОМАХИ (без ограничения и за трое суток):", *(
        f"  {x.id} {x.at.astimezone():%d.%m %H:%M} [{state_model.SLIP_STATES[ss[x.id]]}] {x.who}: {x.what} — «{x.said}»; "
        f"вместо: {x.fix}" for x in xs)] or ["  нет"])


def dispatcher_found(st: Raw) -> reconcile.Found:
    """Everything the parsers need from the listed record files, reading only what was added since the last call."""
    files = dispatcher_files(st)
    try:   # every file already read in this call and unchanged since: the cache file is not opened again
        keys = [(str(f), (s := f.stat()).st_ino, s.st_size, s.st_mtime_ns) for f in files]
        if keys and all(k in _found for k in keys):
            return sum((_found[k] for k in keys), reconcile.Found())
    except OSError:
        pass
    try:
        cache = cast(dict[str, Raw], json.loads(FOUND_CACHE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        cache = {}
    entries = {k: id(v) for k, v in cache.items()}
    out = reconcile.Found()
    for f in files:
        out = out + record_found(f, cache)
    kept = {k: v for k, v in cache.items() if k in {str(f) for f in files}}
    if {k: id(v) for k, v in kept.items()} != entries:   # an entry was rewritten, added or dropped
        tmp = FOUND_CACHE.with_suffix(f".{os.getpid()}.tmp")   # no lock on reads: each writer its own temp file
        tmp.write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, FOUND_CACHE)
    return out


def dispatcher_stale(st: Raw) -> str | None:
    """The listed record stopped while a newer file titled as the dispatcher exists: the tool reads the wrong record."""
    files = [f for f in dispatcher_files(st) if f.exists()]
    if not files:
        return None
    last = max(f.stat().st_mtime for f in files)
    if datetime.now().timestamp() - last <= DISPATCHER_STALE.total_seconds():
        return None
    title = re.compile(rf'"customTitle":\s*"{re.escape(DISPATCHER_NAME)}(?: \(\d+\))?"')   # a reopened window: «name (2)»
    newer = [f for f in files[-1].parent.glob("*.jsonl") if f not in files and f.stat().st_mtime > last
             and title.search(f.read_text(encoding="utf-8", errors="replace"))]
    if not newer:
        return None
    return (f"‼ журнал диспетчера устарел: последняя запись {datetime.fromtimestamp(last):%H:%M}, свежее — {newer[0].name}; "
            f"ctl.py dispatcher-log {newer[0]}")


def c_dispatcher_log(st: Raw, a: argparse.Namespace) -> None:
    cand = Path(a.path).expanduser()
    if not cand.is_file() and (agy := agy_transcript_for(a.path)).is_file():
        cand = agy
    f = cand.resolve()
    if not f.is_file():
        raise Refused(f"файл не найден: {f}")
    logs = cast(list[str], st.setdefault("dispatcher_logs", []))
    named = dispatcher_id_file()
    sid = log_session_id(f)
    own = os.environ.get("CLAUDE_CODE_SESSION_ID") == sid   # the dispatcher adds its own record: it is the session now
    if str(f) in logs:
        if not own or logs[-1] == str(f) and (named is None or recorded_id(named) == sid):
            raise Refused(f"уже в списке: {f}")
        logs.remove(str(f))   # reopened: the last listed is the current one
    logs.append(str(f))
    if named is None:
        return
    if own:
        named.parent.mkdir(parents=True, exist_ok=True)
        named.write_text(sid + "\n", encoding="utf-8")
        print(f"номер сессии диспетчера: {sid} ({named})")
    else:
        print(f"номер сессии диспетчера не менялся ({named}): команду запустила не эта сессия")


def sent_since(st: Raw) -> tuple[list[reconcile.Sent], set[str]]:
    """The dispatcher's sent messages since the reconciliation start, and the ids already reconciled."""
    if not isinstance(st.get("reconciled"), dict):
        raise Refused("сверка не начата: ctl.py reconcile --start ЧЧ:ММ (с какого времени спрашивать)")
    sent = auto_reconcile(st)
    return sent, reconciled_ids(st) | closed_ids(st)


def no_overdue(st: Raw) -> None:
    sent, done = sent_since(st)
    late = reconcile.overdue(sent, done, datetime.now().astimezone())
    if late:
        first = late[0]
        raise Refused(f"несверенных сообщений старше 30 минут: {len(late)}; первое — "
                      f"{first.at.astimezone():%H:%M} → {first.to}: {first.summary!r}. Сначала ctl.py unrecorded")


def owner_since(st: Raw) -> tuple[list[reconcile.Said], set[str]]:
    """The owner's own messages since the last «проверено» (or the reconciliation start), and those already marked."""
    r, ck = st.get("reconciled"), st.get("checked")
    if not isinstance(r, dict):
        raise Refused("сверка не начата: ctl.py reconcile --start ЧЧ:ММ (с какого времени спрашивать)")
    since = cast(Raw, ck)["at"] if isinstance(ck, dict) else cast(Raw, r)["since"]
    said = reconcile.said_since(dispatcher_found(st).said, datetime.fromisoformat(cast(str, since)))
    o = st.get("owner_reconciled")
    return said, {cast(str, x["id"]) for x in lst(cast(Raw, o), "items")} if isinstance(o, dict) else set()


def no_unanswered(st: Raw) -> None:
    said, done = owner_since(st)
    left = reconcile.unanswered(said, done)
    if left:
        raise Refused(f"сообщений владельца без отметки: {len(left)}. Сначала ctl.py unanswered, затем ctl.py "
                      "owner-reconcile НОМЕР --ask A-N | --ruling R-N | --decision D-N | --none")


def no_stale_asks(st: Raw, since: datetime | None = None) -> None:
    """Every open request is confirmed as still needed at each look; one made since the last look counts as confirmed.
    `since`: a publish with no look before it asks for a confirmation at least that late."""
    ck = st.get("checked")
    if not isinstance(ck, dict):
        return
    prev = datetime.fromisoformat(cast(str, cast(Raw, ck)["at"]))
    prev = max(prev, since) if since else prev
    # >=: times are kept to the minute, so a confirmation in the minute of the last look still counts.
    # every urgency alike, «whenever» too
    stale = [cast(str, x["id"]) for x in lst(st, "owner_asks") if x["state"] == "open"
             and datetime.fromisoformat(cast(str, x.get("confirmed") or x["since"])) < prev]
    if stale:
        ids = " ".join(stale)
        raise Refused(f"открытые запросы не подтверждены с прошлой проверки: {', '.join(stale)}. Ещё нужны — "
                      f"ctl.py still-open {ids}; уже не нужны — ctl.py close")


def c_still_open(st: Raw, a: argparse.Namespace) -> None:
    at = when(a.at)
    for i in a.ids:
        x = find(lst(st, "owner_asks"), "id", i, "пункт для владельца")
        if x["state"] != "open":
            raise Refused(f"{i} уже закрыт")
        x["confirmed"] = at


OWNER_REFS = {"ask": ("owner_asks", "пункт для владельца"), "ruling": ("rulings", "решение владельца"),
              "decision": ("decisions", "решение")}


def c_owner_reconcile(st: Raw, a: argparse.Namespace) -> None:
    said, done = owner_since(st)
    todo = reconcile.unanswered(said, done)
    if a.ref.isdigit():
        n = int(a.ref)
        if not 1 <= n <= len(todo):
            raise Refused(f"номера {n} нет: без отметки {len(todo)}")
        hit = [todo[n - 1]]
    else:
        hit = [s for s in todo if at_ref(a.ref, s.at)]
        if len(hit) != 1:
            raise Refused(f"{a.ref}: подходит {len(hit)} сообщений без отметки; назови номер из ctl.py unanswered")
    handled: Raw = {"kind": "none"}
    for kind, (section, noun) in OWNER_REFS.items():
        ref = getattr(a, kind)
        if ref:
            x = find(lst(st, section), "id", ref, noun)
            if kind == "ruling" and not x.get("about"):
                raise Refused(f"у {ref} нет «о чём»: сначала ctl.py reword ruling {ref} --about …")
            handled = {"kind": kind, "ref": ref}
    if (a.slip is None) == (a.no_slip is None):   # every message of his passes the question «did he point at a slip?»
        raise Refused("владелец указал на промах? Нужно одно из двух: --slip S-N (сначала ctl.py slip …) "
                      "или --no-slip «почему не промах»")
    if a.no_slip is not None:
        why = " ".join(a.no_slip.split())
        if not why:
            raise Refused("--no-slip: нужна причина одной фразой — почему это сообщение не указывает на промах")
        seen = {" ".join(o.no_slip.split()).casefold(): o.head for o in parse_state(st).owner_reconciled if o.no_slip}
        if why.casefold() in seen:
            raise Refused(f"та же причина уже записана для «{seen[why.casefold()]}»: «не промах» решается по каждому "
                          "сообщению отдельно — напиши, почему не промах именно это")
    s = hit[0]
    item: Raw = {"id": s.id, "at": s.at.isoformat(timespec="seconds"), "head": s.head, "handled": handled}
    if a.slip:
        find(cast(list[Raw], st.get("slips") or []), "id", a.slip, "промах")
        item["slip"] = a.slip
    else:
        item["no_slip"] = " ".join(cast(str, a.no_slip).split())
    o = cast(Raw, st.setdefault("owner_reconciled", {"items": []}))
    lst(o, "items").append(item)


def c_slip(st: Raw, a: argparse.Namespace) -> None:
    """A slip the owner pointed at: whose, what, his words, what it cost, what holds it from repeating."""
    slips = cast(list[Raw], st.setdefault("slips", []))
    sid = next_id(slips, "S")
    item: Raw = {"id": sid, "at": when(a.at), "who": a.who, "what": a.what, "said": a.said, "cost": a.cost, "fix": a.fix,
                 "fix_kind": a.fix_kind}
    if a.repeat:
        find(slips, "id", a.repeat, "промах")
        item["repeat"] = a.repeat
    if a.ref:
        item["ref"] = a.ref
    failed = a.repeat and state_model.slip_states(parse_state(st).slips)[a.repeat] == "held"
    slips.append(with_detail(item, a))
    print(sid)
    if failed:
        print(f"\n!!! ОХРАНА НЕ СРАБОТАЛА: {a.repeat} было помечено «ограничено», а владелец указал на то же снова ({sid}).\n"
              f"!!! Чини охрану, затем: ctl.py slip-guard {a.repeat} --what … --proof …")


def c_slip_guard(st: Raw, a: argparse.Namespace) -> None:
    """A real restriction now holds this slip: what refuses, and the command or test that shows it."""
    find(cast(list[Raw], st.get("slips") or []), "id", a.id, "промах")["hold"] = {
        "kind": "guarded", "what": a.holds, "proof": a.proof, "at": now_iso()}


def c_slip_no_guard(st: Raw, a: argparse.Namespace) -> None:
    find(cast(list[Raw], st.get("slips") or []), "id", a.id, "промах")["hold"] = {"kind": "no_guard", "why": a.reason, "at": now_iso()}


def page_hash() -> str:
    """The look of the owner's page: its template and styles, without the data."""
    return hashlib.sha256(b"".join((Path(__file__).parent / f).read_bytes() for f in ("index.html", "owner-carbon.css"))).hexdigest()[:16]


def c_page_accepted(st: Raw, a: argparse.Namespace) -> None:
    if a.judge == "user":
        raise Refused(USER_CHECK_OFF)
    cast(list[Raw], st.setdefault("page_accepted", [])).append({"at": now_iso(), "by": a.judge, "verdict": a.verdict, "hash": page_hash()})


def page_unaccepted(st: Raw) -> str | None:
    """Who has not accepted the page as it looks now; None when the interface advisor did."""
    h = page_hash()
    seen = {p.by for p in parse_state(st).page_accepted if p.hash == h}
    left = [w for k, w in (("advisor", "советник по интерфейсу"),) if k not in seen]
    return (f"вид страницы изменился после приёмки, не принимали: {', '.join(left)} — после прохода: "
            "ctl.py page-accepted --by advisor --verdict …") if left else None


def c_watcher(st: Raw, a: argparse.Namespace) -> None:
    """The list a fresh dispatcher raises its background watchers from; the tool itself runs none of them."""
    ws = cast(list[Raw], st.setdefault("watchers", []))
    old = [w for w in ws if w["name"] == a.name]
    if a.action == "remove" and not old:
        raise Refused(f"сторожа {a.name} в списке нет")
    if a.action == "add" and not (a.cmd_line and a.watches):
        raise Refused("watcher add: нужны --cmd и --why")
    ws[:] = [w for w in ws if w["name"] != a.name]   # add replaces a watcher of the same name
    if a.action == "add":
        ws.append({"name": a.name, "cmd": a.cmd_line, "why": a.watches})
    print("ok")


DECISION_WORDS = re.compile(r"\b(решение|решаю|принимаю|согласен|убери|делай)\b", re.I)
NONE_ROW, NONE_WINDOW = 3, timedelta(minutes=1)   # more «nothing to record» in a row within a minute is a batch


_whys: set[str] = set()   # reasons given in this process: a batch names its own reason per message


def none_gate(st: Raw, text: str, decision: str | None, why: str | None = None) -> None:
    """A mark with no record: refused on words of a decision, and as the fourth in a row within a minute unless each
    names its own reason (--why), which shows the message was read; the same reason twice is refused."""
    if decision is not None:
        find(lst(st, "decisions"), "id", decision, "решение")
        st["nones"] = []
        return
    if ws := unnegated(DECISION_WORDS, text):
        raise Refused(f"в сообщении слово решения «{ws[0].group(0)}»: запиши ctl.py decide …, затем отметь с --decision D-N")
    if why is not None:
        key = " ".join(why.split()).casefold()
        if not key:
            raise Refused("--why: причина одной фразой — почему записывать нечего")
        if key in _whys:
            raise Refused(f"причина «{why}» уже дана другому сообщению: у каждого своя")
        _whys.add(key)
        return
    now = datetime.now().astimezone()
    recent = [t for t in parse_state(st).nones if now - t <= NONE_WINDOW]
    if len(recent) >= NONE_ROW:
        raise Refused(f"«записывать нечего» {NONE_ROW + 1}-й раз подряд за минуту: сверка пачкой не принимается — "
                      "прочти сообщение; решение — ctl.py decide …, затем --decision D-N")
    st["nones"] = [t.isoformat(timespec="seconds") for t in recent] + [now.isoformat(timespec="seconds")]


DECISION_LEAD = timedelta(minutes=10)   # log, 10.12: 84 % of messages within 10 min of their decision, the rest a long tail


def recorded_for(decided: datetime, sent_at: datetime) -> bool:
    """The decision is not an old one: written at most DECISION_LEAD before the message, or after it."""
    return sent_at - decided <= DECISION_LEAD


def decision_before(st: Raw, did: str, sent_at: datetime) -> None:
    """A message is matched only to a decision recorded just before it (or after): an old number is not a new decision."""
    at = datetime.fromisoformat(cast(str, find(lst(st, "decisions"), "id", did, "решение")["at"]))
    if not recorded_for(at, sent_at):
        raise Refused(f"{did} записано {at.astimezone():%d.%m %H:%M}, сообщение ушло {sent_at.astimezone():%d.%m %H:%M} — "
                      f"больше {timing.minutes(DECISION_LEAD)} мин раньше: запиши новое решение (ctl.py decide) или --none")


def write_one(st: Raw, a: argparse.Namespace) -> None:
    for f in OWNER_FIELDS:
        if (f == "text" and a.cmd == "ruling") or (f == "text" and a.cmd == "reword" and a.kind == "ruling"):
            continue   # his words are kept verbatim; «about» carries the checks
        v = getattr(a, f, None)
        for x in v if isinstance(v, list) else [v]:
            for y in x if isinstance(x, list) else [x]:  # --answer Q-N «text» arrives as a pair
                plain(y, f)
    WRITES[a.cmd](st, a)
    parse_state(st)


BATCHABLE = frozenset({"track", "reconcile", "owner-reconcile"})


def c_batch(st: Raw, a: argparse.Namespace) -> None:
    """Many marks in one call, one command per line; all or nothing: a refused line refuses the batch."""
    lines = [x for x in Path(a.file).read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines:
        raise Refused("пакет пуст")
    p = parser()
    for i, line in enumerate(lines, 1):
        try:
            sa = p.parse_args(shlex.split(line))
        except SystemExit:
            raise Refused(f"строка {i}: команда не разобрана — {line}") from None
        if sa.cmd not in BATCHABLE:
            raise Refused(f"строка {i}: в пакете только {', '.join(sorted(BATCHABLE))}, а не {sa.cmd}")
        try:
            write_one(st, sa)
        except Refused as e:
            raise Refused(f"строка {i} ({line}): {e}") from None


def c_reconcile(st: Raw, a: argparse.Namespace) -> None:
    slips_read_gate(st)
    if a.start:
        st.setdefault("reconciled", {"since": when(a.start), "items": []})
        cast(Raw, st["reconciled"])["since"] = when(a.start)
        return
    if not a.ref or (a.decision is None) == (not a.none):
        raise Refused("нужно: reconcile НОМЕР|ЧЧ:ММ … --decision D-N | --none, или reconcile --start ЧЧ:ММ")
    if len(a.ref) > 1 and (a.none or a.slip):
        raise Refused("несколько сообщений одной командой — только с --decision; --none и --slip у каждого свои")
    sent, done = sent_since(st)
    seen: set[str] = set()
    for ref in a.ref:
        mid = reconcile_one(st, a, ref, sent, done)
        if mid in seen:
            raise Refused(f"{ref}: это сообщение в команде уже названо")
        seen.add(mid)


def reconcile_one(st: Raw, a: argparse.Namespace, ref: str, sent: Sequence[reconcile.Sent], done: Container[str]) -> str:
    """Mark the message `ref` names, or change its mark; the message's id."""
    s = numbered(sent, ref) if ref.isdigit() else sent_at(sent, ref, done)
    rec_items = lst(cast(Raw, st["reconciled"]), "items")
    item = next((x for x in rec_items if x["id"] == s.id), None)
    if item is None and s.id in done:
        raise Refused(f"{ref}: это сообщение закрыто вместе с хвостом прежнего диспетчера")
    if a.decision:
        decision_before(st, a.decision, s.at)
    none_gate(st, s.words, a.decision, a.why)
    if a.slip is None:   # a refused message is still recorded, as the slip it is
        if item is None:
            to_session_gate(parse_state(st), s.words, s.at, SETTINGS.limit_cap)
    elif datetime.fromisoformat(cast(str, find(lst(st, "slips"), "id", a.slip, "промах")["at"])) < s.at:
        raise Refused(f"{a.slip} записан раньше сообщения: промах об этом сообщении — ctl.py slip …, потом его номер")
    if item is None:
        item = sent_item(s)
        rec_items.append(item)
    else:
        item["changed"] = now_iso()
        item.pop("decision", None)
    item.update({k: v for k, v in (("why", a.why), ("decision", a.decision), ("slip", a.slip)) if v})
    return s.id


def numbered[T](every: Sequence[T], ref: str) -> T:
    """The message with this number. A number is its place among all, not among those left: a mark never shifts it."""
    if not 1 <= int(ref) <= len(every):
        raise Refused(f"номера {ref} нет: сообщений {len(every)}")
    return every[int(ref) - 1]


def sent_at(sent: Sequence[reconcile.Sent], ref: str, done: Container[str]) -> reconcile.Sent:
    """The message of this time: on the day of the one that waits, if one does; two of one time are told by number."""
    hit = [s for s in sent if at_ref(ref, s.at)]
    days = {s.at.astimezone().date() for s in hit if s.id not in done}
    hit = [s for s in hit if not days or s.at.astimezone().date() in days]
    if len(hit) != 1:
        raise Refused(f"{ref}: подходит {len(hit)} сообщений; назови номер из ctl.py unrecorded")
    return hit[0]


# ---------- agents' deadlines ----------

TRACKER = SETTINGS.tracker
TIMING_CMDS = {"batch", "review", "timing", "task", "task-start", "task-done", "task-more", "task-cause", "measure", "track", "estimate", "task-wait"}


def timing_raw(st: Raw) -> Raw:
    t = st.get("timing")
    if not isinstance(t, dict):
        raise Refused("сроки не начаты: ctl.py timing --start ЧЧ:ММ (с какого времени спрашивать о сообщениях)")
    return cast(Raw, t)


def task_raw(st: Raw, tid: str) -> Raw:
    return find(lst(timing_raw(st), "tasks"), "id", tid, "задача")


def next_id(items: list[Raw], prefix: str) -> str:
    return f"{prefix}-{max((int(cast(str, x['id'])[2:]) for x in items), default=0) + 1}"


def c_timing(st: Raw, a: argparse.Namespace) -> None:
    t = st.get("timing")
    if not isinstance(t, dict):
        if not a.start:
            raise Refused("первый запуск: ctl.py timing --start ЧЧ:ММ")
        t = st["timing"] = {"since": when(a.start), "threshold": 0.25, "tasks": [], "causes": [], "measures": [],
                            "marks": []}
    elif a.start:
        cast(Raw, t)["since"] = when(a.start)
    if a.threshold is not None:
        cast(Raw, t)["threshold"] = a.threshold
    if a.review_hours is not None:
        cast(Raw, t)["review_hours"] = a.review_hours
    if a.split_minutes is not None:
        cast(Raw, t)["split_minutes"] = a.split_minutes
    if a.checkin_every is not None:
        cast(Raw, t)["checkin_every"] = a.checkin_every


def c_review(st: Raw, a: argparse.Namespace) -> None:
    """A look through a session's order of work with minutes: what was found, how many speed-ups taken."""
    item: Raw = {"at": when(a.at), "session": a.session, "found": a.found, "taken": a.taken}
    if a.decision:
        find(lst(st, "decisions"), "id", a.decision, "решение")
        item["decision"] = a.decision
    cast(list[Raw], timing_raw(st).setdefault("reviews", [])).append(with_detail(item, a))


def messages(st: Raw) -> tuple[list[reconcile.Sent], list[reconcile.Heard], set[str]]:
    """The dispatcher's sent messages and the sessions' messages since the deadlines start, and the marked ids."""
    t = timing_raw(st)
    since = datetime.fromisoformat(cast(str, t["since"]))
    found = dispatcher_found(st)
    return (reconcile.sent_since(found.sent, since), reconcile.heard_since(found.heard, since),
            {cast(str, x["id"]) for x in lst(t, "marks")})


Pending = reconcile.Sent | reconcile.Heard


def reconciled_ids(st: Raw) -> set[str]:
    r = st.get("reconciled")
    return {cast(str, x["id"]) for x in lst(cast(Raw, r), "items")} if isinstance(r, dict) else set()


def auto_reconcile(st: Raw) -> list[reconcile.Sent]:
    """The messages sent since the reconciliation start; those that need no mark by hand get theirs (22 Dec). The mark is
    written, not worked out anew: a cap or a stop changed later does not reopen an old message."""
    s = parse_state(st)
    if s.reconciled is None:
        return []
    sent = reconcile.sent_since(dispatcher_found(st).sent, s.reconciled.since)
    done = reconciled_ids(st) | closed_ids(st)
    for m, by in settled(sent, done, s, SETTINGS.limit_cap):
        lst(cast(Raw, st["reconciled"]), "items").append(sent_item(m) | ({"decision": by} if by else {}))
    return sent


def sent_item(m: reconcile.Sent) -> Raw:
    return {"id": m.id, "at": m.at.isoformat(timespec="seconds"), "to": m.to, "summary": m.summary}


def settled(sent: Sequence[reconcile.Sent], done: Container[str], s: State, cap: int | None) -> list[tuple[reconcile.Sent, str | None]]:
    """Messages that need no mark by hand, each with its decision: a round's, one with no words of a decision, one whose
    decision is written down within DECISION_LEAD of it and names the session, one the day's decision covers. One an order to a session breaks never is."""
    draws = s.rounds.draws if s.rounds else ()
    out: list[tuple[reconcile.Sent, str | None]] = []
    for m in sent:
        if m.id in done or session_breach(s, m.words, m.at, cap):
            continue
        if not unnegated(DECISION_WORDS, m.words) or rounds.of_round(m, sent, draws):
            out.append((m, None))
        elif near := [d for d in s.decisions if d.covers is None and recorded_for(d.at, m.at)
                      and d.at - m.at <= DECISION_LEAD and names_session(d, m.to, s)]:
            out.append((m, min(near, key=lambda d: abs(d.at - m.at)).id))
        elif not OWN_RECORD.search(m.words) and (day := days_decision(s.decisions, m.at)):
            out.append((m, day.id))
    return out


OWN_RECORD = re.compile(rf"владел|\bowner|{MERGE_WORD.pattern}|\bвыпус|релиз|\breleas|продукт|\bproduct", re.I)
"""His words, a merge, a release or the product: such a message needs its own decision, never the day's."""


def days_decision(decisions: Sequence[state_model.Decision], at: datetime) -> state_model.Decision | None:
    """The one decision covering that day's handing out and passing on, in force."""
    return next((d for d in decisions if d.covers == "day" and d.superseded_by is None and d.withdrawn is None
                 and d.at.astimezone().date() == at.astimezone().date()), None)


def names_session(d: state_model.Decision, session: str, s: State) -> bool:
    """The decision is about the session: recorded for it, or its text names it or a task of its own."""
    text = f"{d.what} {d.why} {d.detail or ''}"
    own = {t.id for t in (s.timing.tasks if s.timing else ()) if t.session == session}
    return d.session == session or not own.isdisjoint(tasks_named(text)) \
        or re.search(rf"(?<![\w-]){re.escape(session)}(?![\w-])", text) is not None


def tasks_named(text: str) -> set[str]:
    return set(re.findall(rf"\b{state_model.TASK_ID.pattern}\b", text))


def closed_ids(st: Raw) -> set[str]:
    """What was closed with the previous dispatcher's rest."""
    tm = parse_state(st).timing
    return {m.id for c in tm.closed for m in c.items} if tm is not None else set()


def open_tasks(tm: state_model.Timing) -> dict[str, str]:
    """The dispatcher's tasks not ended yet: id -> session."""
    return {t.id: t.session for t in state_model.orders(tm.tasks) if isinstance(t.phase, timing.Waiting | timing.Running)}


def untracked(st: Raw) -> list[Pending]:
    """Messages nothing in the records accounts for, oldest first. Accounted (22 Dec): marked, by hand or by auto_track;
    sent and reconciled, unless it names a task still open; closed with the previous dispatcher's rest."""
    auto_track(st)
    sent, _, done = messages(st)
    tm = parse_state(st).timing
    assert tm is not None
    tasks = open_tasks(tm).keys()
    reconciled = reconciled_ids(st)
    done |= closed_ids(st) | {m.id for m in sent if m.id in reconciled
                              and tasks.isdisjoint(tasks_named(m.words))}
    return [m for m in all_messages(st) if m.id not in done]


def describe(m: Pending) -> str:
    if isinstance(m, reconcile.Sent):
        return f"{m.at.astimezone():%H:%M:%S} → {m.to}: {m.summary}"
    return f"{m.at.astimezone():%H:%M:%S} ← {m.who}: {m.head}"


def all_messages(st: Raw) -> list[Pending]:
    """Both ways, oldest first: what `untracked` numbers its messages by."""
    sent, heard, _ = messages(st)
    return sorted((*sent, *heard), key=lambda m: m.at)


def pick(st: Raw, ref: str) -> Pending:
    """By its number in `untracked`, or by its time: a listed one, or one of the last day not yet tied to a task."""
    todo = untracked(st)
    if ref.isdigit():
        m = numbered(all_messages(st), ref)
        if m not in todo:
            raise Refused(f"{ref}: это сообщение уже учтено; чтобы связать его с задачей, назови время из ctl.py unrecorded или incoming")
        return m
    sent, heard, _ = messages(st)
    tied = {cast(str, x["id"]) for x in lst(timing_raw(st), "marks") if "task" in x}
    listed, day = {m.id for m in todo}, datetime.now().astimezone() - timedelta(days=1)   # a time has no date
    hit = [m for m in (*sent, *heard) if (m.id in listed or m.at > day and m.id not in tied) and at_ref(ref, m.at)]
    if len(hit) != 1:
        raise Refused(f"{ref}: подходит {len(hit)} сообщений без задачи; назови номер из ctl.py untracked или время с секундами")
    return hit[0]


def mark_item(m: Pending) -> Raw:
    item: Raw = {"id": m.id, "at": m.at.isoformat(timespec="seconds")}
    if isinstance(m, reconcile.Sent):
        return item | {"kind": "sent", "who": m.to, "summary": m.summary}
    return item | {"kind": "heard", "who": m.who, "summary": m.head}


def c_close_backlog(st: Raw, a: argparse.Namespace) -> None:
    """22 Dec: what the previous dispatcher left unmarked before the stop is closed by one record, once per change."""
    s = parse_state(st)
    stop = s.work_stopped
    if stop is None or s.timing is None:
        raise Refused("остановки по пределу в записях нет: остаток закрывается только до неё")
    files = dispatcher_files(st)
    if not files:
        raise Refused("журнал диспетчера не назван: ctl.py dispatcher-log ФАЙЛ")
    log = files[-1]
    if any(c.log == str(log) for c in s.timing.closed):
        raise Refused("остаток по этой смене диспетчера уже закрыт: ctl.py untracked --closed")
    new = record_found(log, {})
    if (first := min((m.at for m in (*new.sent, *new.heard)), default=None)) is None or first <= stop:
        raise Refused(f"после последней остановки {stop.astimezone():%d.%m %H:%M} диспетчер не менялся: {log.name} начат раньше неё или пуст")
    left = [m for m in untracked(st) if m.at <= stop]
    if not left:
        raise Refused(f"сообщений без отметки до остановки {stop.astimezone():%d.%m %H:%M} нет")
    cast(list[Raw], timing_raw(st).setdefault("closed", [])).append(
        {"log": str(log), "at": now_iso(), "until": stop.isoformat(), "why": a.why, "items": [mark_item(m) for m in left]})


def closed_line(c: state_model.Closed) -> str:
    return (f"закрыто при смене диспетчера {c.at.astimezone():%d.%m %H:%M}: сообщений {len(c.items)}, "
            f"с {c.items[0].at.astimezone():%d.%m %H:%M} по {c.items[-1].at.astimezone():%d.%m %H:%M} — {c.why}")


def mark(st: Raw, m: Pending, task: str | None) -> Raw:
    """The message's mark: a new one, or the one it has, now tied to the task."""
    marks = lst(timing_raw(st), "marks")
    item = next((x for x in marks if x["id"] == m.id), None)
    if item is None:
        item = mark_item(m)
        marks.append(item)
    if task:
        task_raw(st, task)
        item["task"] = task
        item.pop("decision", None)   # a decision is kept only on a message with no task
    return item


def unmarked_holes(st: Raw) -> list[str]:
    now = datetime.now().astimezone()
    return [f"сообщение без отметки старше 30 минут: {describe(m)} — ctl.py track N --task T-N | --none "
            "(сессия сообщила о конце — ctl.py task-done)" for m in untracked(st) if now - m.at > reconcile.GRACE]


def timing_holes(st: Raw) -> list[str]:
    """Unmarked messages, then the deadlines: what blocks a check."""
    return ([] if parse_state(st).timing is None else unmarked_holes(st)) + deadline_holes(st)


def deadline_holes(st: Raw) -> list[str]:
    """Everything about deadlines the dispatcher still owes, in words; empty when nothing blocks a check."""
    tm = parse_state(st).timing
    if tm is None:
        return ["сроки не начаты: ctl.py timing --start ЧЧ:ММ"]
    tm = dataclasses.replace(tm, tasks=state_model.orders(tm.tasks))   # a session's own records are its debt: term_notes
    now = datetime.now().astimezone()
    holes = [f"{t.id} ({t.session}): оценка истекла в {timing.deadline(t):%H:%M}, а факта нет — ctl.py task-done "
              f"{t.id} или task-more {t.id} --minutes N --why …" for t in timing.overrun(tm.tasks, now)]
    # what goes to the owner is accepted as a report (report-accept); any other task ends with the session's «ГОТОВО» (23 Dec)
    said = [(h.who, h.at, tasks_named(h.line)) for h in messages(st)[1] if head_kind(h.head) == "done"]
    holes += [f"{t.id} ({t.session}): закончена в {t.phase.ended.astimezone():%H:%M}, а «ГОТОВО» от сессии нет — спроси её "
              f"или прими сама: ctl.py task-accept {t.id} --feature Ф | --no-feature --answer Q-N «…»" for t in tm.tasks
              if isinstance(t.phase, timing.Finished) and t.answers is not None and t.accepted is None
              and now - t.phase.ended > reconcile.GRACE
              and not any(who == t.session and at >= t.phase.started and (t.id in named or not named) for who, at, named in said)]
    holes += [f"{t.id} ({t.session}): шаг {k} отмечен, а сверки по ходу после него нет — ctl.py checkin {t.id} --step {k} "
              f"--msg N --answer Q-N «…»" for t, k in timing.no_checkin(tm, now)]
    holes += [f"{t.id} ({t.session}): поставлена в {t.asked.astimezone():%H:%M}, начало не отмечено — ctl.py "
              f"task-start {t.id} или task-done {t.id} --cut …" for t in timing.not_started(tm.tasks, now)]
    holes += [f"{session}: порядок действий не разбирался после {t.id} (разошлось, закончена "
              f"{t.phase.ended.astimezone():%d.%m %H:%M}) — ctl.py review {session} --found … --taken N"
              for session, t in timing.unreviewed(tm, now) if isinstance(t.phase, timing.Finished)]
    holes += [f"{t.id} ({t.session}): разошлось на {timing.minutes(d)} мин, причина не записана — ctl.py task-cause "
              f"{t.id} --text …" for t in timing.uncaused(tm.tasks, tm.threshold) if (d := timing.deviation(t))]
    return holes


def term_notes(st: Raw) -> list[str]:
    """Said at the tick, never blocking it: the sessions owe these, not the dispatcher (23 Dec)."""
    tm = parse_state(st).timing
    if tm is None:
        return []
    now = datetime.now().astimezone()
    return [f"срок назван, записи нет: {h.at.astimezone():%H:%M} {h.who} «{h.term}» — пусть внесёт: ctl.py estimate {h.who} "
            "--what … --minutes N" for h in timing.unwritten(tm.tasks, messages(st)[1], now)] \
        + [f"{t.id} ({t.session}): своя оценка истекла в {timing.deadline(t):%H:%M} — пусть отметит конец, ожидание или новую "
           "оценку: task-done, task-wait, task-more" for t in timing.overrun(tm.tasks, now) if timing.is_own(t)] \
        + [f"{t.id} ({t.session}): ждёт ({state_model.WAITED_ON[w.on]}) уже {timing.minutes(now - w.start)} мин — если дождалась: "
           f"ctl.py task-wait {t.id} --by {t.session} --over" for t in tm.tasks
           if (w := timing.open_wait(t)) is not None and now - w.start > timing.WAIT_LONG]


def print_term_notes(st: Raw) -> None:
    for x in term_notes(st):
        print(f"  сроки сессий: {x}")


def other_holes(st: Raw) -> list[str]:
    """What untracked lists besides the sessions' messages: «прочего не внесено»."""
    now = datetime.now().astimezone()
    holes = deadline_holes(st)
    s = parse_state(st)   # parsed once: each parse of the whole state costs a few hundredths of a second
    holes += stale_cards(st) + behind.holes(s, now) + redchecks.holes(s, now)
    holes += told_holes(st, s) + stand_holes(s) + run_holes(st, s) + round_holes(s)
    return holes + round_due(s, now)


def round_due(s: State, now: datetime) -> list[str]:
    if (rs := s.rounds) is None:
        return []
    due = ["круги случайных вопросов: пора подвести итог — ctl.py rounds, затем ctl.py round-result --text …"] if rounds.due(rs) else []
    return due + ([h] if (h := rounds.draw_hole(rs, now)) else [])


TOLD_FLAGS: Mapping[str, state_model.ToldKind] = {"merged": "merged", "stopped": "stopped", "new-ask": "new_ask",
                                                  "answer": "answer", "silence": "silence", "slip": "slip", "done": "done",
                                                  "round": "round", "risk": "risk"}
TOLD_ARGS: Mapping[str, state_model.ToldKind] = {"ask": "new_ask", "slip": "slip", "pr": "merged", "msg": "stopped",
                                                 "limit": "stopped", "task": "done", "report": "new_ask"}   # each flag belongs to one kind
SILENCE_MAX = 200
SILENCE_GAP = timedelta(minutes=15)   # sessions write every 2-5 min: at most four such lines an hour
NEWS: frozenset[state_model.Proto] = frozenset({"finding", "decision", "done"})   # the owner allowed one short line on a silence reminder


def owner_told_raw(st: Raw) -> Raw:
    t = st.get("owner_told")
    if not isinstance(t, dict):
        raise Refused("отметка сообщений владельцу не начата: ctl.py owner-told --start ЧЧ:ММ")
    return cast(Raw, t)


def spoke_print(head: str, size: int) -> str:
    """A message's print: its size and opening words, as the record keeps them."""
    return f"{size}|{head}"


def text_print(text: str) -> str:
    t = text.strip()
    return spoke_print(" ".join(t.split())[:reconcile.SPOKE_HEAD], len(t))


def told_view(st: Raw, s: State) -> tuple[list[state_model.Told], list[reconcile.Spoke]]:
    """Kinds of messages to the owner: marked by hand, or checked before sending (each print once); and the surplus."""
    t = s.owner_told
    if t is None:
        return [], []
    items = list(t.items)
    if t.say_since is None:
        return items, []
    marked, left, extra = {x.id for x in items}, sorted(t.allowed, key=lambda x: x.at), []
    for m in reconcile.spoke_since(dispatcher_found(st).spoke, t.say_since):
        if m.id in marked:
            continue
        hit = next((x for x in left if x.id == spoke_print(m.head, m.size) and x.at <= m.at), None)
        if hit is None:
            if not reconcile.plain(m):
                extra.append(m)
            continue
        left.remove(hit)
        items.append(state_model.Told(m.id, m.at, hit.kind, hit.ask, hit.slip, hit.pr, hit.stop, hit.task, hit.round))
    return sorted(items, key=lambda x: x.at), extra


def untold(st: Raw, s: State | None = None) -> list[reconcile.Spoke]:
    """The dispatcher's messages to the owner since the start that have no kind yet, oldest first."""
    s = s or parse_state(st)
    t = s.owner_told
    if t is None:
        return []
    done = {x.id for x in t.items}
    return [x for x in reconcile.spoke_since(dispatcher_found(st).spoke, t.since)
            if x.id not in done and (t.say_since is None or x.at < t.say_since)]


def told_holes(st: Raw, s: State) -> list[str]:
    now = datetime.now().astimezone()
    return [f"сообщение владельцу без вида: {x.at.astimezone():%H:%M} «{one_line(x.head)}» — ctl.py owner-told 1 --kind …"
            for x in untold(st, s) if now - x.at > reconcile.GRACE]


def at_ref(ref: str, at: datetime) -> bool:
    """A time reference names this moment: its minute or its second, on the local clock."""
    return ref in (f"{at.astimezone():%H:%M}", f"{at.astimezone():%H:%M:%S}")


def one_line(text: str, n: int = 80) -> str:
    t = " ".join(text.split())
    return t if len(t) <= n else t[:n - 1] + "…"


def told_fact(st: Raw, a: argparse.Namespace, at: datetime, size: int, text: str | None = None) -> Raw:
    """The kind of a message to the owner sent (or to be sent) at `at`, checked against the facts; its record."""
    if a.kind is None:
        raise Refused("вид сообщения: --kind " + " | ".join(TOLD_FLAGS))
    kind = TOLD_FLAGS[a.kind]
    s = parse_state(st)
    t = s.owner_told
    assert t is not None
    items, _ = told_view(st, s)
    earlier = [x for x in items if x.at < at]
    if stray := [f"--{f}" for f, k in TOLD_ARGS.items() if getattr(a, f, None) not in (None, False) and k != kind]:
        raise Refused(f"{', '.join(stray)} не бывает у вида {a.kind}")
    if kind == "new_ask" and a.ask is None:
        raise Refused("--ask A-N — обязательно у нового запроса")
    if kind == "slip" and getattr(a, "slip", None) is None:
        raise Refused("--slip S-N — обязательно у лишнего сообщения: сначала ctl.py slip …, потом его номер")
    fact: Raw = {"kind": kind}
    match kind:
        case "new_ask":
            ask = find(lst(st, "owner_asks"), "id", cast(str, a.ask), "пункт для владельца")
            if ask["state"] != "open":
                raise Refused(f"{a.ask} закрыт: новым запросом сообщение о нём быть не может")
            if datetime.fromisoformat(cast(str, ask["since"])) > at + timedelta(minutes=1):
                raise Refused(f"{a.ask} открыт позже сообщения: сначала ctl.py ask, потом сообщение")
            if prev := [x for x in items if x.kind == "new_ask" and x.ask == a.ask]:
                raise Refused(f"о {a.ask} владельцу уже писали в {prev[0].at.astimezone():%H:%M}: повтор запроса в чате "
                              "не принимается — он открыт на странице; новое о нём — только ответ на его вопрос")
            fact["ask"] = a.ask
            if getattr(a, "report", None):
                report(st, a.report)
                to_owner_gate(st, a.report)
            ob = next(x.observed for x in s.owner_asks if x.id == a.ask)
            if isinstance(ob, state_model.Partial):
                if text is None:
                    raise Refused(f"у {a.ask} оговорка ({state_model.OBSERVED[ob.where]}): сообщение проверяется до отправки — "
                                  "ctl.py owner-say --kind new-ask --ask … --file …")
                if " ".join(ob.caveat.split()) not in " ".join(text.split()):
                    raise Refused(f"{a.ask} наблюдалось {state_model.OBSERVED[ob.where]}: в тексте нет оговорки дословно — «{ob.caveat}»")
        case "answer":   # one per his message: since the last message to him, sent or cleared to be sent
            if not owner_turn(dispatcher_found(st), t.since, at, {x.id for x in items}):   # a cleared, unsent answer is rewritable
                raise Refused("«ответ на его вопрос»: после прошлого сообщения ему он ничего не писал")
        case "silence":
            if size > SILENCE_MAX:
                raise Refused(f"строка на напоминание о молчании — до {SILENCE_MAX} знаков, здесь {size}")
            if earlier and earlier[-1].kind == "silence":   # in a row only with news, at most one per SILENCE_GAP
                prev = earlier[-1].at
                if at - prev < SILENCE_GAP:
                    raise Refused(f"строка о молчании подряд — не раньше {timing.minutes(SILENCE_GAP)} мин после прошлой "
                                  f"({prev.astimezone():%H:%M})")
                news = [h for h in dispatcher_found(st).heard if prev < h.at <= at and heard_kind(h, heard_kinds(st)) in NEWS]
                if not news:
                    raise Refused("две строки о молчании подряд: вторая — только с новостью, с прошлой строки нет находки, "
                                  "решения или «готово» от сессий")
        case "slip":
            find(cast(list[Raw], st.get("slips") or []), "id", cast(str, a.slip), "промах")
            fact["slip"] = a.slip
        case "merged":
            if a.pr is None:
                raise Refused("«влито» — только о слитой работе: --pr N")
            d = gh_read("pr", "view", str(a.pr), "--json", "state")
            if not isinstance(d, dict) or cast(Raw, d).get("state") != "MERGED":
                raise Refused(f"работа {a.pr} не слита: «влито» о ней не пишут")
            fact["pr"] = a.pr
        case "stopped":
            fact["stop"] = told_stop(st, a, at)
        case "done":
            fact["task"] = told_done(st, a, items, at)
        case "round":
            fact["round"] = told_round(s, items, text)
        case "risk":   # night of 11 Dec: a breakage seen on the stand with unmerged work was told as the users' own
            if getattr(a, "observed", None) is None:
                raise Refused("риск проверяется до отправки, с --observed live|stand|code|none — где это видели (none — не о поломке)")
            if a.observed != "none":
                if not a.version:
                    raise Refused("риск о поломке: --version «на какой версии видели: основная или наша невлитая работа»")
                if text is None or " ".join(a.version.split()) not in " ".join(text.split()):
                    raise Refused(f"в тексте нет строки о версии дословно — «{a.version}»")
            elif a.version:
                raise Refused("--version — только у риска о поломке")
    if text is not None and (again := asked_again(s, text, a.ask if kind == "new_ask" else None)):
        raise Refused(f"в тексте снова вопрос открытого запроса {again[0]} — он открыт на странице, повтор в чате не принимается")
    if text is not None and kind not in OTHERS_TURN and not owner_turn(dispatcher_found(st), t.since, at, {x.id for x in items}):
        raise Refused(f"ход начат не его сообщением (сессия, уведомление, таймер): «{a.kind}» в таком ходе не пишут — только "
                      + ", ".join(k for k, v in TOLD_FLAGS.items() if v in OTHERS_TURN))
    return fact


QUESTION = re.compile(r"[^.!?\n]*\?")


def asked_again(s: State, text: str, asking: str | None) -> list[str]:
    """Open requests whose question a question sentence of the text repeats; the request being asked now is not a repeat."""
    qs = [(str(n), q.group(0)) for n, q in enumerate(QUESTION.finditer(text))]
    return [x.id for x in s.owner_asks if isinstance(x.status, state_model.AskOpen) and x.id != asking and qs and similar.similar(x.what, qs)]


OTHERS_TURN: frozenset[state_model.ToldKind] = frozenset({"merged", "stopped", "new_ask", "round"})   # owner 17 Dec


def owner_turn(f: reconcile.Found, since: datetime, at: datetime, checked: set[str]) -> bool:
    """He wrote after the last message to him: the turn answers him. A dot or an unchecked plain line is no message to him."""
    last = max([since, *(x.at for x in f.spoke if x.at < at and (x.id in checked or not reconcile.mute(x.head)
                                                                 and not reconcile.plain(x)))])
    return any(last < x.at <= at for x in f.said)


def told_round(s: State, items: Sequence[state_model.Told], text: str | None) -> int:
    """Round results go to the owner once per lot, after its round is recorded, with its questions word for word."""
    if text is None:
        raise Refused("итоги круга проверяются до отправки: ctl.py owner-say --kind round --file …")
    r = s.rounds
    if r is None or not r.draws or not any(x.draw == len(r.draws) - 1 for x in r.items):
        raise Refused("круг последнего жребия не записан: сначала ctl.py round …")
    n = len(r.draws) - 1
    if any(x.round == n for x in items):   # a cleared text not yet sent may be corrected and checked again
        raise Refused("итоги этого круга владельцу уже писали: следующие — после нового жребия и круга")
    if bad := rounds.reworded(r.draws[n].texts, text):
        raise Refused(f"в тексте нет вопросов круга дословно ({len(bad)} из {len(r.draws[n].texts)}): «{bad[0][0]}»")
    return n


def c_owner_told(st: Raw, a: argparse.Namespace) -> None:
    """Each message to the owner has a kind resting on a fact; a request repeated in his chat is refused (R-407)."""
    if a.start:
        if st.get("owner_told") is not None:
            raise Refused("отметка уже начата")
        st["owner_told"] = {"since": when(a.start), "items": []}
        return
    raw = owner_told_raw(st)
    todo = untold(st)
    if not todo:
        raise Refused("сообщений владельцу без вида нет")
    if a.ref not in ("1", f"{todo[0].at.astimezone():%H:%M}", f"{todo[0].at.astimezone():%H:%M:%S}"):
        raise Refused(f"отмечаются по порядку: первое без вида — {todo[0].at.astimezone():%H:%M:%S} «{one_line(todo[0].head)}»")
    m = todo[0]
    lst(raw, "items").append({"id": m.id, "at": m.at.isoformat(timespec="seconds"), **told_fact(st, a, m.at, m.size)})


def c_owner_say(st: Raw, a: argparse.Namespace) -> None:
    if a.kind:   # a message, not the setting of the start
        slips_read_gate(st)
    """A message to the owner is checked before it is sent; its print is kept, the text printed to send as is."""
    raw = owner_told_raw(st)
    if a.start:
        if "say_since" in raw:
            raise Refused("проверка до отправки уже идёт")
        raw["say_since"] = when(a.start)
        return
    if "say_since" not in raw:
        raise Refused("проверка до отправки не начата: ctl.py owner-say --start ЧЧ:ММ")
    if a.file is None:
        raise Refused("текст сообщения: --file ПУТЬ")
    try:
        text = Path(a.file).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise Refused(f"файл не прочитан: {e}") from e
    if not text:
        raise Refused("пустое сообщение")
    now = datetime.now().astimezone()
    no_limit_raise(text)
    batch_gate(parse_state(st), text, a.batch_run, now, a.tip_is, a.tip_fix)
    if a.try_kinds:
        for k, why in kinds_now(st, a, now, text):
            print(f"{k}: " + ("пройдёт" if why is None else f"нет — {why}"))
        return
    try:
        fact = told_fact(st, a, now, len(text), text)
    except Refused as e:
        ok_ = [k for k, why in kinds_now(st, a, now, text) if why is None and k != a.kind]
        raise Refused(f"{e}; этот текст сейчас пройдёт как: " + (", ".join(f"--kind {k}" for k in ok_) if ok_ else
                      "ни один вид без других флагов (все: --try-kinds)")) from None
    cast(list[Raw], raw.setdefault("allowed", [])).append({"id": text_print(text), "at": now.isoformat(timespec="seconds"), **fact})
    print(text)


def kinds_now(st: Raw, a: argparse.Namespace, now: datetime, text: str) -> list[tuple[str, str | None]]:
    """Each kind this text would pass as now, with the flags given; checked on a copy, nothing kept."""
    out: list[tuple[str, str | None]] = []
    for k in (x for x in TOLD_FLAGS if x != "slip"):
        try:
            told_fact(copy.deepcopy(st), argparse.Namespace(**{**vars(a), "kind": k}), now, len(text), text)
            out.append((k, None))
        except Refused as e:
            out.append((k, str(e)))
    return out


CLEARED_FOR = timedelta(minutes=15)   # owner-say prints the text, the reply follows within the same turn


def owner_cleared(st: Raw, text: str, now: datetime) -> None:
    """For the Stop hook: the reply to the owner is a text owner-say cleared just now, however short."""
    if reconcile.mute(text):
        return
    t = parse_state(st).owner_told
    p = text_print(text)
    if not any(x.id == p and now - x.at <= CLEARED_FOR for x in (t.allowed if t else ())):
        raise Refused("текст владельцу не проверено ctl.py owner-say за последние "
                      f"{timing.minutes(CLEARED_FOR)} мин: лишнее, даже одной строкой")


BATCH_COUNT = re.compile(r"\b\d+\s+из\s+\d+\b")   # «3 из 5 дошли»: a count from a batch run


def batch_gate(s: State, text: str, run: str | None, now: datetime, tip_is: str | None = None,
               tip_fix: str | None = None) -> None:
    """Night of 11 Dec: a count to the owner rests on a run at the last recorded tip, not on one before it moved."""
    if not BATCH_COUNT.search(text):
        return
    m = re.fullmatch(r"\s*([0-9a-f]{7,40})\s*,\s*(\S+)\s*", run or "")
    if m is None:
        raise Refused("в тексте счёт («N из M»): --batch-run «вершина, ЧЧ:ММ или ISO прогона», на котором он получен")
    tip, at = m.group(1), datetime.fromisoformat(when(m.group(2)))
    if tip_is is None:   # 11 Dec: a count only from a clean version
        raise Refused("счёт — только с чистой версии: --tip-is main (основная) или main-plus-one (основная и одна правка)")
    if tip_is == "main-plus-one" and not tip_fix:
        raise Refused("--tip-is main-plus-one: --tip-fix «какая одна правка»")
    if at > now:
        raise Refused(f"прогон {at.astimezone():%H:%M} позже этого сообщения")
    if s.tips:
        last = max(s.tips, key=lambda x: x.at)
        if at < last.at:
            raise Refused(f"прогон {at.astimezone():%d.%m %H:%M} старше сдвига вершины {last.at.astimezone():%d.%m %H:%M} "
                          f"({last.tip}: {last.why}): перепроверь на новой вершине")
        if not (last.tip.startswith(tip) or tip.startswith(last.tip)):
            raise Refused(f"вершина прогона {tip} — не последняя записанная {last.tip}: ctl.py tip-moved, если она сдвинулась")


def c_tip_moved(st: Raw, a: argparse.Namespace) -> None:
    if not re.fullmatch(r"[0-9a-f]{7,40}", a.tip):
        raise Refused(f"вершина — хеш коммита, получено {a.tip!r}")
    cast(list[Raw], st.setdefault("tips", [])).append({"at": when(a.at), "tip": a.tip, "why": a.why})


def c_stand_close(st: Raw, a: argparse.Namespace) -> None:
    """A stand window ends with every pass saved whole (night of 11 Dec: pages only, answers lost); oldest open first."""
    ws = [w for w in cast(list[Raw], st.get("stand_windows") or []) if w["session"] == a.session and "seen" in w
          and "closed" not in w]
    if not ws:
        raise Refused(f"открытого окна у {a.session} нет")
    if bool(a.passes) == bool(a.no_passes):
        raise Refused("закрытие окна: --pass ПАПКА на каждый проход (сколько было) или --no-passes «почему проходов не было»")
    if a.no_passes:
        ws[0]["closed"] = {"at": now_iso(), "none": a.no_passes}
        return
    short = [f"{p}: нет {', '.join(f for f in state_model.PASS_FILES if not (Path(p) / f).is_file())}"
             for p in a.passes if not all((Path(p) / f).is_file() for f in state_model.PASS_FILES)]
    if short:
        raise Refused("проход сохранён не целиком (одной командой до возврата пары): " + "; ".join(short))
    ws[0]["closed"] = {"at": now_iso(), "passes": list(a.passes)}   # oldest open first


def told_stop(st: Raw, a: argparse.Namespace, before: datetime) -> str:
    """«Stopped» rests on a session's stop message to the dispatcher, or on the stop recorded at the weekly cap."""
    if a.limit:
        tk = parse_state(st).tick
        if tk is None or tk.limit is None or tk.limit.stopped is None:
            raise Refused("остановки по пределу не записано: ctl.py limit-stopped --session …")
        return "limit"
    if a.msg is None:
        raise Refused("«остановлено» — по сообщению сессии вида стоп (--msg ЧЧ:ММ) или по пределу (--limit)")
    hs = [h for h in dispatcher_found(st).heard if h.at <= before and f"{h.at.astimezone():%H:%M}" == a.msg]
    if not hs:
        raise Refused(f"сообщения сессии в {a.msg} до этого сообщения владельцу нет")
    if not (stops := [h for h in hs if heard_kind(h, heard_kinds(st)) == "stop"]):
        raise Refused(f"сообщение в {a.msg} — не стоп: «{one_line(hs[0].head)}»")
    return stops[-1].id


def told_done(st: Raw, a: argparse.Namespace, items: Sequence[state_model.Told], at: datetime) -> str:
    """«Done» reports, once, the end of a task the owner ordered (it has his ruling), after task-done."""
    if a.task is None:
        raise Refused("итог — какой задачи: --task T-N")
    tm = parse_state(st).timing
    x = next((x for x in (tm.tasks if tm else ()) if x.id == a.task), None)
    if x is None:
        raise Refused(f"задачи {a.task} нет")
    if not isinstance(x.order, state_model.Ordered):
        raise Refused(f"{a.task} поставлена не по решению владельца: её итог ему не пишут")
    if not isinstance(x.phase, state_model.Finished) or x.phase.ended > at:
        raise Refused(f"{a.task} не закрыта до этого сообщения: сначала ctl.py task-done")
    if prev := [y for y in items if y.task == a.task]:
        raise Refused(f"итог {a.task} владельцу уже писали в {prev[0].at.astimezone():%H:%M}")
    return a.task


SURPLUS_LOUD = timedelta(hours=6)   # while any surplus is this fresh, every call opens with the count


def surplus(st: Raw, s: State, now: datetime) -> tuple[str, bool]:
    """Surplus messages to the owner in the last day (marked as slips, or sent unchecked) and whether one is recent."""
    items, extra = told_view(st, s)
    sl = [x for x in items if x.kind == "slip" and now - x.at <= timedelta(days=1)]
    ex = [x for x in extra if now - x.at <= timedelta(days=1)]
    ids = sorted({cast(str, x.slip) for x in sl})
    line = f"лишних сообщений владельцу за сутки: {len(sl) + len(ex)}" + (f" ({', '.join(ids)})" if ids else "")
    return line, any(now - x.at <= SURPLUS_LOUD for x in [*sl, *ex])


def c_owner_untold(st: Raw, a: argparse.Namespace) -> None:
    for n, x in enumerate(untold(st), 1):
        print(f"{n}. {x.at.astimezone():%H:%M:%S} «{x.head}»")


def tick_left(st: Raw) -> tuple[list[str], list[str], list[str]]:
    """What keeps an hourly notice from being taken: other holes, unreconciled sent messages, unmarked owner's ones."""
    sent, done = sent_since(st)
    out = [f"не сверено: {x.at.astimezone():%H:%M} → {x.to}: {x.summary}" for x in reconcile.pending(sent, done)]
    owner = [f"владелец без отметки: {x.at.astimezone():%H:%M}: {x.head}" for x in reconcile.unanswered(*owner_since(st))]
    return [*other_holes(st), *key_holes(st), *later_holes(st, frozenset({"key"}))], out, owner


LIMIT_ORDER = "недельный лимит дошёл до предела владельца: останови все сессии; владельцу одно уведомление о стопе, ничего не спрашивая"


CAP_UNREAD = "‼ счётчик предела не прочитан: предел не проверен в этом тике — ctl.py usage-now"


def at_cap() -> dict[str, int] | None:
    """The weekly percent and the cap once the percent reached the cap in settings; None below it or without a cap.
    An unread counter is said aloud, never taken as «below the cap»."""
    cap = SETTINGS.limit_cap
    if cap is None:
        return None
    pct = usage.week_pct(usage.read_counter(), SETTINGS.limit_counter)
    if pct is None:
        print(CAP_UNREAD)
        return None
    return {"pct": pct, "cap": cap} if pct >= cap else None


def c_tick_open(st: Raw, a: argparse.Namespace) -> None:
    """The hourly notice starts: its first line is the stop order at the cap, then whether the last one was taken."""
    near = at_cap()
    if near is not None:
        print(LIMIT_ORDER)
    t = parse_state(st).tick
    if t is not None and t.accept is None:
        print(f"‼ прошлый тик ({t.at.astimezone():%H:%M}) не принят: ctl.py tick-status, затем ctl.py tick-accept")
    week = datetime.now().astimezone() - timedelta(days=7)
    kept = [b for b in cast(list[Raw], cast(Raw, st.get("tick", {})).get("bypasses", []))
            if datetime.fromisoformat(cast(str, b["at"])) >= week]
    clean = {"clean_at": (t.clean_at or t.at).isoformat()} if t is not None else {}   # none clean yet: since the first
    st["tick"] = {"at": now_iso(), **({"bypasses": kept} if kept else {}), **clean, **({"limit": near} if near else {})}
    if SETTINGS.key_budget_cmd is not None:
        try:
            c_key_budget(st, a)
        except Refused as e:
            print(f"остаток ключа не спрошен: {e}")
    try:
        print_term_notes(st)
    except Refused as e:   # the notice always opens: what was not looked at is said, not hidden
        print(f"сроки сессий не проверены: {e}")


def c_limit_stopped(st: Raw, a: argparse.Namespace) -> None:
    t = parse_state(st).tick
    if t is None or t.limit is None or t.accept is not None:
        raise Refused("открытого тика с приказом о пределе нет")
    cast(Raw, cast(Raw, st["tick"])["limit"])["stopped"] = list(a.session)
    st["work_stopped"] = now_iso()


def c_tick_accept(st: Raw, a: argparse.Namespace) -> None:
    slips_read_gate(st)
    t = parse_state(st).tick
    if t is None or t.accept is not None:
        raise Refused("нечего принимать: тик не открыт или уже принят")
    if rf := run_findings(st, parse_state(st)):   # never taken around: a run on code found wrong is ruled on first
        raise Refused(f"находок во время прогона без решения: {len(rf)} — ctl.py run-check {rf[0][0].task} --msg … "
                      "--still-valid «почему» | --stopped")
    given: Mapping[state_model.ReadCmd, str | None] = {"red": a.red_seen, "behind": a.behind_seen}
    if unread := [n for n in state_model.READ_CMDS if not t.read.get(n) or given[n] != t.read[n]]:
        raise Refused(f"вывод не прочитан в этом тике: {', '.join(unread)} — запусти и прочти, код с первой строки: "
                      + " ".join(f"--{n}-seen КОД" for n in unread))
    if (rh := round_hole(parse_state(st), t, wrote(st))) is not None:
        raise Refused(rh)
    if t.limit is not None and t.limit.stopped is None:
        raise Refused(f"недельный лимит {t.limit.pct} % при пределе {t.limit.cap} %: тик не принимается, пока не записано, "
                      "какие сессии остановлены — ctl.py limit-stopped --session ИМЯ …")
    left = [x for part in tick_left(st) for x in part]
    if not left:
        at = now_iso()
        cast(Raw, st["tick"]).update(accept={"kind": "clean", "at": at}, clean_at=at)
        return
    if not a.why:
        raise Refused(f"тик не принят, не внесено {len(left)}:\n" + "\n".join(f"  — {x}" for x in left)
                      + "\nвнеси или прими в обход: ctl.py tick-accept --why «почему» (уйдёт в реестр промахов)")
    if t.bypasses and (same := set(left) & set(t.bypasses[-1].left)):
        raise Refused(f"те же записи не внесены и при прошлом обходе ({t.bypasses[-1].slip}): {len(same)}; второй обход "
                      "по ним не принимается — внеси их: ctl.py untracked, unrecorded, unanswered")
    slips = cast(list[Raw], st.setdefault("slips", []))
    sid = next_id(slips, "S")
    slips.append({"id": sid, "at": now_iso(), "who": "диспетчер",
                  "what": f"часовой тик {t.at.astimezone():%H:%M} принят в обход, не внесено {len(left)}: {a.why}",
                  "said": "(слов владельца нет: обход стража тика)", "cost": "; ".join(left[:3]),
                  "fix": "—", "fix_kind": "word"})
    tick = cast(Raw, st["tick"])
    tick["accept"] = {"kind": "bypass", "at": now_iso(), "why": a.why, "slip": sid}
    past = cast(list[Raw], tick.setdefault("bypasses", []))
    for b in past:
        b.pop("left", None)   # only the newest bypass is compared with the next one
    past.append({"at": now_iso(), "why": a.why, "slip": sid, "n": len(left), "left": left})
    print(sid)


def wrote(st: Raw) -> list[tuple[str, datetime]]:
    """Who wrote the dispatcher and when: a session that wrote within the hour is working."""
    return [(h.who, h.at) for h in dispatcher_found(st).heard]


def round_hole(s: State, t: state_model.Tick, wrote_: Sequence[tuple[str, datetime]]) -> str | None:
    """Working sessions and no closed round of three questions since the last acceptance (clean or bypass): not taken."""
    since = max([x for x in (t.clean_at, *(b.at for b in t.bypasses)) if x], default=t.at - rounds.RECENT)
    pauses = s.later.pause if s.later else ()
    if pauses and pauses[-1].on or t.limit is not None and t.limit.stopped is not None:
        return None   # work stopped: nobody is asked
    if not rounds.to_ask(s, t.at, wrote=wrote_):
        return None
    r = s.rounds
    if r is None or not r.draws or r.draws[-1].at < since.replace(second=0, microsecond=0):   # a draw is stamped by minute
        return "за круг не было вопросов сессиям: ctl.py round-draw, задать дословно, ctl.py round …"
    if rounds.open_draw(r):
        return f"круг не закрыт: не спрошены {', '.join(rounds.not_asked(r, r.draws[-1]))} — ctl.py round … или round-skip"
    return None


TICK_LIMIT = timedelta(minutes=90)
TICK_OPEN = timedelta(minutes=30)   # an open tick lets decide record the debts it lists, but only this long


def tick_overdue(s: State, now: datetime) -> timedelta | None:
    """How long since the last clean hourly tick, or the owner's lift of a pause if later; None when in time, paused,
    or a tick was opened under half an hour ago and not yet taken."""
    t = s.tick
    if t is None:
        return None
    pauses = s.later.pause if s.later is not None else ()
    if pauses and pauses[-1].on or t.accept is None and now - t.at <= TICK_OPEN:
        return None
    since = max([t.clean_at or t.at, *(p.at for p in pauses if not p.on)])
    return now - since if now - since > TICK_LIMIT else None


def no_overdue_tick(st: Raw) -> None:
    if (late := tick_overdue(parse_state(st), datetime.now().astimezone())) is not None:
        raise Refused(f"часовой круг просрочен на {timing.minutes(late - TICK_LIMIT)} мин (не принят чисто "
                      f"{timing.minutes(late)} мин): сначала ctl.py tick-open (решения записываются полчаса после него), tick-status, tick-accept")


def stale_cards(st: Raw) -> list[str]:
    """A session wrote after its card last changed: its step, wait, request or end may be missing from the page."""
    _, heard, _ = messages(st)
    now = datetime.now().astimezone()
    out = []
    for name, c in sessions(st).items():
        upd = datetime.fromisoformat(cast(str, c["updated"]))
        late = [h for h in heard if h.who == name and h.at > upd and now - h.at > reconcile.GRACE]
        if late:
            out.append(f"карточка {name} не менялась после её сообщения в {late[-1].at.astimezone():%H:%M} "
                       f"({late[-1].head!r}) — внеси шаг, ожидание, запрос или конец; если вносить нечего, "
                       f"ctl.py session {name}")
    return out


def later_raw(st: Raw) -> Raw:
    return cast(Raw, st.setdefault("later", {"items": [], "happened": []}))


def merged_number(a: argparse.Namespace) -> None:
    if a.when == "merged" and not (a.text or "").isdigit():
        raise Refused("для merged нужен номер работы цифрами (--text 4238): хранилище кода спрашивается по номеру")
    if a.when == "limit" and not ((a.text or "").isdigit() and 1 <= int(a.text) <= 100):
        raise Refused("для limit нужен порог недельного лимита цифрами, процент (--text 30)")


def c_defer(st: Raw, a: argparse.Namespace) -> None:
    merged_number(a)
    items = lst(later_raw(st), "items")
    wid = next_id(items, "W")
    items.append(with_detail({"id": wid, "at": when(a.at), "what": a.what, "who": a.who, "when": a.when,
                              "text": a.text or WHENS[a.when], "notes": []}, a))
    print(wid)


def c_defer_close(st: Raw, a: argparse.Namespace) -> None:
    x = find(lst(later_raw(st), "items"), "id", a.id, "отложенное")
    if "closed" in x:
        raise Refused(f"{a.id} уже закрыто")
    if (a.drop is None) == (not a.done):
        raise Refused("нужно --done или --drop «почему снято»")
    x["closed"] = when(a.at)
    if a.drop:
        x["dropped"] = a.drop


def c_defer_wait(st: Raw, a: argparse.Namespace) -> None:
    x = find(lst(later_raw(st), "items"), "id", a.id, "отложенное")
    if "closed" in x:
        raise Refused(f"{a.id} уже закрыто")
    lst(x, "notes").append({"at": when(a.at), "why": a.why})


def c_happened(st: Raw, a: argparse.Namespace) -> None:
    lst(later_raw(st), "happened").append({"at": when(a.at), "kind": a.kind, "text": a.text or WHENS[a.kind]})


def c_defer_move(st: Raw, a: argparse.Namespace) -> None:
    """The condition came but the work still waits for something else: a new condition, counted from now, and why."""
    merged_number(a)
    x = find(lst(later_raw(st), "items"), "id", a.id, "отложенное")
    if "closed" in x:
        raise Refused(f"{a.id} уже закрыто")
    at = when(a.at)
    x.update({"when": a.when, "text": a.text or WHENS[a.when], "moved": at})
    lst(x, "notes").append({"at": at, "why": a.why})


def c_pause(st: Raw, a: argparse.Namespace) -> None:
    cast(list[Raw], later_raw(st).setdefault("pause", [])).append({"at": when(a.at), "on": a.state == "on", "said": a.said})
    if a.waits:
        if a.state != "on":
            raise Refused("--waits — только у паузы, которую ставят")
        c_defer(st, argparse.Namespace(at=a.at, what=f"пауза: {a.said}", who="владелец", when=a.waits, text=None, detail=None))


def later_holes(st: Raw, kinds: frozenset[state_model.When] = frozenset(state_model.WHEN_KEYS)) -> list[str]:
    parsed = parse_state(st)
    lt = parsed.later
    if lt is None:
        return []
    heard: dict[str, list[datetime]] = {}
    try:
        for m in messages(st)[1]:
            heard.setdefault(m.who, []).append(m.at)
    except Refused:   # no record of the dispatcher's session to read: «session is up» is then seen only by a mark
        pass
    return [f"{d.id}: «{d.what}» ждало условия «{WHENS[d.when]}: {d.text}», оно наступило "
            f"{m.astimezone():%d.%m %H:%M} — ctl.py defer-close {d.id} --done | --drop …, "
            f"defer-move {d.id} --when … --why …, или defer-wait {d.id} --why …"
            for d, m in deferred.overdue(lt, datetime.now().astimezone(), deferred.task_starts(parsed), heard) if d.when in kinds]


def reports(st: Raw) -> list[Raw]:
    return cast(list[Raw], st.setdefault("reports", []))


def report(st: Raw, rid: str) -> Raw:
    return find(reports(st), "id", rid, "отчёт")


def last_round(x: Raw) -> Raw:
    if not lst(x, "rounds"):
        raise Refused(f"{x['id']}: кругов чтения ещё нет — ctl.py report-read {x['id']} --returned …")
    return lst(x, "rounds")[-1]


def c_report(st: Raw, a: argparse.Namespace) -> None:
    rid = next_id(reports(st), "P")
    reports(st).append(with_detail({"id": rid, "session": a.session, "feature": a.feature, "path": a.path,
                                    "rounds": []}, a))
    print(rid)


def c_report_read(st: Raw, a: argparse.Namespace) -> None:
    given = answers_from(a)
    need(st, "accept", given, f"круг чтения {a.id}")
    lst(report(st, a.id), "rounds").append({"read": when(a.at), "returned": a.returned, "answers": given})


def c_report_evidence(st: Raw, a: argparse.Namespace) -> None:
    """What the person sees, shown: a screen recording with the event tape and the path file; or why there is none."""
    x = report(st, a.id)
    if a.none:
        if a.recording or a.path:
            raise Refused("либо запись и путь, либо --none с причиной")
        x["evidence"] = {"none": a.none}
        return
    if not (a.recording and a.path):
        raise Refused("нужны оба: --recording <запись экрана> и --path <файл пути человека>; или --none «почему записи нет»")
    for f in (a.recording, a.path):
        if not Path(f).is_file():
            raise Refused(f"файла нет: {f}")
    x["evidence"] = {"recording": a.recording, "path": a.path}


def c_report_fixed(st: Raw, a: argparse.Namespace) -> None:
    r = last_round(report(st, a.id))
    r["fixed"], r["fixed_at"] = a.fixed, datetime.now().astimezone().isoformat()  # to the microsecond: compared with a check


def c_report_accept(st: Raw, a: argparse.Namespace) -> None:
    x = report(st, a.id)
    r = last_round(x)
    bf = parse_state(st).behind.get(cast(str, x["session"]))
    if bf is not None and not bf.clean:  # no way round: a report is not handed over on work that collides with main
        raise Refused(f"{a.id}: {behind.fact(parse_state(st), cast(str, x['session']))} — отчёт не принимается, пока работа "
                      "не сведена с основной версией")
    if "evidence" not in x:
        raise Refused(f"{a.id}: нет записи экрана и пути человека — ctl.py report-evidence {a.id} --recording … --path … "
                      "(или --none «почему записи нет»)")
    no_na(st, answers_from(a))
    answers = cast(list[Raw], r.setdefault("answers", []))
    answers[:] = [x for x in answers if x["q"] not in {g["q"] for g in answers_from(a)}] + answers_from(a)
    qs = parse_state(st).questions
    left = questions.unanswered_for_report(qs, [questions.Answer(cast(str, x["q"]), cast(str | None, x.get("text")),
                                                                 cast(str | None, x.get("na"))) for x in answers])
    if left:
        texts = {q.id: q.text for q in qs}
        raise Refused(f"{a.id}: к показу не принять без настоящего ответа (не «не применимо») на "
                      + "; ".join(f"{i} «{texts[i]}»" for i in left) + " — --answer Q-N «…»")
    r["accepted"] = when(a.at)


def to_owner_gate(st: Raw, rid: str) -> None:
    """A report goes to the owner with the advisor's look at its shots, or why it is missing (the plain-user check: R-382)."""
    r = next(x for x in parse_state(st).reports if x.id == rid)
    miss = [w for k, w, done in (("advisor", "просмотра снимков советником по интерфейсу (ctl.py report-advisor)", r.advisor),)
            if not done and k not in r.skipped]
    if miss:
        raise Refused(f"{rid} владельцу не идёт: нет {' и '.join(miss)}; или причина — ctl.py report-skip {rid} --check … --why …")


def c_report_advisor(st: Raw, a: argparse.Namespace) -> None:
    x = report(st, a.id)
    if missing := [f for f in a.shot if not Path(f).is_file()]:
        raise Refused(f"файла нет: {', '.join(missing)}")
    x["advisor"] = {"at": now_iso(), "said": a.said, "shots": list(a.shot)}


USER_CHECK_OFF = ("R-382: проверку глазами пользователя больше не проводим (09.12, подтверждено 11.12) — "
                  "ни записи о ней, ни решений, которые ею что-то держат")
USER_CHECK_WORDS = re.compile(r"глазами\s+пользовател|хомяч|hamster", re.IGNORECASE)


def c_report_skip(st: Raw, a: argparse.Namespace) -> None:
    if a.check == "hamster":
        raise Refused(USER_CHECK_OFF)
    cast(Raw, report(st, a.id).setdefault("skipped", {}))[a.check] = a.why


def c_report_shown(st: Raw, a: argparse.Namespace) -> None:
    x = report(st, a.id)
    last_round(x)
    to_owner_gate(st, a.id)
    x["shown"] = when(a.at)


def c_report_answer(st: Raw, a: argparse.Namespace) -> None:
    x = report(st, a.id)
    if "shown" not in x:
        raise Refused(f"{a.id} ещё не показан владельцу — ctl.py report-shown {a.id}")
    x["answer"] = a.answer
    if a.approved:
        x["approved"] = when(a.at)


CORRECT = {"decision": lambda st: (lst(st, "decisions"), "id"), "ask": lambda st: (lst(st, "owner_asks"), "id"),
           "ruling": lambda st: (lst(st, "rulings"), "id"), "milestone": lambda st: (lst(st, "milestones"), "text"),
           "task": lambda st: (lst(timing_raw(st), "tasks"), "id"),
           "deferred": lambda st: (lst(later_raw(st), "items"), "id"), "report": lambda st: (reports(st), "id")}


def c_correct(st: Raw, a: argparse.Namespace) -> None:
    """Withdrawn or corrected: kept beside the record, which is never rewritten (a lie fixed silently is still a lie)."""
    if a.on != "chat":
        items, key = CORRECT[a.on](st)
        find(items, key, a.ref, "запись")
    elif re.search(r"(?i)\bвладел", a.ref):
        raise Refused("«где сказано» читает сам владелец: не «сообщение владельцу о…», а «сообщение вам о…»")
    cast(list[Raw], st.setdefault("corrections", [])).append(
        with_detail({"at": when(a.at), "on": a.on, "ref": a.ref, "was": a.was, "is": a.is_, "source": a.source}, a))


QUESTIONS = SETTINGS.questions
QUESTION_CMDS = {"question-add", "question-reword", "question-retire", "question-set"}


def questions_raw(st: Raw) -> list[Raw]:
    return cast(list[Raw], st.setdefault("questions", []))


def answers_from(a: argparse.Namespace) -> list[Raw]:
    """--answer Q-N «text» and --na Q-N «why it does not apply», any number, each question once."""
    out: list[Raw] = [{"q": q, "text": t} for q, t in a.answer or []] + [{"q": q, "na": t} for q, t in a.na or []]
    ids = [cast(str, x["q"]) for x in out]
    if len(ids) != len(set(ids)):
        raise Refused("на один вопрос — один ответ")
    for x in out:
        plain(cast(str, x.get("text") or x.get("na")), "answer")
    return out


def need(st: Raw, stage: str, given: list[Raw], where: str, *, skip: frozenset[str] = frozenset()) -> None:
    """Every question of this stage answered (those in `skip` are answered elsewhere), none «n/a» where it is barred."""
    qs = [q for q in parse_state(st).questions if q.id not in skip]
    no_na(st, given)
    known = {q.id for q in qs}
    unknown = [cast(str, x["q"]) for x in given if x["q"] not in known]
    if unknown:
        raise Refused(f"таких вопросов нет: {', '.join(unknown)} — список: ctl.py questions")
    left = questions.missing(qs, cast(questions.Stage, stage),
                             [questions.Answer(cast(str, x["q"]), cast(str | None, x.get("text")), cast(str | None, x.get("na")))
                              for x in given])
    if left:
        texts = {q.id: q.text for q in qs}
        raise Refused(f"{where}: нет ответа на {len(left)} вопросов — " + "; ".join(f"{i} «{texts[i]}»" for i in left)
                      + ". Ответ --answer Q-N «…» или --na Q-N «не применимо: …»")


def no_na(st: Raw, given: list[Raw]) -> None:
    barred = {q.id: q.text for q in parse_state(st).questions if q.no_na}
    bad = [cast(str, x["q"]) for x in given if "na" in x and x["q"] in barred]
    if bad:
        raise Refused("на эти вопросы «не применимо» не принимается: " + "; ".join(f"{i} «{barred[i]}»" for i in bad))


def c_question_set(st: Raw, a: argparse.Namespace) -> None:
    x = find(questions_raw(st), "id", a.id, "вопрос")
    if not (a.no_na or a.during or a.decide or a.decide_no_na or a.rounds_only or a.at_task or a.not_in_rounds
            or a.needs_action):
        raise Refused("нужно --no-na, --during, --decide, --decide-no-na, --rounds-only, --at-task, --not-in-rounds "
                      "или --needs-action")
    if a.not_in_rounds:
        x["not_in_rounds"] = True
    if a.needs_action:
        x["needs_action"] = True
    if a.rounds_only and a.at_task:
        raise Refused("--rounds-only и --at-task вместе не бывают")
    if (a.rounds_only or a.at_task) and x["stage"] != "set":
        raise Refused(f"{a.id} — вопрос приёмки; «только в кругах» бывает у вопроса постановки")
    if a.rounds_only:
        x["rounds_only"] = True
    if a.at_task:
        x.pop("rounds_only", None)
    if a.decide or a.decide_no_na:
        x["decide"] = True
    if a.decide_no_na:
        x["decide_no_na"] = True
    if a.during:
        x["during"] = True
    if a.no_na:
        x["no_na"] = True


def c_checkin(st: Raw, a: argparse.Namespace) -> None:
    """Mid-task check against the «during» questions, in the session's words: refused without its message."""
    x = task_raw(st, a.id)
    not_behind(st, cast(str, x["session"]))
    steps = lst(x, "steps") if "steps" in x else []
    if not 1 <= a.step <= len(steps) or "done" not in steps[a.step - 1]:
        raise Refused(f"{a.id}: сверка — на границе отмеченного шага; шаг {a.step} не отмечен (ctl.py task-step)")
    if a.msg == "last-round":   # the session's latest КРУГ answer after this step was marked
        _, heard, _ = messages(st)
        since = datetime.fromisoformat(cast(str, steps[a.step - 1]["done"]))
        kinds = heard_kinds(st)
        hit = [h for h in heard if h.who == x["session"] and h.at >= since and heard_kind(h, kinds) == "round"]
        if not hit:
            raise Refused(f"ответа сессии {x['session']} вида КРУГ после шага {a.step} ({since.astimezone():%H:%M}) нет — "
                          f"ctl.py incoming {x['session']} --kind круг")
        m = max(hit, key=lambda h: h.at)
    elif a.msg.isdigit():
        m = pick(st, a.msg)
    else:  # by time: a message of the session already marked counts too (steps marked at once, one message for all)
        _, heard, _ = messages(st)
        hit = [h for h in heard if h.who == x["session"]
               and at_ref(a.msg, h.at)]
        if len(hit) != 1:
            raise Refused(f"{a.msg}: сообщений сессии {x['session']} с таким временем — {len(hit)}")
        m = hit[0]
    if not isinstance(m, reconcile.Heard) or m.who != x["session"]:
        raise Refused(f"сверка опирается на сообщение самой сессии {x['session']}, а {a.msg} — не её")
    given = answers_from(a)
    no_na(st, given)
    qs = parse_state(st).questions
    unknown = [g["q"] for g in given if g["q"] not in {q.id for q in qs}]
    if unknown:
        raise Refused(f"таких вопросов нет: {', '.join(map(str, unknown))}")
    left = [q.id for q in qs if q.during and q.retired is None and q.id not in {g["q"] for g in given}]
    if left:
        raise Refused("сверка по ходу: нет ответа на " + "; ".join(f"{q.id} «{q.text}»" for q in qs if q.id in left))
    cast(list[Raw], x.setdefault("checkins", [])).append({"at": when(None), "step": a.step, "msg": m.id, "answers": given})
    if m.id not in {y["id"] for y in lst(timing_raw(st), "marks")}:
        mark(st, m, a.id)


HAMSTER_DIR = SETTINGS.hamster_dir


def c_report_hamster(st: Raw, a: argparse.Namespace) -> None:
    """The plain-user check's verdict on a report: cancelled by R-382, kept only so old records still read."""
    raise Refused(USER_CHECK_OFF)
    x = report(st, a.id)
    if a.verdict == "not_applicable" and not a.why:
        raise Refused("«не применимо» — только с причиной: --why «человек ничего не видит и не нажимает»")
    if a.verdict != "not_applicable" and not a.main:
        raise Refused("нужна строка «главное» из ответа дословно: --main «…»")
    src = Path(a.path)
    if not src.is_file():
        raise Refused(f"файла пути нет: {a.path}")
    missing = [f for f in a.shot or [] if not Path(f).is_file()]
    if missing:
        raise Refused(f"снимков нет: {', '.join(missing)}")
    at = datetime.now().astimezone().isoformat()   # to the microsecond: a fix in the same minute must still outdate it
    HAMSTER_DIR.mkdir(exist_ok=True)
    dst = HAMSTER_DIR / f"{a.id}-{datetime.fromisoformat(at):%Y%m%d-%H%M}-{src.name}"
    dst.write_bytes(src.read_bytes())
    item: Raw = {"at": at, "verdict": a.verdict, "path": str(dst), "shots": list(a.shot or [])}
    for k, v in (("main", a.main), ("why_na", a.why), ("detail", a.detail)):
        if v:
            item[k] = v
    cast(list[Raw], x.setdefault("hamster", [])).append(item)


def c_question_add(st: Raw, a: argparse.Namespace) -> None:
    qs = questions_raw(st)
    qid = next_id(qs, "Q")
    item: Raw = {"id": qid, "text": a.text, "stage": a.stage, "added": when(a.at), "history": []}
    if a.covered_by:
        item["covered_by"] = a.covered_by
    if a.report:
        item["report"] = True
    qs.append(with_detail(item, a))
    print(qid)


def c_question_reword(st: Raw, a: argparse.Namespace) -> None:
    x = find(questions_raw(st), "id", a.id, "вопрос")
    lst(x, "history").append({"at": when(a.at), "was": x["text"], "why": a.why})
    x["text"] = a.text


def c_question_retire(st: Raw, a: argparse.Namespace) -> None:
    x = find(questions_raw(st), "id", a.id, "вопрос")
    if "retired" in x:
        raise Refused(f"{a.id} уже снят")
    x["retired"], x["retired_why"] = when(a.at), a.why


def c_task_unaccepted(st: Raw, a: argparse.Namespace) -> None:
    """Finished tasks closed without an acceptance: one reason, one slip for all of them, never an acceptance."""
    if not a.why:
        raise Refused("нужно --why «почему их не принять по вопросам»")
    xs = [task_raw(st, i) for i in a.ids]
    for i, x in zip(a.ids, xs):
        if "ended" not in x or "cut" in x:
            raise Refused(f"{i}: закрыть без приёмки можно только законченную задачу")
        if "accepted" in x:
            raise Refused(f"{i} уже принята")
    slips = cast(list[Raw], st.setdefault("slips", []))
    sid = next_id(slips, "S")
    slips.append({"id": sid, "at": now_iso(), "who": "диспетчер", "what": f"закрыты без приёмки: {', '.join(a.ids)} — {a.why}",
                  "said": "(слов владельца нет: задачи закрыты без приёмки)", "cost": "приёмочные вопросы по ним не заданы",
                  "fix": "—", "fix_kind": "word"})
    for x in xs:
        x["accepted"] = {"at": now_iso(), "answers": [], "stale": f"закрыта без приёмки ({sid}): {a.why}"}
    print(sid)


def c_task_accept(st: Raw, a: argparse.Namespace) -> None:
    x = task_raw(st, a.id)
    if "ended" not in x or "cut" in x:
        raise Refused(f"{a.id}: принять можно только законченную задачу")
    if "accepted" in x:
        raise Refused(f"{a.id} уже принята")
    if a.stale:   # an honest close with a reason, not an acceptance: only when the session has no card any more
        if any(s.name == x["session"] for s in parse_state(st).sessions):
            raise Refused(f"{a.id}: у сессии {x['session']} есть карточка — задачу принимают обычным порядком")
        if not a.stale_why:
            raise Refused("--stale: нужно --why «почему принимать уже нечего»")
        x["accepted"] = {"at": when(a.at), "answers": [], "stale": a.stale_why}
        return
    if a.feature is None and not a.no_feature:
        raise Refused("скажи, к какой функции задача: --feature ФУНКЦИЯ или --no-feature")
    given = answers_from(a)
    need(st, "accept", given, f"приёмка {a.id}")
    item: Raw = {"at": when(a.at), "answers": given}
    if a.feature is not None:
        item["feature"] = a.feature
    x["accepted"] = item
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def rounds_raw(st: Raw) -> Raw:
    return cast(Raw, st.setdefault("rounds", {"items": []}))


def drawn(s: State) -> state_model.Rounds:
    """The rounds, refused while nothing was drawn."""
    if s.rounds is None or not s.rounds.draws:
        raise Refused("жребия не было: вопросы круга тянет инструмент — ctl.py round-draw")
    return s.rounds


def open_draw(st: Raw) -> Raw:
    rs = drawn(parse_state(st))
    if rounds.open_draw(rs) is None:
        raise Refused("последний жребий закрыт: все его сессии спрошены или пропущены — новый: ctl.py round-draw")
    return cast(list[Raw], rounds_raw(st)["draws"])[-1]


RNG = random.Random(int(seed)) if (seed := os.environ.get("CONTROL_SEED")) else random.Random()   # a test fixes the seed


def c_round_draw(st: Raw, a: argparse.Namespace) -> None:
    """Three questions by lot, for every session with an open task or a task that moved in the last hour."""
    parsed = parse_state(st)
    if parsed.rounds and (d := rounds.open_draw(parsed.rounds)):
        raise Refused(f"прошлый жребий ({', '.join(d.questions)}) не закрыт; не спрошены: {', '.join(rounds.not_asked(parsed.rounds, d))}")
    live = [q for q in parsed.questions if q.retired is None and not q.not_in_rounds]
    at = when(a.at)
    who = rounds.to_ask(parsed, datetime.fromisoformat(at), wrote=wrote(st))
    if not live or not who:
        raise Refused("тянуть не из чего или некого спрашивать: нужен действующий вопрос и работающая сессия (с карточкой, "
                      "и задача открыта или двигалась, или писала тебе за последний час)")
    last = max([d.at for d in parsed.rounds.draws] + [x.at for x in parsed.rounds.items] if parsed.rounds else [], default=None)
    if last is not None and datetime.fromisoformat(at) < last:
        raise Refused(f"жребий раньше последнего жребия или круга ({last.astimezone():%d.%m %H:%M}): прошлый круг закрыл бы его")
    if a.questions:   # a round drawn by hand: the questions named, every one in force
        by_id = {q.id: q for q in live}
        if bad := [x for x in a.questions if x not in by_id]:
            raise Refused(f"не действующие в кругах вопросы: {', '.join(bad)} — ctl.py questions")
        picked = [by_id[x] for x in a.questions]
    else:
        picked = rounds.draw(live, RNG)
    cast(list[Raw], rounds_raw(st).setdefault("draws", [])).append(
        {"at": at, "questions": [q.id for q in picked], "sessions": who, "skips": [], "texts": [q.text for q in picked]})
    print(" ".join(q.id for q in picked))
    print(f"спросить: {', '.join(who)}")
    if handed := rounds.handed_in(parsed):
        print(f"не спрашивать, сдали работу и ждут владельца: {', '.join(handed)}")
    print("Сообщение сессиям — дословно, вопросы не менять (своё — отдельной строкой после них):\n")
    print(rounds.message([q.text for q in picked]))


def asked_verbatim(st: Raw, d: Raw, sessions: list[str]) -> None:
    """A round counts only if the dispatcher's message to the session after the draw carries every question word for word."""
    texts = cast(list[str], d.get("texts") or [])
    if not texts:   # a draw made before the texts were kept
        return
    since = datetime.fromisoformat(cast(str, d["at"]))
    for name in sessions:
        mine = [m for m in messages(st)[0] if m.to == name and m.at >= since]
        if not mine:
            raise Refused(f"{name}: твоего сообщения ей после жребия нет — вопросы не заданы")
        bad = min((rounds.reworded(texts, m.text) for m in mine), key=len)
        if bad:
            raise Refused(f"{name}: вопросы заданы не дословно ({len(bad)} из {len(texts)}). " + " ".join(
                f"Нужно: «{t}» — в сообщении: «{near}»." for t, near in bad) + " Отправь сообщение из ctl.py round-draw как есть")


def c_round_skip(st: Raw, a: argparse.Namespace) -> None:
    d = open_draw(st)
    if a.session not in cast(list[str], d["sessions"]):
        raise Refused(f"{a.session} в жребии нет")
    if "лимит" in a.reason.lower():
        raise Refused("лимит — не причина пропустить круг: до предела работа идёт как обычно, на пределе останавливается вся")
    cast(list[Raw], d["skips"]).append({"session": a.session, "why": a.reason})


def c_round(st: Raw, a: argparse.Namespace) -> None:
    parsed = parse_state(st)
    known = {q.id for q in parsed.questions}
    unknown = [q for q in a.questions if q not in known]
    if unknown:
        raise Refused(f"таких вопросов нет: {', '.join(unknown)}")
    draws = cast(list[Raw], rounds_raw(st).get("draws") or [])
    if a.before_draw:   # an answer to a round asked by hand before the tool drew lots: only with a time before the first draw
        if not a.at or (draws and datetime.fromisoformat(when(a.at)) >= datetime.fromisoformat(cast(str, draws[0]["at"]))):
            raise Refused("--before-draw: нужно --at раньше первого жребия; круги после него идут только по жребию")
        a.detail = "до жребия" + (f": {a.detail}" if a.detail else "")
    else:
        rs = drawn(parsed)
        d = draws[-1]   # open or closed, its sessions or others: whoever was asked its questions counts, once
        if twice := sorted(rounds.recorded(rs, rs.draws[-1]) & set(a.sessions)):
            raise Refused(f"{', '.join(twice)}: в последнем жребии уже записаны — новый: ctl.py round-draw")
        missing = [q for q in cast(list[str], d["questions"]) if q not in a.questions]
        if missing:   # all drawn questions are asked every time
            raise Refused(f"в круге нет вопросов из жребия: {', '.join(missing)} — задаются все выпавшие, свой набор не принимается")
        asked_verbatim(st, d, a.sessions)
    lst(rounds_raw(st), "items").append(with_detail(
        {"at": when(a.at), "sessions": a.sessions, "questions": a.questions, "found_on": a.found_on or [],
         "findings": a.findings, "actions": a.actions, "empty": a.empty, "cost": a.cost, "acts": [],
         **({} if a.before_draw else {"draw": len(draws) - 1})}, a))


def unacted(s: State) -> list[tuple[int, state_model.Round_, str]]:
    """Findings in rounds on a question that needs an action, with neither the action nor why there is none."""
    need = {q.id for q in s.questions if q.needs_action}
    return [(n, r, q) for n, r in enumerate(s.rounds.items if s.rounds else ()) if r.acts is not None
            for q in r.found_on if q in need and q not in {x.q for x in r.acts}]


def round_holes(s: State) -> list[str]:
    return [f"круг {r.at.astimezone():%d.%m %H:%M} ({', '.join(r.sessions)}): находка на {q} без действия — "
            f"ctl.py round-act {q} --ref D-N|T-N|W-N | --why «почему действия нет»" for _, r, q in unacted(s)]


def c_round_act(st: Raw, a: argparse.Namespace) -> None:
    """The action on a round's finding: a decision, task or deferral that exists, or why there is none."""
    if (a.ref is None) == (a.why is None):
        raise Refused("нужно --ref D-N|T-N|W-N или --why «почему действия нет»")
    hit = [(n, r) for n, r, q in unacted(parse_state(st)) if q == a.q]
    if not hit:
        raise Refused(f"на {a.q} нет находки круга, ждущей действия")
    if a.ref is not None:
        if not state_model.ACT_REF.fullmatch(a.ref):
            raise Refused(f"--ref вида D-N, T-N или W-N, получено {a.ref!r}")
        match a.ref[0]:
            case "D":
                find(lst(st, "decisions"), "id", a.ref, "решение")
            case "T":
                task_raw(st, a.ref)
            case _:
                find(lst(later_raw(st), "items"), "id", a.ref, "отложенное")
    item = lst(rounds_raw(st), "items")[hit[0][0]]
    lst(item, "acts").append({"q": a.q, **({"ref": a.ref} if a.ref else {"why": a.why})})


def c_round_result(st: Raw, a: argparse.Namespace) -> None:
    r = rounds_raw(st)
    r["result"], r["result_at"] = a.text, when(a.at)


def git(path: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=120)


def c_behind(st: Raw, a: argparse.Namespace) -> None:
    """Compare each working session's folder with the main version; the only command that touches git or the network."""
    read_code(st, "behind")
    parsed = parse_state(st)
    b = cast(Raw, st.setdefault("behind", {"facts": {}, "fetched": {}}))
    fetched, facts = cast(dict[str, str], b.setdefault("fetched", {})), cast(dict[str, Raw], b["facts"])
    now = datetime.now().astimezone()
    by_name = {s.name: s for s in parsed.sessions}
    for name in behind.working(parsed):
        code = by_name[name].code
        if not isinstance(code, Worktree):
            print(f"{name}: " + ("кода нет — " + code.why if code else "рабочая папка не названа"))
            continue
        p = code.path
        repo = git(p, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
        if not repo:
            print(f"‼ {name}: {p} — не рабочая папка git; поправь карточку (ctl.py session {name} --code … или --no-code …)")
            continue
        last = fetched.get(repo)
        if last is None or now - datetime.fromisoformat(last) > timedelta(minutes=10):
            if git(p, "fetch", "-q", "origin", "main").returncode == 0:
                fetched[repo] = now.isoformat(timespec="seconds")
            else:
                print(f"{name}: основную версию обновить не удалось (сеть?); сверяю с прежней копией")
        main = git(p, "rev-parse", "origin/main").stdout.strip()
        base = git(p, "merge-base", "HEAD", "origin/main").stdout.strip()
        if not main or not base:
            print(f"‼ {name}: в {p} нет origin/main или общей точки с ней")
            continue
        commits = int(git(p, "rev-list", "--count", "HEAD..origin/main").stdout.strip() or 0)
        trial = git(p, "merge-tree", "--write-tree", "--name-only", "HEAD", "origin/main")
        clean = trial.returncode == 0
        # after the tree id come the colliding files, up to the first empty line
        collide = [] if clean else sorted(set(trial.stdout.split("\n\n", 1)[0].split("\n")[1:]) - {""})
        names = lambda *args: set(git(p, "diff", "--name-only", *args).stdout.split("\n")) - {""}  # noqa: E731
        mine = names(base, "HEAD")   # the work's commits only: a folder mid-merge holds main's files in its index
        files = sorted(names(base, "origin/main") & mine)
        moved = git(p, "log", "-1", "--format=%cI", f"{base}..origin/main", "--", *files).stdout.strip() if files else ""
        old = facts.get(name)
        fact: Raw = {"at": now.isoformat(timespec="seconds"), "commits": commits, "clean": clean, "files": files, "main": main,
                     "collide": collide, **({"moved": moved} if moved else {})}
        if old and "told" in old and not (names(cast(str, old["main"]), "origin/main") & mine):
            fact["told"] = old["told"]                           # the main version has not moved on its files since
        facts[name] = fact
        full = a.full and a.name in (None, name)
        brief = lambda xs: ", ".join(xs if full else xs[:5]) + (f" и ещё {len(xs) - 5}" if len(xs) > 5 and not full else "")  # noqa: E731
        print(f"{name}: отстала на {commits}; "
              + ("сводится без расхождений" if clean else f"при сведении расходится ({len(collide)}): {brief(collide)}")
              + (f"; основная версия изменила её файлы ({len(files)}): {brief(files)}" if files else "; общих изменённых файлов нет"))
    for gone in set(facts) - set(behind.working(parsed)):
        del facts[gone]


GH = SETTINGS.gh
REPO = SETTINGS.product_repo
PR_WATCH = SETTINGS.pr_watch   # the project's one shared watcher


def see_merged(st: Raw) -> None:
    """«merged» with a work's number: the code host knows, no mark needed."""
    lt = cast(Raw, st.get("later") or {"items": [], "happened": []})
    for d in cast(list[Raw], lt["items"]):
        n = cast(str, d["text"])
        if d["when"] != "merged" or "closed" in d or not n.isdigit() or any(
                h["kind"] == "merged" and h["text"] == n for h in cast(list[Raw], lt["happened"])):
            continue
        try:
            r = subprocess.run([GH, "pr", "view", n, "--json", "state,mergedAt"], cwd=REPO, capture_output=True, text=True, timeout=60)
            got = cast(dict[str, object], json.loads(r.stdout)) if r.returncode == 0 else {}
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            got = {}
        if got.get("state") == "MERGED" and isinstance(got.get("mergedAt"), str):
            cast(list[Raw], lt["happened"]).append({"at": datetime.fromisoformat(cast(str, got["mergedAt"]).replace("Z", "+00:00"))
                                                    .astimezone().isoformat(timespec="seconds"), "kind": "merged", "text": n})
            print(f"работа {n} слита — отложенное {d['id']} ждало её")


VM_TOOL = SETTINGS.vm_tool
STAND_VMS = SETTINGS.stand_vms   # the stand: what «stand_free» waits for


def held_stand() -> list[str] | None:
    """Stand VMs under a lease, by name; None when the VM tool could not be read."""
    try:
        if VM_TOOL is None:
            raise OSError("vm_tool не задан в настройках")
        r = subprocess.run([str(VM_TOOL), "list", "--json"], capture_output=True, text=True, timeout=60)
        vms = cast(list[dict[str, object]], json.loads(r.stdout)) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        vms = None
    if vms is None:
        return None
    return sorted(n for v in vms if isinstance(n := cast(dict[str, object], v["spec"])["name"], str)
                  and n in STAND_VMS and v.get("lease"))


def stand_hole(st: Raw) -> list[str]:
    """The stand is up and no written window covers now."""
    held = held_stand()
    now = datetime.now().astimezone()
    if not held or any(w.until > now for w in parse_state(st).stand_windows):
        return []
    return [f"стенд поднят: {', '.join(held)}, записи окна нет — ctl.py stand-window СЕССИЯ --work … --until ЧЧ:ММ "
            "--replay-dir ПАПКА --stop-line «…» | --no-replay «почему»"]


def c_stand_window(st: Raw, a: argparse.Namespace) -> None:
    """A stand window is given only after the stop was replayed without the stand, or with the reason it cannot be."""
    replay_dir: str | None = a.replay_dir
    no_replay: str | None = a.no_replay
    if replay_dir is None and no_replay is None:
        raise Refused("окно стенда — только после повтора остановки без стенда: --replay-dir ПАПКА_ПРОХОДА "
                      "--stop-line «строка остановки», или --no-replay «почему повтором нельзя»")
    if prev := [w for w in parse_state(st).stand_windows if w.session == a.session and w.seen and w.closed is None]:
        raise Refused(f"прошлое окно {a.session} ({prev[-1].at.astimezone():%d.%m %H:%M}) не закрыто: ctl.py stand-close "
                      f"{a.session} --pass ПАПКА … (в каждой {', '.join(state_model.PASS_FILES)}) или --no-passes «почему»")
    side_work_gate(st, None, a.session, a.not_a_side_work)   # a window names no goal: any other session's window
    seen = {k: (getattr(a, f"{k}_seen") or "").strip() for k in state_model.STAND_FACTS}
    if missing := [k for k, v in seen.items() if not v]:
        raise Refused("окно стенда — с тремя проверенными фактами, чем проверено каждое: "
                      + "; ".join(f"--{k.replace('_', '-')}-seen ({state_model.STAND_FACTS[k]})" for k in missing))
    item: Raw = {"at": now_iso(), "session": a.session, "work": a.work, "until": when(a.until), "seen": seen}
    if no_replay is not None:
        why = no_replay.strip()
        if not why:
            raise Refused("--no-replay: напиши, почему повтором нельзя")
        item["no_replay"] = why if why.startswith("повтором нельзя") else f"повтором нельзя: {why}"
    elif replay_dir is not None:
        line = cast(str, a.stop_line or "").strip()
        if not Path(replay_dir).is_dir():
            raise Refused(f"нет папки прохода {replay_dir}")
        if not line:
            raise Refused("--stop-line: строка, на которой повтор остановился")
        reached, goal = cast(str, a.reached or "").strip(), cast(str, a.goal or "").strip()
        if not reached or not goal:
            raise Refused("--reached «до какого состояния дошёл прогон на сохранённых страницах после правки» и "
                          "--goal «цель прохода на стенде»: стенд — только для пути, который без него не пройти")
        rp: Raw = {"dir": replay_dir, "line": line, "reached": reached, "goal": goal}
        if reached.casefold() != goal.casefold():
            only = cast(str, a.stand_only or "").strip()
            if not only:
                raise Refused(f"прогон дошёл до «{reached}», а цель — «{goal}»: --stand-only «почему дальше без стенда нельзя»")
            rp["stand_only"] = only
            print(f"‼ ДАЛЬШЕ ТОЛЬКО НА СТЕНДЕ: {only}\n‼ без стенда дошли до «{reached}», цель — «{goal}»")
        item["replay"] = rp
    if datetime.fromisoformat(cast(str, item["until"])) <= datetime.now().astimezone():
        raise Refused("срок окна уже прошёл")
    cast(list[Raw], st.setdefault("stand_windows", [])).append(item)


def see_stand_free(st: Raw) -> None:
    """No stand VM under a lease while an item waits for it: the condition came now, recorded once per coming."""
    held = held_stand()
    if held is None:
        print("аренды машин не прочитаны: свободен ли стенд, неизвестно")
        return
    if held:
        print(f"стенд занят: {', '.join(held)}")
        return
    lt = parse_state(st).later
    if lt is None:
        return
    now = datetime.now().astimezone()
    waiting = [d.id for d in lt.items if d.closed is None and d.when == "stand_free" and deferred.met_at(d, lt, now) is None]
    if waiting:
        c_happened(st, argparse.Namespace(at=None, kind="stand_free", text="стенд свободен: аренд нет"))
        print(f"стенд свободен — ждали его: {', '.join(waiting)}")


def see_limit(st: Raw) -> None:
    """The weekly counter reached an item's threshold after the item: the condition came at that sample, once."""
    lt = parse_state(st).later
    if lt is None:
        return
    now = datetime.now().astimezone()
    pts = [(datetime.fromisoformat(cast(str, r["at"])), usage.week_pct(cast(list[Raw], r.get("counters") or []),
                                                                       SETTINGS.limit_counter)) for r in usage.records("sample")]
    for d in lt.items:
        if d.closed is None and d.when == "limit" and deferred.met_at(d, lt, now) is None:
            hit = sorted(t for t, p in pts if t >= (d.moved or d.at) and isinstance(p, int) and p >= int(d.text))
            if hit:
                c_happened(st, argparse.Namespace(at=hit[0].isoformat(timespec="minutes"), kind="limit", text=d.text))
                lt = parse_state(st).later
                assert lt is not None
                print(f"лимит дошёл до {d.text} % — ждали его: {d.id}")


def c_seen(st: Raw, a: argparse.Namespace) -> None:
    see_merged(st)
    see_stand_free(st)
    see_limit(st)


RED_WORKERS = 4   # parallel watcher calls in red: GitHub's rate, not the host, is the limit


def read_code(st: Raw, name: state_model.ReadCmd) -> None:
    """In an open tick: a fresh code on the output's first line; the tick is taken only with it (owner 17 Dec)."""
    t = parse_state(st).tick
    if t is None or t.accept is not None:
        return
    code = random.SystemRandom().choice("абвгдежзиклмнпрстуфхцчшэюя") + f"{random.SystemRandom().randrange(1000):03d}"
    cast(Raw, cast(Raw, st["tick"]).setdefault("read", {}))[name] = code
    print(f"код прочтения {name}: {code} — для ctl.py tick-accept --{name}-seen {code}")


def c_red(st: Raw, a: argparse.Namespace) -> None:
    """Ask the shared watcher about every open work of the account, one after another; whose each is — by its branch."""
    read_code(st, "red")
    whose = {git(s.code.path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(): s.name
             for s in parse_state(st).sessions if isinstance(s.code, Worktree)}
    old = {cast(int, p["pr"]): p for p in cast(list[Raw], cast(Raw, st.get("red") or {}).get("prs") or [])}
    now, prs = now_iso(), list[Raw]()
    try:
        r = subprocess.run([GH, "pr", "list", "--author", "@me", "--state", "open", "--limit", "100", "--json", "number,headRefName"],
                           cwd=REPO, capture_output=True, text=True, timeout=60)
        listed = cast(list[dict[str, object]], json.loads(r.stdout)) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        listed = None
    if listed is None:
        print("служба не ответила: состояние работ неизвестно, публикацию это не держит")
    def watch(n: int) -> tuple[int, str]:
        try:
            w = subprocess.run([sys.executable, PR_WATCH, str(n), "--once"], cwd=REPO, capture_output=True, text=True, timeout=180)
            return w.returncode, redchecks.short((w.stdout.strip().splitlines() or ["?"])[-1])
        except (OSError, subprocess.TimeoutExpired):
            return 2, "наблюдатель не ответил"

    rows = sorted(listed or [], key=lambda x: cast(int, x["number"]))
    with concurrent.futures.ThreadPoolExecutor(max_workers=RED_WORKERS) as pool:   # each waits on the network, not the CPU
        seen = list(pool.map(watch, [cast(int, x["number"]) for x in rows]))
    for x, (code, reason) in zip(rows, seen):
        n = cast(int, x["number"])
        was = old.get(n) or {}
        same = was.get("code") == code and was.get("reason") == reason
        fact: Raw = {"pr": n, "code": code, "reason": reason, "since": was["since"] if same else now,
                     **({"told": was["told"]} if same and "told" in was else {})}
        if (name := whose.get(cast(str, x["headRefName"]))):
            fact["session"] = name
        prs.append(fact)
    st["red"] = {"at": now, "prs": prs}
    see_merged(st)
    for p in red.prs if (red := parse_state(st).red) else ():
        if p.code == redchecks.ACTION or p.code == 2:
            print(f"{p.session or 'ничья'}: работа {p.pr} — " + ("не знаю: " if p.code == 2 else "" if redchecks.holds(p) else "не стоп: ")
                  + p.reason)
    print(f"открытых работ: {len(prs)}")


def told_message(st: Raw, name: str, msg: str) -> reconcile.Sent:
    """The dispatcher's message to this session, by its number in `untracked` or by its time."""
    sent, _, _ = messages(st)
    if msg.isdigit():
        m = pick(st, msg)
        if not isinstance(m, reconcile.Sent) or m.to != name:
            raise Refused(f"нужно твоё сообщение сессии {name}, а {msg} — не оно")
        return m
    hit = [m for m in sent if m.to == name and at_ref(msg, m.at)]
    if len(hit) != 1:
        raise Refused(f"{msg}: твоих сообщений сессии {name} с таким временем — {len(hit)}")
    return hit[0]


TOLD_AHEAD = timedelta(minutes=10)   # the dispatcher may write the session before the tool sees the stop


def c_red_told(st: Raw, a: argparse.Namespace) -> None:
    red = parse_state(st).red
    held = [p for p in (red.prs if red else ()) if p.session == a.name and redchecks.holds(p)]
    if not held:
        raise Refused(f"{a.name}: стоящих работ за ней нет — отмечать нечего (ctl.py red)")
    m = told_message(st, a.name, a.msg)
    if m.at < max(p.since for p in held) - TOLD_AHEAD:
        raise Refused(f"сообщение {m.at.astimezone():%H:%M:%S} старше, чем причина появилась, больше чем на "
                      f"{timing.minutes(TOLD_AHEAD)} мин: скажи ей заново")
    if m.id not in messages(st)[2]:
        mark(st, m, None)
    for p in cast(list[Raw], cast(Raw, st["red"])["prs"]):
        if p.get("session") == a.name:
            p["told"] = now_iso()


def c_behind_told(st: Raw, a: argparse.Namespace) -> None:
    f = cast(dict[str, Raw], cast(Raw, st.get("behind") or {"facts": {}})["facts"]).get(a.name)
    if f is None or (f["clean"] and not f["files"]):
        raise Refused(f"{a.name}: отставание не сработало — отмечать нечего (ctl.py behind)")
    _, _, done = messages(st)
    m = told_message(st, a.name, a.msg)   # by time an already marked message counts too
    moved = f.get("moved")
    if moved and m.at < datetime.fromisoformat(cast(str, moved)):
        raise Refused(f"сообщение {m.at.astimezone():%H:%M:%S} старше последнего изменения её файлов в основной версии "
                      f"({datetime.fromisoformat(cast(str, moved)).astimezone():%H:%M:%S}): скажи ей заново")
    if m.id not in done:
        mark(st, m, None)
    f["told"] = now_iso()


def not_behind(st: Raw, session: str) -> None:
    why = behind.must_merge(parse_state(st), session)
    if why:
        raise Refused(why)


def task_row(st: Raw, tid: str) -> dict[str, object]:
    """One finished task for the long collection: estimate, declared time, measured work/wait/idle and raw tokens."""
    tm = parse_state(st).timing
    if tm is None:
        raise Refused("сроки не начаты: ctl.py timing --start ЧЧ:ММ")
    t = next(x for x in tm.tasks if x.id == tid)
    assert isinstance(t.phase, timing.Finished)
    marks = [m for m in tm.marks if m.task == tid]
    sent, heard = [m.at for m in marks if m.kind == "sent"], [m.at for m in marks if m.kind == "heard"]
    log_bounds = {"start": min(sent).isoformat(), "end": max(heard).isoformat()} if sent and heard and max(heard) > min(sent) \
        else None
    files = [f for sid in set(t.sids) - dispatcher_sids(parse_state(st)) for f in usage.session_files(sid)]
    binding = "session id" if files else "session name (unreliable)"
    if not files:
        files = usage.titled_files(t.session)
    row: dict[str, object] = {
        "kind": "task", "at": now_iso(), "id": t.id, "session": t.session, "sids": list(t.sids), "binding": binding,
        "estimate_min": t.estimate.minutes if isinstance(t.estimate, timing.Estimated) else None,
        "declared": {"start": t.phase.started.isoformat(), "end": t.phase.ended.isoformat(),
                     "minutes": timing.minutes(t.phase.ended - t.phase.started)},
        "log_bounds": log_bounds}
    for name, a, b in (("measured", t.phase.started, t.phase.ended + timedelta(seconds=59)),   # times are kept to the minute
                       *((("measured_log_bounds", datetime.fromisoformat(log_bounds["start"]),
                           datetime.fromisoformat(log_bounds["end"])),) if log_bounds else ())):
        ans = usage.read_answers(files, a, b)
        work, wait, idle = usage.bands([x.at for x in ans])
        row[name] = {"work_min": work, "wait_min": wait, "idle_min": idle, **usage.spent(ans)}
    return row


NO_DATA = "нет данных"


def day_numbers(st: State, start: datetime) -> dict[str, object]:
    """One day's numbers from the logs: the dispatcher's wake-ups and answers, blocking replies, work, counter growth."""
    end = min(start + timedelta(days=1), datetime.now().astimezone())
    files = dispatcher_paths(st.dispatcher_logs)
    lines = [x for f in files if f.exists() for x in f.read_text(encoding="utf-8", errors="replace").splitlines()]
    wakes = [w for w in measure.wakeups(lines) if start <= w.at < end]
    disp = [x for x in usage.read_answers(files, start, end) if not x.sub]
    tm = st.timing
    marks = [m for m in (tm.marks if tm else ()) if start <= m.at < end and m.kind == "heard"]
    sent = [(x.at, x.to) for x in reconcile.parse_record(lines, start) if x.at < end]
    replies = measure.answer_minutes([(m.at, m.who) for m in marks if m.proto in ("decision", "stop", "stand")], sent)
    steps = [s_ for t in (tm.tasks if tm else ()) for s_ in t.steps if s_.done is not None and start <= s_.done < end]
    in_day = [r for r in usage.records("sample") if start <= datetime.fromisoformat(str(r["at"])) < end]
    base_win = usage.primary_window(in_day)
    pts = [(datetime.fromisoformat(str(r["at"])), c["pct"]) for r in in_day
           for c in cast(list[Raw], r.get("counters") or []) if c.get("window") == base_win]
    return {"start": start, "end": end, "wakes": wakes, "disp": disp, "marks": marks, "replies": replies,
            "steps": len(steps), "milestones": sum(start <= m.at < end for m in st.milestones),
            "growth": measure.growth(cast(list[tuple[datetime, int]], pts))}


def nkc(wakes: Sequence[measure.Wake], disp: Sequence[usage.Answer]) -> tuple[int, str, str, str, str]:
    """N wake-ups, k answers per wake-up, C mean conversation, mean output (thousands), weighted cost (millions)."""
    n = len(wakes)
    ctx = [x.tokens[0] + x.tokens[1] + x.tokens[2] + x.tokens[3] for x in disp]
    return (n, f"{len(disp) / n:.1f}" if n else NO_DATA, f"{sum(ctx) / len(ctx) / 1000:.0f}" if ctx else NO_DATA,
            f"{sum(x.tokens[4] for x in disp) / len(disp) / 1000:.1f}" if disp else NO_DATA,
            f"{usage.cost(disp) / 1e6:.1f}" if disp else NO_DATA)


def day_row(d: Mapping[str, object], variant: str) -> str:
    disp = cast(list[usage.Answer], d["disp"])
    c, steps, g = usage.cost(disp) / 1e6, cast(int, d["steps"]), cast("int | None", d["growth"])
    n, k, ctx, _, _ = nkc(cast(list[measure.Wake], d["wakes"]), disp)
    mm = measure.median_max(cast(list[float], d["replies"]))
    return (f"  {cast(datetime, d['start']):%d.%m} | {variant} | {f'{c / steps:.2f}' if disp and steps else NO_DATA} | "
            f"{f'{c / g:.2f}' if disp and g else NO_DATA} | {n if d['wakes'] else NO_DATA} | {k} | {ctx} | "
            f"{f'{mm[0]:.0f}' if mm else NO_DATA}")


def measure_day_report(st_raw: Raw, start: datetime) -> str:
    st = parse_state(st_raw)
    d = day_numbers(st, start)
    end = cast(datetime, d["end"])
    wakes, disp = cast(list[measure.Wake], d["wakes"]), cast(list[usage.Answer], d["disp"])
    out = [f"Меры дня {start:%d.%m} ({start:%H:%M}–{end:%H:%M}); вес — виды токенов × множитель модели "
           f"{dict(usage.MODEL_FACTOR)}, млн взвешенных; C и вывод — тыс. токенов на ответ", "",
           "== диспетчер по часам: N (сессии/владелец/таймеры) | ответов | k | C | вывод | цена =="]
    h = start
    while h < end:
        w = [x for x in wakes if h <= x.at < h + timedelta(hours=1)]
        a = [x for x in disp if h <= x.at < h + timedelta(hours=1)]
        if w or a:
            n, k, ctx, o, c = nkc(w, a)
            by = "/".join(str(sum(x.src == s_ for x in w)) for s_ in measure.SOURCES)
            out.append(f"  {h:%H}:00 | {n} ({by}) | {len(a)} | {k} | {ctx} | {o} | {c}")
        h += timedelta(hours=1)
    n, k, ctx, o, c = nkc(wakes, disp)
    by = ", ".join(f"{v} {sum(x.src == s_ for x in wakes)}" for s_, v in measure.SOURCES.items())
    out += [f"  итог: N {n} ({by}); ответов {len(disp)}; k {k}; C {ctx}; вывод {o}; цена {c}"]
    ans = usage.read_answers(usage.recent_files(start), start, end)
    out += ["", "== промахи кэша: пауза перед ответом в своём разговоре — число, вес =="]
    for title, xs, b in (("главные", [x for x in ans if not x.sub], measure.MAIN_BUCKETS),
                         ("помощники", [x for x in ans if x.sub], measure.SUB_BUCKETS)):
        p = measure.pauses(xs, b)
        out.append(f"  {title}: " + "; ".join(f"{k_} {n_}, {w_ / 1e6:.1f}" for k_, (n_, w_) in p.items()))
    sub = [x for x in ans if x.sub]
    tot = usage.cost(sub)
    miss = measure.pauses(sub, measure.SUB_BUCKETS)["≥5"][1]
    out.append(f"  доля веса ответов после паузы ≥5 мин в расходе помощников: "
               + (f"{100 * miss / tot:.0f} %" if tot else NO_DATA))
    mm = measure.median_max(cast(list[float], d["replies"]))
    out += ["", "== ответ на блокирующее (decision/stop/stand) до первого сообщения диспетчера той сессии, мин ==",
            f"  блокирующих {sum(m.proto in ('decision', 'stop', 'stand') for m in cast(list[state_model.Mark], d['marks']))}, "
            f"с ответом {len(cast(list[float], d['replies']))}; медиана / максимум: "
            + (f"{mm[0]:.0f} / {mm[1]:.0f}" if mm else NO_DATA)]
    g, steps, ms = cast("int | None", d["growth"]), cast(int, d["steps"]), cast(int, d["milestones"])
    out += ["", "== работа ==", f"  шагов задач {steps}, вех {ms}; рост общего счётчика " + (f"{g} %" if g is not None else NO_DATA)
            + "; на 1 %: " + (f"шагов {steps / g:.1f}, вех {ms / g:.1f}" if g else NO_DATA)]

    def raw_day(key: str) -> int:
        return sum(start <= datetime.fromisoformat(str(x["at"])) < end for x in cast(list[Raw], st_raw.get(key) or []))
    out += ["", "== качество ==", f"  поправок записей {raw_day('corrections')}, промахов в реестре {raw_day('slips')}, "
            f"входящих вида off {sum(m.proto == 'off' for m in cast(list[state_model.Mark], d['marks']))}"]
    variants = {str(r["day"]): str(r["variant"]) for r in usage.records("variant")}
    days = sorted({datetime.fromisoformat(k).astimezone() for k in variants} | {start})
    out += ["", "== сравнение дней: день | вариант | цена диспетчера на шаг | на 1 % | N | k | C | медиана ответа =="]
    out += [day_row(d if dd == start else day_numbers(st, dd), variants.get(f"{dd:%Y-%m-%d}", NO_DATA)) for dd in days]
    return "\n".join(out)


def spend_report(st: State, since: datetime, protocol_at: datetime) -> str:
    """Numbers only, from the logs: counters, spend by session and by task, the dispatcher's calls by hour."""
    now = datetime.now().astimezone()
    out = [f"Расход с {since:%d.%m %H:%M} до {now:%H:%M}. Вес — виды токенов {dict(usage.WEIGHTS)} × множитель модели "
           f"{dict(usage.MODEL_FACTOR)} (грубый замер); млн взвешенных", "", "== счётчики (замеры из журнала) =="]
    smp = [r for r in usage.records("sample") if datetime.fromisoformat(str(r["at"])) >= since]
    ans = usage.read_answers(usage.recent_files(since), since, now)
    ivs = usage.intervals(smp, ans)          # by time, not by line; spend recounted from the logs

    def pcts(c: Mapping[str, int]) -> str:
        return ", ".join(f"{w} {p} %" for w, p in c.items()) or "счётчиков нет"
    if ivs:
        out.append(f"  {ivs[0].start.astimezone():%H:%M} {pcts(ivs[0].before)}")
    for iv in ivs:
        spend = "; ".join(f"{m} {usage.weight(t) * usage.model_factor(m) / 1e6:.1f}" for m, t in
                          sorted(iv.by_model.items(), key=lambda kv: -usage.weight(kv[1]))) or "расхода нет"
        out.append(f"  {iv.end.astimezone():%H:%M} {pcts(iv.after)} | с {iv.start.astimezone():%H:%M}: {spend}")
    out += [] if len(smp) >= 2 else ["  замеров меньше двух: начало и конец не измерены (ctl.py usage-sample)"]
    sid_name = sid_names(st)
    titles = usage.titles()
    by: dict[str, list[usage.Answer]] = {}
    for x in ans:
        by.setdefault(x.sid, []).append(x)
    out += ["", f"== по сессиям: всего {usage.cost(ans) / 1e6:.1f}; главная / помощники; ответов главная / помощники; "
            "средний размер разговора главной, тыс. =="]
    for sid, xs in sorted(by.items(), key=lambda kv: -usage.cost(kv[1])):
        main, sub = [x for x in xs if not x.sub], [x for x in xs if x.sub]
        ctx = sum(x.tokens[1] for x in main) / len(main) / 1000 if main else 0
        name = sid_name.get(sid) or (f"{titles[sid]} (по заголовку)" if sid in titles else sid[:8])
        out.append(f"  {name}: {usage.cost(main) / 1e6:.1f} / {usage.cost(sub) / 1e6:.1f}; {len(main)} / {len(sub)}; {ctx:.0f}")
    out += ["", "== по задачам: расход сессии за время задачи (не только этой задачи), шаги и вехи в это время =="]
    tasks = st.timing.tasks if st.timing else ()
    ms = st.milestones
    for t in tasks:
        ph = t.phase
        start = None if isinstance(ph, state_model.Waiting) else ph.started
        end = now if isinstance(ph, (state_model.Waiting, state_model.Running)) else ph.ended
        if start is None or end < since:
            continue
        a, b = max(start, since), end
        files = [f for sid in set(t.sids) - dispatcher_sids(st) for f in usage.session_files(sid)]
        bind = "по id сессии" if files else "по заголовку сессии — НЕНАДЁЖНО"
        files = files or usage.titled_files(t.session)
        xs = usage.read_answers(files, a, b)
        over = [o.id for o in tasks if o.id != t.id and o.session == t.session
                and isinstance(o.phase, (state_model.Running, state_model.Finished))
                and o.phase.started < b and (o.phase.ended if isinstance(o.phase, state_model.Finished) else now) > a]
        out.append(f"  {t.id} {t.session} «{t.what[:70]}» {a:%H:%M}–{b:%H:%M}"
                   + (" (идёт)" if isinstance(ph, state_model.Running) else "")
                   + f": {usage.cost(xs) / 1e6:.1f} млн, {len(xs)} ответов; привязка {bind}"
                   + (f"; в то же время у сессии задачи {', '.join(over)} — расход общий" if over else ""))
        out += [f"    шаг {k}: {s_.what} — {s_.done.astimezone():%H:%M}" for k, s_ in enumerate(t.steps, 1)
                if s_.done is not None and a <= s_.done <= b]
        out += [f"    веха {m.at.astimezone():%H:%M}: {m.text}" for m in ms if m.session == t.session and a <= m.at <= b]
    disp = [x for x in usage.read_answers(dispatcher_paths(st.dispatcher_logs), since, now) if not x.sub]
    out += ["", f"== диспетчер: ответов модели главной сессии по часам (протокол с {protocol_at:%H:%M}) =="]
    edges = sorted({since, protocol_at, now} | {since.replace(minute=0, second=0, microsecond=0) + timedelta(hours=h)
                                                 for h in range(1, 48)})
    edges = [e for e in edges if since <= e <= now]
    for a, b in zip(edges, edges[1:]):
        n = sum(a <= x.at < b for x in disp)
        out.append(f"  {a:%H:%M}–{b:%H:%M} {'после' if a >= protocol_at else 'до'}: {n} ({n / ((b - a).total_seconds() / 3600):.0f} в час)")
    return "\n".join(out)


def usage_report(st: State, hours: int) -> str:
    now = datetime.now().astimezone()
    since = now - timedelta(hours=hours)
    ans = usage.read_answers(usage.recent_files(since), since, now)
    tot = usage.cost(ans) or 1.0
    sid_name = sid_names(st)
    titles = usage.titles()   # a log's own title: less reliable than the id a session recorded, better than eight hex digits
    out = [f"Расход за {hours} ч (по журналам этой машины). Веса видов токенов — допущение: {dict(usage.WEIGHTS)}; "
           f"множители моделей — грубый замер, пересчёт ctl.py usage-factor: {dict(usage.MODEL_FACTOR)}",
           f"Ответов {len(ans)}; токены по видам: {dict(zip(usage.KINDS, usage.total(ans)))}",
           f"Помощники: {100 * usage.cost([a for a in ans if a.sub]) / tot:.0f} % веса", "", "По сессиям (доля веса, ответов, средний размер разговора у главной):"]
    by: dict[str, list[usage.Answer]] = {}
    for a in ans:
        by.setdefault(a.sid, []).append(a)
    for sid, xs in sorted(by.items(), key=lambda kv: -usage.cost(kv[1]))[:12]:
        main = [a for a in xs if not a.sub]
        ctx = sum(a.tokens[1] for a in main) / len(main) / 1000 if main else 0
        out.append(f"  {100 * usage.cost(xs) / tot:5.1f} %  {len(xs):5}  {ctx:5.0f} тыс.  "
                   f"{sid_name.get(sid) or titles.get(sid) or sid[:8]}")
    rows = [r for r in usage.records("task") if datetime.fromisoformat(str(r["at"])) >= since]
    out += ["", "По задачам (оценка / заявлено / работа+ожидание+простой, мин; вес):"]
    for r in rows:
        m = cast(Raw, r.get("measured") or {})
        bm = cast(dict[str, dict[str, int]], m.get("by_model") or {})
        w = (usage.cost_by_model(bm) if bm else
             usage.weight([cast(dict[str, int], m.get("tokens") or {}).get(k, 0) for k in usage.KINDS])) / 1e6
        out.append(f"  {r['id']} {r['session']}: {r['estimate_min']} / {cast(Raw, r['declared'])['minutes']} / "
                   f"{m.get('work_min')}+{m.get('wait_min')}+{m.get('idle_min')}; {w:.2f} млн; привязка: {r['binding']}")
    samples = usage.records("sample")
    speed = usage.pct_per_hour(samples, usage.primary_window(samples))
    out += ["", "Скорость общего счётчика между двумя последними замерами, где он вырос: "
            + (f"{speed} % в час" if speed is not None else "замеров мало")]
    out += ["", "Цена одного процента между соседними замерами (вес, млн; только где счётчик вырос):"]
    for a, b in zip(samples, samples[1:]):
        for ca in cast(list[Raw], a["counters"]):
            cb = next((c for c in cast(list[Raw], b["counters"]) if c["window"] == ca["window"]), None)
            if cb and cast(int, cb["pct"]) > cast(int, ca["pct"]):
                spent = cast(Raw, b["spent"])
                tokens = cast(dict[str, int], spent["tokens"])
                m = re.fullmatch(r"week \((.+)\)", str(ca["window"]))
                if m and m.group(1) != "all models":   # a per-model counter is priced with that model's spend only
                    mine = [v for k, v in cast(dict[str, dict[str, int]], spent["by_model"]).items() if m.group(1).lower() in k]
                    tokens = {k: sum(v.get(k, 0) for v in mine) for k in usage.KINDS}
                    w = usage.weight([tokens.get(k, 0) for k in usage.KINDS]) / 1e6
                else:   # the common counter: each model's spend by its factor
                    w = usage.cost_by_model(cast(dict[str, dict[str, int]], spent["by_model"])) / 1e6
                d = cast(int, cb["pct"]) - cast(int, ca["pct"])
                out.append(f"  {str(a['at'])[5:16]} → {str(b['at'])[5:16]} {ca['window']}: +{d} %, {w:.0f} млн, {w / d:.1f} за 1 %")
    events = usage.records("event")
    out += ["", "События:"] + [f"  {str(e['at'])[5:16]} {e['text']}" for e in events]
    return "\n".join(out)


def owner_guards(st: Raw) -> None:
    """What always blocks a look and a publish: the owner's words, what he was told, the dispatcher's own decisions."""
    line, loud = surplus(st, parse_state(st), datetime.now().astimezone())
    if not loud:   # a loud count already opened the call
        print(line)
    no_overdue(st)
    no_unanswered(st)
    if th := told_holes(st, parse_state(st)):
        raise Refused(f"сообщений владельцу без вида: {len(th)}; первое — {th[0]}")


def loose_ends(st: Raw) -> dict[str, list[str]]:
    """The dispatcher's other bookkeeping not done yet, by what it is about. It blocks «проверено»; a publish only names it."""
    s, now = parse_state(st), datetime.now().astimezone()
    found = {"сообщения агентов": unmarked_holes(st) if s.timing else [], "сроки": deadline_holes(st), "карточки агентов": stale_cards(st),
             "окна стенда": stand_holes(s), "находки во время прогона": finding_holes(st, s),
             "отставание от основной версии": behind.holes(s, now), "открытые работы, где надо действовать": redchecks.holes(s, now),
             "круги случайных вопросов": round_due(s, now), "отложенное с наступившим условием": later_holes(st)}
    return {about: holes for about, holes in found.items() if holes}


def entered(st: Raw) -> None:
    """What blocks «проверено»: anything the dispatcher should have put on the page."""
    owner_guards(st)
    for about, holes in loose_ends(st).items():
        raise Refused(f"{about}: не внесено {len(holes)}; первое — {holes[0]}. Остальное — ctl.py untracked и ctl.py deferred")


ASKS_FRESH = timedelta(hours=1)   # the page is published hourly: a request on it was confirmed within that hour


def before_publish(st: Raw) -> tuple[str, ...]:
    """Refuses on the owner's own matters; the rest is returned, for the page to name as not reconciled (23 Dec)."""
    owner_guards(st)
    c = parse_state(st).checked
    if c is None:
        raise Refused("страницу ещё ни разу не проверяли — сначала ctl.py checked")
    if (now := datetime.now().astimezone()) - c.at > CHECK_FRESH:
        no_stale_asks(st, now - ASKS_FRESH)
    return tuple(loose_ends(st))


def goal_of(s: State, tid: str | None) -> str | None:
    """The owner's ruling a task serves, through the tasks it is a step of."""
    ts = {t.id: t for t in s.timing.tasks} if s.timing else {}
    while tid is not None and (t := ts.get(tid)) is not None:
        match t.order:
            case state_model.Ordered(ruling=r):
                return r
            case state_model.StepOf(task=up):
                tid = up
            case state_model.Own() | None:
                return None
    return None


def open_fixes(s: State) -> list[state_model.Task]:
    return [t for t in (s.timing.tasks if s.timing else ()) if t.the_fix and isinstance(t.phase, (state_model.Waiting, state_model.Running))]


def side_work_gate(st: Raw, goal: str | None, session: str, why: str | None) -> None:
    """11 Dec: once a cause is found, one work fixes it; other work for the same goal says why it is not a side work."""
    s = parse_state(st)
    fixes = [t for t in open_fixes(s) if (goal is None or goal_of(s, t.id) == goal) and t.session != session]
    if fixes and not why:
        f = fixes[0]
        raise Refused(f"идёт починка найденной причины: {f.id} ({f.session}) «{f.the_fix}» — другая работа той же цели "
                      "только с --not-a-side-work «почему это не побочное»")


def c_task(st: Raw, a: argparse.Namespace) -> None:
    t = timing_raw(st)
    steps = a.step or []
    if len(steps) != len(a.step_minutes or []):
        raise Refused("у каждого --step своя --step-minutes, по порядку")
    if steps:
        total = sum(a.step_minutes)
        if a.minutes is not None and a.minutes != total:
            raise Refused(f"оценка задачи — сумма шагов: {total}, а не {a.minutes}")
        a.minutes = total
    tm_ = parse_state(st).timing
    assert tm_ is not None  # timing_raw above refused otherwise
    if a.minutes is not None and not steps and timedelta(minutes=a.minutes) > tm_.split_over:
        raise Refused(f"оценка {a.minutes} мин больше порога: разбей на подзадачи — --step «что» --step-minutes N, по каждой")
    if (a.minutes is None) == (a.not_asked is None) or (a.minutes is not None and not a.basis):
        raise Refused("нужна оценка: --minutes N --basis «на чём основана», или --not-asked «почему её нет»")
    if (a.slow_spots is None) == (a.slow_spots_none is None):
        raise Refused("спроси у сессии медленные и неудобные места, которые можно ускорить без потери качества: "
                      "--slow-spots «что назвала» или --slow-spots-none «почему не спрашивал»")
    order = task_order(st, a)
    premise = task_premise(st, a)
    given = answers_from(a)
    need(st, "set", given, "постановка задачи")
    tid = next_id(lst(t, "tasks"), "T")
    item: Raw = {"id": tid, "session": a.session, "what": a.what, "asked": when(a.at), "more": [],
                 "estimate": {"minutes": a.minutes, "basis": a.basis} if a.minutes is not None else {"none": a.not_asked},
                 "slow": {"named": a.slow_spots} if a.slow_spots is not None else {"none": a.slow_spots_none},
                 "order": order, "premise": premise}
    if questions_raw(st):
        item["answers"] = given
    if steps:
        item["steps"] = [{"what": w, "minutes": m} for w, m in zip(steps, a.step_minutes)]
    side_work_gate(st, cast(str | None, cast(Raw, order).get("ruling")) or goal_of(parse_state(st), a.step_of),
                   a.session, a.not_a_side_work)
    if a.the_fix:
        item["the_fix"] = a.the_fix
    if a.not_a_side_work:
        item["side"] = a.not_a_side_work
    lst(t, "tasks").append(with_detail(item, a))
    if a.msg:
        mark(st, pick(st, a.msg), tid)
    print(tid)
    pr = parse_state(st).priority
    assert pr is not None   # task_premise refused otherwise
    print(f"приоритет владельца: {pr.ruling} «{next(r.text for r in parse_state(st).rulings if r.id == pr.ruling)}»")


def live_ruling(st: Raw, rid: str) -> None:
    r = next((x for x in parse_state(st).rulings if x.id == rid), None)
    if r is None:
        raise Refused(f"решения владельца {rid} нет")
    if r.superseded_by or r.withdrawn:
        raise Refused(f"{rid} уже не действует (заменено или снято)")


def task_order(st: Raw, a: argparse.Namespace) -> Raw:
    """A task rests on the owner's ruling or is a step of a running task of the same session on the same subject."""
    if (a.ruling is None) == (a.step_of is None):
        raise Refused("на чём задача: --ruling R-N (решение владельца) или --step-of T-N (шаг идущей задачи "
                      "той же сессии с тем же предметом); новая работа без его слова не ставится")
    if a.ruling:
        live_ruling(st, a.ruling)
        return {"ruling": a.ruling}
    tm = parse_state(st).timing
    t = next((x for x in tm.tasks if x.id == a.step_of), None) if tm else None
    if t is None:
        raise Refused(f"задачи {a.step_of} нет")
    if timing.is_own(t):
        raise Refused(f"{a.step_of} — своя запись срока сессии, а не задача: за ней нет слова владельца, нужно --ruling R-N")
    if t.session != a.session:
        raise Refused(f"{a.step_of} — задача сессии {t.session}, не {a.session}")
    if isinstance(t.phase, (timing.Finished, timing.Cut)):
        raise Refused(f"{a.step_of} уже закончена: продолжение после конца — новая работа, нужно --ruling R-N")
    if not similar.similar(a.what, [(t.id, t.what)]):
        raise Refused(f"предмет не тот же: {t.id} «{t.what}», а здесь «{a.what}» — нужно --ruling R-N")
    return {"step_of": a.step_of}


GUESS_WORD = re.compile(r"предполож|вероятн|похоже|наверн|кажется|видимо|возможно", re.IGNORECASE)
SOURCE = re.compile(r"(msg|path|run):(.+)")


def task_premise(st: Raw, a: argparse.Namespace) -> Raw:
    """A task stands on a measurement or a reproduction one can open, and says how it serves the owner's priority."""
    pr = parse_state(st).priority
    if pr is None:
        raise Refused("приоритет владельца не записан: ctl.py priority R-N (его слово)")
    if not a.premise or not a.source or not a.advances:
        raise Refused("задаче нужны --premise «замер или воспроизведение», --source msg:ЧЧ:ММ | path:/… | run:… "
                      "и --advances «как приближает приоритет владельца»")
    if g := GUESS_WORD.search(f"{a.premise} {a.source}"):
        raise Refused(f"посылка — догадка («{g.group(0)}…»): сначала замер или воспроизведение, потом задача")
    m = SOURCE.fullmatch(a.source.strip())
    if m is None or not m.group(2).strip():
        raise Refused("--source: msg:ЧЧ:ММ (сообщение сессии), path:/путь (файл или папка) или run:номер (прогон)")
    kind, ref = m.group(1), m.group(2).strip()
    if kind == "msg" and len([h for h in messages(st)[1] if at_ref(ref, h.at)]) != 1:
        raise Refused(f"--source msg:{ref}: нужно ровно одно сообщение сессии в это время (ctl.py untracked)")
    if kind == "path" and not Path(ref).exists():
        raise Refused(f"--source path:{ref}: такого пути нет")
    item: Raw = {"text": a.premise, "source": a.source.strip(), "advances": a.advances}
    if a.tool:
        item["tool"] = a.tool
        tm = parse_state(st).timing
        on_priority = [t for t in (tm.tasks if tm else ()) if isinstance(t.phase, timing.Running)
                       and isinstance(t.order, state_model.Ordered) and t.order.ruling == pr.ruling]
        ordered = a.ruling and similar.similar(a.what, [(r.id, f"{r.text} {r.about or ''}") for r in parse_state(st).rulings
                                                        if r.id == a.ruling])
        if on_priority and not ordered:
            if not a.unblocks:
                raise Refused(f"идёт работа по приоритету ({', '.join(t.id for t in on_priority)}), а это работа на "
                              "инструмент: --unblocks «что из приоритета она разблокирует сегодня», или запиши её на "
                              "потом: ctl.py defer")
            item["unblocks"] = a.unblocks
    return item


def c_priority(st: Raw, a: argparse.Namespace) -> None:
    live_ruling(st, a.ruling)
    st["priority"] = {"ruling": a.ruling, "at": now_iso()}


def own_task(st: Raw, a: argparse.Namespace) -> Raw:
    """A session marks only its own task, only by the host clock (one session's clock ran 16 minutes fast)."""
    x = task_raw(st, a.id)
    if a.by:
        if x["session"] != a.by:
            raise Refused(f"{a.id} — задача сессии {x['session']}, не {a.by}")
        if a.at or getattr(a, "cut", None):
            raise Refused("сессия отмечает только начало и конец, время ставят часы хоста: без --at и --cut")
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID")   # binds the task to the session's log; its name is not reliable
        if sid and sid not in dispatcher_sids(parse_state(st)) and sid not in cast(list[str], x.setdefault("sids", [])):
            cast(list[str], x["sids"]).append(sid)
    return x


LATE_START = timedelta(minutes=60)


def c_estimate(st: Raw, a: argparse.Namespace) -> None:
    """A session writes its own estimate: no setting questions, started at once. Those stay with `task`."""
    card(st, a.session)
    began, now = datetime.fromisoformat(when(a.start)), datetime.now().astimezone()
    if a.start and ":" in a.start and len(a.start) == 5 and began > now:
        began -= timedelta(days=1)   # «23:50» said just after midnight
    if not now - LATE_START <= began <= now:
        raise Refused("--start: не позже чем сейчас и не раньше часа назад — оценка пишется до работы")
    tm = parse_state(st).timing
    if tm is None:
        timing_raw(st)   # refuses with the command that starts it
        return
    tid = next_id(lst(timing_raw(st), "tasks"), "T")
    item: Raw = {"id": tid, "session": a.session, "what": a.what, "asked": now_iso(), "more": [], "order": "own",
                 "estimate": {"minutes": a.minutes, "basis": a.basis or "оценка сессии до начала"},
                 "started": began.isoformat(timespec="minutes")}
    if sid := os.environ.get("CLAUDE_CODE_SESSION_ID"):
        item["sids"] = [sid]
    lst(timing_raw(st), "tasks").append(item)
    print(tid)
    for x in timing.reminder(tm, a.session, now):
        print(x)


def c_task_wait(st: Raw, a: argparse.Namespace) -> None:
    """The session stands still for something outside the task, or goes on: kept apart from its own work."""
    x = own_task(st, a)
    if "started" not in x or "ended" in x:
        raise Refused(f"{a.id}: ждать может только идущая задача")
    waits = cast(list[Raw], x.setdefault("waited", []))
    open_ = waits[-1] if waits and "end" not in waits[-1] else None
    if a.over:
        if open_ is None:
            raise Refused(f"{a.id}: ожидание не начато")
        open_["end"] = now_iso()
        return
    if open_ is not None:
        raise Refused(f"{a.id}: уже ждёт ({state_model.WAITED_ON[cast(state_model.WaitedOn, open_['on'])]}): сначала --over")
    waits.append({"on": a.on, "start": now_iso()})


def c_task_start(st: Raw, a: argparse.Namespace) -> None:
    x = own_task(st, a)
    not_behind(st, cast(str, x["session"]))
    if "started" in x or "ended" in x:
        raise Refused(f"{a.id} уже начата")
    x["started"] = when(a.at)
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def c_task_done(st: Raw, a: argparse.Namespace) -> None:
    x = own_task(st, a)
    if "ended" in x:
        raise Refused(f"{a.id} уже закрыта")
    if "started" not in x and not a.cut:
        raise Refused(f"{a.id} не начата: сначала task-start, или --cut «почему сняли»")
    x["ended"] = when(a.at)
    if "waited" in x:
        close_waits(x, datetime.fromisoformat(x["ended"]))
    if a.cut:
        x["cut"] = a.cut
    if a.repeat:
        known = repeated(lst(timing_raw(st), "causes"), x, a.repeat)
        x["cause"] = a.cause or known["text"]
    elif a.cause:
        x["cause"] = a.cause
        new_cause(lst(timing_raw(st), "causes"), x, a.cause)
    elif a.by:
        ask_cause(st, a.id)
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def ask_cause(st: Raw, tid: str) -> None:
    """Who did the work says why it took longer or less, at once: nobody remembers it an hour later."""
    tm = parse_state(st).timing
    t = next((t for t in tm.tasks if t.id == tid), None) if tm else None
    if tm is None or t is None or not timing.missed(t, tm.threshold) or not isinstance(t.estimate, timing.Estimated):
        return
    known = "".join(f"\n  {c.id}: {c.text}" for c in timing.recurring(tm, t.session)[:5])
    raise Refused(f"{tid}: оценка {t.estimate.minutes} мин, своей работы {timing.minutes(timing.worked(t) or timedelta())}, "
                  f"ожидания {timing.waits_text(t, datetime.now().astimezone()) or 'нет'} — почему? --cause «причина», "
                  f"или та же, что раньше: --repeat C-N{known}")


def close_waits(x: Raw, ended: datetime) -> None:
    """The task ended at a named time: what was waited for after it is not part of the task."""
    at = lambda w, k: datetime.fromisoformat(cast(str, w[k]))  # noqa: E731
    kept = [w for w in lst(x, "waited") if at(w, "start") < ended]
    if kept and ("end" not in kept[-1] or at(kept[-1], "end") > ended):
        kept[-1]["end"] = ended.isoformat(timespec="minutes")
    x["waited"] = kept


def new_cause(causes: list[Raw], x: Raw, text: str) -> str:
    cid = next_id(causes, "C")
    causes.append({"id": cid, "session": x["session"], "text": text, "times": 1, "last": now_iso()})
    return cid


def repeated(causes: list[Raw], x: Raw, cid: str) -> Raw:
    c = find(causes, "id", cid, "причина")
    if c["session"] != x["session"]:
        raise Refused(f"{cid} — причина сессии {c['session']}, а задача {x['session']}")
    c["times"], c["last"] = cast(int, c["times"]) + 1, now_iso()
    return c


def c_task_step(st: Raw, a: argparse.Namespace) -> None:
    """A step done, by the host clock; steps end in order."""
    x = own_task(st, a)
    if "started" not in x or "ended" in x:
        raise Refused(f"{a.id}: шаг отмечается только у идущей задачи")
    steps = lst(x, "steps") if "steps" in x else []
    if not 1 <= a.k <= len(steps):
        raise Refused(f"{a.id}: шага {a.k} нет (шагов {len(steps)})")
    if "done" in steps[a.k - 1]:
        raise Refused(f"{a.id}: шаг {a.k} уже отмечен")
    if any("done" not in s_ for s_ in steps[:a.k - 1]):
        raise Refused(f"{a.id}: сначала отметь предыдущие шаги")
    steps[a.k - 1]["done"] = when(None)
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def c_task_more(st: Raw, a: argparse.Namespace) -> None:
    x = own_task(st, a)
    if x.get("order") == "own" and a.ruling is None and a.time_only is None:
        a.time_only = a.why   # a time record carries no order to extend
    if "started" not in x or "ended" in x:
        raise Refused(f"{a.id}: продлить можно только идущую задачу")
    if "none" in cast(Raw, x["estimate"]):
        raise Refused(f"{a.id}: у задачи нет оценки — продлевать нечего")
    if (a.ruling is None) == (a.time_only is None):
        raise Refused("продление: --ruling R-N (новый объём по решению владельца) или --time-only «почему это только "
                      "время, без новой работы»")
    if a.ruling:
        live_ruling(st, a.ruling)
    order = {"ruling": a.ruling} if a.ruling else {"time_only": a.time_only}
    lst(x, "more").append({"at": when(a.at), "minutes": a.minutes, "why": a.why, "order": order})
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def c_task_cause(st: Raw, a: argparse.Namespace) -> None:
    x = task_raw(st, a.id)
    if a.repeat and a.new_cause:
        raise Refused("либо --repeat C-N, либо --new-cause, не оба")
    x["cause"] = a.text
    causes = lst(timing_raw(st), "causes")
    if a.repeat:
        repeated(causes, x, a.repeat)
    if a.new_cause:
        print(new_cause(causes, x, a.new_cause))
    if a.msg:
        mark(st, pick(st, a.msg), a.id)


def c_measure(st: Raw, a: argparse.Namespace) -> None:
    ms = lst(timing_raw(st), "measures")
    for m in ms:
        if m["session"] == a.session and m["work"] == a.work:
            m["measure"] = a.measure
            return
    ms.append({"session": a.session, "work": a.work, "measure": a.measure})


# ---------- the board (interaction model, variant Б): non-blocking notes read in a batch ----------

HEAD_KINDS: Mapping[str, state_model.Proto] = {w.upper(): k for k, v in state_model.PROTOS.items() if k != "off"
                                               for w in (v, k)}   # «СТОП | …» and «STOP | …» alike
KIND_WORDS: Mapping[str, state_model.Proto] = {**{k: k for k in state_model.PROTO_KEYS},
                                               **{v: k for k, v in state_model.PROTOS.items()}}


def heard_kinds(st: Raw) -> dict[str, state_model.Proto]:
    """Kinds given by hand marks, by message id."""
    tm = parse_state(st).timing
    return {m.id: m.proto for m in tm.marks if m.proto is not None} if tm is not None else {}


DECIDE: frozenset[state_model.Proto] = frozenset({"decision", "stop", "finding"})   # left to the dispatcher's hand mark


ROUND_ANSWER = re.compile(r"^(?!.*(нужн|прошу|решени|стоп|находк|\?\s*$)).*\b(круг|ответ)", re.I)   # names itself an answer and asks for nothing


def head_kind(head: str) -> state_model.Proto | None:
    """The protocol kind named by the message's first word: «СТОП от …», «ГОТОВО | T-1 | …»."""
    m = re.match(r"\s*([^\s|:;,.!—-]+)", head)
    return HEAD_KINDS.get(m.group(1).upper()) if m else None


def heard_kind(h: reconcile.Heard, kinds: Mapping[str, state_model.Proto]) -> state_model.Proto | None:
    """From the head's first word, else from the hand mark."""
    return head_kind(h.head) or kinds.get(h.id)


BOARD_STALE = timedelta(minutes=60)


def c_say(st: Raw, a: argparse.Namespace) -> None:
    if a.kind not in state_model.BOARD_KINDS:
        raise Refused(f"{a.kind}: блокирующее не идёт на доску — это шлётся диспетчеру сообщением")
    if not a.text.strip():
        raise Refused("пустая запись")
    if a.task:
        task_raw(st, a.task)
    items = cast(list[Raw], st.setdefault("board", []))
    items.append({"id": next_id(items, "B"), "at": when(a.at), "session": a.session, "kind": a.kind, "text": a.text,
                  **({"task": a.task} if a.task else {})})


def board_lines(st: Raw) -> list[str]:
    notes = parse_state(st).board
    now = datetime.now().astimezone()
    unread = [b for b in notes if b.read is None]
    out = []
    for who in sorted({b.session for b in unread}):
        mine = [b for b in unread if b.session == who]
        out.append(f"{who} ({len(mine)}):")
        out += [f"  {b.at.astimezone():%H:%M} {state_model.PROTOS[b.kind]}{' ' + b.task if b.task else ''}: {b.text}" for b in mine]
    read = len(notes) - len(unread)
    out.append(f"подано {len(notes)} / прочитано {read}" + (f" — ‼ не прочитано {len(unread)}" if unread else ""))
    out += [f"‼ {w}: запись старше 60 минут не прочитана" for w in sorted({b.session for b in unread if now - b.at > BOARD_STALE})]
    return out


def c_board(st: Raw, a: argparse.Namespace) -> None:
    """--read: print the unread and mark exactly those read, under the same lock."""
    print("\n".join(board_lines(st)))
    now = now_iso()
    for b in cast(list[Raw], st.get("board") or []):
        b.setdefault("read", now)


def auto_track(st: Raw) -> None:
    """A session's message marks itself, kind from its first word (none: «вне протокола»), task from «ВИД | T-N | …»
    when that task exists; only a decision, stop or finding waits for a hand mark, unless a reconciled message went back to
    the session in time (22, 23 Dec). A reconciled message is tied to the one open task it names, when that is the receiver's."""
    if not isinstance(st.get("timing"), dict):
        return
    auto_reconcile(st)
    sent, heard, done = messages(st)
    done |= closed_ids(st)
    tasks = {cast(str, t["id"]) for t in lst(timing_raw(st), "tasks")}
    tm = parse_state(st).timing
    running = open_tasks(tm) if tm else {}
    reconciled = reconciled_ids(st)
    for m in sent:
        if m.id not in done and m.id in reconciled and len(named := set(running) & tasks_named(m.words)) == 1 \
                and running[only := named.pop()] == m.to:
            mark(st, m, only)
    waiting = [h for h in heard if h.id not in done]
    if not waiting:
        return
    rs = parse_state(st).rounds
    replied, answers = rounds.replied(waiting, sent, reconciled_ids(st), rs), rounds.round_answers(heard, sent, rs)
    for h in waiting:
        kind = head_kind(h.head) or ("round" if h.id in answers and ROUND_ANSWER.search(h.line or h.head) else "off")
        if kind in DECIDE and h.id not in replied:
            continue
        parts = [x.strip() for x in h.head.split("|")]
        named = len(parts) >= 3 and parts[1] in tasks
        mark(st, h, parts[1] if named else None)["proto"] = kind


def c_track(st: Raw, a: argparse.Namespace) -> None:
    if (a.task is None) == (not a.none):
        raise Refused("нужно: track НОМЕР|ЧЧ:ММ --task T-N | --none")
    if a.decision and not a.none:
        raise Refused("--decision — только с --none: сообщение без задачи, записанное решением")
    m = pick(st, a.ref)
    if isinstance(m, reconcile.Heard) != (a.kind is not None):
        raise Refused("входящее от сессии отмечается с --kind (вид по протоколу или off); исходящее — без него")
    if a.none:
        none_gate(st, m.words if isinstance(m, reconcile.Sent) else m.head, a.decision, a.why)
    else:
        st["nones"] = []
    item = mark(st, m, a.task)
    if a.why:
        item["why"] = a.why
    if a.decision:
        item["decision"] = a.decision
    if a.kind:
        item["proto"] = a.kind


def protocol_report(st: Raw) -> list[str]:
    auto_track(st)
    now = datetime.now().astimezone()
    _, heard, _ = messages(st)
    tm = parse_state(st).timing
    assert tm is not None
    calls = [x for x in usage.read_answers(dispatcher_files(st), now - protocol.DAY) if not x.sub]
    stale = dispatcher_stale(st)
    return ([stale] if stale else []) + (["== входящие по протоколу =="] + (protocol.counts([h for h in heard if h.id not in closed_ids(st)], tm.marks, now) or ["за сутки входящих нет"])
            + [f"обращений диспетчера к модели: за час {sum(now - x.at <= protocol.HOUR for x in calls)}, "
               f"за сутки {len(calls)}", "== давность карточек =="]
            + protocol.card_ages({c.name: c.updated for c in parse_state(st).sessions}, now))


CHECK_FRESH = timedelta(minutes=10)


def c_check(st: Raw, a: argparse.Namespace) -> None:
    entered(st)
    no_stale_asks(st)
    at = when(a.at)
    t = datetime.fromisoformat(at)
    if a.next and re.fullmatch(r"\d{1,2}:\d{2}", a.next):   # an hour counts from the day of the look, not from today
        h, m = map(int, a.next.split(":"))
        n = t.replace(hour=h, minute=m)
        nxt = (n if n > t else n + timedelta(days=1)).isoformat(timespec="minutes")   # 00:20 after 23:50 means tomorrow
    else:
        nxt = when(a.next) if a.next else (t + timedelta(minutes=30)).isoformat(timespec="minutes")
    st["checked"] = {"at": at, "next_by": nxt}


REWORD = {"decision": ("decisions", "id", ("what", "why", "undo_how", "area"), "решение"),
          "ask": ("owner_asks", "id", ("what", "action", "blocks", "reply", "answer", "urgency", "if_not", "advice"), "пункт"),
          "ruling": ("rulings", "id", ("text", "area", "about"), "решение владельца"),
          "milestone": ("milestones", "text", ("text",), "веха")}


def c_reword(st: Raw, a: argparse.Namespace) -> None:
    """Rewrite the owner-facing text of a decision (by id), an owner item (by id) or a milestone (by its old text)."""
    section, key, fields, noun = REWORD[a.kind]
    x = find(lst(st, section), key, a.ref, noun)
    given = {f: getattr(a, f) for f in fields if getattr(a, f, None)}
    if not given:
        raise Refused(f"для {a.kind} нечего менять: нужны {', '.join('--' + f.replace('_', '-') for f in fields)}")
    x.update(given)
    if a.kind == "ruling" and ("about" in given or x.get("about")):   # old bare ones still load; a new «about» is checked
        ruling_about(cast(str, x["text"]), cast(str, x.get("about")))
    if a.kind == "ask":  # only what this command changes: older long or bare records keep loading
        ask_reads_in_a_minute(x, what="what" in given, blocks="urgency" in given)
        whenever_complete(x)
        whole_on_page(x)
        options_in_words(x, tuple(f for f in ("what", "action", "advice") if f in given))


def c_prune(st: Raw, a: argparse.Namespace) -> None:
    cutoff = datetime.now().astimezone() - timedelta(days=a.days)
    old = lambda s: datetime.fromisoformat(cast(str, s)) < cutoff  # noqa: E731
    st["owner_asks"] = [x for x in lst(st, "owner_asks") if x["state"] == "open" or not old(x["closed"])]
    for sec in ("decisions", "milestones", "rulings"):
        st[sec] = [x for x in lst(st, sec) if not old(x["at"])]


def migrate(st: Raw) -> list[str]:
    """v5 → v6 → v7 → v8. Returns what was dropped or added."""
    if st.get("version") == 7:
        ms = sorted(lst(st, "milestones"), key=lambda x: datetime.fromisoformat(cast(str, x["at"])))
        for n, x in enumerate(ms, 1):
            x["id"] = f"M-{n}"
        st["milestones"] = ms
        st["version"] = VERSION
        return [f"номера M-1…M-{len(ms)} вехам"]
    if st.get("version") == 6:
        rulings = sorted(lst(st, "rulings"), key=lambda x: datetime.fromisoformat(cast(str, x["at"])))
        for n, x in enumerate(rulings, 1):
            x["id"] = f"R-{n}"
        st["version"] = 7
        return [f"номера R-1…R-{len(rulings)} решениям владельца"] + migrate(st)
    if st.get("version") != 5:
        raise Refused(f"переводить нечего: версия {st.get('version')}")
    dropped = [f"раздел {k}" for k in ("stand_queue", "questions", "events", "prs", "history") if st.pop(k, None)]
    for name, c in sessions(st).items():
        about = c.get("about") or c.get("now") or name
        where = c.get("where") or c.get("now") or about
        sessions(st)[name] = {"about": about, "where": where, "todo": c.get("todo", []), "waits": c.get("waits", []),
                              "updated": c["updated"], **({"spec": c["spec"]} if c.get("spec") else {})}
    for x in lst(st, "decisions"):
        x.pop("direction", None)
    st["version"] = 6
    return dropped + migrate(st)


WRITES: dict[str, Callable[[Raw, argparse.Namespace], None]] = {
    "session": c_session, "session-end": c_session_end, "rename": c_rename, "wait": c_wait, "unwait": c_unwait,
    "priority": c_priority, "red-cause": c_red_cause, "stand-wait": c_stand_wait, "run-start": c_run_start, "run-check": c_run_check, "run-end": c_run_end, "key-budget": c_key_budget, "owner-told": c_owner_told, "owner-say": c_owner_say, "full-run": c_full_run,
    "ask": c_ask, "close": c_close, "decide": c_decide, "milestone": c_milestone, "ruling": c_ruling,
    "checked": c_check, "stand-window": c_stand_window, "reconcile": c_reconcile, "owner-reconcile": c_owner_reconcile, "still-open": c_still_open, "timing": c_timing, "task": c_task, "task-start": c_task_start,
    "task-done": c_task_done, "estimate": c_estimate, "task-wait": c_task_wait, "task-more": c_task_more, "task-cause": c_task_cause, "measure": c_measure, "track": c_track, "close-backlog": c_close_backlog, "detail": c_detail, "review": c_review, "defer": c_defer, "defer-close": c_defer_close, "defer-wait": c_defer_wait,
    "happened": c_happened, "defer-move": c_defer_move, "pause": c_pause, "report": c_report, "report-read": c_report_read, "report-fixed": c_report_fixed,
    "correct": c_correct, "question-add": c_question_add, "question-reword": c_question_reword,
    "question-retire": c_question_retire, "question-set": c_question_set, "checkin": c_checkin, "task-step": c_task_step, "report-hamster": c_report_hamster, "report-evidence": c_report_evidence, "round": c_round, "round-act": c_round_act, "round-draw": c_round_draw, "round-skip": c_round_skip, "slip": c_slip, "watcher": c_watcher, "behind": c_behind, "behind-told": c_behind_told, "red": c_red, "seen": c_seen, "say": c_say, "board": c_board, "dispatcher-log": c_dispatcher_log, "tick-open": c_tick_open, "task-unaccepted": c_task_unaccepted, "tick-accept": c_tick_accept, "limit-stopped": c_limit_stopped, "red-told": c_red_told, "slip-guard": c_slip_guard, "slip-no-guard": c_slip_no_guard, "page-accepted": c_page_accepted, "round-result": c_round_result, "task-accept": c_task_accept, "report-accept": c_report_accept, "report-shown": c_report_shown, "report-advisor": c_report_advisor, "tip-moved": c_tip_moved, "stand-close": c_stand_close, "report-skip": c_report_skip, "report-answer": c_report_answer, "supersede": c_supersede, "forget": c_forget, "reword": c_reword, "prune": c_prune,
}


AREA_HELP = "; ".join(f"{k} — {v}" for k, v in AREAS.items()) + " (риск — вместо любой другой)"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ctl", description="Обновить state.json страницы владельца")
    sp = p.add_subparsers(dest="cmd", required=True)

    def cmd(name: str, help_: str, at: bool = False) -> argparse.ArgumentParser:
        s = sp.add_parser(name, help=help_)
        if at:
            s.add_argument("--at", help="ЧЧ:ММ или ISO; по умолчанию сейчас")
        return s

    s = cmd("session", "создать (нужны --about и --where) или обновить карточку агента", at=True)
    s.add_argument("name")
    s.add_argument("--about", help="над чем работает, одна-две фразы")
    s.add_argument("--where", help="где работа сейчас")
    s.add_argument("--spec", help="спека простыми словами: что получит пользователь и где граница")
    s.add_argument("--worktree", help="рабочая папка сессии: по ней ctl.py behind сверяет работу с основной версией")
    s.add_argument("--no-code", help="кода у сессии нет или он в другом месте: почему")
    s.add_argument("--todo", action="append", help="добавить шаг в конец «ещё надо»")
    s.add_argument("--todo-done", action="append", help="шаг сделан (текст или номер с 1): уходит в путь со временем")
    s.add_argument("--todo-reword", nargs=2, action="append", metavar=("СТАРЫЙ", "НОВЫЙ"),
                   help="переписать шаг в «ещё надо» по его точному тексту")
    s = cmd("session-end", "агент закончил: карточка убирается со страницы")
    s.add_argument("name")
    s = cmd("rename", "переименовать агента везде")
    s.add_argument("old")
    s.add_argument("new")
    s = cmd("wait", "агент ждёт: другого агента, stand, dispatcher, network, owner:ID или pr:N", at=True)
    s.add_argument("who")
    s.add_argument("--on", required=True)
    s.add_argument("--mode", choices=("blocked", "parallel"), default="blocked",
                   help="blocked — стоит; parallel — ждёт, но работает над другим")
    s.add_argument("why")
    s = cmd("stand-window", "окно стенда сессии: только после повтора остановки без стенда или с причиной, почему нельзя")
    s.add_argument("session")
    s.add_argument("--work", required=True, help="какая работа")
    s.add_argument("--until", required=True, help="срок окна, ЧЧ:ММ или ISO")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--replay-dir", help="папка прохода, на которой остановку повторили без стенда (с --stop-line)")
    g.add_argument("--no-replay", help="почему повтором нельзя")
    s.add_argument("--stop-line", help="строка, на которой повтор остановился")
    s.add_argument("--reached", help="до какого состояния дошёл прогон на сохранённых страницах после правки")
    s.add_argument("--goal", help="цель прохода на стенде")
    s.add_argument("--stand-only", help="когда не дошли до цели: почему дальше без стенда нельзя")
    for k, v in state_model.STAND_FACTS.items():
        s.add_argument(f"--{k.replace('_', '-')}-seen", help=f"{v}: чем проверено")
    s.add_argument("--not-a-side-work", help="идёт починка найденной причины у другой сессии: почему это окно не побочное")
    s = cmd("stand-close", "окно стенда закрыто: каждый проход сохранён целиком")
    s.add_argument("session")
    s.add_argument("--pass", dest="passes", action="append", help="папка прохода; на каждый проход окна")
    s.add_argument("--no-passes", help="почему проходов в окне не было")
    s = cmd("checked", "диспетчер проверил запросы и агентов; обещает следующую проверку", at=True)
    s.add_argument("--next", help="ЧЧ:ММ или ISO следующей проверки; по умолчанию через 30 минут")
    s = cmd("reconcile", "сверить исходящее сообщение диспетчера: записано решением или не решение")
    s.add_argument("ref", nargs="*", help="номер из ctl.py unrecorded или время ЧЧ:ММ[:СС]; с --decision можно несколько")
    s.add_argument("--decision", help="id решения, которым они записаны")
    s.add_argument("--none", action="store_true", help="не решение: вопрос, пересылка, объявление")
    s.add_argument("--why", help="с --none: почему записывать нечего, своя причина у каждого сообщения")
    s.add_argument("--slip", help="S-N: сообщение нарушило охрану сообщений сессиям, промах о нём записан")
    s.add_argument("--start", help="с какого времени спрашивать (ЧЧ:ММ или ISO); первый запуск")
    s = cmd("owner-cleared", "для Stop-хука: этот текст владельцу проверен owner-say только что; иначе отказ")
    s.add_argument("--file", required=True, help="путь к тексту; /dev/stdin — со входа")
    cmd("unrecorded", "исходящие сообщения диспетчера, ещё не сверенные со страницей")
    cmd("unanswered", "сообщения владельца с прошлой проверки, ещё не отмеченные на странице")
    s = cmd("owner-reconcile", "отметить сообщение владельца: записано запросом, его решением, решением или ничем")
    s.add_argument("ref", help="номер из ctl.py unanswered или время ЧЧ:ММ[:СС]")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--ask", help="id запроса, который оно закрыло или открыло")
    g.add_argument("--ruling", help="id решения владельца, которым оно записано")
    g.add_argument("--decision", help="id решения, которым оно записано")
    g.add_argument("--none", action="store_true", help="записывать нечего: вопрос, просьба показать, разговор")
    s.add_argument("--slip", help="S-N: в этом сообщении владелец указал на промах")
    s.add_argument("--no-slip", metavar="ПОЧЕМУ", help="на промах он не указывал: почему, одной фразой своей для сообщения")
    s = cmd("still-open", "запросы владельцу ещё нужны: подтверждение к этой проверке", at=True)
    s.add_argument("ids", nargs="+", metavar="A-N")
    s = cmd("unwait", "снять ожидание")
    s.add_argument("who")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--on")
    g.add_argument("--all", action="store_true")
    s = cmd("ask", "пункт для владельца", at=True)
    s.add_argument("--detail", help="подробно для себя: что знал, какие были варианты, почему так, чем проверил")
    s.add_argument("id")
    s.add_argument("--from", dest="source", required=True)
    s.add_argument("--what", required=True, help="вопрос или что нужно от него, одной фразой")
    s.add_argument("--action", required=True, help="что сделать")
    s.add_argument("--blocks", help="что стоит, пока нет ответа, одной фразой")
    s.add_argument("--reply", help="готовый текст, который владелец копирует")
    s.add_argument("--paste-to", help="куда вставить, его словами")
    s.add_argument("--minutes", type=int, help="сколько минут займёт")
    s.add_argument("--urgency", required=True, choices=URGENCIES,
                   help="; ".join(f"{k} — {v}" for k, v in URGENCY_WORDS.items()))
    s.add_argument("--if-not", help="что будет, если не решать (обязательно для whenever)")
    s.add_argument("--advice", help="рекомендация диспетчера одной фразой (обязательно для whenever)")
    s.add_argument("--seen", nargs="+", help="решения владельца R-N, похожие на запрос: прочитаны, и вопрос не тот же")
    s.add_argument("--observed", required=True, choices=state_model.OBSERVED_KEYS,
                   help="где наблюдалось то, о чём вопрос: " + "; ".join(f"{k} — {v}" for k, v in state_model.OBSERVED.items()))
    s.add_argument("--caveat", help="для stand и code: чем там стенд совпадает с настоящей программой или что не проверено; "
                   "войдёт в сообщение владельцу дословно")
    s = cmd("owner-told", "вид сообщения владельцу: влито, остановлено, новый запрос, ответ ему, молчание, итог задачи, лишнее (промах)")
    s.add_argument("ref", nargs="?", help="1 или ЧЧ:ММ первого из ctl.py owner-untold: отмечаются по порядку")
    s.add_argument("--start", help="ЧЧ:ММ или ISO: с какого сообщения отмечать (один раз)")
    s.add_argument("--kind", choices=tuple(TOLD_FLAGS))
    s.add_argument("--ask", help="A-N: запрос, который сообщение открывает (только с --kind new-ask)")
    s.add_argument("--slip", help="S-N: лишнее сообщение, записанное промахом (только с --kind slip)")
    s.add_argument("--pr", type=int, help="N: слитая работа (только и обязательно с --kind merged)")
    s.add_argument("--msg", help="ЧЧ:ММ сообщения сессии вида стоп (с --kind stopped)")
    s.add_argument("--limit", action="store_true", help="остановка по недельному пределу (с --kind stopped)")
    s.add_argument("--task", help="T-N: задача по решению владельца, закрытая task-done (только с --kind done)")
    cmd("owner-untold", "сообщения владельцу без вида, по порядку")
    s = cmd("owner-say", "проверить сообщение владельцу до отправки: вид по фактам; печатает текст, запоминает отпечаток")
    s.add_argument("--start", help="ЧЧ:ММ или ISO: с этого времени непроверенное сообщение — лишнее (один раз)")
    s.add_argument("--kind", choices=tuple(k for k in TOLD_FLAGS if k != "slip"))
    s.add_argument("--file", help="файл с текстом сообщения, ровно как уйдёт")
    s.add_argument("--try-kinds", action="store_true", help="только показать, каким видом текст пройдёт сейчас; ничего не пишет")
    s.add_argument("--ask", help="A-N (с --kind new-ask)")
    s.add_argument("--pr", type=int, help="N (с --kind merged)")
    s.add_argument("--msg", help="ЧЧ:ММ сообщения сессии вида стоп (с --kind stopped)")
    s.add_argument("--limit", action="store_true", help="остановка по пределу (с --kind stopped)")
    s.add_argument("--task", help="T-N (с --kind done)")
    s.add_argument("--observed", choices=state_model.OBSERVED_KEYS, help="у risk: где видели; none — не о поломке")
    s.add_argument("--version", help="у risk о поломке: на какой версии видели; войдёт в текст дословно")
    s.add_argument("--tip-is", choices=("main", "main-plus-one"), help="при --batch-run: вершина — основная или основная+одна правка")
    s.add_argument("--tip-fix", help="при main-plus-one: какая правка")
    s.add_argument("--batch-run", help="при счёте «N из M» в тексте: «вершина, ЧЧ:ММ» прогона, на котором он получен")
    s.add_argument("--report", help="P-N: запрос об отчёте — нужны проверка глазами пользователя и советник, или причина")
    s = cmd("priority", "приоритет владельца: одна запись из его слова, показывается при постановке задач")
    s.add_argument("ruling", help="R-N")
    s = cmd("red-cause", "ответ сессии по красному на работе: падает сервер на этом пути или только тесты")
    s.add_argument("pr", type=int)
    s.add_argument("--msg", required=True, help="ЧЧ:ММ или ЧЧ:ММ:СС сообщения сессии с этим ответом")
    s.add_argument("--server", action="store_true", help="падает сервер на этом пути")
    s.add_argument("--tests-only", action="store_true", help="падают только тесты")
    s = cmd("stand-wait", "почему задача на стенд ждёт окна больше часа")
    s.add_argument("task")
    s.add_argument("--why", required=True, choices=tuple(STAND_WHY_FLAGS))
    s.add_argument("--ruling", help="R-N: слово владельца (с --why owner-word)")
    s = cmd("run-start", "долгий прогон сессии: что меряет, на каком коде, до какого времени", at=True)
    s.add_argument("session")
    s.add_argument("--task", required=True)
    s.add_argument("--what", required=True, help="что меряет")
    s.add_argument("--commit", required=True, help="SHA кода, на котором идёт")
    s.add_argument("--until", required=True, help="ЧЧ:ММ: когда должен кончиться")
    s.add_argument("--condition", help="условие, поставленное прогону: при run-end отмечается, выполнено ли")
    s.add_argument("--live-model", action="store_true", help="прогон зовёт живую модель: нужен свежий остаток ключа")
    cmd("key-budget", "спросить поставщика модели остаток ключа и запомнить числа (ни ключа, ни меток)")
    s = cmd("run-check", "решение о находке во время прогона: прогон верен или остановлен")
    s.add_argument("task")
    s.add_argument("--msg", required=True, help="ЧЧ:ММ сообщения-находки")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--still-valid", help="почему прогон остаётся верным")
    g.add_argument("--stopped", action="store_true", help="прогон остановлен")
    s = cmd("run-end", "прогон кончился", at=True)
    s.add_argument("task")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--met", action="store_true", help="условие выполнено")
    g.add_argument("--unmet", action="store_true", help="условие не выполнено")
    s.add_argument("--msg", help="ЧЧ:ММ сообщения сессии, по которому видно")
    s = cmd("full-run", "полный набор проверок работы прошёл на её нынешней голове: читается с хоста кода")
    s.add_argument("pr", type=int)
    s = cmd("close", "закрыть пункт для владельца", at=True)
    s.add_argument("id")
    s.add_argument("--answer", help="что владелец ответил, одной фразой")
    s.add_argument("--read", action="store_true", help="подробности запроса прочитаны (нужно, когда они есть)")
    s = cmd("decide", "решение без владельца", at=True)
    s.add_argument("--until", help="временное: держится до ЧЧ:ММ или ISO, потом на странице «истекло»")
    s.add_argument("--detail", help="подробно для себя: что знал, какие были варианты, почему так, чем проверил")
    s.add_argument("id", nargs="?", help="не указывать: инструмент выдаст следующий D-N и напечатает его")
    s.add_argument("--day", action="store_true", help="одно на день: раздача работы и пересылки; сообщения с решением свяжутся с ним сами")
    s.add_argument("--what", required=True)
    s.add_argument("--why", required=True)
    s.add_argument("--undo", choices=("yes", "no"), required=True)
    s.add_argument("--undo-how")
    s.add_argument("--session")
    s.add_argument("--area", choices=tuple(AREAS), required=True, help=AREA_HELP)
    s.add_argument("--by", help="имя сессии, если решила она сама, а не диспетчер")
    s.add_argument("--can-stop-work", choices=("yes", "no"), help="может ли решение остановить работу всех сессий")
    s.add_argument("--pr", type=int, help="решение о слиянии: номер работы")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"), help="ответ себе на вопрос из списка")
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"))
    s.add_argument("--page-meaning", choices=("yes", "no"), help="для --area product: решение о том, что значит страница")
    s.add_argument("--reproduced", help="для --page-meaning yes: «причина воспроизведена на сохранённом шаге: …»")
    s.add_argument("--owner-of-question", choices=state_model.PAGE_ANSWERERS, help="кто по правилам отвечает на вопрос о странице")
    s.add_argument("--owner-why", help="почему по правилам проекта (AC-9..12, без антенн) отвечает он")
    s.add_argument("--structural-only", help="для code: какие структурные факты, без положения, порядка и порогов")
    s.add_argument("--last-good", help="для product: версия, дошедшая до конца на настоящей вакансии, и где это видели")
    s.add_argument("--no-last-good", help="для product: почему такой версии нет")
    s.add_argument("--local-run", help="с --pr: какие местные проверки и тесты прошли и на каком коммите")
    s = cmd("supersede", "решение отменено или заменено другим: помечается, не исчезает")
    s.add_argument("id")
    s.add_argument("--by", help="чем заменено: D-… на D-…, R-… на R-…; веху (M-…) — чем угодно из трёх")
    s.add_argument("--why", help="снято без замены: почему")
    s = cmd("forget", "удалить решение, записанное по ошибке (дубль, мусор); отменённое — через supersede")
    s.add_argument("id")
    s = cmd("digest", "Markdown-сводка действующих решений")
    s.add_argument("--area", choices=tuple(AREAS))
    s.add_argument("--session")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--out", type=Path, help=f"файл; по умолчанию только печать")
    s = cmd("milestone", "веха работы агента; печатает M-N", at=True)
    s.add_argument("--until", help="временная: держится до ЧЧ:ММ или ISO, потом на странице «истекло»")
    s.add_argument("--detail", help="подробно для себя: что знал, какие были варианты, почему так, чем проверил")
    s.add_argument("session")
    s.add_argument("text")
    s = cmd("ruling", "решение владельца: время ставится само в момент записи", at=True)
    s.add_argument("--until", help="временное: держится до ЧЧ:ММ или ISO, потом на странице «истекло»")
    s.add_argument("--detail", help="подробно для себя: что знал, какие были варианты, почему так, чем проверил")
    s.add_argument("text", help="его слова дословно: проверок текста для владельца на них нет")
    s.add_argument("--about", help="о чём: предмет, вопрос, на который он отвечал, что из этого следует")
    s.add_argument("--ask", help="A-N: ответ на этот запрос — о чём берётся из его вопроса; запрос закрывается")
    s.add_argument("--read", action="store_true", help="с --ask: подробности запроса прочитаны (нужно, когда они есть)")
    s.add_argument("--msg", help="его сообщение (номер из unanswered или ЧЧ:ММ): отмечается этим решением")
    s.add_argument("--slip", help="с --msg: S-N, он указал на промах")
    s.add_argument("--no-slip", metavar="ПОЧЕМУ", help="с --msg: почему не промах")
    s.add_argument("--session", help="к работе какого агента относится")
    s.add_argument("--area", choices=tuple(AREAS), required=True, help=AREA_HELP)
    s = cmd("reword", "переписать текст решения, пункта для владельца или вехи (время не меняется)")
    s.add_argument("kind", choices=tuple(REWORD))
    s.add_argument("ref", help="id решения или пункта; для вехи и решения владельца — нынешний текст")
    for f in ("--what", "--why", "--undo-how", "--action", "--blocks", "--reply", "--answer", "--text"):
        s.add_argument(f)
    s.add_argument("--about", help="только для ruling: о чём его слова")
    s.add_argument("--area", choices=tuple(AREAS), help="только для decision и ruling")
    s.add_argument("--urgency", choices=URGENCIES, help="только для ask: переклассифицировать запрос")
    s.add_argument("--if-not", help="только для ask")
    s.add_argument("--advice", help="только для ask")
    s = cmd("asks", "открытые запросы владельцу, по срочности")
    s.add_argument("--urgency", choices=URGENCIES)
    s = cmd("prune", "убрать закрытые пункты, решения и вехи старше N дней")
    s.add_argument("--days", type=int, default=7)
    s = cmd("timing", "сроки агентов: с какого времени спрашивать о сообщениях, порог расхождения")
    s.add_argument("--start", help="ЧЧ:ММ или ISO; первый запуск")
    s.add_argument("--threshold", type=float, help="доля оценки, после которой «разошлось» (по умолчанию 0.25)")
    s.add_argument("--review-hours", type=int, help="разбор порядка действий нужен не позже, чем через N часов "
                   "после разошедшейся задачи (по умолчанию 24)")
    s.add_argument("--split-minutes", type=int, help="задача с оценкой больше N минут заводится только шагами (45)")
    s.add_argument("--checkin-every", type=int, help="сверка по ходу не реже чем через N шагов и перед последним (2)")
    s = cmd("review", "разбор порядка действий: сессии, самого диспетчера или общего процесса", at=True)
    s.add_argument("session", help="имя сессии, «диспетчер» или процесс: стенд, сборка, отчёты")
    s.add_argument("--found", required=True, help="что нашёл, одной-двумя фразами")
    s.add_argument("--taken", type=int, required=True, help="сколько ускорений взято")
    s.add_argument("--decision", help="D-N, если разбор записан решением")
    s.add_argument("--detail", help="подробно: порядок с минутами, что взято и что нет, почему")
    s = cmd("task", "поставить сессии задачу с оценкой; печатает T-N", at=True)
    s.add_argument("--detail", help="подробно для себя: что знал, какие были варианты, почему так, чем проверил")
    s.add_argument("session")
    s.add_argument("--what", required=True, help="задача, одной фразой")
    s.add_argument("--minutes", type=int, help="оценка сессии до начала, минут")
    s.add_argument("--basis", help="на чём оценка основана")
    s.add_argument("--not-asked", help="оценки нет: почему")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которым задача поставлена")
    s.add_argument("--step", action="append", help="подзадача; у каждой своя --step-minutes, сумма — оценка задачи")
    s.add_argument("--step-minutes", type=int, action="append")
    s.add_argument("--slow-spots", help="медленные и неудобные места, которые сессия назвала к этой задаче")
    s.add_argument("--slow-spots-none", help="не спрашивал: почему")
    s.add_argument("--ruling", help="R-N: решение владельца, по которому задача поставлена")
    s.add_argument("--step-of", help="T-N: шаг идущей задачи той же сессии с тем же предметом")
    s.add_argument("--premise", help="на чём задача стоит: замер или воспроизведение, не догадка")
    s.add_argument("--source", help="где это видно: msg:ЧЧ:ММ (сообщение сессии), path:/путь или run:номер прогона")
    s.add_argument("--advances", help="как задача приближает приоритет владельца")
    s.add_argument("--tool", choices=state_model.TOOL_KINDS, help="работа на инструмент: повтор, стенд или учёт")
    s.add_argument("--unblocks", help="работа на инструмент при идущей по приоритету: что из приоритета она разблокирует сегодня")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"), help="ответ на вопрос из ctl.py questions")
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"), help="не применимо: почему")
    s.add_argument("--the-fix", help="причина найдена, задача её чинит: другие работы той же цели ждут")
    s.add_argument("--not-a-side-work", help="идёт починка найденной причины: почему эта работа не побочная")
    s = cmd("task-start", "задача начата (по часам хоста)", at=True)
    s.add_argument("id")
    s.add_argument("--by", help="имя сессии, если отмечает она сама (только своя задача, без --at)")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s = cmd("task-done", "задача закончена или снята (по часам хоста)", at=True)
    s.add_argument("id")
    s.add_argument("--by", help="имя сессии, если отмечает она сама (только своя задача, без --at и --cut)")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s.add_argument("--cut", help="сорвана или снята: почему")
    s.add_argument("--cause", help="почему разошлось с оценкой больше чем на четверть; сессия без неё не закроет")
    s.add_argument("--repeat", help="C-N: та же причина, что раньше")
    s = cmd("estimate", "своя оценка сессии до начала работы: что и сколько минут, без ожиданий; печатает T-N и прошлые причины")
    s.add_argument("session")
    s.add_argument("--what", required=True, help="что делаю, одной фразой")
    s.add_argument("--minutes", type=int, required=True, help="минуты своей работы, без очередей и стенда")
    s.add_argument("--start", help="ЧЧ:ММ, если уже начала: не раньше часа назад")
    s.add_argument("--basis", help="на чём основана: прошлый факт, мерка")
    s = cmd("task-wait", "задача стоит и ждёт чего-то снаружи (--on) или снова идёт (--over); в свою работу не входит")
    s.add_argument("id")
    s.add_argument("--by", required=True, help="имя сессии: только своя задача")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--on", choices=tuple(state_model.WAITED_ON), help="; ".join(f"{k} — {v}" for k, v in state_model.WAITED_ON.items()))
    g.add_argument("--over", action="store_true", help="дождалась")
    s.set_defaults(at=None)
    s = cmd("estimates", "оценка, своя работа, ожидание, во сколько раз ошиблась и почему; итог по сессиям")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--session")
    s = cmd("task-step", "шаг задачи сделан (по часам хоста)")
    s.add_argument("id")
    s.add_argument("k", type=int, help="номер шага с 1")
    s.add_argument("--by", help="имя сессии, если отмечает она сама")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s.set_defaults(at=None)
    s = cmd("task-more", "задача ещё идёт: новая полная оценка от начала", at=True)
    s.add_argument("id")
    s.add_argument("--minutes", type=int, required=True)
    s.add_argument("--why", required=True)
    s.add_argument("--ruling", help="R-N: новый объём по решению владельца")
    s.add_argument("--by", help="имя сессии, если продлевает она сама (только своя задача, без --at)")
    s.add_argument("--time-only", help="только время, без новой работы: почему")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s = cmd("task-cause", "причина расхождения оценки и факта")
    s.add_argument("id")
    s.add_argument("--text", required=True, help="причина по этой задаче")
    s.add_argument("--repeat", help="C-N: та же повторяющаяся причина ещё раз")
    s.add_argument("--new-cause", help="завести повторяющуюся причину сессии (общими словами); печатает C-N")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s = cmd("measure", "мерка сессии по фактам: какая работа сколько занимает")
    s.add_argument("session")
    s.add_argument("--work", required=True)
    s.add_argument("--measure", required=True)
    s = cmd("untracked", "что по срокам не внесено: сообщения без отметки, истёкшие оценки, расхождения без причины")
    s.add_argument("--closed", action="store_true", help="сообщения, закрытые при смене диспетчера")
    s = cmd("close-backlog", "одной записью закрыть неотмеченное прежним диспетчером до остановки; один раз на смену")
    s.add_argument("--why", required=True, help="причина словами: сменился диспетчер, остановка по пределу")
    s = cmd("batch", "много отметок одной командой: по строке на track, reconcile или owner-reconcile; всё или ничего")
    s.add_argument("--file", required=True, help="файл со строками команд без «ctl.py»")
    s = cmd("track", "отметить сообщение: ставит или касается задачи T-N, или не задача")
    s.add_argument("ref", help="номер из ctl.py untracked или время ЧЧ:ММ[:СС]")
    s.add_argument("--kind", choices=state_model.PROTO_KEYS, help="вид входящего по протоколу; off — вне протокола")
    s.add_argument("--task")
    s.add_argument("--none", action="store_true")
    s.add_argument("--decision", help="D-N: сообщение без задачи со словами решения записано этим решением")
    s.add_argument("--why", help="с --none: почему не задача, своя причина у каждого сообщения")
    s = cmd("defer", "отложить работу до условия; печатает W-N", at=True)
    s.add_argument("--what", required=True)
    s.add_argument("--who", required=True, help="сессия, «диспетчер» или «владелец»")
    s.add_argument("--when", required=True, choices=tuple(WHENS), help="; ".join(f"{k} — {v}" for k, v in WHENS.items()))
    s.add_argument("--text", help="условие словами; для merged — какая работа, для date — дата ISO")
    s.add_argument("--detail")
    s = cmd("defer-close", "отложенное сделано или снято", at=True)
    s.add_argument("id")
    s.add_argument("--done", action="store_true")
    s.add_argument("--drop", help="снято: почему")
    s = cmd("defer-wait", "условие наступило, а отложенное ещё ждёт: почему", at=True)
    s.add_argument("id")
    s.add_argument("--why", required=True)
    s = cmd("defer-move", "условие наступило, но дело ждёт другого: новое условие, считается с этого момента", at=True)
    s.add_argument("id")
    s.add_argument("--when", required=True, choices=tuple(WHENS), help="; ".join(f"{k} — {v}" for k, v in WHENS.items()))
    s.add_argument("--text", help="условие словами; для session_up — имя сессии, для merged — номер или имя работы")
    s.add_argument("--why", required=True)
    s = cmd("pause", "владелец поставил всю работу на паузу или снял её", at=True)
    s.add_argument("state", choices=("on", "off"))
    s.add_argument("--said", required=True, help="слова владельца")
    s.add_argument("--waits", choices=("key",), help="пауза ждёт условия: key — остатка ключа модели; печатает W-N")
    s = cmd("happened", "условие наступило: пауза снята, стенд свободен, работа слита…", at=True)
    s.add_argument("kind", choices=tuple(WHENS))
    s.add_argument("--text", help="для merged — какая работа (тем же словом, что в defer --text); для функций "
                   f"под правилом одобрения — {', '.join(sorted(GATED)) or 'в настройках их нет'}: отказ без одобренного отчёта")
    s = cmd("deferred", "открытое отложенное, по условиям")
    s.add_argument("--due", action="store_true", help="только то, чьё условие наступило")
    cmd("protocol", "входящие по видам протокола за час и сутки, обращения диспетчера к модели, давность карточек")
    s = cmd("correct", "поправка: запись или сказанное в переписке отозвано или исправлено", at=True)
    s.add_argument("on", choices=("decision", "ask", "ruling", "milestone", "task", "deferred", "report", "chat"))
    s.add_argument("ref", help="id записи (для вехи — её текст); для chat — где и когда сказано")
    s.add_argument("--was", required=True, help="что было сказано")
    s.add_argument("--is", dest="is_", required=True, help="что на деле")
    s.add_argument("--source", required=True, help="откуда узнал")
    s.add_argument("--detail")
    s = cmd("question-add", "добавить простой вопрос; печатает Q-N", at=True)
    s.add_argument("--text", required=True)
    s.add_argument("--stage", required=True, choices=("set", "accept"), help="set — при постановке, accept — при приёмке")
    s.add_argument("--covered-by", choices=("estimate", "slow_spots"), help="уже закрыт оценкой или медленными местами")
    s.add_argument("--report", action="store_true", help="без настоящего ответа отчёт не принимается к показу")
    s.add_argument("--detail", help="слова владельца, породившие вопрос")
    s = cmd("question-reword", "переформулировать вопрос: прежний текст остаётся в истории", at=True)
    s.add_argument("id")
    s.add_argument("--text", required=True)
    s.add_argument("--why", required=True)
    s = cmd("question-retire", "снять вопрос", at=True)
    s.add_argument("id")
    s.add_argument("--why", required=True)
    s = cmd("question-set", "условия вопроса: «не применимо» не принимается; у отчёта отвечает проверка пользователем")
    s.add_argument("id")
    s.add_argument("--no-na", action="store_true")
    s.add_argument("--during", action="store_true", help="задаётся и по ходу длинной задачи (ctl.py checkin)")
    s.add_argument("--decide", action="store_true", help="диспетчер отвечает на него при каждом своём решении")
    s.add_argument("--decide-no-na", action="store_true", help="то же, и «не применимо» не принимается")
    s.add_argument("--rounds-only", action="store_true", help="вопрос постановки задаётся только в кругах: ctl.py task его не требует")
    s.add_argument("--at-task", action="store_true", help="вернуть вопрос постановки в обязательные при ctl.py task")
    s.add_argument("--not-in-rounds", action="store_true", help="не выпадает в жребии кругов; там, где обязателен, остаётся")
    s.add_argument("--needs-action", action="store_true",
                   help="находка на нём в круге называет действие (D-N, T-N, W-N) или почему его нет: ctl.py round-act")
    cmd("questions", "список простых вопросов")
    s = cmd("checkin", "сверка по ходу задачи: ответы сессии на вопросы «по ходу», с её сообщением")
    s.add_argument("id")
    s.add_argument("--step", type=int, required=True, help="после какого шага (с 1)")
    s.add_argument("--msg", required=True, help="номер из ctl.py untracked, ЧЧ:ММ[:СС] из ctl.py incoming или last-round — её последний КРУГ после шага")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"))
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"))
    s = cmd("behind", "сверить работу сессий с основной версией: отстала ли, сводится ли, какие общие файлы")
    s.add_argument("name", nargs="?", help="с --full: чья печать полная")
    s.add_argument("--full", action="store_true", help="все файлы, а не первые пять")
    s = cmd("behind-told", "сессии сказано свести работу с основной версией")
    s.add_argument("name")
    s.add_argument("--msg", required=True, help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: твоё сообщение этой сессии")
    s = cmd("dispatcher-log", "добавить файл записи сессии диспетчера (после возобновления она пишет в новый)")
    s.add_argument("path")
    s = cmd("say", "сессия пишет неблокирующее на доску: готово, находка, круг", at=True)
    s.add_argument("session")
    s.add_argument("--kind", required=True, choices=tuple(k for k in state_model.PROTO_KEYS if k != "off"))
    s.add_argument("--task")
    s.add_argument("text")
    s = cmd("board", "доска: непрочитанное по сессиям, счёт «подано / прочитано»; --read — прочесть и отметить")
    s.add_argument("--read", action="store_true")
    s = cmd("incoming", "последние сообщения сессии диспетчеру: время, вид, первая строка — на что сослаться")
    s.add_argument("session")
    s.add_argument("--kind", help="вид по протоколу: round|круг, done|готово, …")
    s.add_argument("-n", type=int, default=10)
    s = cmd("task-unaccepted", "законченные задачи закрыть без приёмки: одна причина, одна запись в реестре промахов")
    s.add_argument("ids", nargs="+")
    s.add_argument("--why")
    cmd("tick-open", "часовое уведомление началось; первой строкой — если прошлое не принято")
    s = cmd("limit-stopped", "какие сессии остановлены по приказу о пределе лимита в этом тике")
    s.add_argument("--session", action="append", required=True, help="остановленная сессия; повторяется")
    cmd("tick-status", "три числа тика: прочего не внесено, исходящих несверено, сообщений владельца без отметки")
    s = cmd("tick-accept", "принять тик: только при трёх нулях; --why — в обход, причина уходит в реестр промахов")
    s.add_argument("--why")
    for n in state_model.READ_CMDS:
        s.add_argument(f"--{n}-seen", help=f"код с первой строки вывода ctl.py {n} в этом тике")
    cmd("dispatcher-scratch", "папка выгрузки страницы в блокноте нынешней сессии диспетчера")
    s = cmd("setting", "напечатать значение настройки для скриптов сторожей; не задана — пусто")
    s.add_argument("key")
    cmd("usage-now", "процент счётчика предела (limit_counter) голым числом первой строкой, затем оба; без записи")
    cmd("seen", "что инструмент видит сам: слитые работы по номеру и свободный стенд по арендам машин (vm_tool в настройках)")
    cmd("red", "спросить общего наблюдателя о каждой открытой работе: где кто-то должен действовать сейчас")
    s = cmd("red-told", "сессии сказано, что её работа стоит и почему")
    s.add_argument("name")
    s.add_argument("--msg", required=True, help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: твоё сообщение этой сессии")
    s = cmd("slip-guard", "промах теперь ограничен фактически")
    s.add_argument("id", metavar="S-N")
    s.add_argument("--what", dest="holds", required=True, help="что именно теперь отказывает")
    s.add_argument("--proof", required=True, help="команда или тест, который это показывает")
    s = cmd("slip-no-guard", "промах механически не ограничить: честная запись, видна отдельным числом")
    s.add_argument("id", metavar="S-N")
    s.add_argument("--why", dest="reason", required=True)
    s = cmd("page-accepted", "вид страницы владельца принят: запоминает её шаблон и стили")
    s.add_argument("--by", dest="judge", required=True, choices=state_model.PAGE_JUDGES, help="advisor — советник; user — глазами пользователя")
    s.add_argument("--verdict", required=True)
    s = cmd("usage-sample", "замер счётчиков лимита и расхода по журналам с прошлого замера", at=True)
    s.add_argument("--counter", action="append", metavar="ОКНО=ПРОЦЕНТ", help="точка задним числом, например «week (all models)=80»")
    s.add_argument("--note", help="откуда точка")
    s = cmd("usage-event", "событие для журнала расхода: сброс лимита владельцем, смена плана", at=True)
    s.add_argument("text")
    s = cmd("measure-day", "меры дня для сравнения вариантов взаимодействия: диспетчер N, k, C по часам, промахи кэша, "
                           "ответ на блокирующее, работа, качество, строка сравнения дней")
    s.add_argument("day", help="дата ГГГГ-ММ-ДД")
    s.add_argument("--variant", help="записать вариант этого дня (A, А+Б…) и напечатать меры")
    s = cmd("spend", "отчёт о расходе за период: счётчики, сессии, задачи с шагами и вехами, диспетчер до и после протокола")
    s.add_argument("--since", required=True, help="ЧЧ:ММ сегодня или ISO")
    s.add_argument("--protocol", default="15:35", help="когда введён протокол сообщений")
    cmd("usage-factor", "пересчитать множитель модели Fable по журналу замеров счётчиков")
    s = cmd("usage", "расход за период: по сессиям и задачам, доля помощников, размер разговора, цена процента")
    s.add_argument("--hours", type=int, default=24)
    s = cmd("slip", "промах, на который указал владелец; печатает S-N", at=True)
    s.add_argument("--who", required=True, help="«диспетчер» или имя сессии")
    s.add_argument("--what", required=True, help="что было сделано не так, одной фразой")
    s.add_argument("--said", required=True, help="слова владельца дословно")
    s.add_argument("--cost", required=True, help="чем это грозило или что стоило")
    s.add_argument("--fix", required=True, help="что сделано, чтобы не повторилось")
    s.add_argument("--fix-kind", required=True, choices=FIX_KIND_KEYS, help="; ".join(f"{k} — {v}" for k, v in FIX_KINDS.items()))
    s.add_argument("--repeat", help="S-N: он указал на то же второй раз")
    s.add_argument("--ref", help="связанная запись: R-N, Q-N, T-N")
    s.add_argument("--detail")
    s = cmd("watcher", "список фоновых сторожей для передачи дел: add ИМЯ --cmd … --why … | remove ИМЯ")
    s.add_argument("action", choices=["add", "remove"])
    s.add_argument("name")
    s.add_argument("--cmd", dest="cmd_line", help="команда, которой сторож поднимается")
    s.add_argument("--why", dest="watches", help="что он сторожит")
    cmd("handover", "одна страница новому диспетчеру: что читать первым, какие сторожа поднять, кто чего ждёт")
    s = cmd("rulings", "решения владельца: номер, время, его слова, о чём")
    s.add_argument("--no-context", action="store_true", help="только старые, у которых «о чём» нет")
    cmd("slips", "реестр промахов: повторы сверху, затем по тому, чей, и по роду исправления").add_argument("--no-mark", action="store_true", help="показать, не отмечая прочитанным: для хука после сжатия")
    s = cmd("round", "круг случайных вопросов работающим сессиям", at=True)
    s.add_argument("--sessions", nargs="+", required=True)
    s.add_argument("--questions", nargs="+", required=True, metavar="Q-N")
    s.add_argument("--found-on", nargs="*", metavar="Q-N", help="на каких вопросах были находки")
    s.add_argument("--findings", type=int, required=True)
    s.add_argument("--actions", type=int, required=True)
    s.add_argument("--empty", type=int, required=True)
    s.add_argument("--cost", required=True, help="цена: сообщения, минуты сессии")
    s.add_argument("--before-draw", action="store_true", help="круг, заданный вручную до первого жребия: только с --at раньше него")
    s.add_argument("--detail")
    s = cmd("round-act", "действие по находке круга: решение, задача или отложенное, или почему его нет")
    s.add_argument("q", metavar="Q-N")
    s.add_argument("--ref", help="D-N, T-N или W-N")
    s.add_argument("--why", help="почему действия нет")
    s = cmd("round-draw", "вытянуть три вопроса для круга: печатает их и кого спросить", at=True)
    s.add_argument("--questions", nargs=3, metavar="Q-N", help="круг, вытянутый руками: его три вопроса (с --at — когда)")
    s = cmd("round-skip", "сессию из жребия в этом круге не спрашивали: почему")
    s.add_argument("session")
    s.add_argument("--why", dest="reason", required=True)
    cmd("rounds", "сводка кругов: сессий из 40, доля ответов с находкой, по каждому вопросу")
    s = cmd("round-result", "итог замера кругов случайных вопросов", at=True)
    s.add_argument("--text", required=True)
    s = cmd("report-evidence", "что видит человек: запись экрана с лентой событий и файл пути; или почему записи нет")
    s.add_argument("id")
    s.add_argument("--recording")
    s.add_argument("--path")
    s.add_argument("--none", help="записи нет: почему")
    s = cmd("report-hamster", "проверка глазами пользователя (навык hamster-check) к отчёту; время — часы хоста")
    s.add_argument("id")
    s.add_argument("--verdict", required=True, choices=("ok", "not_ok", "not_applicable"))
    s.add_argument("--main", help="строка «главное» из ответа дословно")
    s.add_argument("--path", required=True, help="файл пути, который показывали; копируется в каталог инструмента")
    s.add_argument("--shot", action="append", help="путь к снимку; сколько угодно")
    s.add_argument("--why", help="при not_applicable: почему человек ничего не видит и не нажимает")
    s.add_argument("--detail", help="весь ответ — только для расширенного вида")
    s = cmd("task-accept", "приёмка законченной задачи: ответы на вопросы приёмки одной командой", at=True)
    s.add_argument("id")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"), help="ответ на вопрос из ctl.py questions")
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"), help="не применимо: почему")
    s.add_argument("--msg", help="номер из ctl.py untracked или ЧЧ:ММ[:СС] из ctl.py unrecorded, incoming: сообщение, которое этим отмечено")
    s.add_argument("--stale", action="store_true", help="сессии уже нет и принимать нечего: закрыть с причиной --why")
    s.add_argument("--why", dest="stale_why")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--feature", choices=tuple(FEATURES), help="функция задачи")
    g.add_argument("--no-feature", action="store_true", help="задача не к функции продукта")
    s = cmd("report", "отчёт сессии по функции для владельца; печатает P-N")
    s.add_argument("session")
    s.add_argument("--feature", required=True, choices=tuple(FEATURES), help="; ".join(f"{k} — {v}" for k, v in FEATURES.items()))
    s.add_argument("--path", required=True, help="путь к файлу отчёта")
    s.add_argument("--detail")
    s = cmd("report-read", "круг чтения: что вернул", at=True)
    s.add_argument("id")
    s.add_argument("--returned", required=True, help="замечания списком")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"), help="ответ на вопрос из ctl.py questions")
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"), help="не применимо: почему")
    s = cmd("report-fixed", "что исправлено по последнему кругу")
    s.add_argument("id")
    s.add_argument("--fixed", required=True)
    s = cmd("report-accept", "последний круг принят к показу владельцу", at=True)
    s.add_argument("id")
    s.add_argument("--answer", nargs=2, action="append", metavar=("Q-N", "ОТВЕТ"), help="ответ на вопрос из ctl.py questions")
    s.add_argument("--na", nargs=2, action="append", metavar=("Q-N", "ПОЧЕМУ"), help="не применимо: почему")
    s = cmd("tip-moved", "вершина эталона сдвинулась: счёт пачки с прогонов раньше этого не идёт владельцу", at=True)
    s.add_argument("--tip", required=True, help="хеш новой вершины")
    s.add_argument("--why", required=True, help="что изменилось")
    s = cmd("report-advisor", "советник по интерфейсу посмотрел снимки отчёта")
    s.add_argument("id")
    s.add_argument("--said", required=True, help="главное из его ответа, дословно")
    s.add_argument("--shot", action="append", required=True, help="снимок, который он смотрел; сколько угодно")
    s = cmd("report-skip", "проверки к отчёту нет: почему")
    s.add_argument("id")
    s.add_argument("--check", required=True, choices=state_model.SKIPPABLE)
    s.add_argument("--why", required=True)
    s = cmd("report-shown", "отчёт показан владельцу", at=True)
    s.add_argument("id")
    s = cmd("report-answer", "ответ владельца на отчёт, дословно", at=True)
    s.add_argument("id")
    s.add_argument("--answer", required=True)
    s.add_argument("--approved", action="store_true", help="владелец одобрил слияние")
    s = cmd("detail", "дописать подробность к записи (на страницу владельца не попадает)")
    s.add_argument("kind", choices=tuple(DETAIL))
    s.add_argument("ref", help="id; для вехи — её текст")
    s.add_argument("--text", required=True)
    s = cmd("chronicle", "хронология всего записанного: обычная или --full с подробностями")
    s.add_argument("--full", action="store_true")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--out", type=Path)
    s = cmd("tracker", "Markdown-выгрузка трекера сроков")
    s.add_argument("--out", type=Path)
    s.add_argument("--unaccepted", action="store_true", help="только сданные и не принятые задачи: номер, сессия, когда сдана, что")
    cmd("migrate", "перевести файл старой версии (5 или 6) в нынешнюю")
    cmd("check", "проверить файл")
    s = cmd("show", "напечатать")
    s.add_argument("section", nargs="?", choices=SECTIONS)
    return p


def load() -> Raw:
    if not STATE.exists():
        return empty_state()
    return cast(Raw, json.loads(STATE.read_text(encoding="utf-8")))


DIGEST = SETTINGS.digest
CHRONICLE = SETTINGS.chronicle
DIGEST_ON = {"decide", "ruling", "supersede", "forget", "reword", "prune", "rename"}


def print_setting(key: str) -> int:
    if key not in {f.name for f in dataclasses.fields(SETTINGS)}:
        print(f"настройки {key!r} нет; есть: {', '.join(f.name for f in dataclasses.fields(SETTINGS))}", file=sys.stderr)
        return 2
    match getattr(SETTINGS, key):
        case None:
            pass
        case frozenset() as names:
            print(" ".join(sorted(str(n) for n in names)))
        case Mapping() as table:
            print("\n".join(f"{k}={v}" for k, v in table.items()))
        case value:
            print(value)
    return 0


READ_ONLY = frozenset({"owner-untold", "check", "digest", "unrecorded", "unanswered", "tick-status", "incoming", "dispatcher-scratch",
                       "untracked", "asks", "usage", "spend", "handover", "rulings", "slips", "rounds", "questions",
                       "protocol", "deferred", "chronicle", "tracker", "show", "estimates",
                       "owner-cleared"})   # print and return before any write


def main(argv: list[str]) -> int:
    a = parser().parse_args(argv)
    if a.cmd == "setting":   # neither reads the state: a watcher asks every few minutes and needs no lock
        return print_setting(a.key)
    if a.cmd == "usage-now":   # first line: the cap's counter alone, for watchers; then all read counters, named
        cs = usage.read_counter()
        cap_win = usage.window(SETTINGS.limit_counter)
        cap_pct, all_pct = usage.week_pct(cs, SETTINGS.limit_counter), usage.week_pct(cs, "all models")
        if cap_pct is None:
            print(f"счётчик не ответил или в нём нет «{cap_win}»", file=sys.stderr)
            return 2
        others = [f"{c['window']}: {c['pct']} %" for c in cs if c["window"] != cap_win]
        tail = f"все модели: {all_pct} %" if all_pct is not None else ("; ".join(others) if others else "все модели: нет")
        print(cap_pct)
        print(f"предел считается по {cap_win}: {cap_pct} %; {tail}")
        return 0
    STATE.parent.mkdir(parents=True, exist_ok=True)
    pre = load() if a.cmd in READ_ONLY or (a.cmd == "board" and not a.read) else None
    free = pre is not None and pre.get("version") not in (5, 6, 7)   # the file is replaced whole: a reader sees one version
    with contextlib.nullcontext() if free else open(STATE.with_suffix(".lock"), "w") as lock:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            st = pre if free and pre is not None else load()
            if a.cmd != "migrate" and st.get("version") in (5, 6, 7):
                migrate(st)  # under the lock: the version moves with the first command, no window of refusals
            if a.cmd == "migrate":
                dropped = migrate(st)
                parse_state(st)
                print("убрано: " + (", ".join(dropped) or "ничего"))
            else:
                # forget repairs a file the parser refuses; dispatcher-scratch prints a path the hourly tick exports to
                if a.cmd not in ("forget", "dispatcher-scratch"):
                    line, loud = surplus(st, parse_state(st), datetime.now().astimezone())
                    if loud:
                        print(line)
                if a.cmd == "owner-cleared":
                    owner_cleared(st, Path(a.file).read_text(encoding="utf-8"), datetime.now().astimezone())
                    return 0
                if a.cmd == "check":
                    print("ok")
                    return 0
                if a.cmd == "digest":
                    text = digest.render(parse_state(st), datetime.now().astimezone(), days=a.days, area=a.area,
                                         session=a.session)
                    if a.out:
                        a.out.write_text(text, encoding="utf-8")
                    print(text)
                    return 0
                if a.cmd == "unrecorded":
                    sent, done = sent_since(st)
                    todo = reconcile.pending(sent, done)
                    for n, s in enumerate(sent, 1):
                        if s in todo:
                            print(f"{n:3} {s.at.astimezone():%H:%M:%S} → {s.to}: {s.summary}")
                    print(f"несверенных: {len(todo)}")
                    print("последние сообщения (время — для track, --msg и правки отметки):")
                    for s in sent[-8:]:
                        print(f"    {s.at.astimezone():%H:%M:%S} → {s.to}: {s.summary}")
                    return 0
                if a.cmd == "unanswered":
                    said, done = owner_since(st)
                    left = reconcile.unanswered(said, done)
                    for n, s in enumerate(left, 1):
                        print(f"{n:3} {s.at.astimezone():%H:%M:%S}: {s.head}")
                    print(f"без отметки: {len(left)}")
                    return 0
                if a.cmd == "tick-status":
                    other, out_, owner = tick_left(st)
                    print(f"прочего не внесено: {len(other)}; исходящих несверено: {len(out_)}; "
                          f"сообщений владельца без отметки: {len(owner)}"
                          + ("" if other or out_ or owner else " — ctl.py tick-accept"))
                    if (kb := parse_state(st).key_budget) is not None:
                        print(key_line(kb))
                    for x in [*other, *out_, *owner]:   # every counted item is named
                        print(f"  — {x}")
                    print_term_notes(st)
                    return 0
                if a.cmd == "incoming":
                    if a.kind is not None and a.kind not in KIND_WORDS:
                        raise Refused(f"вид {a.kind!r}: допустимо {', '.join(KIND_WORDS)}")
                    _, heard, _ = messages(st)
                    kinds = heard_kinds(st)
                    want = KIND_WORDS[a.kind] if a.kind is not None else None
                    mine = [h for h in heard if h.who == a.session and want in (None, heard_kind(h, kinds))]
                    for h in mine[-a.n:]:
                        k = heard_kind(h, kinds)
                        print(f"{h.at.astimezone():%d.%m %H:%M:%S} [{state_model.PROTOS[k] if k else '—'}] {h.head[:160]}")
                    print(f"сообщений: {len(mine)}" + (f", показаны последние {a.n}" if len(mine) > a.n else ""))
                    return 0
                if a.cmd == "dispatcher-scratch":
                    f = dispatcher_files(st)[-1]
                    print(Path(f"/tmp/claude-{os.getuid()}") / f.parent.name / f.stem / "scratchpad" / "artifact")
                    return 0
                if a.cmd == "untracked":
                    tm_ = parse_state(st).timing
                    for c in tm_.closed if tm_ is not None else ():
                        print(closed_line(c))
                        for k in c.items if a.closed else ():
                            print(f"    {k.at.astimezone():%d.%m %H:%M:%S} {'→' if k.kind == 'sent' else '←'} {k.who}: {k.summary}")
                    if a.closed:
                        return 0
                    todo = untracked(st)
                    for n, m in enumerate(all_messages(st), 1):
                        if m in todo:
                            print(f"{n:3} {describe(m)}")
                    holes = other_holes(st) + stand_hole(st)
                    for h in holes:
                        print(f"  — {h}")
                    print(f"сообщений без отметки: {len(todo)}; прочего не внесено: {len(holes)}")
                    return 0
                if a.cmd == "asks":
                    for x in parse_state(st).owner_asks:
                        if x.status.kind == "open" and a.urgency in (None, x.urgency):
                            print(f"{x.id} [{URGENCY_WORDS[x.urgency]}] {x.what}"
                                  + (f" — совет: {x.advice}; если не решать: {x.if_not}" if x.urgency == "whenever" else ""))
                    return 0
                if a.cmd == "usage-sample":
                    if a.counter:   # a point entered after the fact: «window=pct», the spend still comes from the logs
                        counters: list[usage.CounterEntry] = [{"window": c.split("=")[0], "pct": int(c.split("=")[1]), "resets": ""}
                                                              for c in a.counter]
                        source = "entered by hand"
                    else:
                        counters, source = usage.read_counter(), "counter"
                        if not counters:
                            raise Refused("счётчик не ответил или его вывод не разобран")
                    rec = usage.sample(datetime.fromisoformat(when(a.at)), counters, source, a.note)
                    print("; ".join(f"{c['window']}: {c['pct']} %" for c in counters), "—", cast(Raw, rec["spent"])["answers"], "ответов с прошлого замера")
                    return 0
                if a.cmd == "usage-event":
                    usage.append({"kind": "event", "at": when(a.at), "text": a.text})
                    print("ok")
                    return 0
                if a.cmd == "usage":
                    print(usage_report(parse_state(st), a.hours))
                    return 0
                if a.cmd == "measure-day":
                    try:
                        day = datetime.fromisoformat(a.day).astimezone()
                    except ValueError:
                        raise Refused("дата ГГГГ-ММ-ДД") from None
                    if a.variant:
                        usage.append({"kind": "variant", "at": now_iso(), "day": f"{day:%Y-%m-%d}", "variant": a.variant})
                    print(measure_day_report(st, day))
                    return 0
                if a.cmd == "spend":
                    print(spend_report(parse_state(st), datetime.fromisoformat(when(a.since)),
                                       datetime.fromisoformat(when(a.protocol))))
                    return 0
                if a.cmd == "usage-factor":
                    smp = usage.records("sample")
                    first = min((datetime.fromisoformat(str(r["at"])) for r in smp), default=datetime.now().astimezone())
                    ans = usage.read_answers(usage.recent_files(first), first)
                    got = usage.measure_factor(usage.intervals(smp, ans))
                    print(f"в настройках: {dict(usage.MODEL_FACTOR)}; по журналу замеров: "
                          + (f"fable {got[0]} на {got[1]} промежутках между соседними по времени замерами" if got else "замеров мало"))
                    return 0
                if a.cmd == "handover":
                    try:
                        left = reconcile.unanswered(*owner_since(st))
                    except Refused:   # the reconciliation of his messages was never started: nothing to list
                        left = []
                    mark_read(SLIPS_READ, HANDOVER_READ)
                    print(slips_block(parse_state(st), datetime.now().astimezone()) + "\n")
                    print(handover.render(parse_state(st), datetime.now().astimezone(),
                                          [f"{s.at.astimezone():%d.%m %H:%M}: {s.head}" for s in left], later_holes(st)))
                    return 0
                if a.cmd == "rulings":
                    for r in parse_state(st).rulings:
                        if not (a.no_context and r.about):
                            print(f"{r.id}\t{r.at.astimezone():%d.%m %H:%M}\t{r.text}" + (f"\t— {r.about}" if r.about else ""))
                    return 0
                if a.cmd == "slips":
                    if not a.no_mark:
                        mark_read(SLIPS_READ)
                    sl = parse_state(st).slips
                    rep_ = [x for x in sl if x.repeat]
                    ss = state_model.slip_states(sl)
                    n_ = lambda *k: sum(1 for v in ss.values() if v in k)  # noqa: E731
                    print(f"Без ограничения: {n_('open', 'broken')} (из них охрана не сработала: {n_('broken')}); "
                          f"механически не ограничить: {n_('cannot')}; ограничено: {n_('held')}; всего {len(sl)}, повторов {len(rep_)}")
                    if rep_:
                        print("\nПОВТОРЫ:")
                        for x in rep_:
                            print(f"  {x.id} (повтор {x.repeat}) {x.who}: {x.what} — {FIX_KINDS[x.fix_kind]}: {x.fix}")
                    for who in sorted({x.who for x in sl}):
                        print(f"\n{who}:")
                        for kind in FIX_KIND_KEYS:
                            for x in sl:
                                if x.who == who and x.fix_kind == kind:
                                    print(f"  [{state_model.SLIP_STATES[ss[x.id]]}; {FIX_KINDS[kind]}] {x.id} {x.at.astimezone():%d.%m %H:%M} {x.what} — {x.fix}"
                                          + (f" · {x.ref}" if x.ref else ""))
                    return 0
                if a.cmd == "rounds":
                    rs = parse_state(st).rounds
                    print(rounds.render(rs) if rs else "Кругов ещё не было.")
                    return 0
                if a.cmd == "questions":
                    print(questions.render(parse_state(st).questions))
                    return 0
                if a.cmd == "board" and not a.read:
                    print("\n".join(board_lines(st)))
                    return 0
                if a.cmd == "protocol":
                    print("\n".join(protocol_report(st)))
                    return 0
                if a.cmd == "deferred" and a.due:
                    print("\n".join(later_holes(st)) or "наступивших нет")
                    return 0
                if a.cmd == "deferred":
                    lt = parse_state(st).later
                    for d in sorted((d for d in (lt.items if lt else ()) if d.closed is None), key=lambda d: d.when):
                        print(f"{d.id} [{WHENS[d.when]}: {d.text}] {d.what} — {d.who}")
                    for h in later_holes(st):
                        print(f"  — {h}")
                    return 0
                if a.cmd == "chronicle":
                    text = chronicle.render(parse_state(st), datetime.now().astimezone(), full=a.full, days=a.days)
                    if a.out:
                        a.out.write_text(text, encoding="utf-8")
                    print(text)
                    return 0
                if a.cmd == "tracker":
                    tm = parse_state(st).timing
                    if tm is None:
                        raise Refused("сроки не начаты")
                    if a.unaccepted:
                        n = 0
                        for t in tm.tasks:
                            if isinstance(t.phase, state_model.Finished) and t.accepted is None:
                                n += 1
                                print(f"{t.id}  {t.session}  сдана {t.phase.ended.astimezone():%d.%m %H:%M}  {t.what}")
                        print(f"сдано и не принято: {n}")
                        return 0
                    text = timing.render(tm, datetime.now().astimezone())
                    if a.out:
                        a.out.write_text(text, encoding="utf-8")
                    print(text)
                    return 0
                if a.cmd == "estimates":
                    tm = parse_state(st).timing
                    if tm is None:
                        raise Refused("сроки не начаты")
                    now = datetime.now().astimezone()
                    print(timing.table([x for x in timing.lines(tm, now, now - timedelta(days=a.days)) if a.session in (None, x.session)]))
                    return 0
                if a.cmd == "owner-untold":
                    c_owner_untold(st, a)
                    return 0
                if a.cmd == "show":
                    print(json.dumps(st[a.section] if a.section else st, ensure_ascii=False, indent=1))
                    return 0
                if a.cmd == "batch":
                    c_batch(st, a)
                else:
                    write_one(st, a)
        except (ParseError, Refused, json.JSONDecodeError) as e:
            print(f"ОТКАЗ: {e}", file=sys.stderr)
            return 2
        assert not free, f"{a.cmd}: команда без замка дошла до записи состояния"
        if STATE.exists():  # state.json is not in git (a stash once wiped records): one copy an hour, two days kept
            snap = STATE.parent / "backups" / f"state-{datetime.now():%Y%m%d-%H}.json"
            if not snap.exists():
                snap.parent.mkdir(exist_ok=True)
                snap.write_bytes(STATE.read_bytes())
                for old_snap in sorted(snap.parent.glob("state-*.json"))[:-48]:
                    old_snap.unlink()
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, STATE)
        if a.cmd in DIGEST_ON:  # under the same lock, so the file never lags the log
            DIGEST.write_text(digest.render(parse_state(st), datetime.now().astimezone()), encoding="utf-8")
        # the full timeline the dispatcher reads at a session start and after its context is compacted
        if a.cmd == "task-done" and not a.cut:
            try:   # measuring never fails the command: the row can be rebuilt from the logs later
                usage.append(task_row(st, a.id))
            except (OSError, ValueError) as e:
                print(f"замер задачи не записан: {e}", file=sys.stderr)
        if a.cmd in QUESTION_CMDS:  # the sessions' copy: an export, never a source
            QUESTIONS.write_text(questions.render(parse_state(st).questions), encoding="utf-8")
        CHRONICLE.write_text(chronicle.render(parse_state(st), datetime.now().astimezone(), full=True), encoding="utf-8")
        tm = parse_state(st).timing
        if a.cmd in TIMING_CMDS and tm is not None:  # the tracker file is an export, never a source
            TRACKER.write_text(timing.render(tm, datetime.now().astimezone()), encoding="utf-8")
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
