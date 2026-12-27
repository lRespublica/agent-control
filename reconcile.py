"""Which of the dispatcher's sent messages are not yet reconciled with the page (decisions went missing)."""
# Pure: the session record arrives as lines, the state and the clock as parameters; reading the file is ctl's.

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from typing import Any, cast, Final, Literal
from datetime import datetime, timedelta

GRACE = timedelta(minutes=30)  # a message older than this must be reconciled before «проверено» or a publish


@dataclass(frozen=True)
class Sent:
    id: str          # the tool call's id: one per message, the record holds each call twice
    at: datetime
    to: str
    summary: str
    text: str = ''   # the message itself: compared, never stored

    @property
    def words(self) -> str:
        """What the guards read: the summary and the message."""
        return f"{self.summary} {self.text}"


_LEADING_MENTIONS = re.compile(r"^\s*((?:@[a-z0-9][a-z0-9_-]*\s+)+)")
_MENTION = re.compile(r"@([a-z0-9][a-z0-9_-]*)")
_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def _agy_mentions(text: str) -> tuple[list[str], str]:
    """Leading @mentions (excluding coordinator) and the remaining body."""
    m = _LEADING_MENTIONS.match(text)
    if not m:
        return [], text
    seen: list[str] = []
    for name in _MENTION.findall(m.group(1)):
        if name != "coordinator" and name not in seen:
            seen.append(name)
    return seen, text[m.end():]


def _first_line(text: str, limit: int = 120) -> str:
    return " ".join(text.strip().split("\n", 1)[0].split())[:limit]


