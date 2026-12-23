"""The published data as one line per record: the summary and owner.json are both built from these lines. Pure."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]

# Clock stamps of the snapshot itself: left out of the summary, and only while they hold a number or a time.
NOISE = frozenset({"now", "records_at", "usage.at", "checked.at", "checked.next_by"})
_STAMP = re.compile(r'"?[0-9T:+\-. ]+"?')


def _dump(v: object) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _key(x: Json) -> str:
    """A record's own id; a record without one is named by its content, so an insertion moves nothing else."""
    i = x.get("id") if isinstance(x, dict) else None
    if isinstance(i, str) and i and not any(c in i for c in "]\t\n#~"):
        return i
    return "#" + hashlib.sha1(_dump(x).encode()).hexdigest()[:10]


def _plain(k: str) -> bool:
    return not any(c in k for c in ".[\t\n")


def lines(data: Mapping[str, Json]) -> list[str]:
    """`key`, `key[id]` or `key.sub`, a tab, the value as one-line JSON; a repeated id gets «~2», «~3» as the page does."""
    out: list[str] = []
    for k, v in data.items():
        if not _plain(k):
            raise ValueError(f"ключ верхнего уровня {k!r} не годится для записи")
        if isinstance(v, list) and v:
            seen: Counter[str] = Counter()
            for x in v:
                b = _key(x)
                seen[b] += 1
                out.append(f"{k}[{b if seen[b] == 1 else f'{b}~{seen[b]}'}]\t{_dump(x)}")
        elif isinstance(v, dict) and v and all(_plain(s) and "]" not in s for s in v):
            out += [f"{k}.{s}\t{_dump(x)}" for s, x in v.items()]
        else:
            out.append(f"{k}\t{_dump(v)}")
    return out


def rebuild(ls: Sequence[str]) -> dict[str, Json]:
    """The data back from its lines; export publishes this, so nothing outside the lines can be published."""
    out: dict[str, Json] = {}
    for line in ls:
        path, raw = line.split("\t", 1)
        v: Json = json.loads(raw)
        cut = min((i for i in (path.find("."), path.find("[")) if i >= 0), default=len(path))
        k, kind = path[:cut], path[cut:cut + 1]
        if kind == "[":
            lst = out.setdefault(k, [])
            assert isinstance(lst, list)
            lst.append(v)
        elif kind == ".":
            d = out.setdefault(k, {})
            assert isinstance(d, dict)
            d[path[cut + 1:]] = v
        else:
            out[k] = v
    return out


@dataclass(frozen=True)
class Added:
    path: str
    raw: str


@dataclass(frozen=True)
class Gone:
    path: str
    raw: str


@dataclass(frozen=True)
class Edited:
    path: str
    old: str
    new: str


@dataclass(frozen=True)
class Renamed:   # the same record under a new key: equal in everything but its own id
    old: str
    new: str


type Change = Added | Gone | Edited | Renamed


def _map(ls: Sequence[str]) -> dict[str, str]:
    """Path → value, the snapshot's own stamps left out."""
    m = dict(x.split("\t", 1) for x in ls)
    return {p: v for p, v in m.items() if not (p in NOISE and _STAMP.fullmatch(v))}


def _top(path: str) -> str:
    return re.split(r"[.\[#]", path, maxsplit=1)[0]


def _body(raw: str) -> str:
    v = json.loads(raw)
    return _dump({k: x for k, x in v.items() if k != "id"} if isinstance(v, dict) else v)


def _own_id(raw: str) -> object:
    v = json.loads(raw)
    return v.get("id") if isinstance(v, dict) else None


