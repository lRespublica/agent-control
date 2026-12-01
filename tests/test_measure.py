import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import measure  # noqa: E402
import usage  # noqa: E402

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def rec(mins: float, **kw: object) -> str:
    return json.dumps({"timestamp": (T0 + timedelta(minutes=mins)).isoformat().replace("+00:00", "Z"), **kw})


def test_wakeups_are_sorted_by_who_woke_the_dispatcher() -> None:
    lines = [rec(0, type="user", origin={"kind": "peer", "name": "alpha"}, isMeta=True, message={"content": "x"}),
             rec(1, type="user", origin={"kind": "human"}, message={"content": "привет"}),
             rec(2, type="user", origin={"kind": "task-notification"}, message={"content": "<task-notification>"}),
             rec(3, type="user", isMeta=True, message={"content": "Плановая проверка"}),
             rec(4, type="user", isMeta=True, message={"content": [{"type": "text", "text": "skill body"}]}),
             rec(5, type="user", message={"content": [{"type": "tool_result", "content": "ok"}]}),
             rec(6, type="attachment", attachment={"type": "queued_command"})]
    assert [w.src for w in measure.wakeups(lines)] == ["session", "owner", "timer", "timer"]


def test_cache_misses_are_bucketed_by_the_pause_in_each_conversation() -> None:
    def a(mins: float, conv: str, sub: bool) -> usage.Answer:
        return usage.Answer(T0 + timedelta(minutes=mins), "claude-opus-5-5", "s", sub, (0, 0, 0, 1000, 0), conv)
    ans = [a(0, "m", False), a(3, "m", False), a(66, "m", False), a(67, "m", False), a(127, "m", False),
           a(0, "h", True), a(4, "h", True), a(10, "h", True)]
    main = measure.pauses([x for x in ans if not x.sub], measure.MAIN_BUCKETS)
    assert {k: n for k, (n, _) in main.items()} == {"первый": 1, "<5": 2, "5–58": 0, "58–62": 1, ">62": 1}
    sub = measure.pauses([x for x in ans if x.sub], measure.SUB_BUCKETS)
    assert {k: n for k, (n, _) in sub.items()} == {"первый": 1, "<5": 1, "≥5": 1}


def test_blocking_answer_time_is_to_the_first_message_to_that_session() -> None:
    blocking = [(T0, "alpha"), (T0 + timedelta(minutes=30), "vms")]
    sent = [(T0 - timedelta(minutes=1), "alpha"), (T0 + timedelta(minutes=4), "other"), (T0 + timedelta(minutes=6), "alpha")]
    assert measure.answer_minutes(blocking, sent) == [6.0]               # vms never answered: not a zero
    assert measure.median_max([]) is None
    assert measure.median_max([6.0, 2.0, 10.0]) == (6.0, 10.0)


def test_counter_growth_skips_a_reset() -> None:
    pts = [(T0, 90), (T0 + timedelta(hours=1), 95), (T0 + timedelta(hours=2), 1), (T0 + timedelta(hours=3), 4)]
    assert measure.growth(pts) == 8
    assert measure.growth(pts[:1]) is None
