"""Open works where someone has to act now, as the project's shared watcher says (fix the first red at once). Pure."""
import re
from datetime import datetime

from behind import working
from reconcile import GRACE
from state_model import RedPr, State, Worktree

ACTION = 10   # the watcher's exit code «someone has to act»; 2 = the code host did not answer: unknown, never held

# The watcher's own one-line reasons, by their fixed beginning: does the work stand until its session acts?
REASONS: tuple[tuple[str, bool], ...] = (
    ("conflicts with main", True),
    ("required check failed", True),
    ("required check will fail", True),
    ("required check never reported", True),
    ("ready but auto-merge is not armed", True),
    ("review decision is", True),
    ("stalled", True),
    ("still a draft", False),            # every draft says so: holding on it would stop publishing for good
    ("main is red", False),              # not this work's fault
    ("closed without merging", False),
)


def short(last_line: str) -> str:
    """«19:40 action: required check failed: lint» → «required check failed: lint»."""
    return re.sub(r"^\d\d:\d\d \w+: ", "", last_line.strip())


def holds(p: RedPr) -> bool:
    if p.code != ACTION:
        return False
    return next((stop for head, stop in REASONS if p.reason.startswith(head)), True)   # an unknown reason holds, shown as is


def holes(st: State, now: datetime) -> list[str]:
    code = {s.name: s.code for s in st.sessions}
    if not any(isinstance(code[n], Worktree) for n in working(st)):
        return []
    if st.red is None or now - st.red.at > GRACE:
        return ["состояние открытых работ не смотрели больше 30 минут — ctl.py red"]
    return [f"{p.session}: работа {p.pr} стоит — {p.reason} — скажи ей и отметь ctl.py red-told {p.session} --msg N"
            for p in st.red.prs if p.session and holds(p) and not p.told]
