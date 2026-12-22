"""A session keeps its own estimates (23 Dec): written in one line, waits apart from work, a reason asked at once."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import deferred  # noqa: E402
import owner_data  # noqa: E402
import reconcile  # noqa: E402
import timing  # noqa: E402
from state_model import ParseError, parse_state  # noqa: E402
from test_ctl import ago, exchange, load, ok, refused, run, state, timing_ready  # noqa: E402

ME = "proj-96"   # the card `seed` makes


def put(tmp: Path, **task: object) -> None:
    """Rewrite the first task's own fields: a test cannot wait an hour."""
    import json
    s = state(tmp)
    s["timing"]["tasks"][0].update(task)
    parse_state(s)
    (tmp / "state.json").write_text(json.dumps(s))


def test_an_estimate_is_one_line_and_needs_no_setting_questions(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "question-add", "--stage", "set", "--text", "Чтобы что?")
    assert "Чтобы что?" in refused(tmp_path, "task", ME, "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "т",
                               "--slow-spots-none", "т", "--what", "Прогон", "--minutes", "5", "--basis", "x")   # stays with task
    r = run(tmp_path, "estimate", ME, "--what", "Отчёт", "--minutes", "40", "--start", ago(10)[11:16])
    assert r.returncode == 0 and r.stdout.startswith("T-1"), r.stderr
    t = load(tmp_path).timing.tasks[0]
    assert timing.is_own(t) and t.phase.kind == "running" and t.answers is None
    refused(tmp_path, "estimate", "nobody", "--what", "Отчёт", "--minutes", "40")
    refused(tmp_path, "estimate", ME, "--what", "Отчёт", "--minutes", "40", "--start", ago(90))     # not after the fact
    refused(tmp_path, "estimate", ME, "--what", "Отчёт", "--minutes", "0")


