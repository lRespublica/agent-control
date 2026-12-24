"""Strict parse of state.json (written by the dispatcher through ctl.py) into frozen types. Pure: no I/O.

Holds only what the owner's page shows: agents' cards, owner items, decisions made without him,
his own rulings and the agents' milestones.
"""

from __future__ import annotations

from settings import S as SETTINGS
import re
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal, cast, get_args

QUESTION_ID = re.compile(r"Q-[1-9][0-9]*")
ACT_REF = re.compile(r"[DTW]-[1-9][0-9]*")
SLIP_ID = re.compile(r"S-[1-9][0-9]*")
REPORT_ID = re.compile(r"P-[1-9][0-9]*")
WAIT_ID = re.compile(r"W-[1-9][0-9]*")
DECISION_ID = re.compile(r"D-[1-9][0-9]*")   # a mistyped shell call once stored «--undo-how …» as an id
RULING_ID = re.compile(r"R-[1-9][0-9]*")
MILESTONE_ID = re.compile(r"M-[1-9][0-9]*")
TASK_ID = re.compile(r"T-[1-9][0-9]*")
CAUSE_ID = re.compile(r"C-[1-9][0-9]*")
VERSION = 8  # 8: milestones got ids (M-N), replacement and expiry


class ParseError(ValueError):
    pass


# ---------- primitive readers ----------

def _obj(v: object, where: str, required: Set[str], optional: Set[str] = frozenset()) -> Mapping[str, object]:
    if not isinstance(v, dict):
        raise ParseError(f"{where}: ожидался объект")
    d = cast(dict[str, object], v)
    unknown = set(d) - required - optional
    if unknown:
        raise ParseError(f"{where}: неизвестные поля {sorted(unknown)}")
    missing = required - set(d)
    if missing:
        raise ParseError(f"{where}: нет полей {sorted(missing)}")
    return d


def _str(v: object, where: str) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ParseError(f"{where}: нужна непустая строка")
    return v


def _opt_str(d: Mapping[str, object], key: str, where: str) -> str | None:
    return _str(d[key], f"{where}.{key}") if key in d else None


def _int(v: object, where: str, lo: int = 0) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise ParseError(f"{where}: нужно целое ≥ {lo}")
    return v


def _time(v: object, where: str) -> datetime:
    s = _str(v, where)
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        raise ParseError(f"{where}: время не в ISO-формате: {s!r}") from None
    if t.tzinfo is None:
        raise ParseError(f"{where}: у времени нет часового пояса")
    return t


def _lit[T: str](v: object, where: str, allowed: Sequence[T]) -> T:  # Sequence keeps the Literal (tuple widens it)
    if v not in allowed:
        raise ParseError(f"{where}: допустимо {list(allowed)}, получено {v!r}")
    return cast(T, v)


def _list(v: object, where: str) -> list[object]:
    if not isinstance(v, list):
        raise ParseError(f"{where}: ожидался список")
    return cast(list[object], v)


def _unique(ids: Sequence[str], where: str) -> None:
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            raise ParseError(f"{where}: повтор {i!r}")
        seen.add(i)


# ---------- what an agent can wait on ----------

@dataclass(frozen=True)
class OnSession:
    name: str
    kind: Literal["session"] = "session"


@dataclass(frozen=True)
class OnStand:
    kind: Literal["stand"] = "stand"


@dataclass(frozen=True)
class OnDispatcher:
    kind: Literal["dispatcher"] = "dispatcher"


@dataclass(frozen=True)
class OnOwner:
    ask: str
    kind: Literal["owner"] = "owner"


@dataclass(frozen=True)
class OnPr:
    number: int
    kind: Literal["pr"] = "pr"


@dataclass(frozen=True)
class OnNetwork:  # work stands because GitHub or the Claude service is unreachable
    kind: Literal["network"] = "network"


Target = OnSession | OnStand | OnDispatcher | OnOwner | OnPr | OnNetwork
WaitMode = Literal["blocked", "parallel"]
WAIT_MODES: tuple[WaitMode, ...] = ("blocked", "parallel")


def target_from_cli(s: str) -> Target:
    """CLI spelling: <session> | stand | dispatcher (or its session name) | network | owner:A-1 | pr:N."""
    if s == "stand":
        return OnStand()
    if s in ("dispatcher", SETTINGS.dispatcher_name):
        return OnDispatcher()
    if s == "network":
        return OnNetwork()
    if s.startswith("owner:"):
        return OnOwner(_str(s[6:], "owner:"))
    if s.startswith("pr:"):
        try:
            return OnPr(_int(int(s[3:]), "pr:", 1))
        except ValueError:
            raise ParseError(f"pr:{s[3:]!r}: нужен номер") from None
    if ":" in s:
        raise ParseError(f"{s!r}: неизвестный вид цели; есть сессия, stand, dispatcher, network, owner:ID, pr:N")
    return OnSession(_str(s, "сессия"))


def target_to_json(t: Target) -> dict[str, object]:
    match t:
        case OnSession(name):
            return {"kind": "session", "name": name}
        case OnOwner(ask):
            return {"kind": "owner", "ask": ask}
        case OnPr(number):
            return {"kind": "pr", "number": number}
        case OnStand() | OnDispatcher() | OnNetwork():
            return {"kind": t.kind}


def _target(v: object, w: str) -> Target:
    if not isinstance(v, dict):
        raise ParseError(f"{w}: ожидался объект")
    kind = _lit(cast(dict[str, object], v).get("kind"), f"{w}.kind",
                ("session", "stand", "dispatcher", "owner", "pr", "network"))
    match kind:
        case "session":
            return OnSession(_str(_obj(v, w, {"kind", "name"})["name"], f"{w}.name"))
        case "owner":
            return OnOwner(_str(_obj(v, w, {"kind", "ask"})["ask"], f"{w}.ask"))
        case "pr":
            return OnPr(_int(_obj(v, w, {"kind", "number"})["number"], f"{w}.number", 1))
        case "stand":
            _obj(v, w, {"kind"})
            return OnStand()
        case "dispatcher":
            _obj(v, w, {"kind"})
            return OnDispatcher()
        case "network":
            _obj(v, w, {"kind"})
            return OnNetwork()


@dataclass(frozen=True)
class Wait:
    on: Target
    why: str
    since: datetime
    mode: WaitMode  # blocked: stands still; parallel: waits but works on something else


# ---------- records ----------

@dataclass(frozen=True)
class Worktree:
    path: str


@dataclass(frozen=True)
class NoCode:
    why: str


@dataclass(frozen=True)
class Session:
    name: str
    about: str               # what it works on, one or two sentences
    where: str               # where the work is now
    spec: str | None         # the spec in plain words, if there is one
    todo: tuple[str, ...]    # what is left to the goal, in order
    waits: tuple[Wait, ...]
    updated: datetime
    code: Worktree | NoCode | None = None   # where its work lives; None until the dispatcher names it


@dataclass(frozen=True)
class AskOpen:
    kind: Literal["open"] = "open"


@dataclass(frozen=True)
class AskDone:
    closed: datetime
    answer: str | None  # what the owner answered, one phrase
    kind: Literal["done"] = "done"


Urgency = Literal["blocking", "soon", "whenever"]   # work stands / needed within days / neither blocking nor urgent
URGENCIES: tuple[Urgency, ...] = ("blocking", "soon", "whenever")
URGENCY_WORDS: Mapping[Urgency, str] = {"blocking": "стоит работа", "soon": "нужно в ближайшие дни",
                                        "whenever": "когда будет время"}


@dataclass(frozen=True)
class OwnerAsk:
    id: str
    what: str
    source: str
    since: datetime
    action: str
    blocks: str | None
    status: AskOpen | AskDone
    reply: str | None     # ready text the owner copies
    paste_to: str | None  # where to paste it, in his words
    minutes: int | None   # how long it takes him
    confirmed: datetime | None = None  # the dispatcher's last «still needed» (ctl still-open); None = only at since
    urgency: Urgency = "blocking"      # the default for requests made before urgency
    if_not: str | None = None          # what happens if it is never decided; required for «whenever»
    advice: str | None = None          # the dispatcher's recommendation, so the owner can answer «да» unopened
    detail: str | None = None         # the dispatcher's own history: never on the owner's page
    observed: Literal["live", "none"] | Partial | None = None  # where the thing asked about was seen; None: asked before this was required


Observed = Literal["live", "stand", "code", "none"]
OBSERVED: Mapping[Observed, str] = {"live": "на живой программе", "stand": "только на стенде или повторе",
                                    "code": "только в коде", "none": "не о поломке"}
OBSERVED_KEYS: Sequence[Observed] = tuple(OBSERVED)


@dataclass(frozen=True)
class Partial:
    """Seen only on the stand or in code: what there matches the real program, or what was not checked."""
    where: Literal["stand", "code"]
    caveat: str


@dataclass(frozen=True)
class Undoable:
    how: str | None
    kind: Literal["yes"] = "yes"


@dataclass(frozen=True)
class Final:
    kind: Literal["no"] = "no"


# Decision categories for the owner: closed set, one per decision; «risk» wins over any other.
Area = Literal["product", "acceptance", "host", "agents", "risk"]
AREAS: Mapping[Area, str] = {"product": "Продукт", "acceptance": "Приёмка", "host": "Хост и стенд",
                                 "agents": "Агенты", "risk": "Риск"}


@dataclass(frozen=True)
class Decision:
    id: str
    what: str
    why: str
    at: datetime
    undo: Undoable | Final
    session: str | None
    area: Area | None = None   # None only on records made before categories
    by: str | None = None              # the agent that decided; None = the dispatcher
    superseded_by: str | None = None   # a later decision that replaced or cancelled it
    answers: tuple[Answer, ...] | None = None   # the dispatcher's answers to the plain questions; never on the page
    detail: str | None = None         # the dispatcher's own history: never on the owner's page
    withdrawn: str | None = None      # taken back with no replacement: why (never together with superseded_by)
    until: datetime | None = None     # a temporary one: holds until then, shown as expired after
    pr: int | None = None             # a merge decision: the work it lets in
    page: Literal["no"] | PageOwner | None = None   # a product decision: is it about what a page means; None before the rule
    covers: Literal["day"] | None = None   # one a day: work handed out and messages passed on (23 Dec)


PageAnswerer = Literal["code", "model", "route"]
PAGE_ANSWERERS: Sequence[PageAnswerer] = ("code", "model", "route")


@dataclass(frozen=True)
class PageOwner:
    """Who answers a question about a page by the project's rules (AC-9..12, no antennas), and why."""
    owner: PageAnswerer
    why: str
    structural: str | None   # for code only, and required there: the structural facts it reads
    reproduced: str | None   # where the cause was replayed on a saved step, text after REPRODUCED; None only before the rule


REPRODUCED = "причина воспроизведена на сохранённом шаге: "
REPRODUCED_SINCE = datetime.fromisoformat("2026-12-17T15:00:00+04:00")


@dataclass(frozen=True)
class OwnerRuling:
    id: str               # R-N in recording order
    at: datetime          # stamped when recorded
    text: str             # what he said, one phrase
    session: str | None   # the agent's work it concerns
    area: Area | None = None
    superseded_by: str | None = None
    detail: str | None = None         # the dispatcher's own history: never on the owner's page
    withdrawn: str | None = None
    until: datetime | None = None
    about: str | None = None          # what his words answer; None only on records made before it was required


@dataclass(frozen=True)
class Milestone:
    id: str                           # M-N
    at: datetime
    session: str
    text: str
    detail: str | None = None         # the dispatcher's own history: never on the owner's page
    superseded_by: str | None = None  # M-N, D-N or R-N that replaced it
    withdrawn: str | None = None
    until: datetime | None = None


@dataclass(frozen=True)
class Check:
    at: datetime          # when the dispatcher last looked at requests and agents
    next_by: datetime     # the next look it promises; after it the page may not say «тихо»


@dataclass(frozen=True)
class Reconciled:
    """One of the dispatcher's sent messages, accounted for: written down as a decision, or not a decision."""
    id: str                  # the session record's tool-call id
    at: datetime
    to: str
    summary: str             # the message's own one-line summary; its body is never copied
    decision: str | None     # the decision id it was recorded as; None = not a decision


@dataclass(frozen=True)
class Reconciliation:
    since: datetime          # messages before this are not asked about
    items: tuple[Reconciled, ...]


@dataclass(frozen=True)
class HandledAs:
    """An owner message acted on and written down as this request, ruling or decision."""
    kind: Literal["ask", "ruling", "decision"]
    ref: str


@dataclass(frozen=True)
class NothingToRecord:
    kind: Literal["none"] = "none"


@dataclass(frozen=True)
class OwnerReconciled:
    """One of the owner's own messages, accounted for on the page."""
    id: str                  # the session record entry's uuid
    at: datetime
    head: str                # its first 40 characters
    handled: HandledAs | NothingToRecord
    slip: str | None = None  # the slip (S-N) he pointed at in this message; None = not a slip, or marked before the register
    no_slip: str | None = None   # why this message is not a slip, in the dispatcher's words; None only on older marks


