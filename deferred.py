"""Work put off until a condition: which conditions have come and the work still waits. Pure."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from state_model import Deferred, Finished, Later, Running, State, When, orders

# Conditions the tool sees for itself: no day of silence once they come.
SEEN: frozenset[When] = frozenset({"pause_lifted", "session_up", "merged", "date", "stand_free", "limit", "key"})


def task_starts(st: State) -> list[datetime]:
    return [t.phase.started for t in orders(st.timing.tasks if st.timing else ()) if isinstance(t.phase, (Running, Finished))]


def met_at(d: Deferred, lt: Later, now: datetime, starts: Sequence[datetime] = (),
           heard: Mapping[str, Sequence[datetime]] | None = None) -> datetime | None:
    """When the condition came: a mark of that kind after the item (same work for «merged»), the date, or what the tool sees.

    starts — when sessions started tasks (work goes, so no pause); heard — when each session wrote to the dispatcher.
    """
    base = d.moved or d.at
    if d.when == "date":
        due = datetime.fromisoformat(d.text)
        due = due if due.tzinfo else due.astimezone()
        return due if now >= due else None
    hits = [h.at for h in lt.happened if h.kind == d.when and h.at >= base and (d.when not in ("merged", "limit") or h.text == d.text)]
    if d.when == "pause_lifted":
        offs = [p.at for p in lt.pause if not p.on and p.at >= base]
        if offs:
            return min(offs)                       # the owner's recorded word outweighs the sign
        if not (lt.pause and lt.pause[-1].on):     # a recorded pause that is still on: started tasks prove nothing
            hits += [t for t in starts if t > base]
    if d.when == "session_up":
        hits += [t for t in (heard or {}).get(d.text, ()) if t > base]
    return min(hits) if hits else None


def overdue(lt: Later, now: datetime, starts: Sequence[datetime] = (),
            heard: Mapping[str, Sequence[datetime]] | None = None) -> list[tuple[Deferred, datetime]]:
    """Open items whose condition came with no «still waiting, because…» since; a dispatcher-only mark waits `after` first."""
    out = []
    for d in lt.items:
        m = met_at(d, lt, now, starts, heard)
        grace = timedelta(0) if d.when in SEEN else lt.after
        if d.closed is None and m is not None and now - m > grace and not any(n.at >= m for n in d.notes):
            out.append((d, m))
    return out
