"""Which of the dispatcher's sent messages are not yet reconciled with the page (decisions went missing)."""
# Pure: the session record arrives as lines, the state and the clock as parameters; reading the file is ctl's.

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

GRACE = timedelta(minutes=30)  # a message older than this must be reconciled before «проверено» or a publish


@dataclass(frozen=True)
class Sent:
    id: str          # the tool call's id: one per message, the record holds each call twice
    at: datetime
    to: str
    summary: str
    text: str = ''   # the message itself: compared, never stored


def parse_record(lines: Iterable[str], since: datetime) -> list[Sent]:
    """The dispatcher's SendMessage calls at or after `since`, oldest first; lines that are not such calls are skipped."""
    seen: dict[str, Sent] = {}
    for line in lines:
        if '"SendMessage"' not in line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue                                   # a line being written right now
        if r.get("type") != "assistant" or not isinstance(r.get("timestamp"), str):
            continue
        at = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
        if at < since:
            continue
        for b in (r.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "SendMessage":
                inp = b.get("input") or {}
                seen.setdefault(str(b.get("id")), Sent(str(b.get("id")), at, str(inp.get("to", "")),
                                                       str(inp.get("summary") or ""), str(inp.get("message") or "")))
    return sorted(seen.values(), key=lambda s: s.at)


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


def owner_messages(lines: Iterable[str], since: datetime) -> list[Said]:
    """The owner's typed turns at or after `since`, oldest first: no reminders, notices, peers, schedules, summaries.

    Three shapes: a turn of his own, a queued_command attachment with a human origin (typed mid-turn), or a queue
    enqueue line (typed mid-turn, no origin kept: machine lines are told apart by their start).
    The same words seen in both shapes within 15 minutes count once.
    """
    found: list[Said] = []
    for line in lines:
        if '"human"' not in line and '"enqueue"' not in line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(r.get("timestamp"), str):
            continue
        origin, att = r.get("origin"), r.get("attachment")
        if r.get("type") == "user" and isinstance(origin, dict) and origin.get("kind") == "human" \
                and not r.get("isMeta") and not r.get("isCompactSummary"):
            uid, text = str(r.get("uuid")), _text((r.get("message") or {}).get("content"))
        elif r.get("type") == "attachment" and isinstance(att, dict) and att.get("type") == "queued_command" \
                and isinstance(att.get("origin"), dict) and att["origin"].get("kind") == "human":
            uid, text = str(att.get("source_uuid") or r.get("uuid")), att.get("prompt")
            text = text if isinstance(text, str) else None
        elif r.get("type") == "queue-operation" and r.get("operation") == "enqueue" and isinstance(r.get("content"), str):
            uid, text = f"q-{r['timestamp']}", r["content"]
            if text.lstrip().casefold().startswith(NOT_TYPED):
                continue
        else:
            continue
        if text is None or not text.strip() or "<cross-session-message" in text \
                or text.lstrip().casefold().startswith(SCHEDULED):
            continue
        at = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
        head = " ".join(text.split())[:HEAD]
        same = [k for k, s in enumerate(found) if s.head == head and abs(s.at - at) < timedelta(minutes=15)]
        if at < since:
            continue
        if not same:
            found.append(Said(uid, at, head))
        else:
            s0 = found[same[0]]
            found[same[0]] = Said(s0.id, s0.at, s0.head, (*s0.aka, uid))
    return sorted(found, key=lambda s: s.at)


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


_PEER_TAG = re.compile(r'<cross-session-message\b[^>]*\bfrom-name="([^"]*)"[^>]*>\s*(.*)', re.S)


def heard_messages(lines: Iterable[str], since: datetime) -> list[Heard]:
    """Messages other sessions sent the dispatcher at or after `since`, oldest first.

    Two shapes in the record: a peer turn (between turns), or a queued_command attachment (arrived mid-turn).
    A message seen in both shapes is kept once, by sender and opening words.
    """
    seen: dict[tuple[str, str], Heard] = {}
    for line in lines:
        if '"peer"' not in line and "queued_command" not in line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(r.get("timestamp"), str):
            continue
        o, att = r.get("origin"), r.get("attachment")
        if r.get("type") == "user" and isinstance(o, dict) and o.get("kind") == "peer":
            mid, who, body = str(o.get("msg_id") or r.get("uuid")), str(o.get("name") or o.get("from") or "?"), \
                str(o.get("body") or "")
        elif r.get("type") == "attachment" and isinstance(att, dict) and att.get("type") == "queued_command" \
                and (m := _PEER_TAG.match(str(att.get("prompt") or "").lstrip())):
            mid, who, body = str(r.get("uuid")), m.group(1), m.group(2).split("</cross-session-message>")[0]
        else:
            continue
        at = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
        head = " ".join(body.split())[:HEAD]
        if at >= since and (who, head) not in seen:
            seen[(who, head)] = Heard(mid, at, who, head, " ".join(body.strip().split("\n", 1)[0].split()))
    return sorted(seen.values(), key=lambda s: s.at)