# ---------- agents' deadlines: estimate before the start, the host clock's start and end ----------

@dataclass(frozen=True)
class Estimated:
    minutes: int          # given by the session before the start
    basis: str            # what it rests on: a past actual, a measure


@dataclass(frozen=True)
class NotAsked:
    why: str              # rows from before the rule, or work nobody asked about


@dataclass(frozen=True)
class Waiting:
    kind: Literal["waiting"] = "waiting"


@dataclass(frozen=True)
class Running:
    started: datetime
    kind: Literal["running"] = "running"


@dataclass(frozen=True)
class Finished:
    started: datetime
    ended: datetime
    kind: Literal["finished"] = "finished"


@dataclass(frozen=True)
class Cut:
    started: datetime | None   # None: dropped before it started
    ended: datetime
    why: str
    kind: Literal["cut"] = "cut"


@dataclass(frozen=True)
class More:
    """«Still going»: the session's new total estimate from the start, given when the old one ran out."""
    at: datetime
    minutes: int
    why: str
    order: Ordered | TimeOnly | None = None   # None only on extensions made before the rule


@dataclass(frozen=True)
class Ordered:
    """Work the owner ordered: his ruling R-N."""
    ruling: str


@dataclass(frozen=True)
class StepOf:
    """A step of a task already set, still running, on the same subject."""
    task: str


@dataclass(frozen=True)
class Own:
    """An estimate the session wrote itself, with none of the setting's questions: a time record, not an order."""


WaitedOn = Literal["tests", "github", "stand", "answer"]
WAITED_ON: Mapping[WaitedOn, str] = {"tests": "очередь тестов", "github": "очередь GitHub", "stand": "стенд", "answer": "чужой ответ"}


@dataclass(frozen=True)
class Waited:
    """A stretch of a running task when the session stood still for something outside it; not its work."""
    on: WaitedOn
    start: datetime
    end: datetime | None    # None: still waiting


@dataclass(frozen=True)
class Past:
    """A row of the table kept by hand on 22 Dec: its own words; minutes only where the file gives both."""
    at: datetime            # the round it was written in, not the work's own time
    session: str
    what: str
    estimate: str
    fact: str
    minutes: tuple[int, int] | None    # estimate, fact
    cause: str | None


@dataclass(frozen=True)
class TimeOnly:
    """An extension of time with no new work: why."""
    why: str


# ---------- plain questions at every task and acceptance ----------

Stage = Literal["set", "accept"]
Covered = Literal["estimate", "slow_spots"]
STAGES: tuple[Stage, ...] = ("set", "accept")
COVERED: tuple[Covered, ...] = ("estimate", "slow_spots")


@dataclass(frozen=True)
class Reworded:
    at: datetime
    was: str
    why: str


@dataclass(frozen=True)
class Question:
    id: str                   # Q-N
    text: str
    stage: Stage              # asked when a task is set, or when work is accepted
    added: datetime
    history: tuple[Reworded, ...]
    retired: tuple[datetime, str] | None
    covered_by: Covered | None  # already answered by the estimate or the slow spots: not asked twice
    report: bool              # a report is not accepted without a real answer to it
    detail: str | None = None
    no_na: bool = False       # «does not apply» is never accepted for it
    by_hamster: bool = False  # for a report, answered only by the plain-user check, never by text
    during: bool = False      # also asked during a long task (ctl checkin)
    decide: bool = False      # the dispatcher answers it at each decision of its own
    decide_no_na: bool = False
    rounds_only: bool = False  # a setting question asked in rounds only, not required when a task is set
    not_in_rounds: bool = False  # never drawn for rounds; still asked where it is required
    needs_action: bool = False   # a finding on it in a round names an action, or why there is none


@dataclass(frozen=True)
class Answer:
    q: str
    text: str | None          # the answer, short
    na: str | None            # «does not apply, because…»


@dataclass(frozen=True)
class UserCheck:
    """The plain-user check's verdict on a gated feature's task, taken before its review or merge record."""
    verdict: Verdict
    at: datetime
    review_at: datetime
    review_from: str | None = None   # where review_at came from: the work on the code host, or the dispatcher's word


@dataclass(frozen=True)
class Accepted:
    at: datetime
    answers: tuple[Answer, ...]
    stale: str | None = None   # closed without acceptance: its session is gone and nothing is left to accept; why
    feature: str | None = None          # None: off the features, or accepted before the rule
    user_check: UserCheck | None = None


@dataclass(frozen=True)
class Checkin:
    """The «during» questions answered at a step's end, in the session's own words: tied to its message."""
    at: datetime
    step: int                 # 1-based: the step after which it was held
    msg: str                  # the session message it rests on
    answers: tuple[Answer, ...]


@dataclass(frozen=True)
class Step:
    """A smaller part of a big task, with its own estimate; the session marks its end by the host clock."""
    what: str
    minutes: int
    done: datetime | None


@dataclass(frozen=True)
class SlowNamed:
    """The session was asked for slow or awkward spots it could speed up without losing quality, and named these."""
    text: str


@dataclass(frozen=True)
class SlowNotAsked:
    why: str


@dataclass(frozen=True)
class Review:
    """A look through a session's order of work with minutes: what was found, how many speed-ups taken."""
    at: datetime
    session: str
    found: str
    taken: int
    decision: str | None          # the decision it was written down as, if any
    detail: str | None


@dataclass(frozen=True)
class Task:
    id: str                       # T-N
    session: str
    what: str
    asked: datetime               # when it was set
    estimate: Estimated | NotAsked
    phase: Waiting | Running | Finished | Cut
    more: tuple[More, ...]
    cause: str | None             # why actual and estimate differ; required past the threshold
    detail: str | None = None
    slow: SlowNamed | SlowNotAsked | None = None   # None only on tasks set before the rule
    answers: tuple[Answer, ...] | None = None      # answers at setting; None only before the question list
    accepted: Accepted | None = None
    checkins: tuple[Checkin, ...] = ()
    steps: tuple[Step, ...] = ()
    sids: tuple[str, ...] = ()   # log ids of the sessions that marked its start or end themselves; empty = bound by name
    order: Ordered | StepOf | Own | None = None   # what it rests on; None only on tasks set before the rule
    premise: Premise | None = None          # None only on tasks set before the rule
    the_fix: str | None = None              # the cause found and being fixed: other work for the same goal waits
    waited: tuple[Waited, ...] = ()         # in order, not overlapping; only the last may still be open         # the dispatcher's own history: never on the owner's page


def orders(tasks: Sequence[Task]) -> tuple[Task, ...]:
    """What the dispatcher set. Every check that holds the dispatcher reads tasks through this, never the whole list."""
    return tuple(t for t in tasks if not isinstance(t.order, Own))


@dataclass(frozen=True)
class Cause:
    """A reason for a miss that comes back: shown to the session at its next estimate."""
    id: str                       # C-N
    session: str
    text: str
    times: int
    last: datetime


@dataclass(frozen=True)
class Measure:
    session: str
    work: str
    measure: str


@dataclass(frozen=True)
class Mark:
    """A message accounted for: one the dispatcher sent (a task or not) or one a session sent while its task ran."""
    id: str
    at: datetime
    kind: Literal["sent", "heard"]
    who: str
    summary: str
    task: str | None
    proto: Proto | None = None   # an incoming message's kind under the protocol; None on marks made before it
    decision: str | None = None  # D-N it was recorded as, for a message with no task that carries words of a decision


# The message protocol (docs/protocol.md): six kinds a session sends, or off.
Proto = Literal["decision", "stand", "stop", "finding", "done", "round", "off"]
PROTO_KEYS: tuple[Proto, ...] = ("decision", "stand", "stop", "finding", "done", "round", "off")
PROTOS: Mapping[Proto, str] = {"decision": "решение", "stand": "стенд", "stop": "стоп", "finding": "находка",
                               "done": "готово", "round": "круг", "off": "вне протокола"}


@dataclass(frozen=True)
class Closed:
    """What the previous dispatcher left unmarked before the stop, closed at once by the next one; the messages stay listed."""
    log: str                      # the new dispatcher's record: one closing per change
    at: datetime
    until: datetime               # the stop: nothing later is closed
    why: str
    items: tuple[Mark, ...]


@dataclass(frozen=True)
class Timing:
    since: datetime               # messages before this are not asked about
    threshold: float              # a miss counts past this share of the estimate, either way
    tasks: tuple[Task, ...]
    causes: tuple[Cause, ...]
    measures: tuple[Measure, ...]
    marks: tuple[Mark, ...]
    reviews: tuple[Review, ...] = ()
    closed: tuple[Closed, ...] = ()
    past: tuple[Past, ...] = ()
    review_after: timedelta = timedelta(hours=24)
    split_over: timedelta = timedelta(minutes=45)    # a task estimated longer is set only in steps
    checkin_every: int = 2                            # a check-in at least every N steps, and always before the last  # a missed task wants a review of the session's order within this


# ---------- work put off until a condition ----------

When = Literal["pause_lifted", "stand_free", "merged", "first_users", "owner_word", "date", "session_up", "limit", "key"]
WHEN_KEYS: tuple[When, ...] = ("pause_lifted", "stand_free", "merged", "first_users", "owner_word", "date", "session_up", "limit",
                               "key")
WHENS: Mapping[When, str] = {"pause_lifted": "пауза снята", "stand_free": "стенд свободен", "merged": "работа слита",
                             "first_users": "до первых пользователей", "owner_word": "по слову владельца", "date": "дата",
                             "session_up": "сессия поднята", "limit": "недельный лимит дошёл до порога",
                             "key": "у ключа модели снова есть остаток"}


@dataclass(frozen=True)
class StillWaits:
    at: datetime
    why: str


@dataclass(frozen=True)
class DeferClosed:
    at: datetime
    dropped: str | None   # None: done; else why it was dropped


@dataclass(frozen=True)
class Deferred:
    id: str               # W-N
    at: datetime
    what: str
    who: str              # a session, «диспетчер» or «владелец»
    when: When
    text: str             # the condition in words; for «merged» the work's name, for «date» an ISO date
    notes: tuple[StillWaits, ...]
    closed: DeferClosed | None
    detail: str | None = None
    moved: datetime | None = None   # moved to a new condition: it counts from here


@dataclass(frozen=True)
class Happened:
    """The dispatcher's mark that a condition came: the pause lifted, the stand free, a work merged."""
    at: datetime
    kind: When
    text: str


@dataclass(frozen=True)
class Pause:
    """The owner put all work on hold, or lifted it: his words, when."""
    at: datetime
    on: bool
    said: str


@dataclass(frozen=True)
class Later:
    items: tuple[Deferred, ...]
    happened: tuple[Happened, ...]
    after: timedelta = timedelta(hours=24)
    pause: tuple[Pause, ...] = ()   # in time order


# ---------- reports on features for the owner: the gated ones merge only after he approved a report ----------

type Feature = str   # one of FEATURE_KEYS: this install's features come from its settings
FEATURES: Mapping[Feature, str] = SETTINGS.features
GATED: frozenset[Feature] = SETTINGS.gated
FEATURE_KEYS: tuple[Feature, ...] = tuple(FEATURES)


@dataclass(frozen=True)
class Round:
    read: datetime        # when the dispatcher read it
    returned: str         # the remarks sent back
    fixed: str | None
    accepted: datetime | None   # accepted for showing to the owner
    answers: tuple[Answer, ...] = ()   # the acceptance questions, answered at this reading
    fixed_at: datetime | None = None


@dataclass(frozen=True)
class Recorded:
    """What shows the person's side: a screen recording with the event tape, and the path a person walks, as facts."""
    recording: str
    path: str


@dataclass(frozen=True)
class NoRecording:
    why: str


Verdict = Literal["ok", "not_ok", "not_applicable"]
VERDICTS: tuple[Verdict, ...] = ("ok", "not_ok", "not_applicable")


@dataclass(frozen=True)
class Hamster:
    """The plain-user check (skill hamster-check): a fresh reader of the path a person meets, and its verdict."""
    at: datetime              # host clock
    verdict: Verdict
    main: str | None          # its «главное» line, word for word; None only when not applicable
    path: str                 # the path file, copied into the tool's folder
    shots: tuple[str, ...]
    why_na: str | None        # required when not applicable: the person sees and clicks nothing
    detail: str | None = None  # the whole answer: full view only


@dataclass(frozen=True)
class Report:
    id: str               # P-N
    session: str
    feature: Feature
    path: str
    rounds: tuple[Round, ...]
    shown: datetime | None
    answer: str | None    # the owner's answer, word for word
    approved: datetime | None
    detail: str | None = None
    hamster: tuple[Hamster, ...] = ()
    evidence: Recorded | NoRecording | None = None   # None only on reports from before the rule
    advisor: AdvisorLook | None = None   # the interface advisor's look at the report's shots
    skipped: Mapping[Literal["hamster", "advisor"], str] = MappingProxyType({})   # why a check is missing


