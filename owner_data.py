"""Live data in the shape the owner's page reads: agents, events, ahead. Pure."""

from __future__ import annotations

from settings import S as SETTINGS
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import cast

import behind
import deferred
import rounds
import timing
from state_model import (WAITED_ON, Decision, Milestone, OwnerRuling, FIX_KINDS, SLIP_STATES, slip_states, FEATURES, WHENS, Feature, Task, When, Estimated, Finished, Running, Waiting, AREAS, AskDone, AskOpen, Final, OnDispatcher, OnNetwork, OnOwner, OnPr, OnSession, OnStand, State, Target,
                         Undoable)
def short(name: str) -> str:
    return name.removeprefix(SETTINGS.session_prefix) if SETTINGS.session_prefix else name

STALE = timedelta(minutes=60)
HOSTS = {"api.github.com": "github", "api.anthropic.com": "anthropic"}  # keys the page names  # the dispatcher's records older than this: the page says "don't know"


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def target_words(t: Target) -> str:
    match t:
        case OnOwner():
            return "вашего ответа"
        case OnDispatcher():
            return "решения диспетчера"
        case OnStand():
            return "очереди на тестовый стенд"
        case OnSession(name):
            return f"агента {short(name)}"
        case OnPr():
            return "проверки своей работы"
        case OnNetwork():
            return "связи с внешними сервисами"


def gone(x: Decision | OwnerRuling | Milestone, now: datetime) -> dict[str, object]:
    """No longer holds: replaced, taken back, or a temporary one past its time. Empty while it holds."""
    if x.superseded_by:
        return {"gone": {"kind": "replaced", "by": x.superseded_by}}
    if x.withdrawn:
        return {"gone": {"kind": "withdrawn", "why": x.withdrawn}}
    if x.until is not None and x.until <= now:
        return {"gone": {"kind": "expired", "at": ms(x.until)}}
    return {}


