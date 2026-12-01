"""The message protocol's count: incoming kinds per session, and how old each card is. Pure."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from reconcile import Heard
from state_model import PROTO_KEYS, PROTOS, Mark

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
STALE = timedelta(minutes=60)   # the protocol asks a working session to touch its card at least hourly


def _window(marks: Sequence[Mark], now: datetime, span: timedelta) -> str:
    c = Counter(m.proto for m in marks if now - m.at <= span)
    parts = [f"{PROTOS[k]} {c[k]}" for k in PROTO_KEYS if c[k]] + ([f"без вида {c[None]}"] if c[None] else [])
    return ", ".join(parts) or "—"


def counts(heard: Sequence[Heard], marks: Sequence[Mark], now: datetime) -> list[str]:
    """Per session that wrote within a day or has unmarked messages: kinds for the last hour and day, unmarked."""
    got = [m for m in marks if m.kind == "heard"]
    done = {m.id for m in got}
    unmarked = Counter(h.who for h in heard if h.id not in done)
    who = sorted({m.who for m in got if now - m.at <= DAY} | set(unmarked))
    return [f"{w}: за час {_window(mine, now, HOUR)}; за сутки {_window(mine, now, DAY)}"
            + (f"; не отмечено {unmarked[w]}" if unmarked[w] else "")
            for w in who for mine in [[m for m in got if m.who == w]]]


def card_ages(updated: Mapping[str, datetime], now: datetime) -> list[str]:
    return [f"{n}: карточка {int((now - t).total_seconds() // 60)} мин назад" + (" — старше часа" if now - t > STALE else "")
            for n, t in sorted(updated.items(), key=lambda x: x[1])]
