"""Parsers for the read-only sources. Pure: text in, typed value out; bad input raises SourceError."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from typing import Sequence, cast


class SourceError(ValueError):
    pass


def to_json(v: object) -> object:
    if isinstance(v, (list, tuple)):
        return [to_json(x) for x in cast(list[object], v)]
    if is_dataclass(v) and not isinstance(v, type):
        return asdict(v)
    raise TypeError(f"не запись и не список записей: {type(v).__name__}")


@dataclass(frozen=True)
class NetState:
    fingerprint: str | None              # hash of gateway + interface; None = no default route
    fails: tuple[tuple[str, int], ...]   # consecutive failed probes per host
    first_fail: tuple[tuple[str, str], ...]  # failing host → ISO of the first failure in the current run
    changes: tuple[str, ...]             # ISO times the fingerprint changed (today and earlier, newest last)


@dataclass(frozen=True)
class Probe:
    host: str
    status: int | None   # HTTP status; any status means reachable
    seconds: float
    error: str | None


DOWN_AFTER = 3  # "longer than two probes in a row"


def parse_route(text: str) -> str | None:
    """Fingerprint of `ip route show default`: a hash of the first route's gateway and interface; None if no route."""
    import hashlib
    for line in text.splitlines():
        parts = line.split()
        if parts[:1] == ["default"] and "dev" in parts:
            gw = parts[parts.index("via") + 1] if "via" in parts else ""
            dev = parts[parts.index("dev") + 1]
            return hashlib.sha256(f"{gw}|{dev}".encode()).hexdigest()[:12]
    return None


def net_step(prev: NetState | None, fingerprint: str | None, probes: Sequence[Probe], now: datetime) -> NetState:
    """Next network state: records a fingerprint change and when each host has been unreachable since."""
    at = now.isoformat(timespec="minutes")
    changes = prev.changes if prev else ()
    if prev is not None and fingerprint != prev.fingerprint:
        changes = (*changes, at)[-50:]
    fails = dict(prev.fails) if prev else {}
    first = dict(prev.first_fail) if prev else {}
    for p in probes:
        if p.status is None:
            fails[p.host] = fails.get(p.host, 0) + 1
            first.setdefault(p.host, at)
        else:
            fails[p.host] = 0
            first.pop(p.host, None)
    return NetState(fingerprint, tuple(sorted(fails.items())), tuple(sorted(first.items())), changes)


def outages(st: NetState) -> list[tuple[str, str]]:
    """Hosts unreachable for DOWN_AFTER probes or more, with the time the first failure was seen."""
    fails = dict(st.fails)
    return [(h, t) for h, t in st.first_fail if fails.get(h, 0) >= DOWN_AFTER]
