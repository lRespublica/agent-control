import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import owner_data as od  # noqa: E402
from state_model import empty_state, parse_state  # noqa: E402

TZ = timezone(timedelta(hours=4))
NOW = datetime(2026, 11, 25, 17, 0, tzinfo=TZ)


def card(**kw: object) -> dict:
    return {"about": "Учит поля", "where": "Проверяем на форме", "todo": [], "waits": [],
            "updated": "2026-11-25T16:00+04:00", **kw}


def state(**extra: object) -> dict:
    s = empty_state()
    s["sessions"] = {"proj-forms": card(todo=["Передать два значения", "Показать на форме"],
                                            waits=[{"on": {"kind": "stand"}, "why": "Живая проверка",
                                                    "since": "2026-11-25T16:44+04:00", "mode": "parallel"}]),
                     "finisher": card()}
    s["owner_asks"] = [{"id": "A-1", "what": "Можно ли войти?", "from": "proj-forms",
                        "since": "2026-11-25T16:30+04:00", "action": "войти", "state": "open", "reply": "готово",
                        "minutes": 2}]
    s["decisions"] = [
        {"id": "D-1", "what": "a", "why": "b", "at": "2026-11-25T15:00+04:00", "undo": "no", "session": "finisher"},
        {"id": "D-2", "what": "c", "why": "d", "at": "2026-11-25T15:10+04:00", "undo": "yes", "undo_how": "скажи"},
        {"id": "D-3", "what": "g", "why": "h", "at": "2026-11-25T18:00+04:00", "undo": "no", "session": "finisher"}]
    s["milestones"] = [{"id": "M-1", "at": "2026-11-25T16:10+04:00", "session": "proj-forms", "text": "Основа в продукте"}]
    s.update(extra)
    return s


def build(records_at: datetime = NOW, **extra: object) -> dict:
    return od.build(parse_state(state(**extra)), NOW, records_at)


def test_agents_are_the_cards_with_steps_and_waits() -> None:
    d = build()
    assert [a["id"] for a in d["agents"]] == ["forms", "finisher"]   # active = has a card
    f = d["agents"][0]
    assert f["steps"] == [["d", "Основа в продукте", od.ms(NOW - timedelta(minutes=50))],
                          ["n", "Передать два значения"], ["t", "Показать на форме"]]
    assert "очереди на тестовый стенд" in f["wait"] and "не стоит" in f["wait"] and not f["stands"]


def test_events_kinds_and_never_future() -> None:
    d = build()
    assert {e["k"] for e in d["events"]} == {"ask", "auto", "done"}
    assert all(e["t"] <= d["now"] for e in d["events"])
    auto = {e["x"]: e for e in d["events"] if e["k"] == "auto"}
    assert auto["a"]["undo"] == "" and auto["c"]["undo"] == "скажи" and auto["c"]["a"] == ""
    ask = next(e for e in d["events"] if e["k"] == "ask")
    assert ask["end"] is None and ask["reply"] == "готово" and ask["a"] == "forms"


def test_owner_rulings_with_their_agent() -> None:
    d = build(rulings=[{"id": "R-1", "at": "2026-11-25T16:54+04:00", "text": "Отложить две работы", "session": "finisher"}])
    assert [(e["x"], e["approx"], e["a"]) for e in d["events"] if e["k"] == "you"] == [("Отложить две работы", 0, "finisher")]


def test_stale_and_no_ahead() -> None:
    assert build(records_at=NOW - timedelta(hours=2))["stale"] and not build()["stale"]
    assert build()["ahead"] == []                                       # the owner removed «Впереди»


def test_outages_only_while_work_stands_on_network() -> None:
    down = [{"host": "api.github.com", "since": "2026-11-25T16:50+04:00"}]
    assert od.build(parse_state(state()), NOW, NOW, (), down)["outages"] == []   # nobody stands on it
    s = state()
    s["sessions"]["finisher"]["waits"] = [{"on": {"kind": "network"}, "why": "Нет связи с GitHub",
                                           "since": "2026-11-25T16:50+04:00", "mode": "blocked"}]
    d = od.build(parse_state(s), NOW, NOW, (), down)
    assert d["outages"] == [{"host": "github", "since": od.ms(NOW - timedelta(minutes=10))}]


def test_closed_request_carries_the_answer() -> None:
    asks = [{"id": "A-1", "what": "Можно ли?", "from": "finisher", "since": "2026-11-25T16:30+04:00",
             "action": "Ответить", "state": "done", "closed": "2026-11-25T16:38+04:00", "answer": "Да"}]
    e = next(e for e in build(owner_asks=asks)["events"] if e["k"] == "ask")
    assert e["answer"] == "Да" and e["end"] is not None


def test_the_round_result_is_shown_with_its_date_and_the_counts_of_that_time() -> None:
    """The verdict text is the dispatcher's words from one moment; the counts beside it are built, never stored."""
    from datetime import datetime, timedelta, timezone
    import rounds
    from state_model import Round_, Rounds
    t0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone(timedelta(hours=4)))
    def r(h: int) -> Round_:
        return Round_(t0 + timedelta(hours=h), ("a",), ("Q-1",), ("Q-1",), 1, 0, 0, "x")
    rs = Rounds((r(0), r(1), r(5)), 40, (t0 + timedelta(hours=2), "оставляем"))
    s = rounds.summary(rs)
    assert s["rounds"] == 3 and s["result"] == "оставляем" and s["then"] == {"rounds": 2, "asked": 2, "answers": 2}
    assert s["result_at"] == int((t0 + timedelta(hours=2)).timestamp() * 1000)