def changes(old: Sequence[str], new: Sequence[str]) -> list[Change]:
    """Everything that differs, by record key. A record found under a new key — same content but its id, or the same
    own id — is a rename, followed by its edit when the content moved too."""
    o, n = _map(old), _map(new)
    gone = [p for p in o if p not in n]
    by_body: dict[tuple[str, str], list[str]] = defaultdict(list)
    by_id: dict[tuple[str, str], list[str]] = defaultdict(list)
    for p in gone:
        by_body[(_top(p), _body(o[p]))].append(p)
        if isinstance(i := _own_id(o[p]), str):
            by_id[(_top(p), i)].append(p)
    used: set[str] = set()

    def take(pool: list[str]) -> str | None:
        while pool:
            if (p := pool.pop(0)) not in used:
                used.add(p)
                return p
        return None
    out: list[Change] = []
    for p, v in n.items():
        if p in o:
            if o[p] != v:
                out.append(Edited(p, o[p], v))
            continue
        i = _own_id(v)
        was = take(by_body[(_top(p), _body(v))]) or (take(by_id[(_top(p), i)]) if isinstance(i, str) else None)
        if was is None:
            out.append(Added(p, v))
            continue
        out.append(Renamed(was, p))
        if _body(o[was]) != _body(v):
            out.append(Edited(p, o[was], v))
    return out + [Gone(p, o[p]) for p in gone if p not in used]


def apply(old: Sequence[str], ch: Sequence[Change]) -> dict[str, str]:
    """What the reader holds after the old snapshot and the changes: renamed records keep their old value."""
    m = _map(old)
    for c in ch:
        match c:
            case Added(p, v) | Edited(p, _, v):
                m[p] = v
            case Gone(p, _):
                del m[p]
            case Renamed(a, b):
                m[b] = m.pop(a)
    return m


def covers(old: Sequence[str], ch: Sequence[Change], new: Sequence[str]) -> bool:
    """Nothing of the new snapshot is left unread: old plus the changes is the new one, a renamed record's id aside."""
    got, want = apply(old, ch), _map(new)
    renamed = {c.new for c in ch if isinstance(c, Renamed)} - {c.path for c in ch if isinstance(c, Edited)}
    return got.keys() == want.keys() and all(got[p] == want[p] or (p in renamed and _body(got[p]) == _body(want[p]))
                                              for p in want)


def _keyed(xs: Sequence[object]) -> dict[str, object]:
    seen: Counter[str] = Counter()
    out: dict[str, object] = {}
    for x in xs:
        b = _key(x)  # pyright: ignore[reportArgumentType]
        seen[b] += 1
        out[b if seen[b] == 1 else f"{b}~{seen[b]}"] = x
    return out


def _diff(path: str, a: object, b: object, out: list[str]) -> None:
    """Changed leaves only: objects field by field, lists element by element (by own key), anything else was → is."""
    if isinstance(a, dict) and isinstance(b, dict):
        for f in sorted(set(a) | set(b)):
            if f not in a or f not in b:
                out.append(f"~ {path}.{f}: {_dump(a[f]) if f in a else '(нет)'} → {_dump(b[f]) if f in b else '(нет)'}")
            elif a[f] != b[f]:
                _diff(f"{path}.{f}", a[f], b[f], out)
    elif isinstance(a, list) and isinstance(b, list):   # elements by their own key, as records are
        ka, kb = _keyed(a), _keyed(b)
        for k, x in kb.items():
            if k not in ka:
                out.append(f"~ {path}: + {_dump(x)}")
            elif ka[k] != x:
                _diff(f"{path}[{k}]", ka[k], x, out)
        out += [f"~ {path}: − {k}" for k in ka if k not in kb]
    else:
        out.append(f"~ {path}: {_dump(a)} → {_dump(b)}")


def _key_of(path: str) -> str:
    return path[path.index("[") + 1:-1] if "[" in path else path


def render(ch: Sequence[Change]) -> list[str]:
    """«+» new record, «−» gone (its key), «~» changed fields only (field: was → is), «=» renames counted per list."""
    out: list[str] = []
    renames: dict[str, list[Renamed]] = defaultdict(list)
    for c in ch:
        match c:
            case Added(p, v):
                out.append(f"+ {p}\t{v}")
            case Gone(p, _):
                out.append(f"− {p}")
            case Edited(p, a, b):
                _diff(p, json.loads(a), json.loads(b), out)
            case Renamed():
                renames[_top(c.new)].append(c)
    for top, rs in renames.items():
        named = [r for r in rs if not _key_of(r.old).startswith("#") and _key_of(r.old) != _key_of(r.new)]
        out.append(f"= {top}: {len(rs)} записей под новыми ключами (что в них поменялось — строками «~» выше)"
                   + (f"; напр. {_key_of(named[0].old)} → {_key_of(named[0].new)}" if named else ""))
    return out
