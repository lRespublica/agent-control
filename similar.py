"""Which of the owner's rulings a new request may repeat: the share of its rare word stems they hold. Pure."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

_WORD = re.compile(r"\w+")
STEM = 5          # Russian endings change the tail: the first letters of a word stand for it
MIN_LEN = 4       # shorter words are particles and prepositions
MIN_COVER = 0.4   # chosen on 352 rulings and 88 requests: an answered question is found, an unrelated one finds nothing
SHOWN = 5


def stems(text: str) -> frozenset[str]:
    return frozenset(w[:STEM] for w in _WORD.findall(text.lower()) if len(w) >= MIN_LEN and not w.isdigit())


def similar(query: str, docs: Sequence[tuple[str, str]]) -> list[str]:
    """Ids of the docs holding at least MIN_COVER of the query's stem weight, a stem weighing more the rarer it is."""
    sets = [(i, stems(t)) for i, t in docs]
    df: dict[str, int] = {}
    for _, s in sets:
        for x in s:
            df[x] = df.get(x, 0) + 1
    weight = {x: math.log((len(sets) + 1) / df.get(x, 0.5)) for x in stems(query)}
    total = sum(weight.values())
    if not total:
        return []
    scored = sorted(((sum(w for x, w in weight.items() if x in s) / total, i) for i, s in sets), reverse=True)
    return [i for c, i in scored if c >= MIN_COVER][:SHOWN]