def test_waits_are_not_the_sessions_work(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    put(tmp_path, started=ago(90), waited=[{"on": "tests", "start": ago(80), "end": ago(40)}, {"on": "github", "start": ago(20)}])
    refused(tmp_path, "task-wait", "T-1", "--by", ME, "--on", "stand")                # one wait at a time
    ok(tmp_path, "task-done", "T-1", "--by", ME)                                      # 90 - 40 - 20 = 30: as estimated, the open wait ends too
    out = run(tmp_path, "estimates").stdout
    assert f"| T-1 | {ME} | Правка | 30 | 30 | очередь тестов 40, очередь GitHub 20 | совпало |" in out
    assert f"| {ME} | 1 | 0 | 30 | 30 | 60 | совпало |" in out
    refused(tmp_path, "task-wait", "T-1", "--by", ME, "--over")


def test_a_wait_starts_and_ends_and_belongs_to_its_session(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "session", "alpha", "--about", "Другое", "--where", "Идёт")
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    refused(tmp_path, "task-wait", "T-1", "--by", "alpha", "--on", "stand")
    refused(tmp_path, "task-wait", "T-1", "--by", ME, "--over")
    ok(tmp_path, "task-wait", "T-1", "--by", ME, "--on", "stand")
    assert timing.deadline(load(tmp_path).timing.tasks[0]) is None                    # its time stands still
    ok(tmp_path, "task-wait", "T-1", "--by", ME, "--over")
    assert timing.deadline(load(tmp_path).timing.tasks[0]) is not None


@pytest.mark.parametrize("waited", [
    [{"on": "tests", "start": ago(100)}],                                                          # before the start
    [{"on": "tests", "start": ago(40), "end": ago(50)}],                                           # ends before it starts
    [{"on": "tests", "start": ago(40), "end": ago(20)}, {"on": "github", "start": ago(30)}],        # overlaps
    [{"on": "tests", "start": ago(40)}, {"on": "github", "start": ago(30)}],                        # two open
    [{"on": "lunch", "start": ago(40)}]])
def test_the_parser_refuses_impossible_waits(tmp_path: Path, waited: list[dict[str, str]]) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    with pytest.raises(ParseError):
        put(tmp_path, started=ago(60), waited=waited)


def test_a_miss_is_explained_by_the_session_and_shown_at_its_next_estimate(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    put(tmp_path, started=ago(60))
    assert "почему" in refused(tmp_path, "task-done", "T-1", "--by", ME)
    ok(tmp_path, "task-done", "T-1", "--by", ME, "--cause", "Не прогнала проверку типов заранее")
    r = run(tmp_path, "estimate", ME, "--what", "Ещё правка", "--minutes", "10")
    assert "в 2 раза дольше" in r.stdout and "C-1, раз: 1 — Не прогнала проверку типов заранее" in r.stdout
    put(tmp_path)
    ok(tmp_path, "task-more", "T-2", "--by", ME, "--minutes", "20", "--why", "Нашла второй случай")   # no order asked of its own
    s = state(tmp_path)
    s["timing"]["tasks"][1]["started"] = ago(45)
    (tmp_path / "state.json").write_text(__import__("json").dumps(s))
    assert "C-1: Не прогнала" in refused(tmp_path, "task-done", "T-2", "--by", ME)
    ok(tmp_path, "task-done", "T-2", "--by", ME, "--repeat", "C-1")
    c = load(tmp_path).timing.causes
    assert [(x.id, x.times) for x in c] == [("C-1", 2)] and load(tmp_path).timing.tasks[1].cause == c[0].text


def order(tmp: Path, what: str = "Правка", *more: str, asked: int = 0) -> None:
    ok(tmp, "task", ME, "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "т", "--slow-spots-none", "т",
       "--what", what, "--minutes", "30", "--basis", "мерка", "--at", ago(asked), *more)


def test_a_sessions_own_estimate_never_blocks_the_dispatcher(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Прогон на стенде", "--minutes", "30")
    put(tmp_path, asked=ago(200), started=ago(200))
    at = datetime.now().astimezone() - timedelta(minutes=45)
    exchange(tmp_path, ("to", ME, "По T-1 отметь ожидание", at))
    ok(tmp_path, "reconcile", "1", "--none")
    ok(tmp_path, "checked")
    assert "своя оценка истекла" in run(tmp_path, "tick-status").stdout
    ok(tmp_path, "task-more", "T-1", "--minutes", "400", "--why", "долгий")            # and a deferred work is not due by it
    assert deferred.task_starts(load(tmp_path)) == []
    ok(tmp_path, "task-done", "T-1")                                                  # closed for it, with no reason: no hole either
    ok(tmp_path, "checked")


def test_a_sessions_marks_hide_nothing_about_the_dispatchers_task(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    order(tmp_path, asked=300)
    ok(tmp_path, "task-start", "T-1", "--at", ago(300))
    ok(tmp_path, "task-wait", "T-1", "--by", ME, "--on", "answer")
    assert "оценка истекла" in refused(tmp_path, "checked")                           # its deadline does not stand still
    ok(tmp_path, "task-done", "T-1", "--cut", "снята", "--at", ago(100))              # before the wait began: the wait falls away
    assert load(tmp_path).timing.tasks[0].waited == ()
    order(tmp_path, "Другое дело", asked=60)
    ok(tmp_path, "estimate", ME, "--what", "Своя правка", "--minutes", "30")
    assert "начало не отмечено" in refused(tmp_path, "checked")                       # its own record is no excuse
    assert "нет слова владельца" in refused(tmp_path, "task", ME, "--step-of", "T-3", "--premise", "замер", "--source", "path:/", "--advances", "т",
                                            "--slow-spots-none", "т", "--what", "Своя правка", "--minutes", "5", "--basis", "x")


def test_a_forgotten_wait_is_said_at_the_tick(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    put(tmp_path, started=ago(200), waited=[{"on": "github", "start": ago(90)}])
    assert "ждёт (очередь GitHub) уже 9" in run(tmp_path, "tick-status").stdout
    now = datetime.now().astimezone()
    task = owner_data.build(load(tmp_path), now, now)["agents"][0]["task"]
    assert "due" not in task and task["waits_on"] == "очередь GitHub"


def test_a_term_named_with_no_record_is_said_at_the_tick(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    exchange(tmp_path, ("from", ME, "ГОТОВО | правка | Оценка: 40 минут на отчёт", datetime.now().astimezone() - timedelta(minutes=45)))
    assert f"срок назван, записи нет" in run(tmp_path, "tick-status").stdout
    assert f"{ME} «Оценка: 40 мин»" in run(tmp_path, "tick-open").stdout
    ok(tmp_path, "estimate", ME, "--what", "Отчёт", "--minutes", "40", "--start", ago(50))
    assert "срок назван" not in run(tmp_path, "tick-status").stdout


@pytest.mark.parametrize("text,term", [
    ("Моя оценка 40–60 минут", "Моя оценка 40–60 мин"), ("займёт около 2,5 часа", "займёт около 2,5 час"), ("пришлю к 08:30", "пришлю к 08:30"),
    ("буду готова через 15 минут", "готова через 15 мин"), ("Ещё около 20 минут", "Ещё около 20 мин"), ("Готово к 05:30", "Готово к 05:30"),
    ("Оценка: 40 минут, не считая очереди", "Оценка: 40 мин"), ("Факт был 30 мин.\nТеперь оценка 20 мин", "оценка 20 мин"),
    ("Факт: 40 минут", ""), ("оценки не давала, вышло 40 минут", ""), ("оценка и факт: вышло 45 мин", ""), ("тест шёл 12 минут", ""),
    ("ГОТОВО | отчёт | факт 30 мин, оценка 30 мин", ""), ("Ещё 15 минут назад тест был красным", ""), ("ещё 3 теста, прогон 12 минут", ""),
    ("Оценка истекла 40 мин назад", "")])
def test_what_counts_as_naming_a_term(text: str, term: str) -> None:
    assert reconcile.term(text) == term


@pytest.mark.parametrize("est,fact,words", [
    (40, 100, "в 2,5 раза дольше"), (100, 50, "в 2 раза быстрее"), (10, 50, "в 5 раз дольше"), (10, 210, "в 21 раз дольше"),
    (30, 31, "совпало"), (30, 0, "меньше минуты")])
def test_how_far_off_is_said_in_words(est: int, fact: int, words: str) -> None:
    assert timing.times_off(est, fact) == words


def test_the_page_gets_waits_and_totals(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "estimate", ME, "--what", "Правка", "--minutes", "30")
    put(tmp_path, started=ago(100), waited=[{"on": "tests", "start": ago(80), "end": ago(40)}])
    ok(tmp_path, "task-done", "T-1", "--by", ME, "--cause", "Два круга правок")
    now = datetime.now().astimezone()
    d = owner_data.build(load(tmp_path), now, now)
    e = next(x for x in d["events"] if x["k"] == "task")
    assert (e["est"], e["fact"], e["times"], e["waits"], e["cause"]) == (30, 60, "в 2 раза дольше", "очередь тестов 40", "Два круга правок")
    assert d["est_totals"] == [{"a": owner_data.short(ME), "n": 1, "missed": 1, "est": 30, "fact": 60, "waits": 40, "times": "в 2 раза дольше"}]


def test_rows_kept_by_hand_count_only_with_both_numbers(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    s = state(tmp_path)
    row = {"at": ago(60), "session": ME, "what": "Отчёт", "estimate": "5–10", "fact": "~20", "cause": "очередь"}
    s["timing"]["past"] = [row | {"minutes": {"estimate": 10, "fact": 20}}, row | {"estimate": "к 05:15", "fact": "04:53"}]
    parse_state(s)
    (tmp_path / "state.json").write_text(__import__("json").dumps(s))
    out = run(tmp_path, "estimates").stdout
    assert "| 5–10 | ~20 |  | в 2 раза дольше ‼ | очередь |" in out and "| к 05:15 | 04:53 |  |  | очередь |" in out
    assert f"| {ME} | 1 | 1 | 10 | 20 | 0 | в 2 раза дольше |" in out