def _sent(r: dict[str, Any]) -> list[Sent]:
    """The SendMessage (Claude Code) or post_message/send_message (Antigravity) calls in one record entry."""
    if r.get("type") == "assistant" and isinstance(r.get("timestamp"), str):
        at = _at(r)
        out: list[Sent] = []
        for b in (r.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "SendMessage":
                inp = b.get("input") or {}
                if not inp.get("to"):
                    continue   # sent to nobody
                out.append(Sent(str(b.get("id")), at, str(inp.get("to", "")), str(inp.get("summary") or ""),
                                str(inp.get("message") or "")))
        return out
    if r.get("type") == "PLANNER_RESPONSE" and isinstance(r.get("created_at"), str):
        at = _at(r)
        base_id = str(r.get("response_id") or r.get("step_index") or "agy")
        out = []
        for idx, tc in enumerate(r.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            name = tc.get("name")
            raw_args = tc.get("args")
            args: dict[str, Any] = cast(dict[str, Any], raw_args) if isinstance(raw_args, dict) else {}
            call_id = str(tc.get("id") or f"{base_id}:{idx}")
            if name == "post_message":
                text = str(args.get("text") or "")
                targets, rest = _agy_mentions(text)
                summary = _first_line(rest or text)
                for to in targets:
                    out.append(Sent(f"{call_id}:{to}", at, to, summary, text))
            elif name == "send_message":
                to = str(args.get("Recipient") or args.get("to") or "").strip()
                msg = str(args.get("Message") or args.get("message") or "")
                if to:
                    out.append(Sent(call_id, at, to, _first_line(msg), msg))
        return out
    return []


def sent_since(found: Sequence[Sent], since: datetime) -> list[Sent]:
    """The calls at or after `since`, each once (the record holds each call twice), oldest first."""
    seen: dict[str, Sent] = {}
    for x in found:
        if x.at >= since:
            seen.setdefault(x.id, x)
    return sorted(seen.values(), key=lambda s: s.at)


def parse_record(lines: Iterable[str], since: datetime) -> list[Sent]:
    """The dispatcher's SendMessage calls at or after `since`, oldest first; lines that are not such calls are skipped."""
    return sent_since(scan(lines).sent, since)


def pending(sent: Sequence[Sent], done_ids: set[str]) -> list[Sent]:
    return [s for s in sent if s.id not in done_ids]


def overdue(sent: Sequence[Sent], done_ids: set[str], now: datetime) -> list[Sent]:
    return [s for s in pending(sent, done_ids) if now - s.at > GRACE]


# ---------- the owner's own messages (answers in chat acted on, never closed on the page) ----------

SCHEDULED = ("плановая проверка занятости", "плановое перевзведение наблюдателя сети", "плановое издание страницы обзора",
             "перевзведение наблюдателя сети", "проверка недельного лимита по слову владельца")   # compared case-folded
NOT_TYPED = ("<task-notification", "<cross-session-message", "<agent-message", "[cross-session idle notice]",
             "your claude.ai usage limit has reset", "/")   # a queued line with no origin: these are not his words
HEAD = 40  # only this much of an owner message is shown or kept


@dataclass(frozen=True)
class Said:
    id: str          # the record entry's uuid
    at: datetime
    head: str        # the first HEAD characters, on one line
    aka: tuple[str, ...] = ()   # ids of the same words in another shape: a mark on any of them answers it


def _text(content: object) -> str | None:
    """A turn's typed text; None when it carries a tool result (not something the owner said)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for b in content:
        if not isinstance(b, dict) or b.get("type") == "tool_result":
            return None
        if b.get("type") == "text" and isinstance(b.get("text"), str):
            parts.append(b["text"])
    return " ".join(parts)


def _said(r: dict[str, Any]) -> Said | None:
    """The owner's typed words in one record entry, if it is one of the supported shapes; no reminders, peers, schedules."""
    if r.get("type") == "USER_INPUT" and r.get("source") == "USER_EXPLICIT" and isinstance(r.get("created_at"), str):
        raw = r.get("content")
        if not isinstance(raw, str):
            return None
        m = _USER_REQ.search(raw)
        inner = m.group(1) if m else raw
        if inner.lstrip().startswith("/"):
            return None
        text: str | None = inner
        uid = f"agy-user-{r.get('step_index', r['created_at'])}"
    elif not isinstance(r.get("timestamp"), str):
        return None
    else:
        origin, att = r.get("origin"), r.get("attachment")
        if r.get("type") == "user" and isinstance(origin, dict) and origin.get("kind") == "human" \
                and not r.get("isMeta") and not r.get("isCompactSummary"):
            uid, text = str(r.get("uuid")), _text((r.get("message") or {}).get("content"))
        elif r.get("type") == "attachment" and isinstance(att, dict) and att.get("type") == "queued_command" \
                and isinstance(att.get("origin"), dict) and att["origin"].get("kind") == "human":
            uid, text = str(att.get("source_uuid") or r.get("uuid")), att.get("prompt")
            text = text if isinstance(text, str) else None
        elif r.get("type") == "queue-operation" and r.get("operation") == "enqueue" and isinstance(r.get("content"), str):
            q_text = str(r["content"])
            uid, text = f"q-{r['timestamp']}", q_text
            if q_text.lstrip().casefold().startswith(NOT_TYPED):
                return None
        else:
            return None
    if text is None or not text.strip() or "<cross-session-message" in text \
            or text.lstrip().casefold().startswith(SCHEDULED):
        return None
    return Said(uid, _at(r), " ".join(text.split())[:HEAD])


def said_since(found: Sequence[Said], since: datetime) -> list[Said]:
    """At or after `since`, oldest first; the same words in two shapes within 15 minutes count once, with both ids."""
    out: list[Said] = []
    for x in found:
        same = [k for k, s in enumerate(out) if s.head == x.head and abs(s.at - x.at) < timedelta(minutes=15)]
        if x.at < since:
            continue
        if not same:
            out.append(x)
        else:
            s0 = out[same[0]]
            out[same[0]] = Said(s0.id, s0.at, s0.head, (*s0.aka, x.id))
    return sorted(out, key=lambda s: s.at)


def owner_messages(lines: Iterable[str], since: datetime) -> list[Said]:
    """The owner's typed turns at or after `since`, oldest first.

    Three shapes: a turn of his own, a queued_command attachment with a human origin (typed mid-turn), or a queue
    enqueue line (typed mid-turn, no origin kept: machine lines are told apart by their start).
    """
    return said_since(scan(lines).said, since)


def unanswered(said: Sequence[Said], done_ids: set[str]) -> list[Said]:
    return [s for s in said if not ({s.id, *s.aka} & done_ids)]


# ---------- what sessions send the dispatcher ----------

@dataclass(frozen=True)
class Heard:
    id: str          # the peer message's id
    at: datetime
    who: str         # the sending session's name
    head: str
    line: str = ""   # the body's first line, whole
    term: str = ""   # the words naming how long its work will take; empty when it names none


# A sentence names a term: «Оценка: 40 минут», «займёт 2 часа», «готова через 15 мин», «готово к 05:30». One that tells
# what a thing took, or that none was given, is a fact: «факт 30 мин, оценка 30 мин», «оценки не давала, вышло 40 мин».
_LONG = r"\d+(?:[,.]\d+)?(?:\s*[–-]\s*\d+(?:[,.]\d+)?)?\s*(?:мин|час|ч\b)"
_TERM = re.compile(rf"(?:(?:моя\s+)?оценк[аи]\b|займ[её]т|понадобится|нужн[оы]\s+ещ[её]"
                   rf"|(?:готов\w*|закончу|отдам|пришлю|будет)\s+(?:примерно\s+)?через)[^|]{{0,40}}?{_LONG}"
                   rf"|ещ[её]\s+(?:примерно\s+|около\s+)?{_LONG}"
                   r"|(?:готов\w*|закончу|отдам|пришлю)\s+(?:примерно\s+)?к\s+\d\d:\d\d", re.I)
_TOOK = re.compile(r"\b(?:факт|вышл|занял|истек|назад\b|не\s+(?:дав|был|имел|спра))", re.I)


def term(body: str) -> str:
    """The first words naming how long the sender's work will take; empty when there are none."""
    for part in re.split(r"[.!?;]\s|[\n|]", body):
        if not _TOOK.search(part) and (m := _TERM.search(part)):
            return " ".join(m.group(0).split())
    return ""


_PEER_TAG = re.compile(r'<cross-session-message\b[^>]*\bfrom-name="([^"]*)"[^>]*>\s*(.*)', re.S)


def _heard_board(r: dict[str, Any]) -> list[Heard]:
    """Worker posts returned in a read_board / swarm_wait GENERIC entry of an Antigravity transcript."""
    if r.get("type") != "GENERIC" or not isinstance(r.get("created_at"), str):
        return []
    content = r.get("content")
    if not isinstance(content, str) or '"messages"' not in content:
        return []
    pos = content.find('{"messages"')
    if pos < 0:
        return []
    try:
        payload = json.loads(content[pos:])
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return []
    fallback_at = _at(r)
    out: list[Heard] = []
    for m in payload["messages"]:
        if not isinstance(m, dict):
            continue
        who = m.get("agent")
        if not isinstance(who, str) or not who or who == "coordinator":
            continue
        body = str(m.get("text") or "")
        seq = m.get("seq")
        mid = f"board-{seq}" if isinstance(seq, int) else f"board-{r.get('step_index', 0)}-{who}"
        t_raw = m.get("time")
        msg_at = fallback_at
        if isinstance(t_raw, str) and t_raw:
            try:
                parsed = datetime.fromisoformat(t_raw.replace("Z", "+00:00"))
                msg_at = parsed if parsed.tzinfo else parsed.astimezone()
            except ValueError:
                msg_at = fallback_at
        out.append(Heard(mid, msg_at, who, " ".join(body.split())[:HEAD],
                         " ".join(body.strip().split("\n", 1)[0].split()), term(body)))
    return out


def _heard(r: dict[str, Any]) -> Heard | None:
    """A message another session sent the dispatcher, in either shape: a peer turn or a queued_command attachment."""
    if not isinstance(r.get("timestamp"), str):
        return None
    o, att = r.get("origin"), r.get("attachment")
    if r.get("type") == "user" and isinstance(o, dict) and o.get("kind") == "peer":
        mid, who, body = str(o.get("msg_id") or r.get("uuid")), str(o.get("name") or o.get("from") or "?"), \
            str(o.get("body") or "")
    elif r.get("type") == "attachment" and isinstance(att, dict) and att.get("type") == "queued_command" \
            and (m := _PEER_TAG.match(str(att.get("prompt") or "").lstrip())):
        mid, who, body = str(r.get("uuid")), m.group(1), m.group(2).split("</cross-session-message>")[0]
    else:
        return None
    return Heard(mid, _at(r), who, " ".join(body.split())[:HEAD], " ".join(body.strip().split("\n", 1)[0].split()),
                 term(body))


def heard_since(found: Sequence[Heard], since: datetime) -> list[Heard]:
    """At or after `since`, oldest first; a message seen in both shapes is kept once, by sender and opening words."""
    seen: dict[tuple[str, str], Heard] = {}
    for x in found:
        if x.at >= since and (x.who, x.head) not in seen:
            seen[(x.who, x.head)] = x
    return sorted(seen.values(), key=lambda s: s.at)


def heard_messages(lines: Iterable[str], since: datetime) -> list[Heard]:
    """Messages other sessions sent the dispatcher at or after `since`, oldest first."""
    return heard_since(scan(lines).heard, since)


# ---------- what the dispatcher told the owner ----------

Turn = Literal["his", "other"]
NOT_HIS: Final = ("Another Claude session sent a message", "<task-notification>", "[SYSTEM NOTIFICATION",
                  "[Your previous response had no visible output")   # as in the dispatcher's Stop hook


def _turn(r: dict[str, Any]) -> Turn | None:
    """Who starts a turn with this record entry; None: it starts none."""
    if r.get("type") == "USER_INPUT":
        return "his" if r.get("source") == "USER_EXPLICIT" else "other"
    if r.get("type") == "SYSTEM_MESSAGE":
        return "other"
    text = (r.get("message") or {}).get("content")
    if r.get("type") != "user" or not isinstance(text, str):
        return None
    return "other" if any(k in text for k in NOT_HIS) else "his"


@dataclass(frozen=True)
class Spoke:
    """A message the owner sees: the text that ends a dispatcher turn in his chat, or a push to his phone."""
    id: str
    at: datetime
    head: str    # the first SPOKE_HEAD characters on one line: enough to tell which message it is
    size: int    # the whole text's length in characters
    lines: int
    turn: Turn | None   # who started the turn it ends; None: a push, it ends no turn


SPOKE_HEAD = 160


def _spoke(r: dict[str, Any], turn: Turn) -> list[Spoke]:
    if r.get("type") == "PLANNER_RESPONSE" and isinstance(r.get("created_at"), str):
        if r.get("tool_calls"):
            return []
        text = str(r.get("content") or "").strip()
        if not text:
            return []
        uid = str(r.get("response_id") or f"agy-resp-{r.get('step_index', r['created_at'])}")
        return [Spoke(uid, _at(r), " ".join(text.split())[:SPOKE_HEAD], len(text), len(text.splitlines()), turn)]
    if r.get("type") != "assistant" or not isinstance(r.get("timestamp"), str):
        return []
    m = r.get("message") or {}
    blocks = [b for b in m.get("content") or [] if isinstance(b, dict)]
    def one(i: str, text: str, turn: Turn | None) -> Spoke:
        return Spoke(i, _at(r), " ".join(text.split())[:SPOKE_HEAD], len(text), len(text.strip().splitlines()), turn)
    out = [one(str(b.get("id")), str((b.get("input") or {}).get("message") or ""), None) for b in blocks
           if b.get("type") == "tool_use" and b.get("name") == "PushNotification"]
    text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text").strip()
    if m.get("stop_reason") == "end_turn" and text:
        out.append(one(str(r.get("uuid")), text, turn))
    return out


MUTE: Final = "·"   # owner, 18 Dec: a turn ending in one dot is not a message to him («Прекрати записывать ошибку с точкой»)


def mute(text: str) -> bool:
    return text.strip() in ("", MUTE)


PLAIN_LINE: Final = 200   # as in the dispatcher's Stop hook; owner, 22 Dec: «Перестань отвечать точкой, пиши как есть»


def plain(m: Spoke) -> bool:
    """One short line ending a turn he did not start: allowed without a check, so neither surplus nor an answer to him."""
    return m.turn == "other" and m.lines == 1 and m.size <= PLAIN_LINE


def spoke_since(found: Sequence[Spoke], since: datetime) -> list[Spoke]:
    seen: dict[str, Spoke] = {}
    for x in found:
        if x.at >= since and not mute(x.head):
            seen.setdefault(x.id, x)
    return sorted(seen.values(), key=lambda s: s.at)


# ---------- one pass over the record, kept between calls ----------

@dataclass(frozen=True)
class Found:
    """Every candidate entry of the three kinds, in record order, before the time cut and the merging of duplicates."""
    sent: tuple[Sent, ...] = ()
    said: tuple[Said, ...] = ()
    heard: tuple[Heard, ...] = ()
    spoke: tuple[Spoke, ...] = ()
    compacts: tuple[datetime, ...] = ()   # when the conversation was compacted
    turn: Turn = "his"                    # who started the turn the record stops in: the next lines go on from it

    def __add__(self, o: Found) -> Found:
        return Found(self.sent + o.sent, self.said + o.said, self.heard + o.heard, self.spoke + o.spoke,
                     self.compacts + o.compacts, o.turn)


def _at(r: dict[str, Any]) -> datetime:
    raw = r.get("timestamp") if isinstance(r.get("timestamp"), str) else r.get("created_at")
    return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))