def build(st: State, now: datetime,
          records_at: datetime, ahead: Sequence[Mapping[str, object]] = (),
          outages: Sequence[Mapping[str, str]] = (),
          usage_line: Mapping[str, object] | None = None) -> dict[str, object]:
    agents = [s.name for s in st.sessions]  # an agent is active while it has a card; session-end removes it
    network_stands = any(isinstance(w.on, OnNetwork) and w.mode == "blocked" for s in st.sessions for w in s.waits)
    visible = {a: short(a) for a in agents}
    by_name = {s.name: s for s in st.sessions}

    out_agents = []
    for name in agents:
        c = by_name[name]
        steps: list[list[object]] = [["d", m.text, ms(m.at)] for m in sorted(st.milestones, key=lambda m: m.at)
                                     if m.session == name]
        steps += [list[object](["n" if i == 0 else "t", t]) for i, t in enumerate(c.todo)]
        waits = [f"{w.why} (ждёт {target_words(w.on)}), с {w.since.strftime('%H:%M')}. "
                 + ("Работа из-за этого стоит." if w.mode == "blocked" else "Работа при этом не стоит.") for w in c.waits]
        task = current_task(st, name, now)
        revs = [r for r in (st.timing.reviews if st.timing else ()) if r.session == name]
        review = {"at": ms(max(revs, key=lambda r: r.at).at), "taken": max(revs, key=lambda r: r.at).taken} if revs else None
        out_agents.append({"id": short(name), "about": c.about, "where": c.where, **({"task": task} if task else {}), **({"review": review} if review else {}), **({"behind": bl} if (bl := behind.line(st, name)) else {}), **({"qcheck": ms(q)} if (q := last_qcheck(st, name)) else {}),
                           "spec": c.spec or "", "wait": " ".join(waits), "steps": steps,
                           "stands": any(w.mode == "blocked" for w in c.waits)})

    events: list[dict[str, object]] = []
    for a in st.owner_asks:
        e: dict[str, object] = {"id": "a-" + a.id, "k": "ask", "t": ms(a.since), "a": visible.get(a.source, ""),
                                "x": a.what, "action": a.action, "blocks": a.blocks or "", "reply": a.reply or "",
                                "min": a.minutes or 0, "urgency": a.urgency,
                                **({"if_not": a.if_not or "", "advice": a.advice or ""} if a.urgency == "whenever" else {})}
        match a.status:
            case AskOpen():
                e["end"] = None
            case AskDone(closed, answer):
                e["end"] = ms(closed)
                e["answer"] = answer or ""
        events.append(e)
    for b in st.tick.bypasses if st.tick else ():   # the dispatcher took an hourly notice with records still unentered
        events.append({"id": "tb-" + b.slip, "k": "auto", "t": ms(min(b.at, now)), "a": "",
                       "x": f"Часовой круг принят в обход: не внесено {b.n}", "why": b.why, "undo": ""})
    for d in st.decisions:
        match d.undo:
            case Undoable(how):
                undo = how or "сказать диспетчеру"
            case Final():
                undo = ""
        events.append({"id": "d-" + d.id, "k": "auto", "t": ms(min(d.at, now)), "a": visible.get(d.session or "", ""),
                       "x": d.what, "why": d.why, "undo": undo, **({"area": d.area} if d.area else {}),
                       **({"by_agent": 1} if d.by else {}), **gone(d, now)})
    for i, m in enumerate(st.milestones):
        if m.session in visible:
            fix = next((c for c in st.corrections if c.on == "milestone" and c.ref == m.text), None)
            events.append({"id": f"m-{m.id}", "k": "done", "t": ms(min(m.at, now)), "a": visible[m.session], "x": m.text,
                           **({"fix": {"was": fix.was, "is": fix.is_, "at": ms(fix.at)}} if fix else {}), **gone(m, now)})
    for r in st.rulings:
        events.append({"id": "r-" + r.id, "k": "you", "t": ms(min(r.at, now)),
                       "a": visible.get(r.session or "", ""), "x": r.text, "approx": 0, **({"about": r.about} if r.about else {}),
                       **({"fix": {"was": f.was, "is": f.is_, "at": ms(f.at)}} if (f := next((c for c in st.corrections
                                                                              if c.on == "ruling" and c.ref == r.id), None)) else {}),
                       **({"area": r.area} if r.area else {}), **gone(r, now)})
    tm = st.timing
    for t in tm.tasks if tm else ():
        if isinstance(t.phase, Finished) and isinstance(t.estimate, Estimated):
            d = timing.deviation(t)
            events.append({"id": "t-" + t.id, "k": "task", "t": ms(min(t.phase.ended, now)),
                           "a": visible.get(t.session, short(t.session)), "x": t.what, "est": t.estimate.minutes,
                           "fact": timing.minutes(timing.worked(t) or timedelta()),   # own work: waits stand apart
                           "times": timing.times_off(t.estimate.minutes, timing.minutes(timing.worked(t) or timedelta())),
                           **({"waits": timing.waits_text(t, now)} if t.waited else {}),
                           "dev": timing.minutes(d) if d is not None else 0,
                           "missed": 1 if tm and timing.missed(t, tm.threshold) else 0, "cause": t.cause or ""})
    fixes = {(c.on, c.ref): {"was": c.was, "is": c.is_, "at": ms(c.at)} for c in st.corrections}
    ref_of = {"a-": "ask", "d-": "decision", "t-": "task"}
    for e in events:
        on = ref_of.get(str(e["id"])[:2])
        if on and (fix := fixes.get((on, str(e["id"])[2:]))):
            e["fix"] = fix
    # the brief's rulings are not shown: invented times, unrewritable texts
    return {"now": ms(now), "tz_min": int(off.total_seconds() // 60) if (off := now.utcoffset()) else 0,
            "stale": now - records_at > STALE, "records_at": ms(records_at),
            "areas": [{"id": k, "label": v} for k, v in AREAS.items()],   # the page's labels come from here
            "agents": out_agents, "events": events, "ahead": list(ahead),
            **({"rounds": rounds.summary(st.rounds)} if st.rounds else {}),
            "whenever_open": sum(1 for a in st.owner_asks if isinstance(a.status, AskOpen) and a.urgency == "whenever"),
            # corrections to things said in chat have no line to strike through: listed under the day's counter
            "chat_fixes": [{"where": c.ref, "was": c.was, "is": c.is_, "at": ms(c.at)} for c in st.corrections if c.on == "chat"],
            **({"usage": dict(usage_line)} if usage_line else {}),   # both counters, reset time, speed; no forecast
            "slips": slips_data(st, now),
            "fixes_today": sum(1 for c in st.corrections if c.at.astimezone(now.tzinfo).date() == now.date()),
            "later": later_groups(st, now),
            "reports": [{"id": r.id, "feature": FEATURES[r.feature], "a": short(r.session), "rounds": len(r.rounds),
                         **({"shown": ms(r.shown)} if r.shown else {}), "answer": r.answer or "",
                         "approved": 1 if r.approved else 0,
                         **({"hamster": {"verdict": r.hamster[-1].verdict, "main": r.hamster[-1].main or "",
                                         "at": ms(r.hamster[-1].at)}} if r.hamster else {})} for r in st.reports],
            "est_totals": [{"a": visible.get(x.session, short(x.session)), "n": x.n, "missed": x.missed, "est": x.estimate, "fact": x.fact,
                            "waits": x.waits, "times": timing.times_off(x.estimate, x.fact)}
                           for x in timing.totals(timing.lines(tm, now, now - timing.WEEK))] if tm else [],
            "causes": [{"id": c.id, "a": short(c.session), "x": c.text, "n": c.times, "last": ms(c.last)}
                       for c in timing.recurring(tm) if c.times > 1] if tm else [],
            # open count is taken from the requests themselves, so it cannot disagree with the page
            "checked": {"at": ms(st.checked.at), "next_by": ms(st.checked.next_by),
                        # «needed from you» is what stands or is needed soon; «whenever» is counted apart (whenever_open)
                        "open": sum(isinstance(a.status, AskOpen) and a.urgency != "whenever" for a in st.owner_asks)}
            if st.checked else None,
            # an outage reaches the owner only while some agent's work stands on the network (the dispatcher's call)
            "outages": [{"host": HOSTS.get(o["host"], o["host"]), "since": ms(datetime.fromisoformat(o["since"]))}
                        for o in outages] if network_stands else []}


def current_task(st: State, session: str, now: datetime) -> dict[str, object] | None:
    """The session's running task (else the next waiting one): estimate, elapsed, past the deadline or not."""
    if st.timing is None:
        return None
    mine = [t for t in st.timing.tasks if t.session == session]
    run = [t for t in mine if isinstance(t.phase, Running)]
    if run:
        t = run[-1]
        assert isinstance(t.phase, Running)
        dl = timing.deadline(t)
        return {"x": t.what, "est": timing.allowed(t) or 0, "started": ms(t.phase.started),
                "elapsed": timing.minutes(now - t.phase.started), **({"due": ms(dl), "late": int(now > dl)} if dl else {}),
                **({"waits_on": WAITED_ON[w.on]} if (w := timing.open_wait(t)) else {}),
                **({"steps": steps_data(t)} if t.steps else {})}
    wait = [t for t in mine if isinstance(t.phase, Waiting)]
    if wait:
        t = wait[0]
        return {"x": t.what, "est": timing.allowed(t) or 0, "queued": 1}
    return None


def later_groups(st: State, now: datetime) -> list[dict[str, object]]:
    """Open deferred work grouped by the condition it waits for; «met» when the condition has come."""
    if st.later is None:
        return []
    groups: dict[When, list[dict[str, object]]] = {}
    for d in st.later.items:
        if d.closed is None:
            m = deferred.met_at(d, st.later, now, deferred.task_starts(st))
            cond = (f"когда сольётся работа: {FEATURES[cast(Feature, d.text)]}" if d.when == "merged" and d.text in FEATURES
                    else d.text)  # a feature's key reads as its name
            groups.setdefault(d.when, []).append({"id": d.id, "x": d.what, "who": short(d.who), "since": ms(d.at), "cond": cond,
                                                  **({"met": ms(m)} if m else {})})
    return [{"id": k, "when": WHENS[k], "items": v} for k, v in groups.items()]   # ids: the summary keys records by them


def last_qcheck(st: State, session: str) -> datetime | None:
    """When the session last went through the plain questions: at a task's setting, acceptance or a check-in."""
    tm = st.timing
    times = [x for t in (tm.tasks if tm else ()) if t.session == session for x in
             ([t.asked] if t.answers is not None else []) + ([t.accepted.at] if t.accepted else []) + [c.at for c in t.checkins]]
    return max(times) if times else None


def steps_data(t: Task) -> list[dict[str, object]]:
    """A task's steps: done (with its actual), running or ahead; and the questions asked at a check-in after it."""
    held = {c.step: [a.q for a in c.answers] for c in t.checkins}
    first_open = next((k for k, s in enumerate(t.steps, 1) if s.done is None), None)
    out: list[dict[str, object]] = []
    for k, s in enumerate(t.steps, 1):
        act = timing.step_actual(t, k)
        out.append({"x": s.what, "est": s.minutes,
                    "state": "done" if s.done else ("now" if k == first_open else "ahead"),
                    # steps marked in one go have no measured length: under a minute is not shown as a fact
                    **({"fact": timing.minutes(act)} if act is not None and timing.minutes(act) >= 1 else {}),
                    **({"checkin": held[k]} if k in held else {})})
    return out


def slips_data(st: State, now: datetime) -> dict[str, object]:
    """Slips the owner pointed at in the last seven days: the counts for one line, and the list it opens."""
    week = [x for x in st.slips if now - x.at <= timedelta(days=7)]
    ss = slip_states(st.slips)
    n = lambda *k: sum(1 for x in week if ss[x.id] in k)  # noqa: E731
    return {"week": len(week), "repeats": sum(1 for x in week if x.repeat), "guarded": n("held"),
            "open": n("open", "broken"), "cannot": n("cannot"),
            "items": [{"who": short(x.who), "x": x.what, "said": x.said, "at": ms(x.at), "fix": x.fix,
                       "kind": FIX_KINDS[x.fix_kind], "repeat": 1 if x.repeat else 0, "state": SLIP_STATES[ss[x.id]]}
                      for x in sorted(week, key=lambda x: x.at, reverse=True)]}