@dataclass(frozen=True)
class AdvisorLook:
    at: datetime
    said: str                 # its main line, word for word
    shots: tuple[str, ...]


CorrectionOn = Literal["decision", "ask", "ruling", "milestone", "task", "deferred", "report", "chat"]


@dataclass(frozen=True)
class Correction:
    """Something recorded or said in chat turned out wrong: what was said, what is true, how it came out."""
    at: datetime
    on: CorrectionOn
    ref: str              # the record's id (a milestone's text); for «chat», where it was said
    was: str
    is_: str
    source: str
    detail: str | None = None


def _round_act(x: object, w: str) -> RoundAct:
    a = _obj(x, w, {"q"}, {"ref", "why"})
    if ("ref" in a) == ("why" in a):
        raise ParseError(f"{w}: у действия по находке либо ref, либо why")
    q = _str(a["q"], f"{w}.q")
    return RoundAct(q, ActRef(_id(a["ref"], f"{w}.ref", ACT_REF)) if "ref" in a else NoAction(_str(a["why"], f"{w}.why")))


# ---------- rounds of random questions: does asking three of them every half hour give anything ----------

@dataclass(frozen=True)
class Round_:
    at: datetime
    sessions: tuple[str, ...]     # each asked session counts once per round
    questions: tuple[str, ...]
    found_on: tuple[str, ...]     # the questions whose answer gave a finding
    findings: int
    actions: int
    empty: int
    cost: str
    detail: str | None = None
    draw: int | None = None       # the lot it answered, by number; None on rounds before the binding
    acts: tuple[RoundAct, ...] | None = None   # actions on findings; None on rounds before they were required


@dataclass(frozen=True)
class ActRef:
    """The decision, task or deferral that acts on a finding."""
    ref: str   # D-N, T-N or W-N


@dataclass(frozen=True)
class NoAction:
    why: str


@dataclass(frozen=True)
class RoundAct:
    q: str
    by: ActRef | NoAction


@dataclass(frozen=True)
class Draw:
    """Three questions the tool drew by lot."""
    at: datetime
    questions: tuple[str, ...]
    sessions: tuple[str, ...]                 # the sessions working at the draw: each gets a round or a skip
    skips: tuple[tuple[str, str], ...] = ()   # (session, why it was not asked)
    texts: tuple[str, ...] = ()               # the questions' words at the draw: sent to sessions verbatim; empty on old draws


@dataclass(frozen=True)
class Rounds:
    items: tuple[Round_, ...]
    goal: int = 40                # sessions asked before the result is drawn
    result: tuple[datetime, str] | None = None
    draws: tuple[Draw, ...] = ()


@dataclass(frozen=True)
class Behind:
    """What `ctl.py behind` last saw for a session's work against the main version."""
    at: datetime
    commits: int                  # how many the main version is ahead
    clean: bool                   # a trial merge gives no collisions
    files: tuple[str, ...]        # files the main version changed since the fork that the work changed too
    main: str                     # the main version's commit it was compared with
    told: datetime | None = None  # the dispatcher told the session; cleared when main moves on its files again
    collide: tuple[str, ...] = ()   # files where the trial merge really collides
    moved: datetime | None = None   # main's latest commit that touched the work's files


# ---------- slips the owner pointed at ----------

FixKind = Literal["guard", "memory", "question", "word"]
FIX_KINDS: Mapping[FixKind, str] = {"guard": "охрана в инструменте", "memory": "правило в памяти",
                                    "question": "вопрос в списке", "word": "только слово"}
FIX_KIND_KEYS: tuple[FixKind, ...] = ("guard", "memory", "question", "word")


@dataclass(frozen=True)
class Guarded:
    what: str             # what refuses now
    proof: str            # the command or test that shows it
    at: datetime
    kind: Literal["guarded"] = "guarded"


@dataclass(frozen=True)
class NoGuard:
    why: str              # why nothing mechanical can hold it
    at: datetime
    kind: Literal["no_guard"] = "no_guard"


@dataclass(frozen=True)
class Slip:
    id: str               # S-N
    at: datetime          # when he said it
    who: str              # «диспетчер» or a session's name
    what: str             # what was done wrong, one phrase
    said: str             # his words, verbatim
    cost: str             # what it threatened or cost
    fix: str              # what was done so it does not repeat
    fix_kind: FixKind     # «word» is written honestly when nothing holds it
    repeat: str | None    # the earlier slip he pointed at again
    ref: str | None       # a related record: R-N, Q-N, T-N
    detail: str | None = None
    hold: Guarded | NoGuard | None = None   # marked later: a real restriction with its proof, or an honest «cannot»


SlipState = Literal["held", "cannot", "open", "broken"]
SLIP_STATES: Mapping[SlipState, str] = {"held": "ограничено", "cannot": "механически не ограничить",
                                        "open": "без ограничения", "broken": "охрана не сработала"}


def slip_states(slips: Sequence[Slip]) -> dict[str, SlipState]:
    """Held = something refuses by fact; broken = it was held and he pointed at the same thing again after that."""
    out: dict[str, SlipState] = {}
    for x in slips:
        if isinstance(x.hold, NoGuard):
            out[x.id] = "cannot"
        elif x.fix_kind == "guard" or isinstance(x.hold, Guarded):
            since = x.hold.at if isinstance(x.hold, Guarded) else x.at
            out[x.id] = "broken" if any(r.repeat == x.id and r.at >= since for r in slips) else "held"
        else:
            out[x.id] = "open"
    return out


@dataclass(frozen=True)
class RedPr:
    """What the shared watcher said about one open work at the last `ctl.py red`."""
    pr: int
    session: str | None           # whose it is, by the branch of the card's work folder; None = nobody's
    code: int                     # the watcher's exit code
    reason: str                   # its one-line reason
    since: datetime               # when this reason was first seen
    told: datetime | None = None


@dataclass(frozen=True)
class Red:
    at: datetime
    prs: tuple[RedPr, ...]


PageJudge = Literal["advisor", "user"]
PAGE_JUDGES: tuple[PageJudge, ...] = ("advisor", "user")


@dataclass(frozen=True)
class PageAccepted:
    """The page's look was accepted: by the interface advisor, or by the plain-user check. Bound to the template's hash."""
    at: datetime
    by: PageJudge
    verdict: str
    hash: str


@dataclass(frozen=True)
class Watcher:
    """A background watcher the dispatcher keeps running: a fresh dispatcher raises it again with `cmd`."""
    name: str
    cmd: str
    why: str


@dataclass(frozen=True)
class State:
    owner_asks: tuple[OwnerAsk, ...]
    decisions: tuple[Decision, ...]
    sessions: tuple[Session, ...]
    milestones: tuple[Milestone, ...]
    rulings: tuple[OwnerRuling, ...]
    checked: Check | None = None
    reconciled: Reconciliation | None = None
    owner_reconciled: tuple[OwnerReconciled, ...] = ()
    timing: Timing | None = None
    later: Later | None = None
    reports: tuple[Report, ...] = ()
    corrections: tuple[Correction, ...] = ()
    questions: tuple[Question, ...] = ()
    rounds: Rounds | None = None
    behind: Mapping[str, Behind] = MappingProxyType({})
    slips: tuple[Slip, ...] = ()
    watchers: tuple[Watcher, ...] = ()
    red: Red | None = None
    page_accepted: tuple[PageAccepted, ...] = ()
    board: tuple[BoardNote, ...] = ()
    dispatcher_logs: tuple[str, ...] = ()   # the dispatcher session's record files; a resumed session writes a new one
    tick: Tick | None = None                # the last hourly notice and whether the dispatcher took it
    stand_windows: tuple[StandWindow, ...] = ()
    full_runs: tuple[FullRun, ...] = ()
    owner_told: OwnerTold | None = None
    red_causes: tuple[RedCause, ...] = ()
    stand_waits: tuple[StandWait, ...] = ()
    priority: Priority | None = None
    runs: tuple[Run, ...] = ()
    nones: tuple[datetime, ...] = ()
    key_budget: KeyBudget | None = None   # times of «nothing to record» marks in a row; a mark with a record empties it
    tips: tuple[TipMove, ...] = ()        # the reference tip moved: counts from runs before it are stale
    work_stopped: datetime | None = None  # the last stop at the weekly cap: resuming needs his word recorded after it


@dataclass(frozen=True)
class Priority:
    """The owner's present priority: one ruling of his, shown at every task setting."""
    ruling: str
    at: datetime


@dataclass(frozen=True)
class Premise:
    """What a task stands on: a measurement or a reproduction, and where it can be seen."""
    text: str
    source: str     # «msg:ЧЧ:ММ», «path:/…» or «run:…», checked when the task was set
    advances: str   # how it brings the owner's priority closer
    tool: ToolKind | None = None
    unblocks: str | None = None   # a tool task beside running priority work: what of the priority it unblocks today


ToolKind = Literal["replay", "stand", "ledger"]
TOOL_KINDS: tuple[ToolKind, ...] = ("replay", "stand", "ledger")


# Red checks on a work: does the server fail on that path, or only the tests (the session's answer, by its message).
RedVerdict = Literal["server", "tests"]
RED_VERDICTS: tuple[RedVerdict, ...] = ("server", "tests")
# Why a session's stand task waits for its window over an hour: a closed set.
StandWhy = Literal["memory", "server", "owner_word"]
STAND_WHYS: tuple[StandWhy, ...] = ("memory", "server", "owner_word")


@dataclass(frozen=True)
class RedCause:
    pr: int
    verdict: RedVerdict
    msg: str      # the session's message it was taken from
    who: str
    at: datetime


@dataclass(frozen=True)
class TipMove:
    at: datetime
    tip: str
    why: str


@dataclass(frozen=True)
class KeyBudget:
    """The model key's budget as the provider last gave it; only these numbers are kept, never the key or its labels."""
    at: datetime
    limit: float | None       # dollars; None: no limit on the key
    remaining: float | None
    usage_daily: float
    reset: str | None         # how often the limit resets
    resets: tuple[str, ...]   # when each budget resets next