def scan(lines: Iterable[str], turn: Turn = "his") -> Found:
    """One pass, going on from the turn the lines before stopped in: each line is read as JSON only if one of the three kinds can be in it; a half-written line is skipped."""
    sent: list[Sent] = []
    said: list[Said] = []
    heard: list[Heard] = []
    spoke: list[Spoke] = []
    compacts: list[datetime] = []
    for line in lines:
        s_ = '"SendMessage"' in line or '"post_message"' in line or '"send_message"' in line
        o_ = '"human"' in line or '"enqueue"' in line or '"USER_EXPLICIT"' in line
        h_ = '"peer"' in line or "queued_command" in line
        hb_ = '"GENERIC"' in line and '\\"messages\\"' in line
        p_ = '"end_turn"' in line or '"PushNotification"' in line or ('"PLANNER_RESPONSE"' in line and '"content"' in line)
        c_ = '"isCompactSummary"' in line or '"CHECKPOINT"' in line
        u_ = (('"type":"user"' in line or '"type": "user"' in line) and '"tool_result"' not in line) \
            or '"USER_INPUT"' in line or '"SYSTEM_MESSAGE"' in line
        if not (s_ or o_ or h_ or hb_ or p_ or c_ or u_):
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(r, dict):
            continue
        rd = cast(dict[str, Any], r)
        if u_:
            turn = _turn(rd) or turn
        if s_:
            sent += _sent(rd)
        if o_ and (x := _said(rd)):
            said.append(x)
        if h_ and (y := _heard(rd)):
            heard.append(y)
        if hb_:
            heard += _heard_board(rd)
        if p_:
            spoke += _spoke(rd, turn)
        if c_ and ((rd.get("isCompactSummary") is True and isinstance(rd.get("timestamp"), str))
                   or (rd.get("type") == "CHECKPOINT" and isinstance(rd.get("created_at"), str))):
            compacts.append(_at(rd))
    return Found(tuple(sent), tuple(said), tuple(heard), tuple(spoke), tuple(compacts), turn)


def found_to_json(f: Found) -> dict[str, list[list[object]]]:   # the open turn is kept as a one-cell table
    def row(x: Sent | Said | Heard | Spoke) -> list[object]:
        return [x.at.isoformat() if isinstance(v, datetime) else list(v) if isinstance(v, tuple) else v
                for v in (getattr(x, k.name) for k in fields(x))]
    return {"sent": [row(x) for x in f.sent], "said": [row(x) for x in f.said], "heard": [row(x) for x in f.heard],
            "spoke": [row(x) for x in f.spoke], "compacts": [[x.isoformat()] for x in f.compacts], "turn": [[f.turn]]}


def found_from_json(d: dict[str, list[list[Any]]]) -> Found:
    t = datetime.fromisoformat
    return Found(tuple(Sent(a, t(b), c, e, g) for a, b, c, e, g in d["sent"]),
                 tuple(Said(a, t(b), c, tuple(e)) for a, b, c, e in d["said"]),
                 tuple(Heard(a, t(b), c, e, g, m) for a, b, c, e, g, m in d["heard"]),
                 tuple(Spoke(a, t(b), c, e, n, w) for a, b, c, e, n, w in d["spoke"]),
                 tuple(t(x[0]) for x in d["compacts"]), d["turn"][0][0])