def _money(v: object, w: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ParseError(f"{w}: число, получено {v!r}")
    return float(v)


def key_budget(v: object, w: str = "key_budget") -> KeyBudget:
    d = _obj(v, w, {"at", "limit", "remaining", "usage_daily", "reset", "resets"})
    return KeyBudget(_time(d["at"], f"{w}.at"), None if d["limit"] is None else _money(d["limit"], f"{w}.limit"),
                     None if d["remaining"] is None else _money(d["remaining"], f"{w}.remaining"),
                     _money(d["usage_daily"], f"{w}.usage_daily"), None if d["reset"] is None else _str(d["reset"], f"{w}.reset"),
                     tuple(_str(x, f"{w}.resets") for x in _list(d["resets"], f"{w}.resets")))


@dataclass(frozen=True)
class RunCheck:
    """The dispatcher's ruling on a finding that came during a run: still valid (why) or stopped (why None)."""
    msg: str
    at: datetime
    why: str | None


@dataclass(frozen=True)
class RunEnd:
    at: datetime
    met: Literal["met", "unmet"] | None   # whether the run's condition held; None for a run without one or a stopped run
    msg: str | None                       # the session's message it rests on


@dataclass(frozen=True)
class Run:
    """A session's long run, recorded so a finding during it is ruled on, never let run on wrong code."""
    task: str
    session: str
    what: str
    commit: str
    at: datetime
    until: datetime
    condition: str | None
    checks: tuple[RunCheck, ...]
    end: RunEnd | None


@dataclass(frozen=True)
class StandWait:
    task: str
    why: StandWhy
    at: datetime
    ruling: str | None   # only with owner_word


@dataclass(frozen=True)
class FullRun:
    """Every check of a work passed on this head, with the full-suite label on: read from the code host."""
    pr: int
    sha: str
    at: datetime
    checks: int


# What a message to the owner may be; anything else in his chat is refused (R-407).
ToldKind = Literal["merged", "stopped", "new_ask", "answer", "silence", "slip", "done", "round", "risk"]
TOLD_KINDS: tuple[ToldKind, ...] = ("merged", "stopped", "new_ask", "answer", "silence", "slip", "done", "round", "risk")
# The fact each kind rests on, by field; a field appears only with its kind (None on marks made before S-56).
TOLD_FACT: Mapping[str, ToldKind] = {"ask": "new_ask", "slip": "slip", "pr": "merged", "stop": "stopped", "task": "done",
                                     "round": "round"}


@dataclass(frozen=True)
class Told:
    id: str
    at: datetime
    kind: ToldKind
    ask: str | None   # the request it opens; only with new_ask
    slip: str | None = None   # a message that should not have been sent, written down as this slip; only with slip
    pr: int | None = None     # the merged work; only with merged
    stop: str | None = None   # the session's stop message id, or "limit" for a stop at the weekly cap; only with stopped
    task: str | None = None   # the ordered task whose end it reports; only with done
    round: int | None = None  # the lot (by number) whose round results it carries; only with round


@dataclass(frozen=True)
class OwnerTold:
    since: datetime
    items: tuple[Told, ...]
    say_since: datetime | None = None   # from here a message counts only if checked before sending; else it is surplus
    allowed: tuple[Told, ...] = ()      # checked before sending; id is the message's print (size|opening words)


@dataclass(frozen=True)
class Replay:
    """The stop replayed without the stand: the pass folder it read and the line where it stopped."""
    dir: str
    line: str
    reached: str | None = None     # how far the run on saved pages got after the fix; None on windows from before the rule
    goal: str | None = None        # what the stand pass is for
    stand_only: str | None = None  # why the rest needs the stand: required when reached falls short of goal


@dataclass(frozen=True)
class NoReplay:
    why: str   # «повтором нельзя: …»


@dataclass(frozen=True)
class StandWindow:
    """A stand window the dispatcher gave: who, for what work, until when, and why a replay off the stand did not do."""
    at: datetime
    session: str
    work: str
    until: datetime
    proof: Replay | NoReplay
    seen: StandFacts | None = None   # None on windows before the rule
    closed: StandClosed | None = None   # windows with `seen` are closed with their passes saved whole


@dataclass(frozen=True)
class StandClosed:
    at: datetime
    passes: tuple[str, ...]   # pass folders, each holding the files of PASS_FILES
    none: str | None          # no pass in the window: why


PASS_FILES: tuple[str, ...] = ("profile.json", "answers.json")


STAND_FACTS: Mapping[str, str] = {"queue_empty": "очередь заявок пуста при выключенном клиенте",
                                  "replies_kept": "сохранение ответов модели включено",
                                  "job_filled": "запись вакансии на стенде заполнена из набора"}


@dataclass(frozen=True)
class StandFacts:
    """Night of 11 Dec: each one missing cost passes. How each was checked, in the dispatcher's words."""
    queue_empty: str
    replies_kept: str
    job_filled: str


# A session's non-blocking note (interaction model, variant Б): read by the dispatcher in a batch, not on arrival.
BoardKind = Literal["done", "finding", "round"]
BOARD_KINDS: tuple[BoardKind, ...] = ("done", "finding", "round")


@dataclass(frozen=True)
class TickClean:
    at: datetime


@dataclass(frozen=True)
class TickBypass:   # taken with something still unentered: the reason and the slip it was written to
    at: datetime
    why: str
    slip: str


ReadCmd = Literal["red", "behind"]   # their output is read before the hourly tick is taken
READ_CMDS: tuple[ReadCmd, ...] = get_args(ReadCmd)
READ_CODE = re.compile(r"[а-я]\d{3}")   # one letter and three digits, as ctl's read_code makes it


@dataclass(frozen=True)
class Tick:
    at: datetime
    accept: TickClean | TickBypass | None
    bypasses: tuple[PastBypass, ...] = ()   # the last week's bypasses, carried from tick to tick, oldest first
    clean_at: datetime | None = None        # the last clean acceptance, carried from tick to tick; a bypass is not one
    limit: TickLimit | None = None          # opened with the weekly limit at the owner's cap
    read: Mapping[ReadCmd, str] = MappingProxyType({})   # red/behind → the code their output printed in this tick


@dataclass(frozen=True)
class TickLimit:
    pct: int
    cap: int
    stopped: tuple[str, ...] | None         # the sessions stopped by the order; None: not recorded yet


@dataclass(frozen=True)
class PastBypass:
    at: datetime
    why: str
    slip: str
    n: int                    # how many records were left unentered
    left: tuple[str, ...]     # the records themselves; kept on the newest bypass only, to refuse a second one for them


TickKind = Literal["clean", "bypass"]
TICK_KINDS: tuple[TickKind, ...] = ("clean", "bypass")


def _tick(x: object) -> Tick:
    d = _obj(x, "tick", {"at"}, {"accept", "bypasses", "clean_at", "limit", "read"})
    acc: TickClean | TickBypass | None = None
    if "accept" in d:
        a = _obj(d["accept"], "tick.accept", {"kind", "at"}, {"why", "slip"})
        at = _time(a["at"], "tick.accept.at")
        match _lit(a["kind"], "tick.accept.kind", TICK_KINDS):
            case "clean":
                _obj(a, "tick.accept", {"kind", "at"})
                acc = TickClean(at)
            case "bypass":
                _obj(a, "tick.accept", {"kind", "at", "why", "slip"})
                acc = TickBypass(at, _str(a["why"], "tick.accept.why"), _id(a["slip"], "tick.accept.slip", SLIP_ID))
    past = []
    for k, b in enumerate(_list(d.get("bypasses", []), "tick.bypasses")):
        w = f"tick.bypasses[{k}]"
        bd = _obj(b, w, {"at", "why", "slip", "n"}, {"left"})
        n = bd["n"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise ParseError(f"{w}.n: целое больше нуля")
        past.append(PastBypass(_time(bd["at"], f"{w}.at"), _str(bd["why"], f"{w}.why"), _id(bd["slip"], f"{w}.slip", SLIP_ID),
                               n, tuple(_str(x, f"{w}.left") for x in _list(bd.get("left", []), f"{w}.left"))))
    clean = _time(d["clean_at"], "tick.clean_at") if "clean_at" in d else acc.at if isinstance(acc, TickClean) else None
    lim = None
    if "limit" in d:
        ld = _obj(d["limit"], "tick.limit", {"pct", "cap"}, {"stopped"})
        stopped = tuple(_str(x, "tick.limit.stopped") for x in _list(ld["stopped"], "tick.limit.stopped")) \
            if "stopped" in ld else None
        if stopped == ():
            raise ParseError("tick.limit.stopped: хотя бы одна сессия")
        lim = TickLimit(_int(ld["pct"], "tick.limit.pct"), _int(ld["cap"], "tick.limit.cap", 1), stopped)
    if acc is not None and lim is not None and lim.stopped is None:
        raise ParseError("tick: принят, а остановленные по пределу сессии не записаны")
    rd = _obj(d.get("read", {}), "tick.read", set(), set(READ_CMDS))
    return Tick(_time(d["at"], "tick.at"), acc, tuple(past), clean, lim,
                MappingProxyType({_lit(k, "tick.read", READ_CMDS): _id(v, f"tick.read.{k}", READ_CODE) for k, v in rd.items()}))


@dataclass(frozen=True)
class BoardNote:
    id: str
    at: datetime
    session: str
    kind: BoardKind
    task: str | None
    text: str
    read: datetime | None


def _board_note(x: object, w: str) -> BoardNote:
    d = _obj(x, w, {"id", "at", "session", "kind", "text"}, {"task", "read"})
    return BoardNote(_str(d["id"], f"{w}.id"), _time(d["at"], f"{w}.at"), _str(d["session"], f"{w}.session"),
                     _lit(d["kind"], f"{w}.kind", BOARD_KINDS), _id(d["task"], f"{w}.task", TASK_ID) if "task" in d else None,
                     _str(d["text"], f"{w}.text"), _time(d["read"], f"{w}.read") if "read" in d else None)


# ---------- parsers ----------

def _wait(v: object, w: str) -> Wait:
    d = _obj(v, w, {"on", "why", "since", "mode"})
    return Wait(_target(d["on"], f"{w}.on"), _str(d["why"], f"{w}.why"), _time(d["since"], f"{w}.since"),
                _lit(d["mode"], f"{w}.mode", WAIT_MODES))


def _session(name: str, v: object, w: str) -> Session:
    d = _obj(v, w, {"about", "where", "todo", "waits", "updated"}, {"spec", "worktree", "no_code"})
    if "worktree" in d and "no_code" in d:
        raise ParseError(f"{w}: либо рабочая папка, либо «кода нет»")
    code = (Worktree(_str(d["worktree"], f"{w}.worktree")) if "worktree" in d else
            NoCode(_str(d["no_code"], f"{w}.no_code")) if "no_code" in d else None)
    waits = tuple(_wait(x, f"{w}.waits[{i}]") for i, x in enumerate(_list(d["waits"], f"{w}.waits")))
    if len({x.on for x in waits}) != len(waits):
        raise ParseError(f"{w}.waits: одна цель дважды")
    return Session(_str(name, f"{w} (имя)"), _str(d["about"], f"{w}.about"), _str(d["where"], f"{w}.where"),
                   _opt_str(d, "spec", w),
                   tuple(_str(x, f"{w}.todo[{i}]") for i, x in enumerate(_list(d["todo"], f"{w}.todo"))),
                   waits, _time(d["updated"], f"{w}.updated"), code)


def _ask(v: object, w: str) -> OwnerAsk:
    d = _obj(v, w, {"id", "what", "from", "since", "action", "state"},
             {"blocks", "closed", "reply", "paste_to", "minutes", "answer", "confirmed", "urgency", "if_not", "advice",
              "observed", "caveat"})
    state = _lit(d["state"], f"{w}.state", ("open", "done"))
    if state == "done":
        if "closed" not in d:
            raise ParseError(f"{w}: у закрытого пункта нужно поле closed")
        status: AskOpen | AskDone = AskDone(_time(d["closed"], f"{w}.closed"), _opt_str(d, "answer", w))
    else:
        if "closed" in d or "answer" in d:
            raise ParseError(f"{w}: closed и answer бывают только у state=done")
        status = AskOpen()
    return OwnerAsk(_str(d["id"], f"{w}.id"), _str(d["what"], f"{w}.what"), _str(d["from"], f"{w}.from"),
                    _time(d["since"], f"{w}.since"), _str(d["action"], f"{w}.action"), _opt_str(d, "blocks", w),
                    status, _opt_str(d, "reply", w), _opt_str(d, "paste_to", w),
                    _int(d["minutes"], f"{w}.minutes", 1) if "minutes" in d else None,
                    _time(d["confirmed"], f"{w}.confirmed") if "confirmed" in d else None,
                    _urgency(d, w), _opt_str(d, "if_not", w), _opt_str(d, "advice", w), observed=observed(d, w))


def observed(d: Mapping[str, object], w: str) -> Literal["live", "none"] | Partial | None:
    if "observed" not in d:
        if "caveat" in d:
            raise ParseError(f"{w}: caveat бывает только с observed")
        return None
    o = _lit(d["observed"], f"{w}.observed", OBSERVED_KEYS)
    if o in ("live", "none"):
        if "caveat" in d:
            raise ParseError(f"{w}: оговорка бывает только у «{OBSERVED['stand']}» и «{OBSERVED['code']}»")
        return o
    if "caveat" not in d:
        raise ParseError(f"{w}: «{OBSERVED[o]}» — нужна оговорка: чем это место совпадает с настоящей программой или что не проверено")
    return Partial(o, _str(d["caveat"], f"{w}.caveat"))


def _urgency(d: Mapping[str, object], w: str) -> Urgency:
    u = _lit(d["urgency"], f"{w}.urgency", URGENCIES) if "urgency" in d else "blocking"
    if u == "whenever" and not ("if_not" in d and "advice" in d):
        raise ParseError(f"{w}: несрочному запросу нужны «что будет, если не решать» и рекомендация диспетчера")
    return u


def _decision(v: object, w: str) -> Decision:
    d = _obj(v, w, {"id", "what", "why", "at", "undo"}, {"undo_how", "session", "area", "by", "superseded_by", "answers", "can_stop_work", "withdrawn", "until", "detail", "pr", "page_meaning",
                                                    "last_good", "local_run", "covers"})
    if "can_stop_work" in d and d["can_stop_work"] != "no":   # one that can is the owner's to take: recorded as a request
        raise ParseError(f"{w}: решение, которое может остановить работу, диспетчер сам не принимает")
    if _lit(d["undo"], f"{w}.undo", ("yes", "no")) == "yes":
        u: Undoable | Final = Undoable(_opt_str(d, "undo_how", w))
    else:
        if "undo_how" in d:
            raise ParseError(f"{w}: undo_how бывает только при undo=yes")
        u = Final()
    if "covers" in d and (d.get("area") == "product" or "pr" in d or "page_meaning" in d):
        raise ParseError(f"{w}: решение на день не бывает о продукте или слиянии")
    return Decision(_id(d["id"], f"{w}.id", DECISION_ID), _str(d["what"], f"{w}.what"), _str(d["why"], f"{w}.why"),
                    _time(d["at"], f"{w}.at"), u, _opt_str(d, "session", w), _area(d, w),
                    _opt_str(d, "by", w), _opt_str(d, "superseded_by", w),
                    _answers(d["answers"], f"{w}.answers") if "answers" in d else None, None,
                    *_ending(d, w), pr=_int(d["pr"], f"{w}.pr", 1) if "pr" in d else None,
                    page=page_meaning(d["page_meaning"], f"{w}.page_meaning", _time(d["at"], f"{w}.at")) if "page_meaning" in d else None,
                    covers=_lit(d["covers"], f"{w}.covers", ("day",)) if "covers" in d else None)


def page_meaning(v: object, w: str, at: datetime) -> Literal["no"] | PageOwner:
    if v == "no":
        return "no"
    d = _obj(v, w, {"owner", "why"}, {"structural", "reproduced"})
    owner = _lit(d["owner"], f"{w}.owner", PAGE_ANSWERERS)
    if (owner == "code") != ("structural" in d):
        raise ParseError(f"{w}: при ответчике code нужны --structural-only «какие структурные факты, без положения, порядка "
                         "и порогов»; у model и route их нет")
    seen = _opt_str(d, "reproduced", w)
    if (seen is None and at >= REPRODUCED_SINCE) or (seen is not None and not seen.strip()):
        raise ParseError(f"{w}: о смысле страницы нужно --reproduced «{REPRODUCED}где и что видели» — "
                         "сначала воспроизведи причину на сохранённом шаге")
    return PageOwner(owner, _str(d["why"], f"{w}.why"), _opt_str(d, "structural", w), seen)


def _ending(d: Mapping[str, object], w: str) -> tuple[str | None, datetime | None]:
    """withdrawn and until; replaced and withdrawn at once is no state at all."""
    if "superseded_by" in d and "withdrawn" in d:
        raise ParseError(f"{w}: и заменено, и снято без замены — только одно")
    return _opt_str(d, "withdrawn", w), _time(d["until"], f"{w}.until") if "until" in d else None


def _ruling(v: object, w: str) -> OwnerRuling:
    d = _obj(v, w, {"id", "at", "text"}, {"session", "area", "superseded_by", "withdrawn", "until", "detail", "about"})
    return OwnerRuling(_id(d["id"], f"{w}.id", RULING_ID), _time(d["at"], f"{w}.at"), _str(d["text"], f"{w}.text"),
                       _opt_str(d, "session", w), _area(d, w), _opt_str(d, "superseded_by", w), None, *_ending(d, w),
                       _opt_str(d, "about", w))


def _id(v: object, w: str, shape: re.Pattern[str]) -> str:
    s = _str(v, w)
    if not shape.fullmatch(s):
        raise ParseError(f"{w}: id вида {shape.pattern[:2]}число, получено {s!r} (ctl.py forget убирает ошибочную запись)")
    return s


def _area(d: Mapping[str, object], w: str) -> Area | None:
    if "area" not in d:
        return None
    for k in AREAS:
        if k == d["area"]:
            return k
    raise ParseError(f"{w}.area: допустимо {list(AREAS)}, получено {d['area']!r}")


def _milestone(v: object, w: str) -> Milestone:
    d = _obj(v, w, {"id", "at", "session", "text"}, {"detail", "superseded_by", "withdrawn", "until"})
    return Milestone(_id(d["id"], f"{w}.id", MILESTONE_ID), _time(d["at"], f"{w}.at"), _str(d["session"], f"{w}.session"),
                     _str(d["text"], f"{w}.text"), None, _opt_str(d, "superseded_by", w), *_ending(d, w))


def _detailed[T: (OwnerAsk, Decision, OwnerRuling, Milestone, Task, Slip)](f: Callable[[object, str], T]) -> Callable[[object, str], T]:
    """Any record may carry «detail»: the dispatcher's own reasons and history, read only by it."""
    def g(v: object, w: str) -> T:
        if isinstance(v, dict) and "detail" in v:
            d = dict(cast(dict[str, object], v))
            text = _str(d.pop("detail"), f"{w}.detail")
            return replace(f(d, w), detail=text)
        return f(v, w)
    return g


SECTIONS = ("owner_asks", "decisions", "sessions", "milestones", "rulings")


def parse_state(raw: object) -> State:
    d = _obj(raw, "state", {"version", *SECTIONS}, {"checked", "reconciled", "owner_reconciled", "timing", "later", "reports", "corrections", "questions", "rounds", "behind", "slips", "watchers", "red", "page_accepted", "board", "dispatcher_logs", "tick", "stand_windows", "full_runs", "owner_told", "red_causes", "stand_waits", "priority", "runs", "nones", "key_budget", "tips", "work_stopped"})
    if d["version"] != VERSION:
        raise ParseError(f"state.version: ожидалась {VERSION}")
    sess = d["sessions"]
    if not isinstance(sess, dict):
        raise ParseError("sessions: ожидался объект {имя: карточка}")

    def items[T](key: str, f: Callable[[object, str], T]) -> tuple[T, ...]:
        return tuple(f(x, f"{key}[{i}]") for i, x in enumerate(_list(d[key], key)))

    st = State(items("owner_asks", _detailed(_ask)), items("decisions", _detailed(_decision)),
               tuple(_session(k, v, f"sessions.{k}") for k, v in cast(dict[str, object], sess).items()),
               items("milestones", _detailed(_milestone)), items("rulings", _detailed(_ruling)),
               _check(d["checked"]) if "checked" in d else None,
               _reconciliation(d["reconciled"]) if "reconciled" in d else None,
               _owner_reconciled(d["owner_reconciled"]) if "owner_reconciled" in d else (),
               _timing(d["timing"]) if "timing" in d else None,
               _later(d["later"]) if "later" in d else None,
               tuple(_report(x, f"reports[{n}]") for n, x in enumerate(_list(d["reports"], "reports")))
               if "reports" in d else (),
               tuple(_correction(x, f"corrections[{n}]") for n, x in enumerate(_list(d["corrections"], "corrections")))
               if "corrections" in d else (),
               tuple(_question(x, f"questions[{n}]") for n, x in enumerate(_list(d["questions"], "questions")))
               if "questions" in d else (),
               _rounds(d["rounds"]) if "rounds" in d else None,
               _behind(d["behind"]) if "behind" in d else MappingProxyType({}),
               tuple(_detailed(_slip)(x, f"slips[{n}]") for n, x in enumerate(_list(d["slips"], "slips")))
               if "slips" in d else (),
               tuple(Watcher(_str(w["name"], f"watchers[{n}].name"), _str(w["cmd"], f"watchers[{n}].cmd"),
                             _str(w["why"], f"watchers[{n}].why"))
                     for n, x in enumerate(_list(d["watchers"], "watchers"))
                     for w in [_obj(x, f"watchers[{n}]", {"name", "cmd", "why"})])
               if "watchers" in d else (),
               _red(d["red"]) if "red" in d else None,
               tuple(PageAccepted(_time(p["at"], f"{w}.at"), _lit(p["by"], f"{w}.by", PAGE_JUDGES), _str(p["verdict"], f"{w}.verdict"),
                                  _str(p["hash"], f"{w}.hash"))
                     for n, x in enumerate(_list(d["page_accepted"], "page_accepted"))
                     for w in [f"page_accepted[{n}]"] for p in [_obj(x, w, {"at", "by", "verdict", "hash"})])
               if "page_accepted" in d else (),
               tuple(_board_note(x, f"board[{n}]") for n, x in enumerate(_list(d["board"], "board"))) if "board" in d else (),
               tuple(_str(x, f"dispatcher_logs[{n}]") for n, x in enumerate(_list(d["dispatcher_logs"], "dispatcher_logs")))
               if "dispatcher_logs" in d else (),
               _tick(d["tick"]) if "tick" in d else None,
               items("stand_windows", _stand_window) if "stand_windows" in d else (),
               items("full_runs", _full_run) if "full_runs" in d else (),
               _owner_told(d["owner_told"]) if "owner_told" in d else None,
               items("red_causes", _red_cause) if "red_causes" in d else (),
               items("stand_waits", _stand_wait) if "stand_waits" in d else (),
               Priority(_id(p["ruling"], "priority.ruling", RULING_ID), _time(p["at"], "priority.at"))
               if "priority" in d and (p := _obj(d["priority"], "priority", {"ruling", "at"})) else None,
               items("runs", _run) if "runs" in d else (),
               tuple(_time(x, "nones") for x in _list(d["nones"], "nones")) if "nones" in d else (),
               key_budget(d["key_budget"]) if "key_budget" in d else None,
               tuple(TipMove(_time(t["at"], "tips.at"), _str(t["tip"], "tips.tip"), _str(t["why"], "tips.why"))
                     for t in (_obj(x, "tips", {"at", "tip", "why"}) for x in _list(d["tips"], "tips"))) if "tips" in d else (),
               _time(d["work_stopped"], "work_stopped") if "work_stopped" in d else None)
    _unique(list(st.dispatcher_logs), "dispatcher_logs")
    _unique([b.id for b in st.board], "board.id")
    _unique([w.name for w in st.watchers], "watchers.name")
    ids = [x.id for x in st.slips]
    _unique(ids, "slips.id")
    for x in st.slips:
        if x.repeat is not None and (x.repeat not in ids or x.repeat == x.id):
            raise ParseError(f"slips.{x.id}: повтор промаха {x.repeat}, которого нет")
    for o in st.owner_reconciled:
        if o.slip is not None and o.slip not in ids:
            raise ParseError(f"owner_reconciled: сообщение отмечено промахом {o.slip}, которого нет")
    _unique([a.id for a in st.owner_asks], "owner_asks.id")
    _unique([x.id for x in st.decisions], "decisions.id")
    _unique([f"{x.at.astimezone():%Y-%m-%d}" for x in st.decisions if x.covers == "day" and x.superseded_by is None and x.withdrawn is None],
            "decisions.covers")
    _unique([x.id for x in st.rulings], "rulings.id")
    _check_links(st)
    _unique([r.id for r in st.reports], "reports.id")
    _merges_approved(st)
    return st


def _check(v: object) -> Check:
    c = _obj(v, "checked", {"at", "next_by"})
    ck = Check(_time(c["at"], "checked.at"), _time(c["next_by"], "checked.next_by"))
    if ck.next_by <= ck.at:
        raise ParseError("checked: следующая проверка должна быть позже этой")
    return ck


def _reconciliation(v: object) -> Reconciliation:
    r = _obj(v, "reconciled", {"since", "items"})

    def item(x: object, w: str) -> Reconciled:
        i = _obj(x, w, {"id", "at", "to", "summary"}, {"decision", "changed", "why", "slip"})
        if "slip" in i:
            _id(i["slip"], f"{w}.slip", SLIP_ID)
        if "changed" in i:
            _time(i["changed"], f"{w}.changed")
        if "why" in i:
            _str(i["why"], f"{w}.why")
        return Reconciled(_str(i["id"], f"{w}.id"), _time(i["at"], f"{w}.at"), _str(i["to"], f"{w}.to"),
                          i["summary"] if isinstance(i["summary"], str) else _str(i["summary"], f"{w}.summary"),
                          _opt_str(i, "decision", w))
    items = tuple(item(x, f"reconciled.items[{n}]") for n, x in enumerate(_list(r["items"], "reconciled.items")))
    _unique([x.id for x in items], "reconciled.items.id")
    return Reconciliation(_time(r["since"], "reconciled.since"), items)


HANDLED_REFS: tuple[Literal["ask", "ruling", "decision"], ...] = ("ask", "ruling", "decision")


def _handled(v: object, w: str) -> HandledAs | NothingToRecord:
    if not isinstance(v, dict):
        raise ParseError(f"{w}: ожидался объект")
    kind = cast(dict[str, object], v).get("kind")
    for k in HANDLED_REFS:
        if k == kind:
            return HandledAs(k, _str(_obj(v, w, {"kind", "ref"})["ref"], f"{w}.ref"))
    if kind != "none":
        raise ParseError(f"{w}.kind: допустимо {[*HANDLED_REFS, 'none']}, получено {kind!r}")
    _obj(v, w, {"kind"})
    return NothingToRecord()


def _owner_reconciled(v: object) -> tuple[OwnerReconciled, ...]:
    r = _obj(v, "owner_reconciled", {"items"})

    def item(x: object, w: str) -> OwnerReconciled:
        i = _obj(x, w, {"id", "at", "head", "handled"}, {"slip", "no_slip"})
        if "slip" in i and "no_slip" in i:
            raise ParseError(f"{w}: и промах, и «не промах» сразу")
        return OwnerReconciled(_str(i["id"], f"{w}.id"), _time(i["at"], f"{w}.at"), _str(i["head"], f"{w}.head"),
                               _handled(i["handled"], f"{w}.handled"),
                               _id(i["slip"], f"{w}.slip", SLIP_ID) if "slip" in i else None,
                               _str(i["no_slip"], f"{w}.no_slip") if "no_slip" in i else None)
    items = tuple(item(x, f"owner_reconciled.items[{n}]")
                  for n, x in enumerate(_list(r["items"], "owner_reconciled.items")))
    _unique([x.id for x in items], "owner_reconciled.items.id")
    return items


def _phase(d: Mapping[str, object], w: str) -> Waiting | Running | Finished | Cut:
    started = _time(d["started"], f"{w}.started") if "started" in d else None
    ended = _time(d["ended"], f"{w}.ended") if "ended" in d else None
    if started and ended and ended < started:
        raise ParseError(f"{w}: конец раньше начала")
    if "cut" in d:
        if ended is None:
            raise ParseError(f"{w}: сорванной задаче нужно время конца")
        return Cut(started, ended, _str(d["cut"], f"{w}.cut"))
    if ended is not None:
        if started is None:
            raise ParseError(f"{w}: у законченной задачи нет начала")
        return Finished(started, ended)
    return Running(started) if started else Waiting()


def _task(v: object, w: str) -> Task:
    d = _obj(v, w, {"id", "session", "what", "asked", "estimate", "more"}, {"started", "ended", "cut", "cause", "slow", "answers", "accepted", "checkins", "steps", "sids", "order", "premise", "the_fix", "side", "waited"})
    e = d["estimate"]
    if isinstance(e, dict) and "none" in e:
        est: Estimated | NotAsked = NotAsked(_str(_obj(e, f"{w}.estimate", {"none"})["none"], f"{w}.estimate.none"))
    else:
        o = _obj(e, f"{w}.estimate", {"minutes", "basis"})
        est = Estimated(_int(o["minutes"], f"{w}.estimate.minutes", 1), _str(o["basis"], f"{w}.estimate.basis"))

    def more(x: object, mw: str) -> More:
        m = _obj(x, mw, {"at", "minutes", "why"}, {"order"})
        return More(_time(m["at"], f"{mw}.at"), _int(m["minutes"], f"{mw}.minutes", 1), _str(m["why"], f"{mw}.why"),
                    _more_order(m["order"], f"{mw}.order") if "order" in m else None)
    phase = _phase(d, w)
    mores = tuple(more(x, f"{w}.more[{i}]") for i, x in enumerate(_list(d["more"], f"{w}.more")))
    if mores and isinstance(est, NotAsked):
        raise ParseError(f"{w}: новая оценка у задачи без оценки")
    return Task(_id(d["id"], f"{w}.id", TASK_ID), _str(d["session"], f"{w}.session"), _str(d["what"], f"{w}.what"),
                _time(d["asked"], f"{w}.asked"), est, phase, mores, _opt_str(d, "cause", w),
                slow=_slow(d["slow"], f"{w}.slow") if "slow" in d else None,
                answers=_answers(d["answers"], f"{w}.answers") if "answers" in d else None,
                accepted=_accepted(d["accepted"], f"{w}.accepted") if "accepted" in d else None,
                checkins=tuple(_checkin(x, f"{w}.checkins[{k}]") for k, x in enumerate(_list(d["checkins"], f"{w}.checkins")))
                if "checkins" in d else (),
                steps=tuple(_step(x, f"{w}.steps[{k}]") for k, x in enumerate(_list(d["steps"], f"{w}.steps")))
                if "steps" in d else (),
                sids=tuple(_str(x, f"{w}.sids") for x in _list(d["sids"], f"{w}.sids")) if "sids" in d else (),
                order=_task_order(d["order"], f"{w}.order") if "order" in d else None,
                premise=_premise(d["premise"], f"{w}.premise") if "premise" in d else None,
                the_fix=_opt_str(d, "the_fix", w), waited=_waited(d["waited"], f"{w}.waited", phase) if "waited" in d else ())


def _waited(v: object, w: str, phase: Waiting | Running | Finished | Cut) -> tuple[Waited, ...]:
    def one(x: object, xw: str) -> Waited:
        o = _obj(x, xw, {"on", "start"}, {"end"})
        return Waited(_lit(o["on"], f"{xw}.on", tuple(WAITED_ON)), _time(o["start"], f"{xw}.start"),
                      _time(o["end"], f"{xw}.end") if "end" in o else None)
    out = tuple(one(x, f"{w}[{k}]") for k, x in enumerate(_list(v, w)))
    last = phase.started if not isinstance(phase, Waiting) else None
    for k, x in enumerate(out):
        if last is None or x.start < last or (x.end is not None and x.end < x.start):
            raise ParseError(f"{w}[{k}]: ожидание вне задачи или поверх предыдущего")
        if x.end is None and (k != len(out) - 1 or not isinstance(phase, Running)):
            raise ParseError(f"{w}[{k}]: незаконченным бывает только последнее ожидание идущей задачи")
        last = x.end or x.start
    if isinstance(phase, Finished | Cut) and last is not None and last > phase.ended:
        raise ParseError(f"{w}: ожидание кончилось позже задачи")
    return out


def _past(v: object, w: str) -> Past:
    d = _obj(v, w, {"at", "session", "what", "estimate", "fact"}, {"minutes", "cause"})
    m = None
    if "minutes" in d:
        o = _obj(d["minutes"], f"{w}.minutes", {"estimate", "fact"})
        m = (_int(o["estimate"], f"{w}.minutes.estimate", 1), _int(o["fact"], f"{w}.minutes.fact", 0))
    return Past(_time(d["at"], f"{w}.at"), _str(d["session"], f"{w}.session"), _str(d["what"], f"{w}.what"),
                _str(d["estimate"], f"{w}.estimate"), _str(d["fact"], f"{w}.fact"), m, _opt_str(d, "cause", w))


def _premise(v: object, w: str) -> Premise:
    d = _obj(v, w, {"text", "source", "advances"}, {"tool", "unblocks"})
    return Premise(_str(d["text"], f"{w}.text"), _str(d["source"], f"{w}.source"), _str(d["advances"], f"{w}.advances"),
                   _lit(d["tool"], f"{w}.tool", TOOL_KINDS) if "tool" in d else None, _opt_str(d, "unblocks", w))


def _one_of(v: object, w: str, a: str, b: str) -> tuple[str, str]:
    o = _obj(v, w, set(), {a, b})
    if len(o) != 1:
        raise ParseError(f"{w}: нужно ровно одно из {a}, {b}")
    (k, x), = o.items()
    return k, _str(x, f"{w}.{k}")


def _task_order(v: object, w: str) -> Ordered | StepOf | Own:
    if v == "own":
        return Own()
    k, x = _one_of(v, w, "ruling", "step_of")
    return Ordered(_id(x, f"{w}.ruling", RULING_ID)) if k == "ruling" else StepOf(_id(x, f"{w}.step_of", TASK_ID))


def _more_order(v: object, w: str) -> Ordered | TimeOnly:
    k, x = _one_of(v, w, "ruling", "time_only")
    return Ordered(_id(x, f"{w}.ruling", RULING_ID)) if k == "ruling" else TimeOnly(x)


def _checkin(v: object, w: str) -> Checkin:
    c = _obj(v, w, {"at", "step", "msg", "answers"})
    return Checkin(_time(c["at"], f"{w}.at"), _int(c["step"], f"{w}.step", 1), _str(c["msg"], f"{w}.msg"),
                   _answers(c["answers"], f"{w}.answers"))


def _step(v: object, w: str) -> Step:
    st = _obj(v, w, {"what", "minutes"}, {"done"})
    return Step(_str(st["what"], f"{w}.what"), _int(st["minutes"], f"{w}.minutes", 1),
                _time(st["done"], f"{w}.done") if "done" in st else None)


def _answers(v: object, w: str) -> tuple[Answer, ...]:
    def one(x: object, aw: str) -> Answer:
        a = _obj(x, aw, {"q"}, {"text", "na"})
        if ("text" in a) == ("na" in a):
            raise ParseError(f"{aw}: либо ответ, либо «не применимо, потому что…»")
        return Answer(_id(a["q"], f"{aw}.q", QUESTION_ID), _opt_str(a, "text", aw), _opt_str(a, "na", aw))
    return tuple(one(x, f"{w}[{k}]") for k, x in enumerate(_list(v, w)))


def _accepted(v: object, w: str) -> Accepted:
    a = _obj(v, w, {"at", "answers"}, {"stale", "feature", "user_check"})
    uc = None
    if "user_check" in a:
        u = _obj(a["user_check"], f"{w}.user_check", {"verdict", "at", "review_at"}, {"review_from"})
        uc = UserCheck(_lit(u["verdict"], f"{w}.user_check.verdict", VERDICTS), _time(u["at"], f"{w}.user_check.at"),
                       _time(u["review_at"], f"{w}.user_check.review_at"), _opt_str(u, "review_from", f"{w}.user_check"))
        if uc.at >= uc.review_at:
            raise ParseError(f"{w}.user_check: проверка глазами пользователя после ревью или слияния")
    feature = _opt_str(a, "feature", w)
    return Accepted(_time(a["at"], f"{w}.at"), _answers(a["answers"], f"{w}.answers"), _opt_str(a, "stale", w),
                    feature, uc)


def _slow(v: object, w: str) -> SlowNamed | SlowNotAsked:
    if isinstance(v, dict) and "none" in v:
        return SlowNotAsked(_str(_obj(v, w, {"none"})["none"], f"{w}.none"))
    return SlowNamed(_str(_obj(v, w, {"named"})["named"], f"{w}.named"))


def _timing(v: object) -> Timing:
    d = _obj(v, "timing", {"since", "threshold", "tasks", "causes", "measures", "marks"}, {"reviews", "closed", "past", "review_hours", "split_minutes", "checkin_every"})
    th = d["threshold"]
    if isinstance(th, bool) or not isinstance(th, (int, float)) or not 0 < th < 1:
        raise ParseError("timing.threshold: доля оценки, больше 0 и меньше 1")

    def items[T](key: str, f: Callable[[object, str], T]) -> tuple[T, ...]:
        return tuple(f(x, f"timing.{key}[{i}]") for i, x in enumerate(_list(d[key], f"timing.{key}")))

    def cause(x: object, w: str) -> Cause:
        c = _obj(x, w, {"id", "session", "text", "times", "last"})
        return Cause(_id(c["id"], f"{w}.id", CAUSE_ID), _str(c["session"], f"{w}.session"), _str(c["text"], f"{w}.text"),
                     _int(c["times"], f"{w}.times", 1), _time(c["last"], f"{w}.last"))

    def measure(x: object, w: str) -> Measure:
        m = _obj(x, w, {"session", "work", "measure"})
        return Measure(_str(m["session"], f"{w}.session"), _str(m["work"], f"{w}.work"),
                       _str(m["measure"], f"{w}.measure"))

    def mark(x: object, w: str) -> Mark:
        m = _obj(x, w, {"id", "at", "kind", "who", "summary"}, {"task", "proto", "decision", "why"})
        if "why" in m:
            _str(m["why"], f"{w}.why")
        if "decision" in m and "task" in m:
            raise ParseError(f"{w}: решение — только у сообщения без задачи")
        return Mark(_str(m["id"], f"{w}.id"), _time(m["at"], f"{w}.at"), _lit(m["kind"], f"{w}.kind", ("sent", "heard")),
                    _str(m["who"], f"{w}.who"), m["summary"] if isinstance(m["summary"], str) else "",
                    _id(m["task"], f"{w}.task", TASK_ID) if "task" in m else None,
                    _lit(m["proto"], f"{w}.proto", PROTO_KEYS) if "proto" in m else None,
                    _id(m["decision"], f"{w}.decision", DECISION_ID) if "decision" in m else None)

    def closed(x: object, w: str) -> Closed:
        c = _obj(x, w, {"log", "at", "until", "why", "items"})
        raw = c["items"]
        if not isinstance(raw, list) or not raw:
            raise ParseError(f"{w}.items: непустой список сообщений")
        got = Closed(_str(c["log"], f"{w}.log"), _time(c["at"], f"{w}.at"), _time(c["until"], f"{w}.until"),
                     _str(c["why"], f"{w}.why"), tuple(mark(m, f"{w}.items[{n}]") for n, m in enumerate(cast("list[object]", raw))))
        if any(m.at > got.until or m.task or m.decision or m.proto for m in got.items):
            raise ParseError(f"{w}.items: закрываются только сообщения без отметок и до остановки")
        return got

    def review(x: object, w: str) -> Review:
        r = _obj(x, w, {"at", "session", "found", "taken"}, {"decision", "detail"})
        return Review(_time(r["at"], f"{w}.at"), _str(r["session"], f"{w}.session"), _str(r["found"], f"{w}.found"),
                      _int(r["taken"], f"{w}.taken"),
                      _id(r["decision"], f"{w}.decision", DECISION_ID) if "decision" in r else None,
                      _opt_str(r, "detail", w))
    t = Timing(_time(d["since"], "timing.since"), float(th), items("tasks", _detailed(_task)), items("causes", cause),
               items("measures", measure), items("marks", mark),
               items("reviews", review) if "reviews" in d else (),
               items("closed", closed) if "closed" in d else (),
               items("past", _past) if "past" in d else (),
               timedelta(hours=_int(d["review_hours"], "timing.review_hours", 1)) if "review_hours" in d
               else timedelta(hours=24),
               timedelta(minutes=_int(d["split_minutes"], "timing.split_minutes", 1)) if "split_minutes" in d
               else timedelta(minutes=45),
               _int(d["checkin_every"], "timing.checkin_every", 1) if "checkin_every" in d else 2)
    _unique([x.id for x in t.tasks], "timing.tasks.id")
    _unique([x.id for x in t.causes], "timing.causes.id")
    _unique([x.id for x in t.marks], "timing.marks.id")
    _unique([x.log for x in t.closed], "timing.closed.log")
    _unique([f"{x.session}/{x.work}" for x in t.measures], "timing.measures")
    ids = {x.id for x in t.tasks}
    for m in t.marks:
        if m.task is not None and m.task not in ids:
            raise ParseError(f"timing.marks: сообщение привязано к задаче {m.task}, которой нет")
    return t


def _check_links(st: State) -> None:
    names = {s.name for s in st.sessions}
    open_asks = {a.id for a in st.owner_asks if isinstance(a.status, AskOpen)}
    for s in st.sessions:
        for wt in s.waits:
            match wt.on:
                case OnSession(name) if name not in names or name == s.name:
                    raise ParseError(f"sessions.{s.name}: ждёт сессию {name!r}, которой нет (или себя)")
                case OnOwner(ask) if ask not in open_asks:
                    raise ParseError(f"sessions.{s.name}: ждёт пункт {ask!r}, открытого пункта с таким id нет")
                case _:
                    pass


def empty_state() -> dict[str, object]:
    return {"version": VERSION, "owner_asks": [], "decisions": [], "sessions": {}, "milestones": [], "rulings": []}


def _later(v: object) -> Later:
    d = _obj(v, "later", {"items", "happened"}, {"hours", "pause"})
    whens = WHEN_KEYS

    def item(x: object, w: str) -> Deferred:
        i = _obj(x, w, {"id", "at", "what", "who", "when", "text", "notes"}, {"closed", "dropped", "detail", "moved"})
        notes = tuple(StillWaits(_time(_obj(n, f"{w}.notes[{k}]", {"at", "why"})["at"], f"{w}.notes[{k}].at"),
                                 _str(cast(dict[str, object], n)["why"], f"{w}.notes[{k}].why"))
                      for k, n in enumerate(_list(i["notes"], f"{w}.notes")))
        if "dropped" in i and "closed" not in i:
            raise ParseError(f"{w}: снятой записи нужно время закрытия")
        closed = DeferClosed(_time(i["closed"], f"{w}.closed"), _opt_str(i, "dropped", w)) if "closed" in i else None
        when = _lit(i["when"], f"{w}.when", whens)
        text = _str(i["text"], f"{w}.text")
        if when == "date":
            try:
                datetime.fromisoformat(text)
            except ValueError:
                raise ParseError(f"{w}.text: для условия «дата» нужна дата ISO, получено {text!r}") from None
        return Deferred(_id(i["id"], f"{w}.id", WAIT_ID), _time(i["at"], f"{w}.at"), _str(i["what"], f"{w}.what"),
                        _str(i["who"], f"{w}.who"), when, text, notes, closed, _opt_str(i, "detail", w),
                        _time(i["moved"], f"{w}.moved") if "moved" in i else None)

    def pause(x: object, w: str) -> Pause:
        p = _obj(x, w, {"at", "on", "said"})
        if not isinstance(p["on"], bool):
            raise ParseError(f"{w}.on: true или false")
        return Pause(_time(p["at"], f"{w}.at"), p["on"], _str(p["said"], f"{w}.said"))

    def happened(x: object, w: str) -> Happened:
        h = _obj(x, w, {"at", "kind", "text"})
        return Happened(_time(h["at"], f"{w}.at"), _lit(h["kind"], f"{w}.kind", whens), _str(h["text"], f"{w}.text"))
    items = tuple(item(x, f"later.items[{n}]") for n, x in enumerate(_list(d["items"], "later.items")))
    _unique([x.id for x in items], "later.items.id")
    return Later(items, tuple(happened(x, f"later.happened[{n}]") for n, x in enumerate(_list(d["happened"], "later.happened"))),
                 timedelta(hours=_int(d["hours"], "later.hours", 1)) if "hours" in d else timedelta(hours=24),
                 tuple(sorted((pause(x, f"later.pause[{n}]") for n, x in enumerate(_list(d["pause"], "later.pause"))),
                              key=lambda p: p.at)) if "pause" in d else ())


def _report(v: object, w: str) -> Report:
    d = _obj(v, w, {"id", "session", "feature", "path", "rounds"}, {"shown", "answer", "approved", "detail", "hamster", "evidence",
                                                                      "advisor", "skipped"})

    def rnd(x: object, rw: str) -> Round:
        r = _obj(x, rw, {"read", "returned"}, {"fixed", "accepted", "answers", "fixed_at"})
        return Round(_time(r["read"], f"{rw}.read"), _str(r["returned"], f"{rw}.returned"), _opt_str(r, "fixed", rw),
                     _time(r["accepted"], f"{rw}.accepted") if "accepted" in r else None,
                     _answers(r["answers"], f"{rw}.answers") if "answers" in r else (),
                     _time(r["fixed_at"], f"{rw}.fixed_at") if "fixed_at" in r else None)
    rounds = tuple(rnd(x, f"{w}.rounds[{k}]") for k, x in enumerate(_list(d["rounds"], f"{w}.rounds")))
    shown = _time(d["shown"], f"{w}.shown") if "shown" in d else None
    if shown is not None and not rounds:
        raise ParseError(f"{w}: показан владельцу без записанного круга чтения")
    approved = _time(d["approved"], f"{w}.approved") if "approved" in d else None
    if approved is not None and ("answer" not in d or shown is None):
        raise ParseError(f"{w}: одобрение без показа и его ответа")
    feature = _lit(d["feature"], f"{w}.feature", FEATURE_KEYS)

    def ham(x: object, hw: str) -> Hamster:
        h = _obj(x, hw, {"at", "verdict", "path", "shots"}, {"main", "why_na", "detail"})
        verdict = _lit(h["verdict"], f"{hw}.verdict", VERDICTS)
        if verdict == "not_applicable":
            if "why_na" not in h:
                raise ParseError(f"{hw}: «не применимо» без причины")
            if feature in GATED:
                raise ParseError(f"{hw}: у функции «{FEATURES[feature]}» человек всегда что-то видит — «не применимо» нельзя")
        elif "main" not in h:
            raise ParseError(f"{hw}: нет строки «главное»")
        return Hamster(_time(h["at"], f"{hw}.at"), verdict, _opt_str(h, "main", hw), _str(h["path"], f"{hw}.path"),
                       tuple(_str(y, f"{hw}.shots") for y in _list(h["shots"], f"{hw}.shots")),
                       _opt_str(h, "why_na", hw), _opt_str(h, "detail", hw))
    hams = tuple(ham(x, f"{w}.hamster[{k}]") for k, x in enumerate(_list(d["hamster"], f"{w}.hamster"))) \
        if "hamster" in d else ()
    return Report(_id(d["id"], f"{w}.id", REPORT_ID), _str(d["session"], f"{w}.session"), feature,
                  _str(d["path"], f"{w}.path"), rounds, shown, _opt_str(d, "answer", w), approved,
                  _opt_str(d, "detail", w), hams, _evidence(d["evidence"], f"{w}.evidence") if "evidence" in d else None,
                  _advisor(d["advisor"], f"{w}.advisor") if "advisor" in d else None,
                  MappingProxyType({_lit(k, f"{w}.skipped", SKIPPABLE): _str(v, f"{w}.skipped.{k}")
                                    for k, v in _obj(d["skipped"], f"{w}.skipped", set(), set(SKIPPABLE)).items()})
                  if "skipped" in d else MappingProxyType({}))


SKIPPABLE: Sequence[Literal["hamster", "advisor"]] = ("hamster", "advisor")


def _advisor(v: object, w: str) -> AdvisorLook:
    d = _obj(v, w, {"at", "said", "shots"})
    shots = tuple(_str(x, f"{w}.shots") for x in _list(d["shots"], f"{w}.shots"))
    if not shots:
        raise ParseError(f"{w}: советник смотрит снимки — нужен хотя бы один")
    return AdvisorLook(_time(d["at"], f"{w}.at"), _str(d["said"], f"{w}.said"), shots)


def _evidence(v: object, w: str) -> Recorded | NoRecording:
    if isinstance(v, dict) and "none" in v:
        return NoRecording(_str(_obj(v, w, {"none"})["none"], f"{w}.none"))
    e = _obj(v, w, {"recording", "path"})
    return Recorded(_str(e["recording"], f"{w}.recording"), _str(e["path"], f"{w}.path"))


def _merges_approved(st: State) -> None:
    """A gated feature's work is marked merged only after a report on it was approved by the owner."""
    for h in st.later.happened if st.later else ():
        if h.kind == "merged" and h.text in GATED and not any(
                r.feature == h.text and r.approved is not None and r.approved <= h.at for r in st.reports):
            raise ParseError(f"работа «{FEATURES[cast(Feature, h.text)]}» отмечена слитой без одобренного владельцем отчёта")


CORRECTION_ON: tuple[CorrectionOn, ...] = ("decision", "ask", "ruling", "milestone", "task", "deferred", "report", "chat")


def _correction(v: object, w: str) -> Correction:
    d = _obj(v, w, {"at", "on", "ref", "was", "is", "source"}, {"detail"})
    return Correction(_time(d["at"], f"{w}.at"), _lit(d["on"], f"{w}.on", CORRECTION_ON), _str(d["ref"], f"{w}.ref"),
                      _str(d["was"], f"{w}.was"), _str(d["is"], f"{w}.is"), _str(d["source"], f"{w}.source"),
                      _opt_str(d, "detail", w))


def _question(v: object, w: str) -> Question:
    d = _obj(v, w, {"id", "text", "stage", "added", "history"}, {"retired", "retired_why", "covered_by", "report", "detail", "no_na", "by_hamster", "during", "decide", "decide_no_na", "rounds_only", "not_in_rounds", "needs_action"})
    hist = tuple(Reworded(_time(_obj(h, f"{w}.history[{k}]", {"at", "was", "why"})["at"], f"{w}.history[{k}].at"),
                          _str(cast(dict[str, object], h)["was"], f"{w}.history[{k}].was"),
                          _str(cast(dict[str, object], h)["why"], f"{w}.history[{k}].why"))
                 for k, h in enumerate(_list(d["history"], f"{w}.history")))
    if ("retired" in d) != ("retired_why" in d):
        raise ParseError(f"{w}: снятому вопросу нужны и время, и причина")
    rep_ = d.get("report", False)
    if not isinstance(rep_, bool):
        raise ParseError(f"{w}.report: true или false")
    stage = _lit(d["stage"], f"{w}.stage", STAGES)
    if rep_ and stage != "accept":
        raise ParseError(f"{w}: условие приёмки отчёта бывает только у вопроса приёмки")
    if _flag(d, "rounds_only", w) and stage != "set":
        raise ParseError(f"{w}: «только в кругах» бывает только у вопроса постановки")
    if _flag(d, "rounds_only", w) and _flag(d, "not_in_rounds", w):
        raise ParseError(f"{w}: «только в кругах» и «не в кругах» вместе не бывают")
    return Question(_id(d["id"], f"{w}.id", QUESTION_ID), _str(d["text"], f"{w}.text"), stage,
                    _time(d["added"], f"{w}.added"), hist,
                    (_time(d["retired"], f"{w}.retired"), _str(d["retired_why"], f"{w}.retired_why"))
                    if "retired" in d else None,
                    _lit(d["covered_by"], f"{w}.covered_by", COVERED) if "covered_by" in d else None,
                    rep_, _opt_str(d, "detail", w), _flag(d, "no_na", w), _flag(d, "by_hamster", w),
                    _flag(d, "during", w), _flag(d, "decide", w), _flag(d, "decide_no_na", w), _flag(d, "rounds_only", w),
                    _flag(d, "not_in_rounds", w), _flag(d, "needs_action", w))


def _flag(d: Mapping[str, object], key: str, w: str) -> bool:
    v = d.get(key, False)
    if not isinstance(v, bool):
        raise ParseError(f"{w}.{key}: true или false")
    return v


def _rounds(v: object) -> Rounds:
    d = _obj(v, "rounds", {"items"}, {"goal", "result", "result_at", "draws"})

    def strs(x: object, w: str) -> tuple[str, ...]:
        return tuple(_str(y, w) for y in _list(x, w))

    def item(x: object, w: str) -> Round_:
        r = _obj(x, w, {"at", "sessions", "questions", "found_on", "findings", "actions", "empty", "cost"},
                 {"detail", "draw", "acts"})
        sessions, qs, found = strs(r["sessions"], f"{w}.sessions"), strs(r["questions"], f"{w}.questions"), \
            strs(r["found_on"], f"{w}.found_on")
        if not sessions or not qs or len(set(sessions)) != len(sessions):
            raise ParseError(f"{w}: нужны сессии (каждая один раз) и вопросы")
        if not set(found) <= set(qs):
            raise ParseError(f"{w}: находка на вопросе, который не задавали")
        return Round_(_time(r["at"], f"{w}.at"), sessions, qs, found, _int(r["findings"], f"{w}.findings"),
                      _int(r["actions"], f"{w}.actions"), _int(r["empty"], f"{w}.empty"), _str(r["cost"], f"{w}.cost"),
                      _opt_str(r, "detail", w), _int(r["draw"], f"{w}.draw") if "draw" in r else None,
                      tuple(_round_act(y, f"{w}.acts") for y in _list(r["acts"], f"{w}.acts")) if "acts" in r else None)
    if ("result" in d) != ("result_at" in d):
        raise ParseError("rounds: итогу нужны и текст, и время")
    got = Rounds(tuple(item(x, f"rounds.items[{n}]") for n, x in enumerate(_list(d["items"], "rounds.items"))),
                  _int(d["goal"], "rounds.goal", 1) if "goal" in d else 40,
                  (_time(d["result_at"], "rounds.result_at"), _str(d["result"], "rounds.result")) if "result" in d else None,
                  tuple(Draw(_time(x["at"], f"{w}.at"), strs(x["questions"], f"{w}.questions"), strs(x["sessions"], f"{w}.sessions"),
                             tuple((_str(k["session"], f"{w}.skips"), _str(k["why"], f"{w}.skips"))
                                   for k in (_obj(y, f"{w}.skips", {"session", "why"}) for y in _list(x["skips"], f"{w}.skips"))),
                             strs(x["texts"], f"{w}.texts") if "texts" in x else ())
                        for n, raw in enumerate(_list(d["draws"], "rounds.draws"))
                        for w in [f"rounds.draws[{n}]"] for x in [_obj(raw, w, {"at", "questions", "sessions", "skips"}, {"texts"})])
                  if "draws" in d else ())
    if any(r.draw is not None and r.draw >= len(got.draws) for r in got.items):
        raise ParseError("rounds.items: круг по жребию, которого нет")
    pairs = [(r.draw, s) for r in got.items if r.draw is not None for s in r.sessions]
    if len(set(pairs)) != len(pairs):
        raise ParseError("rounds.items: сессия записана в один жребий дважды")
    return got


def _behind(v: object) -> Mapping[str, Behind]:
    d = _obj(v, "behind", {"facts"}, {"fetched"})
    if not isinstance(d["facts"], dict):
        raise ParseError("behind.facts: ожидался объект {сессия: факты}")
    out: dict[str, Behind] = {}
    for name, x in cast(dict[str, object], d["facts"]).items():
        w = f"behind.facts.{name}"
        f = _obj(x, w, {"at", "commits", "clean", "files", "main"}, {"told", "collide", "moved"})
        if not isinstance(f["clean"], bool):
            raise ParseError(f"{w}.clean: true или false")
        out[name] = Behind(_time(f["at"], f"{w}.at"), _int(f["commits"], f"{w}.commits"), f["clean"],
                           tuple(_str(y, f"{w}.files") for y in _list(f["files"], f"{w}.files")), _str(f["main"], f"{w}.main"),
                           _time(f["told"], f"{w}.told") if "told" in f else None,
                           tuple(_str(y, f"{w}.collide") for y in _list(f["collide"], f"{w}.collide")) if "collide" in f else (),
                           _time(f["moved"], f"{w}.moved") if "moved" in f else None)
        if out[name].clean and out[name].collide:
            raise ParseError(f"{w}: сведение чистое, а расходящиеся файлы названы")
    return MappingProxyType(out)


def _obj_any(v: object, w: str) -> Mapping[str, object]:
    if not isinstance(v, dict):
        raise ParseError(f"{w}: ожидался объект")
    return cast(dict[str, object], v)


def _full_run(v: object, w: str) -> FullRun:
    d = _obj(v, w, {"pr", "sha", "at", "checks"})
    return FullRun(_int(d["pr"], f"{w}.pr", 1), _str(d["sha"], f"{w}.sha"), _time(d["at"], f"{w}.at"),
                   _int(d["checks"], f"{w}.checks", 1))


def _red_cause(v: object, w: str) -> RedCause:
    d = _obj(v, w, {"pr", "verdict", "msg", "who", "at"})
    return RedCause(_int(d["pr"], f"{w}.pr", 1), _lit(d["verdict"], f"{w}.verdict", RED_VERDICTS),
                    _str(d["msg"], f"{w}.msg"), _str(d["who"], f"{w}.who"), _time(d["at"], f"{w}.at"))


def _run(v: object, w: str) -> Run:
    d = _obj(v, w, {"task", "session", "what", "commit", "at", "until", "checks"}, {"condition", "end"})

    def check(x: object, cw: str) -> RunCheck:
        c = _obj(x, cw, {"msg", "at"}, {"why"})
        return RunCheck(_str(c["msg"], f"{cw}.msg"), _time(c["at"], f"{cw}.at"), _str(c["why"], f"{cw}.why") if "why" in c else None)
    end = None
    if "end" in d:
        e = _obj(d["end"], f"{w}.end", {"at"}, {"met", "msg"})
        if "met" in e and "msg" not in e:
            raise ParseError(f"{w}.end: отметка условия — только со ссылкой на сообщение")
        end = RunEnd(_time(e["at"], f"{w}.end.at"), _lit(e["met"], f"{w}.end.met", ("met", "unmet")) if "met" in e else None,
                     _str(e["msg"], f"{w}.end.msg") if "msg" in e else None)
    checks = tuple(check(x, f"{w}.checks[{n}]") for n, x in enumerate(_list(d["checks"], f"{w}.checks")))
    return Run(_id(d["task"], f"{w}.task", TASK_ID), _str(d["session"], f"{w}.session"), _str(d["what"], f"{w}.what"),
               _str(d["commit"], f"{w}.commit"), _time(d["at"], f"{w}.at"), _time(d["until"], f"{w}.until"),
               _str(d["condition"], f"{w}.condition") if "condition" in d else None, checks, end)


def _stand_wait(v: object, w: str) -> StandWait:
    d = _obj(v, w, {"task", "why", "at"}, {"ruling"})
    why = _lit(d["why"], f"{w}.why", STAND_WHYS)
    if (why == "owner_word") != ("ruling" in d):
        raise ParseError(f"{w}: решение владельца R-N бывает только и обязательно при owner_word")
    return StandWait(_id(d["task"], f"{w}.task", TASK_ID), why, _time(d["at"], f"{w}.at"),
                     _id(d["ruling"], f"{w}.ruling", RULING_ID) if "ruling" in d else None)


def _owner_told(v: object) -> OwnerTold:
    d = _obj(v, "owner_told", {"since", "items"}, {"say_since", "allowed"})

    def one(x: object, w: str) -> Told:
        i = _obj(x, w, {"id", "at", "kind"}, set(TOLD_FACT))
        kind = _lit(i["kind"], f"{w}.kind", TOLD_KINDS)
        if bad := [f for f, k in TOLD_FACT.items() if f in i and k != kind]:
            raise ParseError(f"{w}: {', '.join(bad)} не бывает у вида {kind}")
        if kind in ("new_ask", "slip", "done", "round") and not any(f in i for f, k in TOLD_FACT.items() if k == kind):
            raise ParseError(f"{w}: у вида {kind} основание обязательно")
        return Told(_str(i["id"], f"{w}.id"), _time(i["at"], f"{w}.at"), kind,
                    _str(i["ask"], f"{w}.ask") if "ask" in i else None,
                    _id(i["slip"], f"{w}.slip", SLIP_ID) if "slip" in i else None,
                    _int(i["pr"], f"{w}.pr") if "pr" in i else None,
                    _str(i["stop"], f"{w}.stop") if "stop" in i else None,
                    _id(i["task"], f"{w}.task", TASK_ID) if "task" in i else None,
                    _int(i["round"], f"{w}.round") if "round" in i else None)
    items = tuple(one(x, f"owner_told.items[{n}]") for n, x in enumerate(_list(d["items"], "owner_told.items")))
    _unique([x.id for x in items], "owner_told.items.id")
    allowed = tuple(one(x, f"owner_told.allowed[{n}]") for n, x in enumerate(_list(d.get("allowed", []), "owner_told.allowed")))
    return OwnerTold(_time(d["since"], "owner_told.since"), items,
                     _time(d["say_since"], "owner_told.say_since") if "say_since" in d else None, allowed)


def _stand_window(v: object, w: str) -> StandWindow:
    d = _obj(v, w, {"at", "session", "work", "until"}, {"replay", "no_replay", "seen", "closed"})
    if ("replay" in d) == ("no_replay" in d):
        raise ParseError(f"{w}: нужен ровно один из replay и no_replay")
    if "replay" in d:
        r = _obj(d["replay"], f"{w}.replay", {"dir", "line"}, {"reached", "goal", "stand_only"})
        rw = f"{w}.replay"
        proof: Replay | NoReplay = Replay(_str(r["dir"], f"{rw}.dir"), _str(r["line"], f"{rw}.line"), _opt_str(r, "reached", rw),
                                          _opt_str(r, "goal", rw), _opt_str(r, "stand_only", rw))
        if ("reached" in r) != ("goal" in r):
            raise ParseError(f"{rw}: reached и goal — только вместе")
        if proof.reached is not None and proof.goal is not None and proof.reached.casefold() != proof.goal.casefold() \
                and proof.stand_only is None:
            raise ParseError(f"{rw}: до цели не дошли, а почему дальше только стенд — не сказано")
    else:
        proof = NoReplay(_str(d["no_replay"], f"{w}.no_replay"))
    return StandWindow(_time(d["at"], f"{w}.at"), _str(d["session"], f"{w}.session"), _str(d["work"], f"{w}.work"),
                       _time(d["until"], f"{w}.until"), proof,
                       StandFacts(*(_str(x, f"{w}.seen") for x in (_obj(d["seen"], f"{w}.seen", set(STAND_FACTS)) [k] for k in STAND_FACTS)))
                       if "seen" in d else None, _stand_closed(d["closed"], f"{w}.closed") if "closed" in d else None)


def _stand_closed(v: object, w: str) -> StandClosed:
    d = _obj(v, w, {"at"}, {"passes", "none"})
    if ("passes" in d) == ("none" in d):
        raise ParseError(f"{w}: либо папки проходов, либо почему их нет")
    passes = tuple(_str(x, f"{w}.passes") for x in _list(d["passes"], f"{w}.passes")) if "passes" in d else ()
    if "passes" in d and not passes:
        raise ParseError(f"{w}: пустой список проходов")
    return StandClosed(_time(d["at"], f"{w}.at"), passes, _opt_str(d, "none", w))


def _red(v: object) -> Red:
    d = _obj(v, "red", {"at", "prs"})
    prs: list[RedPr] = []
    for n, x in enumerate(_list(d["prs"], "red.prs")):
        w = f"red.prs[{n}]"
        f = _obj(x, w, {"pr", "code", "reason", "since"}, {"session", "told"})
        prs.append(RedPr(_int(f["pr"], f"{w}.pr", 1), _opt_str(f, "session", w), _int(f["code"], f"{w}.code"),
                         _str(f["reason"], f"{w}.reason"), _time(f["since"], f"{w}.since"),
                         _time(f["told"], f"{w}.told") if "told" in f else None))
    _unique([str(p.pr) for p in prs], "red.prs.pr")
    return Red(_time(d["at"], "red.at"), tuple(prs))


def _hold(v: object, w: str) -> Guarded | NoGuard:
    kind = _obj_any(v, w).get("kind")
    if kind == "guarded":
        d = _obj(v, w, {"kind", "what", "proof", "at"})
        return Guarded(_str(d["what"], f"{w}.what"), _str(d["proof"], f"{w}.proof"), _time(d["at"], f"{w}.at"))
    if kind == "no_guard":
        d = _obj(v, w, {"kind", "why", "at"})
        return NoGuard(_str(d["why"], f"{w}.why"), _time(d["at"], f"{w}.at"))
    raise ParseError(f"{w}.kind: guarded или no_guard")


def _slip(v: object, w: str) -> Slip:
    d = _obj(v, w, {"id", "at", "who", "what", "said", "cost", "fix", "fix_kind"}, {"repeat", "ref", "hold"})
    return Slip(_id(d["id"], f"{w}.id", SLIP_ID), _time(d["at"], f"{w}.at"), _str(d["who"], f"{w}.who"),
                _str(d["what"], f"{w}.what"), _str(d["said"], f"{w}.said"), _str(d["cost"], f"{w}.cost"),
                _str(d["fix"], f"{w}.fix"), _lit(d["fix_kind"], f"{w}.fix_kind", FIX_KIND_KEYS),
                _id(d["repeat"], f"{w}.repeat", SLIP_ID) if "repeat" in d else None, _opt_str(d, "ref", w),
                hold=_hold(d["hold"], f"{w}.hold") if "hold" in d else None)
