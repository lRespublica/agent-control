import json
from datetime import datetime, timedelta
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from forked import ctl_call  # noqa: E402
from state_model import ParseError, empty_state, parse_state  # noqa: E402


def run(tmp: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return ctl_call(args, ctl_env(tmp))


def ctl_env(tmp: Path) -> dict[str, str]:
    return {**os.environ, "CONTROL_STATE": str(tmp / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp / "log.jsonl"),
           "CONTROL_DIGEST": str(tmp / "DECISIONS.md"),
           "CONTROL_TRACKER": str(tmp / "tracker.md"), "CONTROL_CHRONICLE": str(tmp / "CHRONICLE.md"),
           "CONTROL_QUESTIONS": str(tmp / "QUESTIONS.md"), "CONTROL_HAMSTER_DIR": str(tmp / "hamster"),
           "CONTROL_GH": str(tmp / "gh") if (tmp / "gh").exists() else "false",
           "CONTROL_VM_TOOL": str(tmp / "vmtool") if (tmp / "vmtool").exists() else "false",
           "CONTROL_PROJECTS": str(tmp / "projects"), "CONTROL_USAGE_LOG": str(tmp / "usage.jsonl"),
           "CONTROL_COMPACTED_AT": str(tmp / "compacted-at"), "CONTROL_SEED": "7"}   # the lot is drawn with a fixed seed: a test gets the same questions every run   # never the real code host from a test


def state(tmp: Path) -> dict:
    return json.loads((tmp / "state.json").read_text())


def ok(tmp: Path, *args: str) -> None:
    r = run(tmp, *args)
    assert r.returncode == 0, r.stderr


def refused(tmp: Path, *args: str) -> str:
    before = (tmp / "state.json").read_text() if (tmp / "state.json").exists() else None
    r = run(tmp, *args)
    assert r.returncode != 0
    after = (tmp / "state.json").read_text() if (tmp / "state.json").exists() else None
    assert before == after, "refused command must not change the file"
    return r.stderr


def load(tmp: Path):  # noqa: ANN201
    import json
    from state_model import parse_state
    return parse_state(json.loads((tmp / "state.json").read_text()))


def seed(tmp: Path) -> None:
    ok(tmp, "session", "proj-96", "--about", "Типы обмена", "--where", "Вторая часть на проверках")


def test_full_flow(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "session", "proj-96", "--spec", "Клиент и сервер говорят одним языком",
       "--todo", "Вторая часть в продукте", "--todo", "Третья часть")
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--from", "proj-96", "--what", "Можно ли?", "--action", "Ответить",
       "--blocks", "Вторая часть", "--reply", "да", "--minutes", "1")
    ok(tmp_path, "wait", "proj-96", "--on", "owner:A-1", "ответ")
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "Перенос", "--why", "Стенд занят", "--undo", "yes", "--session", "proj-96")
    ok(tmp_path, "ruling", "Отложить до субботы", "--area", "product", "--about", ABOUT, "--session", "proj-96")
    ok(tmp_path, "session", "proj-96", "--todo-done", "1")
    ok(tmp_path, "rename", "proj-96", "proj-gamma")
    s = state(tmp_path)
    parse_state(s)
    c = s["sessions"]["proj-gamma"]
    assert c["todo"] == ["Третья часть"] and c["waits"][0]["on"] == {"kind": "owner", "ask": "A-1"}
    assert [m["text"] for m in s["milestones"]] == ["Вторая часть в продукте"]          # a done step is a milestone
    assert s["milestones"][0]["session"] == s["decisions"][0]["session"] == s["rulings"][0]["session"] == "proj-gamma"
    assert s["owner_asks"][0]["from"] == "proj-gamma"
    ok(tmp_path, "close", "A-1")                                                         # closing drops waits on it
    assert state(tmp_path)["sessions"]["proj-gamma"]["waits"] == []
    ok(tmp_path, "session-end", "proj-gamma")
    assert state(tmp_path)["sessions"] == {}
    ok(tmp_path, "check")


@pytest.mark.parametrize("args", [
    ("session", "nobody", "--spec", "x"),                       # new card without --about/--where
    ("session", "proj-96", "--about", ""),
    ("session", "proj-96", "--todo-done", "5"),
    ("session-end", "nobody"),
    ("rename", "nobody", "x"),
    ("rename", "proj-96", "proj-96"),
    ("ask", "--observed", "none", "A-1", "--urgency", "blocking", "--from", "x", "--what", "", "--action", "y"),
    ("close", "A-9"),
    ("decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "no", "--undo-how", "c"),
    ("decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "yes", "--session", "nobody"),
    ("milestone", "nobody", "x"),
    ("ruling", "x", "--area", "product", "--session", "nobody"),
    ("wait", "nobody", "--on", "stand", "x"),
    ("wait", "proj-96", "--on", "other-session", "x"),
    ("wait", "proj-96", "--on", "proj-96", "x"),
    ("wait", "proj-96", "--on", "owner:A-9", "x"),
    ("wait", "proj-96", "--on", "pr:abc", "x"),
    ("wait", "proj-96", "--on", "vm:vm-a", "x"),
    ("wait", "proj-96", "--on", "network:github", "x"),
    ("unwait", "proj-96", "--on", "stand"),
    ("event", "x", "y"),                                        # removed with /ops
    ("queue", "x", "--what", "a", "--mem", "1", "--min", "1", "--state", "waiting"),
    ("pr", "3981", "--stage", "code"),
    ("question", "Q-1", "--who", "x", "y"),
    ("migrate",),                                               # already v6
])
def test_refuses_bad_input(tmp_path: Path, args: tuple[str, ...]) -> None:
    seed(tmp_path)
    refused(tmp_path, *args)


@pytest.mark.parametrize("bad", ["Слить PR 1234", "после #567", "ждёт CI", "влито в main", "пуш в ветку", "Конфликт"])
def test_owner_text_guard(tmp_path: Path, bad: str) -> None:
    seed(tmp_path)
    assert "без номеров" in refused(tmp_path, "session", "proj-96", "--where", bad)


def test_guard_matches_whole_words_only(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "session", "proj-96", "--where", "Домен maintenance и PRO-версия")


def test_reword(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "старый", "--why", "b", "--undo", "yes", "--undo-how", "откат")
    ok(tmp_path, "reword", "decision", "D-1", "--what", "Первая часть в продукте", "--undo-how", "сказать диспетчеру")
    assert state(tmp_path)["decisions"][0]["what"] == "Первая часть в продукте"
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "w", "--action", "x")
    ok(tmp_path, "reword", "ask", "A-1", "--blocks", "Только три старые работы")
    ok(tmp_path, "milestone", "proj-96", "Старая веха")
    ok(tmp_path, "reword", "milestone", "Старая веха", "--text", "Новая веха")
    assert state(tmp_path)["milestones"][0]["text"] == "Новая веха"
    refused(tmp_path, "reword", "decision", "D-1", "--what", "в main")
    refused(tmp_path, "reword", "decision", "D-9", "--what", "x")
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-2", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    refused(tmp_path, "reword", "decision", "D-2", "--undo-how", "x")                   # final stays final


def test_migrate_v5(tmp_path: Path) -> None:
    v5 = {"version": 5, "owner_asks": [], "decisions": [{"id": "D-1", "what": "a", "why": "b",
          "at": "2026-11-25T10:00+00:00", "undo": "no", "session": "s"}], "milestones": [], "rulings": [],
          "stand_queue": [{"who": "s"}], "questions": [], "events": [{"x": 1}], "prs": {}, "history": [],
          "sessions": {"s": {"direction": "d", "now": "Строит страницу", "done_today": ["x"], "next": "n", "waits": [],
                             "prs": [1], "budget": {}, "updated": "2026-11-25T10:00+00:00", "todo": ["шаг"],
                             "spec": "Спека"}}}
    (tmp_path / "state.json").write_text(json.dumps(v5))
    r = run(tmp_path, "migrate")
    assert r.returncode == 0 and "stand_queue" in r.stdout
    s = state(tmp_path)
    assert s["version"] == 8 and set(s) == {"version", "owner_asks", "decisions", "sessions", "milestones", "rulings"}
    assert s["sessions"]["s"] == {"about": "Строит страницу", "where": "Строит страницу", "todo": ["шаг"],
                                  "waits": [], "updated": "2026-11-25T10:00+00:00", "spec": "Спека"}


@pytest.mark.parametrize("patch", [
    {"extra": 1},
    {"version": 5},
    {"sessions": {"s": {"about": "a", "where": "b", "todo": [], "waits": [], "updated": "2026-11-25T10:00"}}},
    {"sessions": {"s": {"about": "a", "where": "b", "todo": [], "waits": [], "updated": "2026-11-25T10:00+00:00",
                        "now": "x"}}},
    {"owner_asks": [{"id": "A", "what": "a", "from": "x", "since": "2026-11-25T10:00+00:00", "action": "b",
                     "state": "open", "closed": "2026-11-25T10:00+00:00"}]},
])
def test_parser_rejects(patch: dict) -> None:
    with pytest.raises(ParseError):
        parse_state({**empty_state(), **patch})


def test_todo_reword(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "session", "proj-96", "--todo", "Ревью пятью рецензентами — после субботы", "--todo", "Включить")
    ok(tmp_path, "session", "proj-96", "--todo-reword", "Ревью пятью рецензентами — после субботы", "Ревью")
    assert state(tmp_path)["sessions"]["proj-96"]["todo"] == ["Ревью", "Включить"]
    refused(tmp_path, "session", "proj-96", "--todo-reword", "нет такого", "x")
    refused(tmp_path, "session", "proj-96", "--todo-reword", "Ревью", "слить в main")
    refused(tmp_path, "session", "proj-96", "--todo-reword", "Ревью", " ")


def test_close_with_answer(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно ли?", "--action", "Ответить")
    ok(tmp_path, "close", "A-1", "--answer", "Да, можно")
    assert state(tmp_path)["owner_asks"][0]["answer"] == "Да, можно"
    ok(tmp_path, "reword", "ask", "A-1", "--answer", "Да, с условием")
    assert state(tmp_path)["owner_asks"][0]["answer"] == "Да, с условием"
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Ещё?", "--action", "Ответить")
    refused(tmp_path, "close", "A-2", "--answer", "сливай в main")


@pytest.mark.parametrize("action", ["Выполнить три команды из сообщения диспетчера", "Ответить в чате выше",
                                    "См. выше и ответить", "Сделать, как я писал", "Открыть по ссылке"])
def test_ask_must_read_whole_from_the_page(tmp_path: Path, action: str) -> None:
    seed(tmp_path)
    assert "целиком со страницы" in refused(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно ли?",
                                             "--action", action, "--reply", "x")


def test_commands_need_the_ready_text(tmp_path: Path) -> None:
    seed(tmp_path)
    assert "--reply" in refused(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Защита памяти?",
                                "--action", "Выполнить четыре команды в терминале")
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Защита памяти?",
       "--action", "Выполнить четыре команды в терминале", "--reply", "sudo a\nsudo b")
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно?", "--action", "Открыть по ссылке http://x/y",
       "--reply", "да")                                                  # a link given on the page is fine
    ok(tmp_path, "ask", "--observed", "none", "A-3", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно?", "--action", "Ответить",
       "--reply", "команда")
    refused(tmp_path, "reword", "ask", "--observed", "none", "A-3", "--action", "Вставить команды из сообщения")   # reword checks too


def test_check_records_the_look_and_the_promise(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    seed(tmp_path)
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно?", "--action", "Ответить да или нет")
    (tmp_path / "log.jsonl").write_text("")
    ok(tmp_path, "reconcile", "--start", "2026-11-26T14:00+00:00")
    ok(tmp_path, "timing", "--start", "2026-11-26T14:00+00:00")
    ok(tmp_path, "checked", "--at", "2026-11-26T14:20+00:00")
    st = load(tmp_path)
    assert st.checked and (st.checked.next_by - st.checked.at).total_seconds() == 30 * 60   # default promise
    out = owner_data.build(st, datetime.fromisoformat("2026-11-26T14:25+00:00"),
                           datetime.fromisoformat("2026-11-26T14:20+00:00"))
    assert out["checked"]["open"] == 1
    ok(tmp_path, "still-open", "A-1", "--at", "2026-11-26T23:00+00:00")
    ok(tmp_path, "checked", "--at", "2026-11-26T23:50+00:00", "--next", "00:20")
    st = load(tmp_path)
    assert st.checked and st.checked.next_by.day == 27                       # past midnight is tomorrow
    refused(tmp_path, "checked", "--at", "2026-11-26T14:20+00:00", "--next", "2026-11-26T14:00+00:00")


def test_area_is_a_closed_required_set(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    seed(tmp_path)
    assert "--area" in refused(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--what", "a", "--why", "b", "--undo", "no")
    refused(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "money", "--what", "a", "--why", "b", "--undo", "no")
    refused(tmp_path, "ruling", "Да", "--area", "money")
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    ok(tmp_path, "ruling", "Да, нужен", "--area", "product", "--about", ABOUT)
    ok(tmp_path, "reword", "decision", "D-1", "--area", "risk")
    ok(tmp_path, "reword", "ruling", "R-1", "--area", "agents")
    st = load(tmp_path)
    assert st.decisions[0].area == "risk" and st.rulings[0].area == "agents"
    out = owner_data.build(st, datetime.now().astimezone(), datetime.now().astimezone())
    assert {e.get("area") for e in out["events"] if e["k"] in ("auto", "you")} == {"risk", "agents"}
    assert [a["id"] for a in out["areas"]] == ["product", "acceptance", "host", "agents", "risk"]


def test_records_made_before_areas_still_load(tmp_path: Path) -> None:
    import json
    seed(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    raw = json.loads((tmp_path / "state.json").read_text())
    raw["decisions"][0].pop("area")
    (tmp_path / "state.json").write_text(json.dumps(raw))
    assert load(tmp_path).decisions[0].area is None


def sent(tmp: Path, *msgs: tuple[str, int]) -> None:
    """Fake dispatcher record: each message (summary, minutes ago) appears twice, as in the real file."""
    from datetime import datetime, timedelta, timezone
    lines = []
    for i, (summary, ago) in enumerate(msgs):
        ts = (datetime.now(timezone.utc) - timedelta(minutes=ago)).isoformat().replace("+00:00", "Z")
        call = {"type": "tool_use", "id": f"toolu_{i}", "name": "SendMessage",
                "input": {"to": "alpha", "summary": summary, "message": "тело не копируется"}}
        lines.append(json.dumps({"type": "assistant", "timestamp": ts, "message": {"content": [call]}}))
        lines.append(json.dumps({"type": "api-request-blob", "message": {"content": [call]}}))
    lines.append('{"type": "assistant", "message": {"content": "half a line')
    (tmp / "log.jsonl").write_text("\n".join(lines) + "\n")


def test_unreconciled_message_older_than_30_minutes_blocks_checked(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    ok(tmp_path, "reconcile", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "timing", "--start", "2000-01-01T00:00+00:00")
    sent(tmp_path, ("Решение: стенд отдан beta", 45), ("Решаю: свежий вопрос", 5))
    err = refused(tmp_path, "checked")
    assert "старше 30 минут: 1" in err and "стенд отдан beta" in err
    r = run(tmp_path, "unrecorded")
    assert r.returncode == 0 and "несверенных: 2" in r.stdout and r.stdout.splitlines()[0].count("стенд отдан") == 1
    refused(tmp_path, "reconcile", "1", "--decision", "D-9")                 # no such decision
    refused(tmp_path, "reconcile", "1")                                      # needs --decision or --none
    ok(tmp_path, "reconcile", "1", "--decision", "D-1")
    ok(tmp_path, "checked")                                                  # the fresh one is within 30 minutes
    item = state(tmp_path)["reconciled"]["items"][0]
    assert item["decision"] == "D-1" and "message" not in item and "тело" not in json.dumps(item, ensure_ascii=False)
    ok(tmp_path, "reconcile", "2", "--decision", "D-1")
    assert "несверенных: 0" in run(tmp_path, "unrecorded").stdout


def exchange(tmp: Path, *msgs: tuple[str, str, str, datetime], log: str = "log.jsonl") -> None:
    """A dispatcher record with both directions: ("to" or "from", session, text, when); ids go by the order."""
    lines = []
    for i, (way, who, text, at) in enumerate(msgs):
        r: dict[str, object] = {"timestamp": at.astimezone().isoformat()}
        if way == "to":
            r |= {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"{log}-{i}", "name": "SendMessage",
                                                                "input": {"to": who, "summary": text[:30], "message": text}}]}}
        else:
            r |= {"type": "user", "uuid": f"{log}-{i}", "origin": {"kind": "peer", "name": who, "msg_id": f"{log}-{i}", "body": text},
                  "message": {"role": "user", "content": "<cross-session-message>"}}
        lines.append(json.dumps(r, ensure_ascii=False))
    (tmp / log).write_text("\n".join(lines) + "\n")


def test_a_message_is_marked_once(tmp_path: Path) -> None:
    """22 Dec: 180 sent messages reconciled one by one were asked about again as «без отметки», and the page was held."""
    timing_ready(tmp_path)
    now = datetime.now().astimezone()
    t = lambda m: now - timedelta(minutes=m)  # noqa: E731
    talk = (("from", "alpha", "НАХОДКА | x | нашла", t(100)), ("to", "alpha", "Беру это в работу", t(95)),
            ("from", "alpha", "НАХОДКА | x | вторая", t(90)), ("to", "alpha", "Поздно", t(50)),
            ("from", "beta", "НАХОДКА | x | третья", t(40)))
    exchange(tmp_path, *talk)
    out = run(tmp_path, "untracked").stdout
    assert "сообщений без отметки: 2" in out and "вторая" in out and "третья" in out   # a late reply answers nothing
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    ok(tmp_path, "track", f"{t(95):%H:%M:%S}", "--task", "T-1")                     # a reconciled one can still set a task
    ok(tmp_path, "track", f"{t(100):%H:%M:%S}", "--task", "T-1", "--kind", "finding")   # and so can one marked by its reply
    refused(tmp_path, "track", f"{t(100):%H:%M:%S}", "--task", "T-1", "--kind", "finding")   # tied once
    marks = {m["summary"]: m for m in state(tmp_path)["timing"]["marks"]}
    assert len(marks) == 2 and all(m["task"] == "T-1" for m in marks.values())
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    exchange(tmp_path, *talk, ("to", "beta", "Решение: ещё одно", t(1)))
    n = run(tmp_path, "unrecorded").stdout.split()[0]
    ok(tmp_path, "reconcile", n, "--decision", "D-1")
    assert "уже учтено" in refused(tmp_path, "track", "6", "--none")


def test_a_round_of_questions_is_no_reply_and_its_first_answer_needs_no_mark() -> None:
    import rounds
    from reconcile import Heard, Sent
    from state_model import Draw, Round_, Rounds
    t = lambda m: datetime(2026, 12, 22, 12, m).astimezone()  # noqa: E731
    rs = Rounds((Round_(t(20), ("a", "b"), ("Q-1",), (), 0, 0, 2, "0", draw=0),), draws=(Draw(t(5), ("Q-1",), ("a", "b"), texts=("Что видел сам?",)),))
    heard = [Heard("find", t(4), "a", "НАХОДКА | x"), Heard("ans", t(9), "a", "Ответы: сам видел"), Heard("more", t(10), "a", "И ещё"),
             Heard("late", t(30), "b", "Ответы")]
    sent = [Sent("q", t(6), "a", "round", "Круг.\nЧто видел сам?"), Sent("qb", t(6), "b", "round", "Что видел сам?")]
    assert rounds.replied(heard, sent, {"q", "qb"}, rs) == set()
    assert rounds.round_answers(heard, sent, rs) == {"ans"}                          # b answered after the round was recorded
    back = [*sent, Sent("r", t(12), "a", "re", "Беру")]
    assert rounds.replied(heard, back, {"r"}, rs) == {"find", "ans", "more"} and rounds.replied(heard, back, set(), rs) == set()


def test_a_round_answer_that_asks_waits_for_a_hand_mark() -> None:
    import ctl
    for line in ("Ответ на круг: сам видел", "Ответы круга (состояние: идёт)", "Ответ на «Что видел сам?»: стенд"):
        assert ctl.ROUND_ANSWER.search(line), line
    for line in ("Ответ на круг. Можно начинать?", "Ответы: стоп по стенду", "Ответ и нужно решение", "И ещё"):
        assert not ctl.ROUND_ANSWER.search(line), line


def test_the_previous_dispatchers_rest_is_closed_once_and_only_before_the_stop(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    t = lambda m: datetime.now().astimezone() - timedelta(minutes=m)  # noqa: E731
    exchange(tmp_path, ("from", "alpha", "НАХОДКА | x | первая", t(200)), ("from", "beta", "НАХОДКА | x | после остановки", t(140)))
    close = ("close-backlog", "--why", "сменился диспетчер")
    ok(tmp_path, "dispatcher-log", str(tmp_path / "log.jsonl"))
    assert "остановки по пределу в записях нет" in refused(tmp_path, *close)
    s = state(tmp_path)
    s["work_stopped"] = t(150).isoformat()
    (tmp_path / "state.json").write_text(json.dumps(s, ensure_ascii=False))
    assert "диспетчер не менялся" in refused(tmp_path, *close)
    exchange(tmp_path, ("from", "alpha", "НАХОДКА | x | новому", t(10)), log="new.jsonl")
    ok(tmp_path, "dispatcher-log", str(tmp_path / "new.jsonl"))
    ok(tmp_path, *close)
    out = run(tmp_path, "untracked").stdout
    assert "сообщений без отметки: 2" in out and "сообщений 1, с " in out and "сменился диспетчер" in out and "первая" not in out
    assert "первая" in run(tmp_path, "untracked", "--closed").stdout
    assert "уже закрыт" in refused(tmp_path, *close)


def test_missing_record_or_no_start_refuses_with_a_reason(tmp_path: Path) -> None:
    seed(tmp_path)
    assert "сверка не начата" in refused(tmp_path, "checked")
    ok(tmp_path, "reconcile", "--start", "00:00")
    ok(tmp_path, "timing", "--start", "00:00")
    assert "запись сессии диспетчера недоступна" in refused(tmp_path, "checked")


def test_digest_written_on_decide_and_superseded_kept(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "Стенд по очереди", "--why", "Памяти мало", "--undo", "no")
    ok(tmp_path, "ruling", "Артефакт нужен", "--area", "product", "--about", ABOUT)
    md = (tmp_path / "DECISIONS.md").read_text()
    assert md.index("Решил владелец") < md.index("Артефакт нужен") < md.index("Решено без владельца") < md.index("D-1")
    assert "### Хост и стенд" in md and "решил диспетчер" in md
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-2", "--area", "host", "--what", "Стенд свободно", "--why", "Память есть", "--undo", "no")
    refused(tmp_path, "supersede", "D-1", "--by", "D-9")
    refused(tmp_path, "supersede", "D-1", "--by", "D-1")
    ok(tmp_path, "supersede", "D-1", "--by", "D-2")
    md = (tmp_path / "DECISIONS.md").read_text()
    assert "Стенд по очереди **(заменено D-2)**" in md
    r = run(tmp_path, "digest", "--area", "product")
    assert "Артефакт нужен" in r.stdout and "D-2" not in r.stdout


def test_a_session_writes_its_own_decision(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    seed(tmp_path)
    refused(tmp_path, "decide", "D-1", "--area", "agents", "--what", "a", "--why", "b", "--undo", "no", "--by", "nobody")
    refused(tmp_path, "decide", "D-1", "--area", "agents", "--what", "см. PR", "--why", "b", "--undo", "no",
            "--by", "proj-96")
    ok(tmp_path, "decide", "D-1", "--area", "agents", "--what", "Тесты по одному", "--why", "Память", "--undo", "no",
       "--by", "proj-96")
    refused(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "agents", "--what", "x", "--why", "y", "--undo", "no")  # id taken
    st = load(tmp_path)
    assert st.decisions[0].by == "proj-96" and st.decisions[0].session == "proj-96"
    assert "решил proj-96" in (tmp_path / "DECISIONS.md").read_text()
    out = owner_data.build(st, datetime.now().astimezone(), datetime.now().astimezone())
    assert [e.get("by_agent") for e in out["events"] if e["k"] == "auto"] == [1]


def test_two_writes_at_once_both_land(tmp_path: Path) -> None:
    seed(tmp_path)
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DIGEST": str(tmp_path / "D.md"),
           "CONTROL_CHRONICLE": str(tmp_path / "C.md")}
    procs = [subprocess.Popen([sys.executable, str(HERE / "ctl.py"), "decide", "--can-stop-work", "no", f"D-{i + 1}", "--area", "host",
                               "--what", f"Решение {i}", "--why", "b", "--undo", "no"], env=env)
             for i in range(8)]
    assert all(p.wait() == 0 for p in procs)
    assert sorted(d["id"] for d in state(tmp_path)["decisions"]) == sorted(f"D-{i}" for i in range(1, 9))


def test_owner_rulings_have_ids_and_can_be_superseded(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "ruling", "Сначала работа Ивана, потом оформление заказа", "--area", "product", "--about", ABOUT)
    ok(tmp_path, "ruling", "Оформление заказа начинаем раньше", "--area", "product", "--about", ABOUT)
    assert [r["id"] for r in state(tmp_path)["rulings"]] == ["R-1", "R-2"]
    refused(tmp_path, "supersede", "R-1", "--by", "D-1")                      # rows do not mix
    ok(tmp_path, "supersede", "R-1", "--by", "R-2")
    md = (tmp_path / "DECISIONS.md").read_text()
    assert md.index("Оформление заказа начинаем раньше") < md.index("Сначала работа Ивана")   # replaced goes last
    assert "**(заменено R-2)**" in md


def test_v6_file_gets_ruling_ids_in_recording_order(tmp_path: Path) -> None:
    v6 = {"version": 6, "owner_asks": [], "decisions": [], "sessions": {}, "milestones": [],
          "rulings": [{"at": "2026-11-26T02:00+00:00", "text": "второе"}, {"at": "2026-11-26T01:00+00:00", "text": "первое"}]}
    (tmp_path / "state.json").write_text(json.dumps(v6, ensure_ascii=False))
    ok(tmp_path, "migrate")
    assert {r["text"]: r["id"] for r in state(tmp_path)["rulings"]} == {"первое": "R-1", "второе": "R-2"}


def test_a_write_on_an_old_version_file_migrates_instead_of_refusing(tmp_path: Path) -> None:
    v6 = {"version": 6, "owner_asks": [], "decisions": [], "sessions": {}, "milestones": [],
          "rulings": [{"at": "2026-11-26T01:00+00:00", "text": "первое"}]}
    (tmp_path / "state.json").write_text(json.dumps(v6, ensure_ascii=False))
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    s = state(tmp_path)
    assert s["version"] == 8 and s["rulings"][0]["id"] == "R-1" and s["decisions"][0]["id"] == "D-1"


def test_eight_decides_without_id_get_eight_numbers(tmp_path: Path) -> None:
    seed(tmp_path)
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DIGEST": str(tmp_path / "D.md"),
           "CONTROL_CHRONICLE": str(tmp_path / "C.md")}
    procs = [subprocess.Popen([sys.executable, str(HERE / "ctl.py"), "decide", "--can-stop-work", "no", "--area", "host",
                               "--what", f"Решение {i}", "--why", "b", "--undo", "no"], env=env,
                              stdout=subprocess.PIPE, text=True) for i in range(8)]
    printed = {p.communicate()[0].split()[0] for p in procs}
    assert all(p.returncode == 0 for p in procs)
    assert printed == {f"D-{i}" for i in range(1, 9)}
    assert sorted(d["id"] for d in state(tmp_path)["decisions"]) == sorted(printed)


def test_decision_ids_have_one_shape_and_check_finds_old_ones(tmp_path: Path) -> None:
    seed(tmp_path)
    assert "D-число" in refused(tmp_path, "decide", "--can-stop-work", "no", "--undo-how Отложить", "--area", "host", "--what", "a", "--why", "b",
                                "--undo", "no")
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    raw = state(tmp_path)
    raw["decisions"].insert(0, {**raw["decisions"][0], "id": "--undo-how Отложить"})
    (tmp_path / "state.json").write_text(json.dumps(raw, ensure_ascii=False))
    assert "forget" in refused(tmp_path, "check")
    ok(tmp_path, "forget", "--undo-how Отложить")
    ok(tmp_path, "check")


def test_forget_refuses_while_referenced(tmp_path: Path) -> None:
    seed(tmp_path)
    for _ in range(2):
        ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    ok(tmp_path, "supersede", "D-1", "--by", "D-2")
    refused(tmp_path, "forget", "D-2")
    ok(tmp_path, "forget", "D-1")
    assert [d["id"] for d in state(tmp_path)["decisions"]] == ["D-2"]


def test_a_mark_can_be_corrected_to_another_decision(tmp_path: Path) -> None:
    from datetime import datetime
    seed(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    ok(tmp_path, "reconcile", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "timing", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "в", "--why", "г", "--undo", "no")
    sent(tmp_path, ("Решаю: стенд отдан", 45))
    ok(tmp_path, "reconcile", "1", "--decision", "D-2")
    hm = datetime.fromisoformat(state(tmp_path)["reconciled"]["items"][0]["at"]).astimezone().strftime("%H:%M:%S")
    ok(tmp_path, "reconcile", hm, "--decision", "D-1")
    item = state(tmp_path)["reconciled"]["items"][0]
    assert item["decision"] == "D-1" and "changed" in item and len(state(tmp_path)["reconciled"]["items"]) == 1


def said(tmp: Path, *entries: dict) -> None:
    """Fake dispatcher record of user turns: each entry gets a uuid, the record's shape and a timestamp minutes ago."""
    from datetime import datetime, timedelta, timezone
    lines = []
    for i, e in enumerate(entries):
        ts = (datetime.now(timezone.utc) - timedelta(minutes=e.pop("ago", 1))).isoformat().replace("+00:00", "Z")
        lines.append(json.dumps({"type": "user", "uuid": f"u-{i}", "timestamp": ts, **e}, ensure_ascii=False))
    (tmp / "log.jsonl").write_text("\n".join(lines) + "\n")


HUMAN = {"kind": "human"}


def owner_ready(tmp: Path) -> None:
    seed(tmp)
    ok(tmp, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "a", "--why", "b", "--undo", "no")
    ok(tmp, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно?", "--action", "Ответить да или нет")
    ok(tmp, "reconcile", "--start", "2000-01-01T00:00+00:00")
    ok(tmp, "timing", "--start", "2000-01-01T00:00+00:00")


def test_an_owner_message_blocks_checked_until_reconciled(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    said(tmp_path, {"origin": HUMAN, "message": {"role": "user", "content": "заведи их сам"}, "ago": 3},
         {"origin": HUMAN, "message": {"role": "user", "content": [{"type": "text", "text": "смёрджи"}]}, "ago": 2})
    err = refused(tmp_path, "checked")
    assert "сообщений владельца без отметки: 2" in err and "ctl.py unanswered" in err
    r = run(tmp_path, "unanswered")
    assert r.returncode == 0 and "заведи их сам" in r.stdout and "без отметки: 2" in r.stdout
    refused(tmp_path, "owner-reconcile", "1", "--ask", "A-9")                 # no such ask
    refused(tmp_path, "owner-reconcile", "1")                                 # needs one of the four
    ok(tmp_path, "owner-reconcile", "1", "--ask", "A-1", "--no-slip", "закрыл запрос")
    ok(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "разговор")
    assert "без отметки: 0" in run(tmp_path, "unanswered").stdout
    items = state(tmp_path)["owner_reconciled"]["items"]
    assert items[0]["handled"] == {"kind": "ask", "ref": "A-1"} and items[1]["handled"] == {"kind": "none"}
    ok(tmp_path, "checked")
    load(tmp_path)


def test_only_the_owners_own_turns_count(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    said(tmp_path,
         {"isMeta": True, "message": {"role": "user", "content": "Плановая проверка занятости сессий"}},
         {"origin": HUMAN, "message": {"role": "user", "content": "Плановое перевзведение наблюдателя сети"}},
         {"origin": HUMAN, "message": {"role": "user", "content": "Плановое издание страницы обзора в артефакт"}},
         {"origin": HUMAN, "message": {"role": "user", "content": '<cross-session-message from="x">привет'}},
         {"origin": {"kind": "peer"}, "isMeta": True, "message": {"role": "user", "content": "отчёт сессии"}},
         {"origin": {"kind": "task-notification"}, "message": {"role": "user", "content": "<task-notification>"}},
         {"isCompactSummary": True, "message": {"role": "user", "content": "This session is being continued"}},
         {"message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}},
         {"isMeta": True, "message": {"role": "user", "content": "<system-reminder>x</system-reminder>"}})
    assert "без отметки: 0" in run(tmp_path, "unanswered").stdout
    ok(tmp_path, "checked")


def test_owner_messages_before_the_last_check_are_not_asked_about(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    from datetime import datetime, timedelta
    (tmp_path / "log.jsonl").write_text("")
    ok(tmp_path, "checked", "--at", (datetime.now().astimezone() - timedelta(minutes=60)).isoformat())
    said(tmp_path, {"origin": HUMAN, "message": {"role": "user", "content": "давнее"}, "ago": 120},
         {"origin": HUMAN, "message": {"role": "user", "content": "свежее"}, "ago": 5})
    out = run(tmp_path, "unanswered").stdout
    assert "без отметки: 1" in out and "свежее" in out and "давнее" not in out


def test_an_open_ask_not_confirmed_since_the_last_check_blocks_checked(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    (tmp_path / "log.jsonl").write_text("")
    ok(tmp_path, "checked", "--at", "2026-11-26T14:20+00:00")                 # first look: new asks count as confirmed
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Ещё?", "--action", "Ответить", "--at",
       "2026-11-26T14:10+00:00")
    ok(tmp_path, "ask", "--observed", "none", "A-3", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Новое?", "--action", "Ответить", "--at",
       "2026-11-26T14:30+00:00")                                              # made after the look: confirmed
    ok(tmp_path, "close", "A-1")
    err = refused(tmp_path, "checked", "--at", "2026-11-26T14:50+00:00")
    assert "A-2" in err and "A-1" not in err and "A-3" not in err and "still-open" in err
    refused(tmp_path, "still-open", "A-1")                                    # closed
    refused(tmp_path, "still-open", "A-9")                                    # no such ask
    ok(tmp_path, "still-open", "A-2", "A-3", "--at", "2026-11-26T14:45+00:00")
    assert state(tmp_path)["owner_asks"][1]["confirmed"].startswith("2026-11-26T14:45")
    ok(tmp_path, "checked", "--at", "2026-11-26T14:50+00:00")
    refused(tmp_path, "checked", "--at", "2026-11-26T15:20+00:00")            # every look needs a fresh confirmation


# ---------- agents' deadlines ----------

_PIN: list[datetime] = []   # one clock per test: a record written and a time named later fall in the same minute


@pytest.fixture(autouse=True)
def _pin_clock() -> None:
    _PIN[:] = [datetime.now().astimezone()]


def clock() -> datetime:
    return _PIN[0] if _PIN else datetime.now().astimezone()


def pin_now() -> datetime:
    """A record written now: later named times (ago, at_hm) count from this same instant."""
    _PIN[:] = [datetime.now().astimezone()]
    return _PIN[0]


def seen(tmp: Path) -> tuple[str, ...]:
    """Run red and behind in the open tick and give the codes their first lines printed, as tick-accept wants them."""
    out: list[str] = []
    for n in ("red", "behind"):
        first = run(tmp, n).stdout.splitlines()[:1]
        if first and first[0].startswith(f"код прочтения {n}: "):
            out += [f"--{n}-seen", first[0].split()[3]]
    return tuple(out)


def ago(minutes: int) -> str:
    from datetime import timedelta
    return (clock() - timedelta(minutes=minutes)).isoformat(timespec="minutes")


def timing_ready(tmp: Path) -> None:
    seed(tmp)
    ok(tmp, "reconcile", "--start", "2000-01-01T00:00+00:00")
    ok(tmp, "timing", "--start", "2000-01-01T00:00+00:00")
    ok(tmp, "timing", "--split-minutes", "999")         # the split rule has its own test
    ok(tmp, "ruling", "Делай", "--area", "agents", "--about", ABOUT)   # R-1: the owner's word every test task rests on
    ok(tmp, "priority", "R-1")
    (tmp / "log.jsonl").write_text("")


def test_checked_refused_until_deadlines_are_started(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "reconcile", "--start", "2000-01-01T00:00+00:00")
    (tmp_path / "log.jsonl").write_text("")
    assert "сроки не начаты" in refused(tmp_path, "checked")


def test_a_message_naming_another_sessions_task_blocks_checked_until_it_is_tied(tmp_path: Path) -> None:
    """Guard a, 22 Dec: a sent message with no decision in it needs a mark only when it sets or moves a task."""
    timing_ready(tmp_path)
    at = datetime.now().astimezone() - timedelta(minutes=45)
    exchange(tmp_path, ("to", "alpha", "Сделай прогон на стенде", at))
    assert "сообщений без отметки: 0" in run(tmp_path, "untracked").stdout
    hm = f"{at:%H:%M:%S}"
    refused(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "45")          # an estimate needs its basis
    r = run(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "45", "--basis", "прошлый 40", "--msg", hm,
            "--at", ago(44))
    assert r.returncode == 0 and r.stdout.startswith("T-1")
    assert state(tmp_path)["timing"]["marks"][0]["task"] == "T-1"
    ok(tmp_path, "task-start", "T-1", "--at", ago(40))
    ok(tmp_path, "checked")
    assert "| T-1 | alpha | Прогон | 45 мин |" in (tmp_path / "tracker.md").read_text()
    exchange(tmp_path, ("to", "alpha", "Сделай прогон на стенде", at), ("to", "beta", "По T-1: сначала повтор", datetime.now().astimezone() - timedelta(minutes=40)))
    err = refused(tmp_path, "checked")
    assert "сообщения агентов" in err and "По T-1" in err
    ok(tmp_path, "track", nth(tmp_path, 1), "--task", "T-1")
    ok(tmp_path, "checked")
    ok(tmp_path, "task-done", "T-1", "--at", ago(30))
    exchange(tmp_path, ("to", "alpha", "T-1 принята", datetime.now().astimezone() - timedelta(minutes=5)), log="new.jsonl")
    ok(tmp_path, "dispatcher-log", str(tmp_path / "log.jsonl"))
    ok(tmp_path, "dispatcher-log", str(tmp_path / "new.jsonl"))
    assert "сообщений без отметки: 0" in run(tmp_path, "untracked").stdout          # a finished task moves no more


def test_an_expired_estimate_without_a_fact_blocks_checked(tmp_path: Path) -> None:
    """Guard b: the estimate ran out and there is neither an end nor a new estimate."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(60))
    ok(tmp_path, "task-start", "T-1", "--at", ago(50))
    assert "оценка истекла" in refused(tmp_path, "checked")
    ok(tmp_path, "task-more", "T-1", "--time-only", "тест", "--minutes", "90", "--why", "модель думает дольше")
    ok(tmp_path, "checked")
    refused(tmp_path, "task-more", "T-9", "--time-only", "тест", "--minutes", "5", "--why", "x")


def test_a_task_never_started_blocks_checked(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(40))
    assert "начало не отмечено" in refused(tmp_path, "checked")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Другое", "--minutes", "40", "--basis", "x", "--at", ago(39))
    ok(tmp_path, "task-start", "T-2", "--at", ago(38))
    ok(tmp_path, "checked")                                                   # queued behind a running one: fine
    ok(tmp_path, "task-done", "T-2", "--at", ago(1))
    assert "начало не отмечено" in refused(tmp_path, "checked")
    refused(tmp_path, "task-done", "T-1")                                     # not started: only a cut
    ok(tmp_path, "task-done", "T-1", "--cut", "снята владельцем")
    ok(tmp_path, "checked")


def test_a_miss_past_the_threshold_without_a_cause_blocks_checked(tmp_path: Path) -> None:
    """Guard c: closed with actual and estimate apart by more than the threshold, and no cause written."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Правки", "--minutes", "60", "--basis", "как человек", "--at", ago(30))
    ok(tmp_path, "task-start", "T-1", "--at", ago(20))
    ok(tmp_path, "task-done", "T-1", "--at", ago(11))                          # 9 min against 60
    assert "причина не записана" in refused(tmp_path, "checked")
    r = run(tmp_path, "task-cause", "T-1", "--text", "оценивала как человек", "--new-cause", "Текст оценивает как человек")
    assert r.returncode == 0 and "C-1" in r.stdout
    ok(tmp_path, "checked")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Ещё правки", "--minutes", "50", "--basis", "x", "--at", ago(9))
    ok(tmp_path, "task-start", "T-2", "--at", ago(8))
    ok(tmp_path, "task-done", "T-2", "--at", ago(1))
    ok(tmp_path, "task-cause", "T-2", "--text", "снова", "--repeat", "C-1")
    assert state(tmp_path)["timing"]["causes"][0]["times"] == 2
    md = (tmp_path / "tracker.md").read_text()
    assert "−51 мин — разошлось" in md and "| C-1 | alpha | Текст оценивает как человек | 2 |" in md


def test_within_the_threshold_needs_no_cause(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "timing", "--threshold", "0.5")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Правки", "--minutes", "20", "--basis", "x", "--at", ago(40))
    ok(tmp_path, "task-start", "T-1", "--at", ago(31))
    ok(tmp_path, "task-done", "T-1", "--at", ago(1))                           # 30 against 20: +50 %, not past 0.5
    ok(tmp_path, "checked")
    refused(tmp_path, "timing", "--threshold", "1.5")


def heard(tmp: Path, *msgs: tuple[str, str, int]) -> None:
    """Fake record of sessions' messages to the dispatcher: (session, body, minutes ago)."""
    from datetime import datetime, timedelta, timezone
    lines = []
    for i, (who, body, ago_) in enumerate(msgs):
        ts = (pin_now().astimezone(timezone.utc) - timedelta(minutes=ago_)).isoformat().replace("+00:00", "Z")
        lines.append(json.dumps({"type": "user", "uuid": f"p-{i}", "timestamp": ts, "origin": {
            "kind": "peer", "name": who, "msg_id": f"m-{i}", "body": body},
            "message": {"role": "user", "content": "<cross-session-message>"}}, ensure_ascii=False))
    (tmp / "log.jsonl").write_text("\n".join(lines) + "\n")


def test_a_session_message_while_its_task_runs_blocks_until_closed_or_marked(tmp_path: Path) -> None:
    """Guard d: every message a session sends needs a mark; closing the task with --msg gives it one."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "60", "--basis", "x",
       "--at", ago(100))
    ok(tmp_path, "task-start", "T-1", "--at", ago(90))
    heard(tmp_path, ("alpha", "НАХОДКА | до начала", 95), ("alpha", "НАХОДКА | закончила", 40), ("other", "НАХОДКА | не про задачу", 40))
    err = refused(tmp_path, "checked")
    assert "← alpha: НАХОДКА | до начала" in err
    assert "сообщений без отметки: 3" in run(tmp_path, "untracked").stdout
    ok(tmp_path, "track", nth(tmp_path, 1), "--task", "T-1", "--kind", "off")
    ok(tmp_path, "task-done", "T-1", "--at", ago(39), "--msg", nth(tmp_path, 1))             # closes it and marks «закончила»
    assert "← other: НАХОДКА | не про задачу" in refused(tmp_path, "checked")
    ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "off")
    ok(tmp_path, "checked")


def test_a_task_touch_without_msg_leaves_the_message_listed(tmp_path: Path) -> None:
    """A case: the task was extended, the message was about the order of work, and slipped by."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Сборка", "--minutes", "35", "--basis", "x",
       "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(75))
    heard(tmp_path, ("alpha", "НАХОДКА | 1. Стендовый прогон: порядок", 40))
    ok(tmp_path, "task-more", "T-1", "--time-only", "тест", "--minutes", "120", "--why", "очередь машин")
    assert "← alpha: НАХОДКА | 1. Стендовый прогон" in refused(tmp_path, "checked")
    ok(tmp_path, "task-more", "T-1", "--time-only", "тест", "--minutes", "121", "--why", "очередь машин", "--msg", "1")
    ok(tmp_path, "checked")


def test_a_session_message_marked_not_a_finish(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "120", "--basis", "x", "--at", ago(100))
    ok(tmp_path, "task-start", "T-1", "--at", ago(90))
    heard(tmp_path, ("alpha", "НАХОДКА | вопрос по стенду", 40))
    refused(tmp_path, "checked")
    ok(tmp_path, "track", "1", "--task", "T-1", "--kind", "off")
    ok(tmp_path, "checked")


def test_timing_parser_refuses_impossible_tasks() -> None:
    base = empty_state() | {"timing": {"since": "2026-11-27T00:00+00:00", "threshold": 0.25, "causes": [],
                                       "measures": [], "marks": []}}
    task = {"id": "T-1", "session": "s", "what": "w", "asked": "2026-11-27T00:00+00:00", "more": [],
            "estimate": {"minutes": 10, "basis": "b"}}
    for bad in ({"ended": "2026-11-27T01:00+00:00"},                                     # end without start
                {"started": "2026-11-27T02:00+00:00", "ended": "2026-11-27T01:00+00:00"},  # end before start
                {"cut": "x"},                                                             # cut without end
                {"id": "X-1"}, {"estimate": {"minutes": 0, "basis": "b"}}):
        with pytest.raises(ParseError):
            parse_state(base | {"timing": base["timing"] | {"tasks": [task | bad]}})
    parse_state(base | {"timing": base["timing"] | {"tasks": [task | {"started": "2026-11-27T00:10+00:00"}]}})


def test_export_names_a_deadline_hole_and_refuses_only_on_the_owners_matters(tmp_path: Path) -> None:
    """23 Dec: deadlines and lag no longer stop the publish; the page says what is not reconciled."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(40))
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp_path / "log.jsonl")}
    r = subprocess.run([sys.executable, str(HERE / "export_artifact.py"), "--out", str(tmp_path / "a")], env=env,
                       capture_output=True, text=True)
    assert "начало не отмечено" not in r.stderr and "сроки" not in r.stderr
    assert "начало не отмечено" in refused(tmp_path, "checked")               # the dispatcher's own look still asks for it
    import export_artifact
    now = datetime.now().astimezone()
    was = {"at": 1, "next_by": 2, "open": 3}
    out = export_artifact.looked_now({"checked": dict(was)}, ("сроки",), now)
    assert out["loose"] == ["сроки"] and out["checked"] == {"at": int(now.timestamp() * 1000), "next_by": int(now.timestamp() * 1000) + 3600_000, "open": 3}
    far = out["checked"]["next_by"] + 1
    kept = export_artifact.looked_now({"checked": {**was, "next_by": far}}, (), now)
    assert "loose" not in kept and kept["checked"]["next_by"] == far             # a promise still ahead stands
    import ctl
    with pytest.raises(ctl.Refused):
        export_artifact.looked_now({"now": 1}, ("сроки",), now)                    # no look in the served data: never published without the line


def test_the_days_decision_covers_work_handed_out_and_never_his_words_or_a_merge(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "reconcile", "--start", ago(100))
    exchange(tmp_path, ("to", "alpha", "Решение: бери T-9, делай сейчас", clock() - timedelta(minutes=50)),
             ("to", "beta", "Решение владельца: делай по-другому", clock() - timedelta(minutes=50)), ("to", "beta", "Решение: вливай 12", clock() - timedelta(minutes=50)))
    assert "несверенных: 3" in run(tmp_path, "unrecorded").stdout
    day = ("decide", "--day", "--why", "по очереди", "--undo", "yes", "--area", "agents", "--can-stop-work", "no", "--what")
    assert "отдельным решением" in refused(tmp_path, *day, "слова владельца розданы")
    ok(tmp_path, *day, "раздача работы на сегодня")
    assert "уже есть" in refused(tmp_path, *day, "ещё одна раздача")
    out = run(tmp_path, "unrecorded").stdout
    assert "несверенных: 2" in out
    two = state(tmp_path)
    two["decisions"].append({**two["decisions"][-1], "id": "D-77"})
    import state_model
    with pytest.raises(state_model.ParseError):
        state_model.parse_state(two)
    with pytest.raises(state_model.ParseError):
        state_model.parse_state({**two, "decisions": [{**two["decisions"][-1], "pr": 12}]})
    ok(tmp_path, "supersede", state(tmp_path)["decisions"][-1]["id"], "--why", "ошибка")
    ok(tmp_path, *day, "раздача заново")                                         # a withdrawn one no longer holds the day


def test_words_of_a_merge_a_release_or_his_own_are_never_the_days() -> None:
    import ctl
    for w in ("мержи PR", "смержить", "сольём", "смержи 12", "влей", "вливай", "слей ветку", "после слияния", "выпусти сборку", "релиз", "слово владельца", "Merge it"):
        assert ctl.OWN_RECORD.search(w), w
    for w in ("бери T-9", "Windows is yours now", "следующее сделай сама", "вложи снимок", "померь память"):
        assert not ctl.OWN_RECORD.search(w), w


def test_a_message_is_tied_only_to_the_receivers_own_task(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    exchange(tmp_path, ("to", "beta", "ждём T-1 у alpha", clock() - timedelta(minutes=5)), ("to", "alpha", "T-1 начинай", clock() - timedelta(minutes=4)))
    left = run(tmp_path, "untracked").stdout
    assert "ждём T-1" in left and "начинай" not in left


def test_a_task_ends_with_the_sessions_word_or_an_acceptance(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "чтобы человек не ждал",
       "--what", "Прогон", "--minutes", "30", "--basis", "x", "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(75))
    ok(tmp_path, "task-done", "T-1", "--at", ago(45))
    heard(tmp_path, ("beta", "ГОТОВО | чужое", 40), ("alpha", "ГОТОВО | до начала", 78))
    assert "«ГОТОВО» от сессии нет" in refused(tmp_path, "checked")               # another's word, or an earlier one, does not end it
    heard(tmp_path, ("alpha", "ГОТОВО | T-2 | другая", 44))
    assert "«ГОТОВО» от сессии нет" in refused(tmp_path, "checked")               # it names another task
    heard(tmp_path, ("alpha", "ГОТОВО | T-1 | прогон слит", 44))
    assert "«ГОТОВО» от сессии нет" not in run(tmp_path, "untracked").stdout


def test_a_session_marks_its_own_start_and_end_by_the_host_clock(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "session", "other", "--about", "a", "--where", "b")
    ok(tmp_path, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    refused(tmp_path, "task-start", "T-1", "--by", "other")                     # not its task
    refused(tmp_path, "task-start", "T-1", "--by", "proj-96", "--at", "00:00")   # no own clock
    ok(tmp_path, "task-start", "T-1", "--by", "proj-96")
    refused(tmp_path, "task-done", "T-1", "--by", "proj-96", "--cut", "x")  # dropping is the dispatcher's
    ok(tmp_path, "task-done", "T-1", "--by", "proj-96", "--cause", "тест")
    t = state(tmp_path)["timing"]["tasks"][0]
    assert t["started"] and t["ended"]


def test_the_dispatchers_own_log_is_never_bound_to_a_task_and_is_labelled_as_the_dispatcher(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dispatcher marking a session's start with --by bound its own log to that task, and spend called it the session."""
    import json as j
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    disp, worker = proj / "d1.jsonl", proj / "w1.jsonl"
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    for f, mid in ((disp, "a"), (worker, "b")):
        f.write_text(j.dumps({"type": "assistant", "timestamp": ts, "message": {"id": mid, "model": "x", "usage": {
            "input_tokens": 10, "output_tokens": 10}}}) + "\n")
    timing_ready(tmp_path)
    ok(tmp_path, "dispatcher-log", str(disp))
    ok(tmp_path, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "d1")
    ok(tmp_path, "task-start", "T-1", "--by", "proj-96")
    assert "sids" not in state(tmp_path)["timing"]["tasks"][0] or state(tmp_path)["timing"]["tasks"][0]["sids"] == []
    s = state(tmp_path)
    s["timing"]["tasks"][0]["sids"] = ["d1", "w1"]                    # a record from before the fix
    (tmp_path / "state.json").write_text(json.dumps(s, ensure_ascii=False))
    out = run(tmp_path, "usage", "--hours", "1").stdout
    assert "dispatcher" in out and out.count("proj-96") == 1


# ---------- detail and the timeline ----------

def test_detail_is_kept_shown_in_the_full_timeline_and_never_on_the_page(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    timing_ready(tmp_path)
    marker = "ВАРИАНТЫ-А-Б-В-ПРОВЕРЕНО"
    ok(tmp_path, "ruling", "Сначала оформление заказа", "--area", "product", "--about", ABOUT, "--detail", marker + "1", "--at", ago(10))
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "Стенд по одному", "--why", "Память", "--undo", "no",
       "--detail", marker + "2", "--at", ago(9))
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно?", "--action", "Ответить", "--detail", marker + "3", "--at", ago(8))
    ok(tmp_path, "milestone", "proj-96", "Сделан первый шаг", "--detail", marker + "4", "--at", ago(7))
    ok(tmp_path, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x", "--detail", marker + "5", "--at", ago(6))
    ok(tmp_path, "detail", "decision", "D-1", "--text", "дописано позже")
    ok(tmp_path, "close", "A-1", "--read", "--answer", "да", "--at", ago(5))
    st = load(tmp_path)
    assert st.decisions[0].detail == marker + "2\nдописано позже"
    page = json.dumps(owner_data.build(st, datetime.now().astimezone(), datetime.now().astimezone()), ensure_ascii=False)
    assert marker not in page and "дописано позже" not in page
    full = (tmp_path / "CHRONICLE.md").read_text()
    assert all(f"{marker}{i}" in full for i in range(1, 6)) and "дописано позже" in full
    plain_ = run(tmp_path, "chronicle").stdout
    assert marker not in plain_
    order = [plain_.index(x) for x in ("Владелец решил: «Сначала оформление заказа»", "Стенд по одному", "Запрос владельцу",
                                        "Шаг proj-96", "Задача proj-96", "Владелец ответил на A-1: да")]
    assert order == sorted(order)


def test_a_card_not_updated_after_its_sessions_message_blocks_checked(tmp_path: Path) -> None:
    """A session wrote (a step, a wait, a request, its end) and its card did not change after that."""
    timing_ready(tmp_path)
    heard(tmp_path, ("proj-96", "встала: ждёт стенд?", 40))                 # marks itself: only the card is left behind
    import re as _re
    st_ = state(tmp_path)
    st_["sessions"]["proj-96"]["updated"] = ago(60)                         # card older than the message
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    err = refused(tmp_path, "checked")
    assert "карточка proj-96 не менялась" in err and _re.search(r"встала", err)
    assert "карточка proj-96" in run(tmp_path, "untracked").stdout
    ok(tmp_path, "wait", "proj-96", "--on", "stand", "стенд занят")
    ok(tmp_path, "checked")


def test_a_message_that_arrived_mid_turn_is_heard_too(tmp_path: Path) -> None:
    """The record keeps a mid-turn message as a queued_command attachment, not a peer turn."""
    from datetime import datetime, timedelta, timezone
    timing_ready(tmp_path)
    ts = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat().replace("+00:00", "Z")
    prompt = ('<cross-session-message from="uds:/x.sock" from-name="alpha" from-mode="prompting">\n'
              "НАХОДКА | прогон 8, 98 мин\n</cross-session-message>")
    lines = [json.dumps({"type": "attachment", "uuid": "q-1", "timestamp": ts,
                         "attachment": {"type": "queued_command", "prompt": prompt}}, ensure_ascii=False),
             json.dumps({"type": "user", "uuid": "p-1", "timestamp": ts, "origin": {           # the same, delivered later
                 "kind": "peer", "name": "alpha", "msg_id": "m-1", "body": "НАХОДКА | прогон 8, 98 мин"}},
                 ensure_ascii=False)]
    (tmp_path / "log.jsonl").write_text(lines[0] + "\n")                                # only the mid-turn shape
    assert "← alpha: НАХОДКА | прогон 8" in refused(tmp_path, "checked")
    (tmp_path / "log.jsonl").write_text("\n".join(lines) + "\n")
    assert "сообщений без отметки: 1" in run(tmp_path, "untracked").stdout              # kept once
    ok(tmp_path, "track", "1", "--none", "--kind", "off")
    ok(tmp_path, "checked")


def test_a_task_needs_the_slow_spots_question(tmp_path: Path) -> None:
    """At every task the session names what is slow or awkward and could be faster."""
    timing_ready(tmp_path)
    assert "медленные" in refused(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x",
       "--slow-spots", "ожидание сборки; ручной вход на чистой машине")
    assert state(tmp_path)["timing"]["tasks"][0]["slow"] == {"named": "ожидание сборки; ручной вход на чистой машине"}


def test_a_missed_task_without_a_later_review_of_the_order_blocks_checked(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Правки", "--minutes", "60", "--basis", "x",
       "--at", ago(30 * 60))
    ok(tmp_path, "task-start", "T-1", "--at", ago(25 * 60 + 5))
    ok(tmp_path, "task-done", "T-1", "--at", ago(25 * 60))                       # missed, 25 hours ago
    ok(tmp_path, "task-cause", "T-1", "--text", "как человек")
    err = refused(tmp_path, "checked")
    assert "порядок действий не разбирался после T-1" in err
    ok(tmp_path, "timing", "--review-hours", "48")
    ok(tmp_path, "checked")                                                       # the setting moves the window
    ok(tmp_path, "timing", "--review-hours", "24")
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "agents", "--what", "Берём два ускорения", "--why", "x", "--undo", "yes")
    ok(tmp_path, "review", "alpha", "--found", "долго ждёт сборку", "--taken", "2", "--decision", "D-1",
       "--detail", "порядок: 10 мин код, 30 ожидание")
    ok(tmp_path, "checked")
    assert load(tmp_path).timing.reviews[0].taken == 2
    ok(tmp_path, "review", "диспетчер", "--found", "168 решений, треть лишние", "--taken", "5", "--at", ago(20 * 60),
       "--detail", "ПОДРОБНО-РАЗБОР")
    assert "Разбор порядка действий (диспетчер): 168 решений" in run(tmp_path, "chronicle").stdout
    assert "ПОДРОБНО-РАЗБОР" not in run(tmp_path, "chronicle").stdout
    assert "ПОДРОБНО-РАЗБОР" in (tmp_path / "CHRONICLE.md").read_text()


# ---------- deferred until a condition ----------

def test_deferred_work_whose_condition_came_blocks_checked(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    r = run(tmp_path, "defer", "--what", "Раздать ускорения сессиям", "--who", "диспетчер", "--when", "pause_lifted",
            "--at", ago(60 * 30))
    assert r.returncode == 0 and "W-1" in r.stdout
    ok(tmp_path, "defer", "--what", "Слить отчёт", "--who", "alpha", "--when", "merged", "--text", "4170",
       "--at", ago(60 * 30))
    ok(tmp_path, "happened", "merged", "--text", "4171", "--at", ago(60 * 26))  # another work: W-2 waits
    ok(tmp_path, "checked")
    ok(tmp_path, "happened", "pause_lifted", "--at", ago(60 * 25))
    err = refused(tmp_path, "checked")
    assert "W-1" in err and "пауза снята" in err
    ok(tmp_path, "defer-wait", "W-1", "--why", "сессии ещё не вернулись")
    ok(tmp_path, "checked")
    refused(tmp_path, "defer-close", "W-1")                                              # --done or --drop
    ok(tmp_path, "defer-close", "W-1", "--done")
    assert "W-2 [работа слита: 4170]" in run(tmp_path, "deferred").stdout


def test_a_date_condition_is_seen_by_the_clock(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    refused(tmp_path, "defer", "--what", "x", "--who", "владелец", "--when", "date", "--text", "в понедельник")
    ok(tmp_path, "defer", "--what", "Вернуться к замерам", "--who", "владелец", "--when", "date",
       "--text", ago(60 * 25)[:16], "--at", ago(60 * 48))
    assert "W-1" in refused(tmp_path, "checked")


# ---------- reports on features ----------

def test_a_report_is_shown_only_after_a_reading_round(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    assert "P-1" in run(tmp_path, "report", "alpha", "--feature", "checkout", "--path", "/tmp/r.md").stdout
    assert "кругов чтения ещё нет" in refused(tmp_path, "report-shown", "P-1")
    ok(tmp_path, "report-read", "P-1", "--returned", "1. нет цифр; 2. лишние слова")
    ok(tmp_path, "report-fixed", "P-1", "--fixed", "оба")
    (tmp_path / "path.md").write_text("1. шаг\n")
    ok(tmp_path, "report-evidence", "P-1", "--none", "тест")
    ok(tmp_path, "report-accept", "P-1")
    ok(tmp_path, "report-skip", "P-1", "--check", "advisor", "--why", "тест")
    ok(tmp_path, "report-shown", "P-1")
    ok(tmp_path, "report-answer", "P-1", "--answer", "Сливай", "--approved")
    assert "Владелец об отчёте P-1: «Сливай» — одобрено" in run(tmp_path, "chronicle").stdout
    st_ = state(tmp_path)
    st_["reports"][0]["rounds"] = []                                              # the parser holds it too
    with pytest.raises(ParseError):
        parse_state(st_)


def test_a_gated_feature_cannot_be_marked_merged_without_approval(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "report", "alpha", "--feature", "search", "--path", "/tmp/r.md")
    assert "без одобренного" in refused(tmp_path, "happened", "merged", "--text", "search")
    ok(tmp_path, "report-read", "P-1", "--returned", "ок")
    ok(tmp_path, "report-skip", "P-1", "--check", "advisor", "--why", "тест")
    ok(tmp_path, "report-shown", "P-1")
    ok(tmp_path, "report-answer", "P-1", "--answer", "Подумаю")                    # shown, not approved
    refused(tmp_path, "happened", "merged", "--text", "search")
    ok(tmp_path, "report-answer", "P-1", "--answer", "Да, сливай", "--approved")
    ok(tmp_path, "happened", "merged", "--text", "search")
    ok(tmp_path, "happened", "merged", "--text", "что-то другое")                  # not under the rule


def test_a_correction_is_kept_beside_the_record(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "Стенд свободен до утра", "--why", "x", "--undo", "no")
    refused(tmp_path, "correct", "decision", "D-9", "--was", "a", "--is", "b", "--source", "c")
    ok(tmp_path, "correct", "decision", "D-1", "--was", "стенд свободен до утра", "--is", "занят с 02:00",
       "--source", "ответ инструмента машин")
    ok(tmp_path, "correct", "chat", "ответ вам в 00:30", "--was", "98 минут", "--is", "102 минуты",
       "--source", "часы хоста")
    st_ = load(tmp_path)
    assert st_.decisions[0].what == "Стенд свободен до утра" and len(st_.corrections) == 2   # the record stays
    out = run(tmp_path, "chronicle").stdout
    assert "Поправка к D-1: было «стенд свободен до утра», на деле «занят с 02:00»" in out
    assert "Поправка к сказанному в переписке (ответ вам в 00:30)" in out


def test_remarks_and_details_of_new_records_stay_off_the_page(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    timing_ready(tmp_path)
    ok(tmp_path, "report", "proj-96", "--feature", "search", "--path", "/tmp/r.md", "--detail", "ЗАМЕТКА-1")
    ok(tmp_path, "report-read", "P-1", "--returned", "ЗАМЕЧАНИЯ-2")
    ok(tmp_path, "report-fixed", "P-1", "--fixed", "ИСПРАВЛЕНО-3")
    ok(tmp_path, "review", "proj-96", "--found", "ожидание", "--taken", "1", "--detail", "ПОРЯДОК-4")
    ok(tmp_path, "defer", "--what", "Позже", "--who", "диспетчер", "--when", "owner_word", "--detail", "ПОЧЕМУ-5")
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "x", "--why", "y", "--undo", "no")
    ok(tmp_path, "correct", "decision", "D-1", "--was", "a", "--is", "b", "--source", "c", "--detail", "КАК-6")
    page = json.dumps(owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone()),
                      ensure_ascii=False)
    assert not [m for m in ("ЗАМЕТКА-1", "ЗАМЕЧАНИЯ-2", "ИСПРАВЛЕНО-3", "ПОРЯДОК-4", "ПОЧЕМУ-5", "КАК-6") if m in page]
    assert '"fix": {"was": "a", "is": "b", "at": ' in page                     # the correction itself is shown


# ---------- plain questions ----------

def questions_ready(tmp: Path) -> None:
    timing_ready(tmp)
    ok(tmp, "question-add", "--stage", "accept", "--report", "--text", "На чём настоящем это проверено?",
       "--detail", "приняли после восьми прогонов на копии формы")
    ok(tmp, "question-add", "--stage", "set", "--text", "Чтобы что?")
    ok(tmp, "question-add", "--stage", "set", "--covered-by", "estimate", "--text", "Сколько займёт?")
    ok(tmp, "question-add", "--stage", "accept", "--text", "Что видел сам, а что предполагаешь?")


def test_a_task_is_not_set_without_the_setting_questions(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    base = ("task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    err = refused(tmp_path, *base)
    assert "Q-2 «Чтобы что?»" in err and "Q-3" not in err                          # the estimate covers Q-3
    refused(tmp_path, *base, "--answer", "Q-9", "x")                                # no such question
    ok(tmp_path, *base, "--na", "Q-2", "не применимо: служебная")
    assert state(tmp_path)["timing"]["tasks"][0]["answers"] == [{"q": "Q-2", "na": "не применимо: служебная"}]
    assert "Q-1. На чём настоящем это проверено? — без ответа отчёт не принимается" in (tmp_path / "QUESTIONS.md").read_text()


def test_a_rounds_only_question_is_not_required_when_a_task_is_set_and_can_be_moved_back(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    base = ("task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    ok(tmp_path, "question-set", "Q-2", "--rounds-only")
    ok(tmp_path, *base)                                                             # Q-2 is asked in rounds only
    assert "Q-2. Чтобы что? — только в кругах" in (tmp_path / "QUESTIONS.md").read_text()
    ok(tmp_path, "question-set", "Q-2", "--at-task")
    assert "Q-2 «Чтобы что?»" in refused(tmp_path, *base)
    refused(tmp_path, "question-set", "Q-1", "--rounds-only")                        # an acceptance question: no
    refused(tmp_path, "question-set", "Q-2", "--rounds-only", "--at-task")


def test_a_finished_task_without_acceptance_blocks_checked(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "чтобы человек не ждал",
       "--what", "Прогон", "--minutes", "30", "--basis", "x", "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(75))
    ok(tmp_path, "task-done", "T-1", "--at", ago(45))
    assert "«ГОТОВО» от сессии нет" in refused(tmp_path, "checked")
    assert "Q-4" in refused(tmp_path, "task-accept", "T-1", "--no-feature", "--answer", "Q-1", "на настоящих данных")
    ok(tmp_path, "task-accept", "T-1", "--no-feature", "--answer", "Q-1", "на настоящих данных", "--na", "Q-4", "не применимо: видел сам")
    ok(tmp_path, "checked")


def test_a_task_on_a_gated_feature_is_accepted_with_no_user_check(tmp_path: Path) -> None:
    """The owner dropped the plain-user check: no acceptance asks for its verdict, and the flags are gone."""
    questions_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "чтобы человек не ждал",
       "--what", "Прогон", "--minutes", "30", "--basis", "x", "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(75))
    ok(tmp_path, "task-done", "T-1", "--at", ago(45))
    ans = ("--answer", "Q-1", "на настоящих данных", "--na", "Q-4", "не применимо: видел сам")
    refused(tmp_path, "task-accept", "T-1", *ans)                                     # feature or none must be said
    refused(tmp_path, "task-accept", "T-1", "--feature", "search", *ans, "--user-check", "ok")
    ok(tmp_path, "task-accept", "T-1", "--feature", "search", *ans)
    acc = state(tmp_path)["timing"]["tasks"][0]["accepted"]
    assert acc["feature"] == "search" and "user_check" not in acc


def test_a_task_off_the_gated_features_needs_no_user_check(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x",
       "--what", "Прогон", "--minutes", "30", "--basis", "x", "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(75))
    ok(tmp_path, "task-done", "T-1", "--at", ago(45))
    ans = ("--answer", "Q-1", "x", "--na", "Q-4", "не применимо: видел сам")
    refused(tmp_path, "task-accept", "T-1", "--no-feature", *ans, "--user-check", "ok")   # a check where none is due: a mix-up
    ok(tmp_path, "task-accept", "T-1", "--no-feature", *ans)


def test_a_report_needs_acceptance_answers_and_a_real_answer_to_what_was_tested(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    ok(tmp_path, "report", "alpha", "--feature", "search", "--path", "/tmp/r.md")
    assert "Q-1" in refused(tmp_path, "report-read", "P-1", "--returned", "ок")
    ok(tmp_path, "report-read", "P-1", "--returned", "ок", "--na", "Q-1", "не применимо: копия формы",
       "--answer", "Q-4", "видел снимки")
    (tmp_path / "path.md").write_text("1. шаг\n")
    ok(tmp_path, "report-evidence", "P-1", "--none", "тест")
    assert "настоящего ответа" in refused(tmp_path, "report-accept", "P-1")       # «does not apply» is not enough
    ok(tmp_path, "report-accept", "P-1", "--answer", "Q-1", "один настоящий заказ на живом сайте")


def test_questions_are_reworded_and_retired_with_history(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    ok(tmp_path, "question-reword", "Q-2", "--text", "Какую задачу человека это закрывает?", "--why", "короче")
    ok(tmp_path, "question-retire", "Q-4", "--why", "дублирует Q-1")
    q = load(tmp_path).questions
    assert q[1].history[0].was == "Чтобы что?" and q[3].retired is not None
    out = run(tmp_path, "questions").stdout
    assert "Какую задачу человека" in out and "Что видел сам" not in out


def test_an_owner_message_typed_mid_turn_is_asked_about_too(tmp_path: Path) -> None:
    """Typed while the dispatcher worked, kept as a queued_command attachment."""
    owner_ready(tmp_path)
    from datetime import datetime, timedelta, timezone
    ts = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
    att = {"type": "attachment", "uuid": "a-1", "timestamp": ts, "attachment": {
        "type": "queued_command", "prompt": "По первому пункту: только уведомление, само не выходит",
        "source_uuid": "s-1", "origin": {"kind": "human"}, "humanTurn": True}}
    peer = {"type": "attachment", "uuid": "a-2", "timestamp": ts, "attachment": {
        "type": "queued_command", "prompt": '<agent-message from="x">отчёт', "origin": {"kind": "peer"}}}
    turn = {"type": "user", "uuid": "u-1", "timestamp": ts, "origin": {"kind": "human"},                # same words later
            "message": {"role": "user", "content": "По первому пункту: только уведомление, само не выходит"}}
    (tmp_path / "log.jsonl").write_text(json.dumps(att, ensure_ascii=False) + "\n")
    assert "сообщений владельца без отметки: 1" in refused(tmp_path, "checked")
    (tmp_path / "log.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (att, peer, turn)) + "\n")
    assert "без отметки: 1" in run(tmp_path, "unanswered").stdout                                     # counted once
    ok(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "разговор")
    ok(tmp_path, "checked")



def test_an_owner_message_kept_only_as_a_queue_line_is_found(tmp_path: Path) -> None:
    """Typed while the dispatcher was busy, a message can be kept only as an enqueue line with no origin."""
    owner_ready(tmp_path)
    from datetime import datetime, timedelta, timezone
    ts = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
    q = lambda text: {"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "sessionId": "s", "content": text}  # noqa: E731
    lines = [q("Удали старый скилл.\n\nНовые отчёты готовь через problem-brief"),
             {"type": "queue-operation", "operation": "dequeue", "timestamp": ts, "sessionId": "s"},
             q('<cross-session-message from="x" from-name="alpha">отчёт'), q("<task-notification>\n<task-id>1"),
             q('<agent-message from="a">x'), q("[Cross-session idle notice] \"alpha\""), q("/usage"),
             q("Your claude.ai usage limit has reset. Continue"), q("плановое издание страницы обзора: выполни")]
    (tmp_path / "log.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    out = run(tmp_path, "unanswered").stdout
    assert "без отметки: 1" in out and "Удали старый скилл" in out
    turn = {"type": "user", "uuid": "u-1", "timestamp": ts, "origin": {"kind": "human"},
            "message": {"role": "user", "content": "Удали старый скилл.\n\nНовые отчёты готовь через problem-brief"}}
    ok(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "разговор")
    (tmp_path / "log.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [*lines, turn]) + "\n")
    assert "Удали" not in run(tmp_path, "unanswered").stdout                          # marked on the queue line: answered

# ---------- the plain-user check gates a report ----------

def hamster_ready(tmp: Path, feature: str = "search") -> None:
    questions_ready(tmp)                       # Q-1 report, Q-2 set, Q-3 covered, Q-4 accept
    ok(tmp, "question-add", "--stage", "accept", "--text", "Не будет ли это раздражать человека?")   # Q-5
    ok(tmp, "question-set", "Q-4", "--no-na")
    ok(tmp, "report", "alpha", "--feature", feature, "--path", "/tmp/r.md")
    (tmp / "path.md").write_text("1. Окно открывается поверх\n")
    (tmp / "s1.png").write_bytes(b"png")


def test_a_report_on_a_gated_feature_is_accepted_without_the_plain_user_check(tmp_path: Path) -> None:
    hamster_ready(tmp_path)
    ok(tmp_path, "report-read", "P-1", "--returned", "ок", "--answer", "Q-1", "заказ", "--answer", "Q-4", "видел",
       "--answer", "Q-5", "нет")
    ok(tmp_path, "report-evidence", "P-1", "--recording", str(tmp_path / "s1.png"), "--path", str(tmp_path / "path.md"))
    ok(tmp_path, "report-accept", "P-1", "--answer", "Q-1", "один настоящий заказ")
    assert "hamster" not in state(tmp_path)["reports"][0]


def test_the_plain_user_check_is_cancelled_and_refused(tmp_path: Path) -> None:
    """R-382 «Проверку глазами пользователя больше не проводим» (09.12, confirmed 11.12): nothing asks for it or records it."""
    hamster_ready(tmp_path, feature="search")
    assert "R-382" in refused(tmp_path, "report-hamster", "P-1", "--verdict", "ok", "--main", "x", "--path", str(tmp_path / "path.md"))
    assert "R-382" in refused(tmp_path, "report-skip", "P-1", "--check", "hamster", "--why", "x")
    assert "R-382" in refused(tmp_path, "page-accepted", "--by", "user", "--verdict", "x")
    dec = ("decide", "--can-stop-work", "no", "--area", "host", "--why", "y", "--undo", "yes")
    assert "R-382" in refused(tmp_path, *dec, "--what", "Отчёт ждёт проверки глазами пользователя")
    assert "R-382" in refused(tmp_path, *dec, "--what", "Покажи хомячку")
    ok(tmp_path, *dec, "--what", "Отчёт ждёт советника по интерфейсу")

def test_what_you_saw_yourself_takes_no_not_applicable_anywhere(tmp_path: Path) -> None:
    hamster_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x", "--what", "П", "--minutes", "30",
       "--basis", "x", "--at", ago(80))
    ok(tmp_path, "task-start", "T-1", "--at", ago(70))
    ok(tmp_path, "task-done", "T-1", "--at", ago(45))
    assert "не принимается" in refused(tmp_path, "task-accept", "T-1", "--no-feature", "--answer", "Q-1", "x", "--na", "Q-4", "не видел",
                                        "--answer", "Q-5", "нет")
    assert "не принимается" in refused(tmp_path, "report-read", "P-1", "--returned", "ок", "--answer", "Q-1", "x",
                                        "--na", "Q-4", "не применимо")


def test_a_big_task_is_set_in_steps(tmp_path: Path) -> None:
    hamster_ready(tmp_path)
    ok(tmp_path, "timing", "--split-minutes", "45")
    base = ("task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x", "--what", "Прогон", "--basis", "мерка")
    assert "разбей на подзадачи" in refused(tmp_path, *base, "--minutes", "90")
    refused(tmp_path, *base, "--minutes", "90", "--step", "a", "--step-minutes", "30", "--step", "b", "--step-minutes", "30")
    ok(tmp_path, *base, "--step", "подготовка", "--step-minutes", "15", "--step", "прогон", "--step-minutes", "40",
       "--step", "отчёт", "--step-minutes", "20")
    assert state(tmp_path)["timing"]["tasks"][0]["estimate"]["minutes"] == 75
    ok(tmp_path, *base, "--minutes", "30")                                     # small: no steps needed


def test_a_step_that_wants_a_checkin_blocks_until_one_is_held(tmp_path: Path) -> None:
    hamster_ready(tmp_path)                    # Q-4 «what you saw» takes no «n/a»
    ok(tmp_path, "question-set", "Q-1", "--during")
    ok(tmp_path, "question-set", "Q-5", "--during")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x", "--what", "Прогон", "--basis", "x",
       "--step", "a", "--step-minutes", "20", "--step", "b", "--step-minutes", "20", "--step", "c", "--step-minutes", "20",
       "--at", ago(100))
    ok(tmp_path, "task-start", "T-1", "--at", ago(95))
    refused(tmp_path, "task-step", "T-1", "2", "--by", "alpha")                 # in order
    ok(tmp_path, "task-step", "T-1", "1", "--by", "alpha")                      # step 1 needs no check-in (every 2nd, before last)
    ok(tmp_path, "task-step", "T-1", "2", "--by", "alpha")
    st_ = state(tmp_path)
    for s_ in st_["timing"]["tasks"][0]["steps"][:2]:
        s_["done"] = ago(40)                                                     # ended 40 minutes ago
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    ok(tmp_path, "task-more", "T-1", "--time-only", "тест", "--minutes", "200", "--why", "x")
    assert "шаг 2 отмечен, а сверки по ходу после него нет" in refused(tmp_path, "checked")
    heard(tmp_path, ("alpha", "НАХОДКА | иду на настоящих данных", 5), ("other", "НАХОДКА | чужое", 4))
    refused(tmp_path, "checkin", "T-1", "--step", "3", "--msg", nth(tmp_path, 1), "--answer", "Q-1", "a", "--answer", "Q-5", "b")  # not done
    refused(tmp_path, "checkin", "T-1", "--step", "2", "--msg", nth(tmp_path, 2), "--answer", "Q-1", "a", "--answer", "Q-5", "b")  # not its session
    refused(tmp_path, "checkin", "T-1", "--step", "2", "--msg", nth(tmp_path, 1), "--answer", "Q-1", "a")                           # Q-5 missing
    ok(tmp_path, "checkin", "T-1", "--step", "2", "--msg", nth(tmp_path, 1), "--answer", "Q-1", "на настоящих данных",
       "--answer", "Q-5", "окно не всплывает", "--answer", "Q-2", "чтобы человек не ждал")                            # any question too
    ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "off")
    ok(tmp_path, "checked")
    import owner_data
    from datetime import datetime
    assert owner_data.last_qcheck(load(tmp_path), "alpha") is not None
    steps = owner_data.steps_data(load(tmp_path).timing.tasks[0])
    assert [s_["state"] for s_ in steps] == ["done", "done", "now"] and steps[1]["checkin"] == ["Q-1", "Q-5", "Q-2"]

def test_other_reports_need_the_recording_not_the_plain_user_check(tmp_path: Path) -> None:
    hamster_ready(tmp_path, feature="other")
    ok(tmp_path, "report-read", "P-1", "--returned", "ок", "--answer", "Q-1", "на сайте", "--answer", "Q-4", "видел",
       "--answer", "Q-5", "нет: правка внутри инструмента")                      # Q-5 in words: no check required
    real = ("--answer", "Q-1", "на настоящем сайте")
    assert "нет записи экрана" in refused(tmp_path, "report-accept", "P-1", *real)
    refused(tmp_path, "report-evidence", "P-1", "--recording", str(tmp_path / "s1.png"))                # both or a reason
    refused(tmp_path, "report-evidence", "P-1", "--recording", "/nonexistent.webm", "--path", str(tmp_path / "path.md"))
    ok(tmp_path, "report-evidence", "P-1", "--recording", str(tmp_path / "s1.png"), "--path", str(tmp_path / "path.md"))
    ok(tmp_path, "report-accept", "P-1", *real)                                   # no check at all: accepted


# ---------- rounds of random questions ----------

def drawn(tmp: Path, questions: list[str], sessions: list[str]) -> None:
    """A draw put into the file as the tool would write it: the lot itself is random."""
    st_ = state(tmp)
    st_.setdefault("rounds", {"items": []}).setdefault("draws", []).append(
        {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "questions": questions, "sessions": sessions, "skips": []})
    (tmp / "state.json").write_text(json.dumps(st_, ensure_ascii=False))


def test_rounds_count_sessions_and_want_a_result_at_the_goal(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    drawn(tmp_path, ["Q-1", "Q-2", "Q-4"], ["alpha"])
    base = ("--questions", "Q-1", "Q-2", "Q-4", "--found-on", "Q-2", "--findings", "1", "--actions", "1", "--empty", "2",
            "--cost", "одно сообщение в каждую сторону")
    refused(tmp_path, "round", "--sessions", "alpha", "--questions", "Q-99", "--findings", "0", "--actions", "0",
            "--empty", "1", "--cost", "x")
    ok(tmp_path, "round", "--sessions", "alpha", *base, "--detail", "ЗАМЕР-КРУГА")
    out = run(tmp_path, "rounds").stdout
    assert "спрошено сессий: 1 из 40" in out and "ответов с находкой: 1 из 3 (33 %)" in out and "Q-2: задан 1 раз, находок 1" in out
    st_ = state(tmp_path); st_["rounds"]["goal"] = 3
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    ok(tmp_path, "checked")
    drawn(tmp_path, ["Q-1", "Q-2", "Q-4"], ["alpha", "gamma"])
    ok(tmp_path, "round", "--sessions", "alpha", "gamma", *base)                 # 3 of 3
    assert "пора подвести итог" in refused(tmp_path, "checked", "--at", ago(-40))
    assert "пора подвести итог" in run(tmp_path, "untracked").stdout
    ok(tmp_path, "round-result", "--text", "Находку даёт каждый третий ответ; оставляем")
    ok(tmp_path, "checked", "--at", ago(-40))
    import owner_data
    from datetime import datetime
    page = json.dumps(owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone()), ensure_ascii=False)
    assert '"asked": 3' in page and "ЗАМЕР-КРУГА" not in page


# ---------- requests that are neither blocking nor urgent ----------

def test_a_request_states_its_urgency_and_whenever_needs_advice(tmp_path: Path) -> None:
    owner_ready(tmp_path)                                                         # A-1, blocking
    base = ("ask", "--observed", "none", "A-2", "--from", "proj-96", "--what", "Сократить общий файл правил?", "--action", "Ответить да или нет")
    r = run(tmp_path, *base)
    assert r.returncode != 0 and "--urgency" in r.stderr                          # required for new requests
    assert "--if-not" in refused(tmp_path, *base, "--urgency", "whenever")
    ok(tmp_path, *base, "--urgency", "whenever", "--if-not", "файл растёт, сессии читают дольше", "--advice", "да, сократить")
    out = run(tmp_path, "asks", "--urgency", "whenever").stdout
    assert "A-2 [когда будет время]" in out and "совет: да, сократить" in out and "A-1" not in out
    refused(tmp_path, "reword", "ask", "A-1", "--urgency", "whenever")            # reclassifying needs the two texts too
    ok(tmp_path, "reword", "ask", "A-1", "--urgency", "soon")
    import owner_data
    from datetime import datetime
    d = owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())
    assert d["whenever_open"] == 1 and [e["urgency"] for e in d["events"] if e["k"] == "ask"] == ["whenever", "soon"]
    ok(tmp_path, "close", "A-1")
    (tmp_path / "log.jsonl").write_text("")
    ok(tmp_path, "checked")
    d = owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())
    assert d["checked"]["open"] == 0 and d["whenever_open"] == 1                 # only «whenever» left: nothing urgent


def test_whenever_is_confirmed_at_every_look_too(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    ok(tmp_path, "close", "A-1")
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "whenever", "--from", "proj-96", "--what", "Позже?", "--action", "Да или нет",
       "--if-not", "ничего страшного", "--advice", "да", "--at", ago(120))
    (tmp_path / "log.jsonl").write_text("")
    ok(tmp_path, "checked", "--at", ago(60))
    assert "A-2" in refused(tmp_path, "checked")
    ok(tmp_path, "still-open", "A-2")
    ok(tmp_path, "checked")


def test_requests_made_before_urgency_read_as_blocking() -> None:
    old = empty_state() | {"owner_asks": [{"id": "A-1", "what": "w", "from": "s", "since": "2026-11-26T10:00+00:00",
                                           "action": "a", "state": "open"}]}
    assert parse_state(old).owner_asks[0].urgency == "blocking"
    with pytest.raises(ParseError):
        parse_state(old | {"owner_asks": [old["owner_asks"][0] | {"urgency": "whenever"}]})


# ---------- work that fell behind the main version ----------

def sh(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True,
                   capture_output=True)


def repo_pair(tmp: Path) -> tuple[Path, Path]:
    """A bare «origin» with main, a clone that plays the main line, and a session's work folder on its own branch."""
    origin, mainline, work = tmp / "origin.git", tmp / "mainline", tmp / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(mainline)], check=True, capture_output=True)
    (mainline / "a.txt").write_text("a\n"); (mainline / "b.txt").write_text("b\n")
    sh(mainline, "add", "."); sh(mainline, "commit", "-qm", "base"); sh(mainline, "push", "-q", "origin", "HEAD:main")
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    sh(work, "checkout", "-qb", "feature")
    return mainline, work


def main_changes(mainline: Path, name: str, text: str) -> None:
    (mainline / name).write_text(text)
    sh(mainline, "add", "."); sh(mainline, "commit", "-qm", f"main: {name}"); sh(mainline, "push", "-q", "origin", "HEAD:main")


def behind_ready(tmp: Path) -> tuple[Path, Path]:
    timing_ready(tmp)
    mainline, work = repo_pair(tmp)
    ok(tmp, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Работа", "--minutes", "30", "--basis", "x")
    ok(tmp, "task-start", "T-1")
    return mainline, work


def sent_to(tmp: Path, to: str, summary: str, ago_: int = 0) -> None:
    from datetime import datetime, timedelta, timezone
    ts = (datetime.now(timezone.utc) - timedelta(minutes=ago_)).isoformat().replace("+00:00", "Z")   # 0: after main's commit
    call = {"type": "tool_use", "id": "toolu_b", "name": "SendMessage", "input": {"to": to, "summary": summary}}
    (tmp / "log.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": ts, "message": {"content": [call]}}) + "\n")


def nth(tmp: Path, n: int, listing: str = "untracked") -> str:
    """The permanent number of the n-th message still listed."""
    return [x.split()[0] for x in run(tmp, listing).stdout.splitlines() if x.strip()[:1].isdigit()][n - 1]


def sent_time(tmp: Path) -> str:
    """The clock time of the last message sent_to wrote: one with no words of a decision has no number to name it by."""
    at = json.loads((tmp / "log.jsonl").read_text().splitlines()[0])["timestamp"]
    return f"{datetime.fromisoformat(at.replace('Z', '+00:00')).astimezone():%H:%M:%S}"


def forget_fetch(tmp: Path) -> None:
    st_ = state(tmp); st_["behind"]["fetched"] = {}
    (tmp / "state.json").write_text(json.dumps(st_, ensure_ascii=False))


def test_a_working_session_must_name_its_work_folder(tmp_path: Path) -> None:
    _, work = behind_ready(tmp_path)
    assert "рабочая папка не названа" in refused(tmp_path, "checked")
    refused(tmp_path, "session", "proj-96", "--worktree", str(tmp_path / "nope"))
    ok(tmp_path, "session", "proj-96", "--no-code", "только тексты")
    ok(tmp_path, "checked")
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    assert "не проверялось" in refused(tmp_path, "checked", "--at", ago(-40))     # named, never compared
    ok(tmp_path, "behind")
    ok(tmp_path, "checked", "--at", ago(-40))


def test_behind_but_apart_is_shown_not_demanded(tmp_path: Path) -> None:
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    (work / "a.txt").write_text("a\nmine\n"); sh(work, "commit", "-qam", "work")
    main_changes(mainline, "b.txt", "b\nmain\n")                                  # another file
    out = run(tmp_path, "behind").stdout
    assert "отстала на 1" in out and "сводится без расхождений" in out and "общих изменённых файлов нет" in out
    ok(tmp_path, "checked")


def test_the_same_file_changed_on_both_sides_blocks_until_told(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    (work / "a.txt").write_text("a\nmine\n"); sh(work, "commit", "-qam", "work")
    (mainline / "a.txt").write_text("top\na\n")                                   # same file, another place: merges clean
    main_changes(mainline, "a.txt", "top\na\n")
    out = run(tmp_path, "behind").stdout
    assert "сводится без расхождений" in out and "изменила её файлы (1): a.txt" in out
    err = refused(tmp_path, "checked")
    assert "та изменила 1 файл из тех, что меняет работа" in err and "main" not in err.split("ctl.py")[0]
    ok(tmp_path, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Ещё", "--minutes", "20", "--basis", "x")
    assert "сначала свести" in refused(tmp_path, "task-start", "T-2")
    data = owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())
    assert "изменила 1 файл" in data["agents"][0]["behind"] and "От вас ничего не нужно" in data["agents"][0]["behind"]
    sent(tmp_path, ("Сведи работу с основной версией", 1))
    assert "с таким временем — 0" in refused(tmp_path, "behind-told", "proj-96", "--msg", sent_time(tmp_path))   # another's
    sent_to(tmp_path, "proj-96", "Сведи работу с основной версией")
    ok(tmp_path, "behind-told", "proj-96", "--msg", sent_time(tmp_path))
    ok(tmp_path, "checked")
    ok(tmp_path, "task-start", "T-2")
    main_changes(mainline, "a.txt", "top\na\nmore from main\n")                   # main moves on its file again
    forget_fetch(tmp_path)
    ok(tmp_path, "behind")
    assert "скажи ей свести" in refused(tmp_path, "checked", "--at", ago(-40))    # the mark went out by itself


def test_a_colliding_merge_stops_a_report_with_no_way_round(tmp_path: Path) -> None:
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    (work / "a.txt").write_text("mine\n"); sh(work, "commit", "-qam", "work")
    main_changes(mainline, "a.txt", "main\n")                                     # the same line both ways
    assert "при сведении расходится" in run(tmp_path, "behind").stdout
    sent_to(tmp_path, "proj-96", "Сведи работу")
    ok(tmp_path, "behind-told", "proj-96", "--msg", sent_time(tmp_path))
    ok(tmp_path, "report", "proj-96", "--feature", "other", "--path", "/tmp/r.md")
    ok(tmp_path, "report-read", "P-1", "--returned", "ок")
    ok(tmp_path, "report-evidence", "P-1", "--none", "тест")
    assert "расходится с ней в 1 файле" in refused(tmp_path, "report-accept", "P-1")   # told or not
    sh(work, "merge", "-q", "-X", "ours", "origin/main")                          # the work is merged
    forget_fetch(tmp_path)
    assert "отстала на 0" in run(tmp_path, "behind").stdout
    ok(tmp_path, "report-accept", "P-1")


def test_a_folder_mid_merge_counts_the_works_commits_and_the_real_collisions(tmp_path: Path) -> None:
    """A session's folder stood in an unfinished merge and «887 files» came out of the index."""
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    (work / "a.txt").write_text("mine\n"); sh(work, "commit", "-qam", "work")
    for i in range(8):
        (mainline / f"m{i}.txt").write_text("x\n")
    main_changes(mainline, "a.txt", "main\n")                                     # one real collision, eight other files
    sh(work, "fetch", "-q", "origin", "main")
    subprocess.run(["git", "-C", str(work), "merge", "origin/main"], capture_output=True)   # stops mid-merge
    out = run(tmp_path, "behind").stdout
    assert "при сведении расходится (1): a.txt" in out and "изменила её файлы (1): a.txt" in out
    assert load(tmp_path).behind["proj-96"].collide == ("a.txt",)


def test_the_file_list_is_cut_to_five_unless_full(tmp_path: Path) -> None:
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    for i in range(7):
        (work / f"f{i}.txt").write_text("w\n"); (mainline / f"f{i}.txt").write_text("m\n")
    sh(work, "add", "."); sh(work, "commit", "-qm", "work")
    main_changes(mainline, "f0.txt", "m\n")
    out = run(tmp_path, "behind").stdout
    assert "(7): f0.txt, f1.txt, f2.txt, f3.txt, f4.txt и ещё 2" in out and "f6.txt" not in out
    forget_fetch(tmp_path)
    assert "f6.txt" in run(tmp_path, "behind", "proj-96", "--full").stdout


def test_told_takes_an_already_marked_message_newer_than_mains_last_move(tmp_path: Path) -> None:
    mainline, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    (work / "a.txt").write_text("mine\n"); sh(work, "commit", "-qam", "work")
    main_changes(mainline, "a.txt", "main\n")
    ok(tmp_path, "behind")
    sent_to(tmp_path, "proj-96", "Сведи работу")                             # sent after main moved
    ok(tmp_path, "track", sent_time(tmp_path), "--none")                                          # already marked before the guard
    from datetime import datetime, timedelta
    hm = datetime.fromisoformat(state(tmp_path)["timing"]["marks"][-1]["at"]).astimezone().strftime("%H:%M:%S")
    refused(tmp_path, "behind-told", "proj-96", "--msg", "1")                 # nothing unmarked to pick
    ok(tmp_path, "behind-told", "proj-96", "--msg", hm)
    st_ = state(tmp_path); st_["behind"]["facts"]["proj-96"].pop("told")
    st_["behind"]["facts"]["proj-96"]["moved"] = ago(-5)                      # main moved after the message
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    assert "скажи ей заново" in refused(tmp_path, "behind-told", "proj-96", "--msg", hm)


def test_a_checkin_takes_the_sessions_already_marked_message_by_time(tmp_path: Path) -> None:
    hamster_ready(tmp_path)
    ok(tmp_path, "question-set", "Q-1", "--during")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x", "--what", "Прогон", "--basis", "x",
       "--step", "a", "--step-minutes", "20", "--step", "b", "--step-minutes", "20", "--step", "c", "--step-minutes", "20")
    ok(tmp_path, "task-start", "T-1")
    ok(tmp_path, "task-step", "T-1", "1"); ok(tmp_path, "task-step", "T-1", "2")
    heard(tmp_path, ("alpha", "два шага готовы, шла на настоящих данных", 3), ("other", "НАХОДКА | чужое", 3))
    ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "off")   # alpha's marks itself, other's by hand: nothing left to pick
    refused(tmp_path, "checkin", "T-1", "--step", "2", "--msg", "1", "--answer", "Q-1", "на настоящей")
    from datetime import datetime
    hms = datetime.fromisoformat(state(tmp_path)["timing"]["marks"][0]["at"]).astimezone().strftime("%H:%M:%S")
    assert "с таким временем — 0" in refused(tmp_path, "checkin", "T-1", "--step", "2", "--msg", "00:00:01", "--answer", "Q-1", "x")
    ok(tmp_path, "checkin", "T-1", "--step", "2", "--msg", hms, "--answer", "Q-1", "на настоящих данных")
    assert len(state(tmp_path)["timing"]["marks"]) == 2                           # not marked twice


def test_a_session_behind_main_cannot_check_in(tmp_path: Path) -> None:
    mainline, work = behind_ready(tmp_path)                                       # T-1 runs, no steps
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "red")
    ok(tmp_path, "task", "proj-96", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Шаги", "--basis", "x",
       "--step", "a", "--step-minutes", "10", "--step", "b", "--step-minutes", "10")
    ok(tmp_path, "task-start", "T-2"); ok(tmp_path, "task-step", "T-2", "1")
    (work / "a.txt").write_text("mine\n"); sh(work, "commit", "-qam", "work")
    main_changes(mainline, "a.txt", "main\n")
    ok(tmp_path, "behind")
    heard(tmp_path, ("proj-96", "шаг готов", 1))
    assert "сначала свести" in refused(tmp_path, "checkin", "T-2", "--step", "1", "--msg", "1")


def test_an_urgent_request_says_what_stands_and_a_question_is_short(tmp_path: Path) -> None:
    seed(tmp_path)
    base = ("ask", "--observed", "none", "A-1", "--from", "proj-96", "--action", "Ответить да или нет")
    assert "--blocks" in refused(tmp_path, *base, "--what", "Можно?", "--urgency", "soon")
    assert "whenever" in refused(tmp_path, *base, "--what", "Можно?", "--urgency", "blocking")
    assert "не длиннее 160" in refused(tmp_path, *base, "--what", "д" * 161, "--urgency", "blocking", "--blocks", "выпуск")
    ok(tmp_path, *base, "--what", "д" * 160, "--urgency", "blocking", "--blocks", "выпуск")
    assert "не длиннее 160" in refused(tmp_path, "reword", "ask", "A-1", "--what", "д" * 200)
    st_ = state(tmp_path)                                                           # an older record: long and bare
    st_["owner_asks"][0] |= {"what": "с" * 300}; del st_["owner_asks"][0]["blocks"]
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    ok(tmp_path, "reword", "ask", "A-1", "--action", "Ответить")                    # untouched fields are not judged
    assert "--blocks" in refused(tmp_path, "reword", "ask", "A-1", "--urgency", "soon")
    ok(tmp_path, "reword", "ask", "A-1", "--urgency", "whenever", "--if-not", "ничего", "--advice", "да")


def test_a_chat_correction_addresses_the_owner_directly(tmp_path: Path) -> None:
    seed(tmp_path)
    assert "вам" in refused(tmp_path, "correct", "chat", "сообщение владельцу о сборке, 16:12", "--was", "a", "--is", "b",
                            "--source", "c")
    ok(tmp_path, "correct", "chat", "сообщение вам о сборке, 16:12", "--was", "a", "--is", "b", "--source", "c")


# ---------- the dispatcher asks itself before deciding ----------

def test_a_dispatchers_decision_answers_the_plain_questions_and_cannot_stop_work(tmp_path: Path) -> None:
    questions_ready(tmp_path)                                                     # Q-1…Q-4
    ok(tmp_path, "question-set", "Q-1", "--decide-no-na")
    ok(tmp_path, "question-set", "Q-2", "--decide")
    base = ("decide", "--area", "host", "--what", "Сторож берёт больший из двух счётчиков", "--why", "проще", "--undo", "yes")
    assert "--can-stop-work" in refused(tmp_path, *base)
    assert "решение владельца" in refused(tmp_path, *base, "--can-stop-work", "yes", "--answer", "Q-1", "x", "--answer", "Q-2", "y")
    err = refused(tmp_path, *base, "--can-stop-work", "no", "--answer", "Q-2", "нет")
    assert "Q-1" in err and "Q-2" not in err
    assert "не принимается" in refused(tmp_path, *base, "--can-stop-work", "no", "--na", "Q-1", "не применимо", "--answer", "Q-2", "нет")
    ok(tmp_path, *base, "--can-stop-work", "no", "--answer", "Q-1", "ОТВЕТ-СЕБЕ встанет один счётчик", "--na", "Q-2", "не применимо: не страховка")
    ok(tmp_path, "decide", "--by", "proj-96", "--area", "host", "--what", "Тесты по одному", "--why", "память", "--undo", "no")
    st_ = load(tmp_path)
    assert st_.decisions[1].answers is not None and st_.decisions[0].answers is None      # a session's own goes as before
    import owner_data
    from datetime import datetime
    page = json.dumps(owner_data.build(st_, datetime.now().astimezone(), datetime.now().astimezone()), ensure_ascii=False)
    assert "ОТВЕТ-СЕБЕ" not in page


# ---------- slips the owner pointed at ----------

def test_every_owner_message_passes_the_slip_question_and_repeats_are_seen(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    owner_ready(tmp_path)
    said(tmp_path, {"origin": HUMAN, "message": {"role": "user", "content": "почему не на настоящих данных?"}, "ago": 3},
         {"origin": HUMAN, "message": {"role": "user", "content": "опять не проверили на настоящих"}, "ago": 2})
    assert "--slip" in refused(tmp_path, "owner-reconcile", "1", "--none")          # neither --slip nor --no-slip
    refused(tmp_path, "owner-reconcile", "1", "--none", "--slip", "S-1")            # no such slip yet
    base = ("slip", "--who", "диспетчер", "--what", "Принял работу без проверки на настоящих данных",
            "--cost", "функция могла не работать у людей", "--fix", "вопрос приёмки без права «не применимо»")
    r = run(tmp_path, *base, "--said", "почему не на настоящих данных?", "--fix-kind", "question", "--ref", "Q-1",
            "--at", ago(3))
    assert r.returncode == 0 and r.stdout.startswith("S-1")
    refused(tmp_path, *base, "--said", "x", "--fix-kind", "word", "--repeat", "S-9")
    assert not run(tmp_path, *base, "--said", "x", "--fix-kind", "word", "--repeat", "S-9").stdout   # no number for a refusal
    ok(tmp_path, *base, "--said", "опять не проверили на настоящих", "--fix-kind", "guard", "--repeat", "S-1",
       "--detail", "ПОДРОБНО-ПРОМАХ")
    ok(tmp_path, "owner-reconcile", "1", "--none", "--slip", "S-1")
    ok(tmp_path, "owner-reconcile", "1", "--none", "--slip", "S-2")
    ok(tmp_path, "checked")
    out = run(tmp_path, "slips").stdout
    assert "ограничено: 1; всего 2, повторов 1" in out and out.index("ПОВТОРЫ") < out.index("диспетчер:")
    d = cast("dict[str, Any]", owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())["slips"])
    assert (d["week"], d["repeats"], d["guarded"]) == (2, 1, 1) and d["items"][0]["said"] == "опять не проверили на настоящих"
    assert "ПОДРОБНО-ПРОМАХ" not in json.dumps(d, ensure_ascii=False)
    assert "Промах (диспетчер)" in run(tmp_path, "chronicle").stdout


def test_handover_gives_the_limit_watcher_the_cap_from_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored watcher line goes stale when the owner moves the cap; the threshold and its reason come from limit_cap."""
    ok(tmp_path, "watcher", "add", "limit", "--cmd", "cd /x; sh limit-watch.sh 25", "--why", "стоп при 25 % (предел на 7 декабря)")
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "40")
    out = run(tmp_path, "handover").stdout
    assert "sh limit-watch.sh 40" in out and "при 40 % недельного лимита" in out
    assert "25" not in out.split("Фоновые сторожа")[1].split("Кто чего ждёт")[0]
    monkeypatch.delenv("CONTROL_LIMIT_CAP")
    assert "sh limit-watch.sh 25" in run(tmp_path, "handover").stdout                 # no cap in settings: as stored


def test_handover_names_what_to_read_the_watchers_and_who_waits(tmp_path: Path) -> None:
    ok(tmp_path, "session", "a", "--about", "x", "--where", "y")
    ok(tmp_path, "wait", "a", "--on", "dispatcher", "ждёт слова")
    assert "нет ни одного" in run(tmp_path, "handover").stdout
    refused(tmp_path, "watcher", "add", "limit")                       # a watcher without its command cannot be raised
    refused(tmp_path, "watcher", "remove", "limit")
    ok(tmp_path, "watcher", "add", "limit", "--cmd", "old", "--why", "x")
    ok(tmp_path, "watcher", "add", "limit", "--cmd", "bash watch-limit.sh", "--why", "стоп на 95 % по PR")   # replaces
    out = run(tmp_path, "handover").stdout
    assert "bash watch-limit.sh" in out and "old" not in out and "a ждёт решения диспетчера" in out and "ctl.py slips" in out
    ok(tmp_path, "watcher", "remove", "limit")
    assert "watch-limit" not in run(tmp_path, "handover").stdout


def test_a_slip_is_open_until_something_really_holds_it_and_a_repeat_of_a_held_one_shouts(tmp_path: Path) -> None:
    import owner_data
    from datetime import datetime
    base = ("slip", "--who", "диспетчер", "--what", "не проверил", "--cost", "день", "--fix", "буду проверять", "--said", "x")
    ok(tmp_path, *base, "--fix-kind", "word")
    assert "Без ограничения: 1 " in run(tmp_path, "slips").stdout
    refused(tmp_path, "slip-guard", "S-1", "--what", "инструмент отказывает")            # no proof, no guard
    refused(tmp_path, "slip-guard", "S-7", "--what", "x", "--proof", "y")
    ok(tmp_path, "slip-guard", "S-1", "--what", "инструмент отказывает", "--proof", "pytest -k slip")
    assert "Без ограничения: 0 " in run(tmp_path, "slips").stdout and "ограничено: 1" in run(tmp_path, "slips").stdout
    again = run(tmp_path, *base, "--fix-kind", "word", "--repeat", "S-1").stdout
    assert again.splitlines()[0] == "S-2" and "ОХРАНА НЕ СРАБОТАЛА: S-1" in again
    out = run(tmp_path, "slips").stdout
    assert "Без ограничения: 2 (из них охрана не сработала: 1)" in out
    ok(tmp_path, "slip-no-guard", "S-2", "--why", "смысл текста машина не проверит")
    d = cast("dict[str, Any]", owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())["slips"])
    assert (d["open"], d["cannot"], d["guarded"]) == (1, 1, 0)


def test_an_ask_names_its_options_in_words(tmp_path: Path) -> None:
    ask = ("ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--action", "Ответить")
    for bad in ("Что выбрать: вариант 1 или второй?", "Берём А или Б?", "А) оставить Б) убрать — что?", "Выбрать A/B"):
        assert "словами" in refused(tmp_path, *ask, "--what", bad), bad
    ok(tmp_path, *ask, "--what", "А если оставить остановку? В работе это проще, чем вводить почту")
    assert "словами" in refused(tmp_path, "reword", "ask", "A-1", "--action", "Ответить: вариант Б")


def fake_watch(tmp: Path, branch: str, code: int, last: str) -> None:
    """A code host with one open work on this branch, and a watcher that answers with this exit code and last line."""
    (tmp / "gh").write_text("#!/bin/sh\ncat <<'X'\n" + json.dumps([{"number": 7, "headRefName": branch}]) + "\nX\n")
    (tmp / "gh").chmod(0o755)
    (tmp / "watch.py").write_text(f"import sys\nprint('Goal: x')\nprint({last!r})\nsys.exit({code})\n")


def test_a_work_where_someone_must_act_blocks_until_its_session_is_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTROL_PR_WATCH", str(tmp_path / "watch.py")); monkeypatch.setenv("CONTROL_REPO", str(tmp_path))
    _, work = behind_ready(tmp_path)
    branch = subprocess.run(["git", "-C", str(work), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "behind")
    assert "ctl.py red" in refused(tmp_path, "checked")                                   # never looked at
    ok(tmp_path, "red")                                                                   # the host does not answer: no block
    ok(tmp_path, "checked")
    for code, last in ((1, "19:00 moving: 3 required check(s) running"), (2, "gh failed"),
                       (10, "19:00 action: still a draft: only quick checks run")):       # none of these is a stop
        fake_watch(tmp_path, branch, code, last)
        ok(tmp_path, "red"); ok(tmp_path, "checked")
    fake_watch(tmp_path, branch, 10, "19:00 action: required check failed: lint")
    assert "proj-96: работа 7 — required check failed: lint" in run(tmp_path, "red").stdout
    assert "required check failed: lint" in refused(tmp_path, "checked")
    refused(tmp_path, "red-told", "proj-96", "--msg", "00:00")
    sent_to(tmp_path, "proj-96", "чини lint сейчас")
    ok(tmp_path, "red-told", "proj-96", "--msg", sent_time(tmp_path))
    ok(tmp_path, "red"); ok(tmp_path, "checked")                                          # the same reason: told stays
    fake_watch(tmp_path, branch, 10, "19:05 action: something the table does not know")
    ok(tmp_path, "red")
    assert "something the table does not know" in refused(tmp_path, "checked")            # a new, unknown reason holds
    fake_watch(tmp_path, "someone-elses-branch", 10, "19:05 action: conflicts with main: CI will not run")
    assert "ничья: работа 7" in run(tmp_path, "red").stdout
    ok(tmp_path, "checked")                                                               # nobody's work is shown, not held


def test_a_message_sent_up_to_ten_minutes_before_the_reason_appeared_counts_as_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dispatcher often writes the session first and the tool sees the stop a few minutes later."""
    monkeypatch.setenv("CONTROL_PR_WATCH", str(tmp_path / "watch.py")); monkeypatch.setenv("CONTROL_REPO", str(tmp_path))
    _, work = behind_ready(tmp_path)
    branch = subprocess.run(["git", "-C", str(work), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "behind")
    fake_watch(tmp_path, branch, 10, "19:00 action: required check failed: lint")
    ok(tmp_path, "red")
    sent_to(tmp_path, "proj-96", "чини lint", 12)
    assert "скажи ей заново" in refused(tmp_path, "red-told", "proj-96", "--msg", sent_time(tmp_path))
    sent_to(tmp_path, "proj-96", "чини lint", 8)
    ok(tmp_path, "red-told", "proj-96", "--msg", sent_time(tmp_path))
    ok(tmp_path, "checked")


def test_export_refuses_a_page_whose_look_nobody_accepted(tmp_path: Path) -> None:
    timing_ready(tmp_path)                                                                 # and nothing was ever published
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp_path / "log.jsonl"),
           "CONTROL_PUBLISHED_DIR": str(tmp_path / "pub")}
    export = lambda: subprocess.run([sys.executable, str(HERE / "export_artifact.py"), "--out", str(tmp_path / "a")], env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=20)
    assert "сначала ctl.py checked" in export().stderr                                   # never checked: nothing to publish
    ok(tmp_path, "checked", "--at", ago(15))
    assert "сначала ctl.py checked" not in export().stderr                               # an old look: the export checks his matters itself
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--blocks", "работа", "--from", "alpha", "--what", "Можно ли?",
       "--action", "Ответить", "--at", ago(20))
    assert "не подтверждены" in refused(tmp_path, "checked")                             # the refused look leaves the old time
    assert "не подтверждены" in export().stderr                                          # and his open request still stops the publish
    ok(tmp_path, "still-open", "A-1", "--at", ago(5)); st_ = state(tmp_path); st_["checked"]["at"] = ago(300)
    st_["owner_asks"][0] |= {"since": ago(200), "confirmed": ago(120)}
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    assert "не подтверждены" in export().stderr                                          # confirmed after the last look, yet two hours ago
    ok(tmp_path, "still-open", "A-1"); ok(tmp_path, "checked")
    r = export()
    assert r.returncode == 2 and "советник по интерфейсу" in r.stderr and "глазами пользователя" not in r.stderr
    ok(tmp_path, "page-accepted", "--by", "advisor", "--verdict", "принято")
    st_ = state(tmp_path); st_["page_accepted"][0]["hash"] = "0" * 16                     # the look changed after his pass
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    assert "советник по интерфейсу" in export().stderr


def test_a_condition_the_tool_sees_itself_blocks_at_once(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "defer", "--what", "Повторить прогон", "--who", "alpha", "--when", "pause_lifted", "--at", ago(30))
    ok(tmp_path, "defer", "--what", "Проверить стенд", "--who", "alpha", "--when", "stand_free", "--at", ago(30))
    ok(tmp_path, "checked")                                                    # nothing is seen yet
    ok(tmp_path, "pause", "on", "--said", "стоп всем", "--at", ago(25))
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(20))
    ok(tmp_path, "task-start", "T-1", "--at", ago(20))
    ok(tmp_path, "checked")                                                    # a recorded pause is on: a started task proves nothing
    ok(tmp_path, "pause", "off", "--said", "продолжаем", "--at", ago(10))
    err = refused(tmp_path, "checked")
    assert "W-1" in err and "defer-move" in err and "W-2" not in err           # the stand is not something the tool sees
    refused(tmp_path, "defer-move", "W-1", "--when", "owner_word")             # a move says why
    ok(tmp_path, "defer-move", "W-1", "--when", "session_up", "--text", "alpha", "--why", "ждём, пока сессию поднимут")
    ok(tmp_path, "checked")
    assert "по слову владельца (0)" in run(tmp_path, "handover").stdout and "уже наступило: 0" in run(tmp_path, "handover").stdout


def test_work_going_means_the_pause_is_over_when_no_pause_was_recorded(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "defer", "--what", "Повторить прогон", "--who", "alpha", "--when", "pause_lifted", "--at", ago(30))
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(20))
    ok(tmp_path, "task-start", "T-1", "--at", ago(20))
    assert "W-1" in refused(tmp_path, "checked")
    assert "уже наступило: 1" in run(tmp_path, "handover").stdout


def test_unaccepted_tasks_are_listed_and_a_gone_sessions_task_closes_with_a_reason(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--at", ago(40))
    ok(tmp_path, "task-start", "T-1", "--at", ago(40)); ok(tmp_path, "task-done", "T-1", "--at", ago(10))
    out = run(tmp_path, "tracker", "--unaccepted").stdout
    assert "T-1  alpha" in out and "Прогон" in out and "не принято: 1" in out
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y")
    assert "карточка" in refused(tmp_path, "task-accept", "T-1", "--stale", "--why", "x")    # its session is here: accept properly
    ok(tmp_path, "session-end", "alpha")
    refused(tmp_path, "task-accept", "T-1", "--stale")                                         # no reason
    ok(tmp_path, "task-accept", "T-1", "--stale", "--why", "сессия снята, работу довела другая")
    assert "не принято: 0" in run(tmp_path, "tracker", "--unaccepted").stdout


def tell(tmp: Path, to: str, message: str) -> None:
    """The dispatcher's message to a session, as its own record keeps it."""
    from datetime import timezone
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    call = {"type": "tool_use", "id": f"toolu_{abs(hash((to, message)))}", "name": "SendMessage", "input": {"to": to, "summary": "круг", "message": message}}
    with (tmp / "log.jsonl").open("a") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": ts, "message": {"content": [call]}}, ensure_ascii=False) + "\n")


def test_the_draw_names_every_session_with_an_open_task_or_one_that_moved_this_hour(tmp_path: Path) -> None:
    """Not a lot of three: running, set but not started, ended within the hour — all asked; older work and no task — not."""
    questions_ready(tmp_path)
    for n in ("alpha", "beta", "gamma", "delta", "eps", "zeta"):
        ok(tmp_path, "session", n, "--about", "x", "--where", "y", "--no-code", "тест")
    task = ("--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--answer", "Q-2", "x")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", *task); ok(tmp_path, "task-start", "T-1")
    ok(tmp_path, "task", "beta", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", *task)                                            # set, not started yet
    ok(tmp_path, "task", "gamma", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", *task, "--at", ago(90)); ok(tmp_path, "task-start", "T-3", "--at", ago(80))
    ok(tmp_path, "task-done", "T-3", "--at", ago(30))                             # ended within the hour
    ok(tmp_path, "task", "delta", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", *task, "--at", ago(300)); ok(tmp_path, "task-start", "T-4", "--at", ago(290))
    ok(tmp_path, "task-done", "T-4", "--at", ago(200))                            # ended long ago
    ok(tmp_path, "task", "zeta", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", *task); ok(tmp_path, "task-start", "T-5")
    out = run(tmp_path, "round-draw").stdout
    assert "спросить: alpha, beta, gamma, zeta" in out
    assert state(tmp_path)["rounds"]["draws"][-1]["sessions"] == ["alpha", "beta", "gamma", "zeta"]


def test_the_draw_passes_over_a_session_that_handed_its_work_in_and_waits_for_the_owner(tmp_path: Path) -> None:
    """Owner: every working session. A task begun after the wait, or a wait beside other work, still counts as working."""
    questions_ready(tmp_path)
    for n in ("alpha", "beta", "gamma"):
        ok(tmp_path, "session", n, "--about", "x", "--where", "y", "--no-code", "тест")
        ok(tmp_path, "estimate", n, "--what", "Правка", "--minutes", "30", "--start", ago(20))
    ok(tmp_path, "ask", "A-1", "--from", "alpha", "--what", "Вливать?", "--action", "Ответить", "--blocks", "слияние", "--urgency", "soon", "--observed", "none")
    ok(tmp_path, "wait", "alpha", "отчёт сдан", "--on", "owner:A-1", "--at", ago(5))
    ok(tmp_path, "wait", "beta", "отчёт сдан", "--on", "owner:A-1", "--at", ago(5))
    ok(tmp_path, "estimate", "beta", "--what", "Новая правка", "--minutes", "30")
    ok(tmp_path, "task-done", "T-4", "--cut", "снята")                              # begun after the wait, though dropped since
    ok(tmp_path, "wait", "gamma", "отчёт сдан, пишет другое", "--on", "owner:A-1", "--at", ago(5), "--mode", "parallel")
    out = run(tmp_path, "round-draw").stdout
    assert "спросить: beta, gamma\n" in out and "ждут владельца: alpha\n" in out
    assert state(tmp_path)["rounds"]["draws"][-1]["sessions"] == ["beta", "gamma"]


def test_a_round_asks_all_three_drawn_questions_and_an_open_draw_does_not_hang(tmp_path: Path) -> None:
    questions_ready(tmp_path)
    tail = ("--findings", "0", "--actions", "0", "--empty", "3", "--cost", "одно сообщение")
    assert "round-draw" in refused(tmp_path, "round", "--sessions", "alpha", "--questions", "Q-1", *tail)   # no lot, no round
    refused(tmp_path, "round-draw")                                                # nobody works: nobody to ask
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка",
       "--answer", "Q-2", "чтобы проверить жребий")
    ok(tmp_path, "task-start", "T-1")
    out = run(tmp_path, "round-draw", "--at", ago(50)).stdout
    qs = out.splitlines()[0].split()
    assert len(qs) == 3 and len(set(qs)) == 3 and "спросить: alpha" in out
    refused(tmp_path, "round-draw")                                                # the last lot is still open
    assert "не закрыт больше 45 минут" in refused(tmp_path, "checked")
    assert qs[2] in refused(tmp_path, "round", "--sessions", "alpha", "--questions", *qs[:2], *tail)   # «этот недавно спрашивал» does not pass
    refused(tmp_path, "round-skip", "nobody", "--why", "x")
    texts = state(tmp_path)["rounds"]["draws"][-1]["texts"]
    assert all(t in out for t in texts) and "все обязательны" in out               # the ready message is printed
    assert "сообщения ей после жребия нет" in refused(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, *tail)
    tell(tmp_path, "alpha", "Три вопроса.\n" + texts[0] + "\n" + texts[1] + "\n" + texts[2].replace("?", " по твоей работе с формами?"))
    err = refused(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, *tail)
    assert "не дословно (1 из 3)" in err and "по твоей работе с формами" in err     # questions are asked word for word
    tell(tmp_path, "alpha", "\n".join(texts) + "\nСлужебное: в 01:26 пропадала сеть.")
    ok(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, *tail)
    ok(tmp_path, "checked")
    assert "уже записаны" in refused(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, *tail)   # once per lot
    assert "раньше" in refused(tmp_path, "round-draw", "--at", ago(50))   # dated before the round: that round would close it
    ok(tmp_path, "round-draw")
    assert "не причина" in refused(tmp_path, "round-skip", "alpha", "--why", "бережём Лимит")
    ok(tmp_path, "round-skip", "alpha", "--why", "сжимает историю")
    ok(tmp_path, "checked")
    qs2 = state(tmp_path)["rounds"]["draws"][-1]["questions"]
    # 24 Dec: the lot is closed by a skip, yet the skipped session and one the lot never named were asked and answered
    assert "нет вопросов из жребия" in refused(tmp_path, "round", "--sessions", "gamma", "--questions", *qs2[:2], *tail)
    assert "сообщения ей после жребия нет" in refused(tmp_path, "round", "--sessions", "gamma", "--questions", *qs2, *tail)
    for who in ("alpha", "gamma"):
        tell(tmp_path, who, "\n".join(state(tmp_path)["rounds"]["draws"][-1]["texts"]))
    ok(tmp_path, "round", "--sessions", "gamma", "alpha", "--questions", *qs2, *tail)
    st = state(tmp_path)
    assert st["rounds"]["items"][-1]["draw"] == 1
    st["rounds"]["items"].append(st["rounds"]["items"][-1])
    with pytest.raises(ParseError, match="дважды"):   # held by the state itself, not only by the command
        parse_state(st)
    refused(tmp_path, "round", "--before-draw", "--sessions", "alpha", "--questions", "Q-1", *tail)    # no time given
    refused(tmp_path, "round", "--before-draw", "--at", ago(5), "--sessions", "alpha", "--questions", "Q-1", *tail)   # after the first draw
    ok(tmp_path, "round", "--before-draw", "--at", ago(90), "--sessions", "alpha", "--questions", "Q-1", *tail)
    assert state(tmp_path)["rounds"]["items"][-1]["detail"] == "до жребия"


def test_track_of_a_session_message_needs_its_protocol_kind(tmp_path: Path) -> None:
    """Every incoming message is marked with one of six kinds or «off»; without a kind track refuses."""
    timing_ready(tmp_path)
    heard(tmp_path, ("alpha", "НАХОДКА | T-1 | прогон слит", 10), ("alpha", "СТОП | упёрлась", 5))
    assert "--kind" in refused(tmp_path, "track", nth(tmp_path, 1), "--none")
    assert "invalid choice" in refused(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "chat")
    ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "finding")
    ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "off")
    assert [m["proto"] for m in state(tmp_path)["timing"]["marks"]] == ["finding", "off"]


def test_protocol_counts_kinds_per_session_and_flags_stale_cards(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    heard(tmp_path, ("alpha", "СТЕНД | освободил", 30), ("alpha", "НАХОДКА | жду", 20), ("other", "НАХОДКА | x", 2000))
    ok(tmp_path, "track", nth(tmp_path, 2), "--none", "--kind", "off")      # СТЕНД marks itself; 1 is other's day-old finding
    out = run(tmp_path, "protocol").stdout
    assert "alpha: за час стенд 1, вне протокола 1; за сутки стенд 1, вне протокола 1" in out
    assert "other: за час —; за сутки —; не отмечено 1" in out
    assert "обращений диспетчера к модели: за час 0, за сутки 0" in out
    assert "proj-96: карточка 0 мин назад" in out
    s = state(tmp_path)
    s["sessions"]["proj-96"]["updated"] = ago(61)
    (tmp_path / "state.json").write_text(json.dumps(s, ensure_ascii=False))
    assert "proj-96: карточка 61 мин назад — старше часа" in run(tmp_path, "protocol").stdout


def test_merged_needs_the_works_number(tmp_path: Path) -> None:
    """The code host is asked by number; a name («search») is never seen, so such an item waited forever."""
    timing_ready(tmp_path)
    assert "номер" in refused(tmp_path, "defer", "--what", "x", "--who", "alpha", "--when", "merged", "--text", "search")
    refused(tmp_path, "defer", "--what", "x", "--who", "alpha", "--when", "merged")
    ok(tmp_path, "defer", "--what", "x", "--who", "alpha", "--when", "stand_free")
    assert "номер" in refused(tmp_path, "defer-move", "W-1", "--when", "merged", "--text", "#4238", "--why", "ждёт слияния")
    ok(tmp_path, "defer-move", "W-1", "--when", "merged", "--text", "4238", "--why", "ждёт слияния")


def fake_vm_tool(tmp: Path, leases: dict[str, bool]) -> None:
    vms = [{"spec": {"name": n}, "lease": {"owner": "search"} if held else None} for n, held in leases.items()]
    (tmp / "vms.json").write_text(json.dumps(vms))
    (tmp / "vmtool").write_text(f"#!/bin/sh\ncat {tmp / 'vms.json'}\n")
    (tmp / "vmtool").chmod(0o755)


def test_the_tool_sees_the_stand_free_by_its_leases(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "defer", "--what", "Замер на Windows", "--who", "worker", "--when", "stand_free", "--at", ago(60))
    fake_vm_tool(tmp_path, {"vm-a": True, "vm-b": False, "w335": False})
    ok(tmp_path, "seen")
    assert "наступивших нет" in run(tmp_path, "deferred", "--due").stdout
    ok(tmp_path, "checked")
    fake_vm_tool(tmp_path, {"vm-a": False, "vm-b": False, "w335": True})      # a VM outside the stand does not count
    ok(tmp_path, "seen")
    ok(tmp_path, "seen")                                                           # once per coming, not per look
    assert len([h for h in state(tmp_path)["later"]["happened"] if h["kind"] == "stand_free"]) == 1
    due = run(tmp_path, "deferred", "--due").stdout
    assert "W-1" in due and "Замер на Windows" in due
    assert "W-1" in refused(tmp_path, "checked")                                    # no grace: the tool saw it itself


def test_a_stand_window_needs_a_replay_of_the_stop_without_the_stand(tmp_path: Path) -> None:
    """A window is written with the pass folder and the stop line replayed off the stand, or «повтором нельзя: …»."""
    timing_ready(tmp_path)
    fake_vm_tool(tmp_path, {"vm-a": True, "vm-b": False})
    assert "стенд поднят: vm-a" in run(tmp_path, "untracked").stdout
    bare = ("stand-window", "alpha", "--work", "формы", "--until", ago(-60), "--no-replay", "страница живая")
    err = refused(tmp_path, *bare)
    assert all(f in err for f in ("--queue-empty-seen", "--replies-kept-seen", "--job-filled-seen"))
    assert "--job-filled-seen" in refused(tmp_path, *bare, "--queue-empty-seen", "список заявок пуст", "--replies-kept-seen", "флаг включён")
    facts = ("--queue-empty-seen", "список заявок пуст, клиент выключен", "--replies-kept-seen", "флаг сохранения включён",
             "--job-filled-seen", "запись вакансии из набора, описание есть")
    base = ("stand-window", "alpha", "--work", "формы", "--until", ago(-60), *facts)
    assert "повтор" in refused(tmp_path, *base)
    assert "нет папки" in refused(tmp_path, *base, "--replay-dir", str(tmp_path / "nope"), "--stop-line", "x")
    assert "строк" in refused(tmp_path, *base, "--replay-dir", str(tmp_path), "--stop-line", " ")
    assert "повтором нельзя" in refused(tmp_path, *base, "--no-replay", "  ")
    refused(tmp_path, *base, "--replay-dir", str(tmp_path), "--stop-line", "x", "--no-replay", "y")
    rp = ("--replay-dir", str(tmp_path), "--stop-line", "stopped: no_admissible_intent")
    assert "--reached" in refused(tmp_path, *base, *rp)                            # how far the saved pages got, and the goal
    assert "--reached" in refused(tmp_path, *base, *rp, "--goal", "отклик отправлен")
    ok(tmp_path, *base, *rp, "--reached", "отклик отправлен", "--goal", "Отклик отправлен ")
    ok(tmp_path, "stand-close", "alpha", "--no-passes", "тест")
    assert "стенд поднят" not in run(tmp_path, "untracked").stdout
    w = state(tmp_path)["stand_windows"][-1]
    assert w["session"] == "alpha" and w["replay"] == {"dir": str(tmp_path), "line": "stopped: no_admissible_intent",
                                                       "reached": "отклик отправлен", "goal": "Отклик отправлен"}
    short = (*rp, "--reached", "форма заполнена", "--goal", "отклик отправлен")
    assert "--stand-only" in refused(tmp_path, *base, *short)                      # short of the goal: say why only the stand
    assert "--stand-only" in refused(tmp_path, *base, *short, "--stand-only", " ")
    out = run(tmp_path, *base, *short, "--stand-only", "кнопку отправки сохранённая страница не нажимает").stdout
    assert "‼ ДАЛЬШЕ ТОЛЬКО НА СТЕНДЕ: кнопку отправки сохранённая страница не нажимает" in out.splitlines()[0]
    assert state(tmp_path)["stand_windows"][-1]["replay"]["stand_only"] == "кнопку отправки сохранённая страница не нажимает"
    ok(tmp_path, "stand-window", "beta", "--work", "капча", "--until", ago(-30), "--no-replay", "страница живая, снимка нет", *facts)
    assert state(tmp_path)["stand_windows"][-1]["no_replay"] == "повтором нельзя: страница живая, снимка нет"
    s = state(tmp_path)
    for x in s["stand_windows"]:
        x["until"] = ago(1)
    (tmp_path / "state.json").write_text(json.dumps(s, ensure_ascii=False))
    assert "стенд поднят: vm-a" in run(tmp_path, "untracked").stdout              # a window past its end covers nothing


def test_seen_without_vm_tool_records_nothing(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    ok(tmp_path, "defer", "--what", "x", "--who", "worker", "--when", "stand_free", "--at", ago(60))
    r = run(tmp_path, "seen")
    assert r.returncode == 0 and "аренды машин не прочитаны" in r.stdout
    assert not [h for h in state(tmp_path)["later"]["happened"] if h["kind"] == "stand_free"]


def test_spend_splits_the_dispatchers_calls_at_the_protocol(tmp_path: Path) -> None:
    from datetime import timedelta, timezone
    timing_ready(tmp_path)
    now = datetime.now(timezone.utc)
    def ans(i: int, mins: int) -> str:
        return json.dumps({"type": "assistant", "timestamp": (now - timedelta(minutes=mins)).isoformat().replace("+00:00", "Z"),
                           "message": {"id": f"a{i}", "model": "claude-opus-5-5", "usage": {"output_tokens": 1000}}})
    (tmp_path / "log.jsonl").write_text("\n".join(ans(i, m) for i, m in enumerate((50, 40, 10))) + "\n")
    out = run(tmp_path, "spend", "--since", ago(55), "--protocol", ago(20)).stdout
    assert "до: 2" in out.replace("до: 0", "") or "до: 1" in out          # split by the hour edge as well
    assert sum(int(l.split("до: ")[1].split()[0]) for l in out.splitlines() if " до: " in l) == 2
    assert sum(int(l.split("после: ")[1].split()[0]) for l in out.splitlines() if " после: " in l) == 1
    assert "замеров меньше двух" in out


def test_measure_day_says_no_data_and_keeps_the_variant(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    day = datetime.now().astimezone().strftime("%Y-%m-%d")
    out = run(tmp_path, "measure-day", day, "--variant", "A").stdout
    assert f"| A | нет данных | нет данных | нет данных |" in out            # no answers, no steps, no counter: never zero
    assert "медиана / максимум: нет данных" in out
    assert "| A |" in run(tmp_path, "measure-day", day).stdout                  # the variant is kept for later reports
    assert "ГГГГ-ММ-ДД" in refused(tmp_path, "measure-day", "вчера")


# ---------- the board: non-blocking notes the dispatcher reads in a batch (interaction model, variant Б) ----------

def board_task(tmp: Path) -> None:
    timing_ready(tmp)
    ok(tmp, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")


def test_say_takes_only_non_blocking_kinds(tmp_path: Path) -> None:
    board_task(tmp_path)
    assert "сообщением" in refused(tmp_path, "say", "alpha", "--kind", "decision", "--task", "T-1", "нужен выбор")
    assert "сообщением" in refused(tmp_path, "say", "alpha", "--kind", "stop", "стою")
    refused(tmp_path, "say", "alpha", "--kind", "done", "--task", "T-9", "нет такой задачи")
    ok(tmp_path, "say", "alpha", "--kind", "done", "--task", "T-1", "прогон слит")
    ok(tmp_path, "say", "vms", "--kind", "finding", "диск растёт")


def test_board_prints_unread_by_session_and_read_marks_them(tmp_path: Path) -> None:
    board_task(tmp_path)
    ok(tmp_path, "say", "alpha", "--kind", "done", "--task", "T-1", "прогон слит")
    ok(tmp_path, "say", "alpha", "--kind", "finding", "форма прячется за кнопкой")
    out = run(tmp_path, "board").stdout
    assert "alpha (2)" in out and "готово T-1: прогон слит" in out
    assert "подано 2 / прочитано 0" in out and "‼ не прочитано 2" in out
    assert "форма прячется" in run(tmp_path, "board", "--read").stdout             # prints what it marks
    out = run(tmp_path, "board").stdout
    assert "подано 2 / прочитано 2" in out and "‼" not in out


def test_an_unread_note_older_than_an_hour_is_flagged(tmp_path: Path) -> None:
    board_task(tmp_path)
    ok(tmp_path, "say", "alpha", "--kind", "round", "три ответа", "--at", ago(61))
    ok(tmp_path, "say", "alpha", "--kind", "round", "ещё", "--at", ago(5))
    out = run(tmp_path, "board").stdout
    assert "‼ alpha: запись старше 60 минут не прочитана" in out


def test_a_session_message_marks_itself_unless_it_asks_for_a_decision(tmp_path: Path) -> None:
    """Kind from the first protocol word; only РЕШЕНИЕ, СТОП, НАХОДКА wait for the dispatcher's hand mark."""
    board_task(tmp_path)
    ok(tmp_path, "task-start", "T-1")
    heard(tmp_path, ("alpha", "ГОТОВО | T-1 | прогон слит", 40), ("alpha", "СТЕНД | задача стенда | освободил", 40),
          ("alpha", "приняла, начинаю", 40), ("alpha", "КРУГ: три ответа", 40),
          ("alpha", "РЕШЕНИЕ | T-1 | нужен выбор", 40), ("alpha", "СТОП от сессии: упёрлась", 40),
          ("alpha", "НАХОДКА | T-77 | задачи такой нет", 40))
    ok(tmp_path, "session", "alpha", "--about", "прогон", "--where", "идёт", "--no-code", "тест")
    left = run(tmp_path, "untracked").stdout
    assert all(w in left for w in ("нужен выбор", "упёрлась", "T-77"))
    assert not any(w in left for w in ("прогон слит", "освободил", "три ответа", "приняла"))
    assert "без отметки" in refused(tmp_path, "checked")
    ok(tmp_path, "track", nth(tmp_path, 1), "--task", "T-1", "--kind", "decision")   # a request for a decision is never «nothing to record»
    for _ in range(2):
        ok(tmp_path, "track", nth(tmp_path, 1), "--none", "--kind", "finding")
    ok(tmp_path, "checked")
    marks = {m["summary"][:6]: m for m in state(tmp_path)["timing"]["marks"]}
    assert marks["ГОТОВО"]["proto"] == "done" and marks["ГОТОВО"]["task"] == "T-1"
    assert marks["СТЕНД "]["proto"] == "stand" and "task" not in marks["СТЕНД "]
    assert marks["КРУГ: "]["proto"] == "round"


def test_a_message_outside_the_protocol_marks_itself(tmp_path: Path) -> None:
    """Only РЕШЕНИЕ, СТОП, НАХОДКА wait for a hand (23 Dec): the first word decides, not what the line seems to ask."""
    board_task(tmp_path)
    heard(tmp_path, ("alpha", "приняла, начинаю", 5), ("alpha", "Прошу посмотреть стенд", 5), ("alpha", "можно взять стенд?", 5),
          ("alpha", "НАХОДКА | видела в логе", 5))
    left = run(tmp_path, "untracked").stdout
    assert "видела в логе" in left and not any(w in left for w in ("приняла", "Прошу", "можно взять"))


def test_a_lot_is_three_different_questions_and_the_seed_fixes_it() -> None:
    import random
    import rounds as r_
    live = ["Q-1", "Q-2", "Q-3", "Q-4", "Q-5"]
    picks = [r_.draw(live, random.Random(n)) for n in range(50)]
    assert all(len(p) == 3 and len(set(p)) == 3 and set(p) <= set(live) for p in picks)
    assert len({tuple(p) for p in picks}) > 1                                    # it is a lot, not a fixed choice
    assert r_.draw(live, random.Random(7)) == r_.draw(live, random.Random(7))
    assert len(r_.draw(live[:2], random.Random(1))) == 2


# ---------- the dispatcher's record may span several files (a resumed session writes a new one) ----------

def test_the_dispatchers_record_is_every_listed_file_once(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    heard(tmp_path, ("alpha", "РЕШЕНИЕ | T-9 | старый файл", 30), ("alpha", "СТОП | приняла", 5))
    both = (tmp_path / "log.jsonl").read_text().splitlines()
    (tmp_path / "new.jsonl").write_text("\n".join(both) + "\n")                  # the resumed copy repeats the first record
    (tmp_path / "log.jsonl").write_text(both[0] + "\n")
    assert "не найден" in refused(tmp_path, "dispatcher-log", str(tmp_path / "nope.jsonl"))
    ok(tmp_path, "dispatcher-log", str(tmp_path / "log.jsonl"))
    assert "сообщений без отметки: 1" in run(tmp_path, "untracked").stdout
    ok(tmp_path, "dispatcher-log", str(tmp_path / "new.jsonl"))
    refused(tmp_path, "dispatcher-log", str(tmp_path / "new.jsonl"))              # listed once
    out = run(tmp_path, "untracked").stdout
    assert "сообщений без отметки: 2" in out and "приняла" in out                  # both files, the shared record once


def test_a_stale_dispatcher_record_is_flagged_when_a_newer_dispatcher_file_exists(tmp_path: Path) -> None:
    import os as os_
    import time
    timing_ready(tmp_path)
    ok(tmp_path, "dispatcher-log", str(tmp_path / "log.jsonl"))
    old = time.time() - 20 * 60
    os_.utime(tmp_path / "log.jsonl", (old, old))
    assert "журнал диспетчера устарел" not in run(tmp_path, "protocol").stdout     # no newer file of the dispatcher
    (tmp_path / "other.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "worker"}) + "\n")
    assert "журнал диспетчера устарел" not in run(tmp_path, "protocol").stdout     # newer, but another session's
    (tmp_path / "resumed.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "dispatcher"}) + "\n")
    out = run(tmp_path, "protocol").stdout
    assert "‼ журнал диспетчера устарел" in out and "resumed.jsonl" in out


def test_at_the_cap_and_not_before_the_tick_says_stop_and_waits_for_who_stopped(tmp_path: Path, monkeypatch) -> None:
    """The cap comes from settings; one point below it nothing is ordered, at it the stop order and no take before the record."""
    timing_ready(tmp_path)
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "30")
    monkeypatch.setenv("CONTROL_USAGE_CMD", "echo 'Current week (all models): 29% used'")
    assert "останови" not in run(tmp_path, "tick-open").stdout
    refused(tmp_path, "limit-stopped")                                             # below the cap: nothing to record
    ok(tmp_path, "tick-accept", *seen(tmp_path))
    monkeypatch.setenv("CONTROL_USAGE_CMD", "echo 'Current week (all models): 30% used'")
    first = run(tmp_path, "tick-open").stdout.splitlines()[0]
    assert first == "недельный лимит дошёл до предела владельца: останови все сессии; владельцу одно уведомление о стопе, ничего не спрашивая"
    assert "какие сессии остановлены" in refused(tmp_path, "tick-accept", *seen(tmp_path))
    assert "какие сессии остановлены" in refused(tmp_path, "tick-accept", *seen(tmp_path), "--why", "в обход")    # not bypassable
    refused(tmp_path, "limit-stopped")
    ok(tmp_path, "limit-stopped", "--session", "alpha", "--session", "beta")
    assert state(tmp_path)["tick"]["limit"]["stopped"] == ["alpha", "beta"] and state(tmp_path)["work_stopped"]
    ok(tmp_path, "tick-accept", *seen(tmp_path))
    monkeypatch.delenv("CONTROL_LIMIT_CAP")
    monkeypatch.setenv("CONTROL_USAGE_CMD", "echo 'Current week (all models): 99% used'")
    assert "останови" not in run(tmp_path, "tick-open").stdout                     # no cap in settings: no order
    assert run(tmp_path, "setting", "limit_cap").stdout == ""
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "95")                                   # 15 Dec: «Лимит -- 95% у fable»
    monkeypatch.setenv("CONTROL_LIMIT_COUNTER", "Fable")
    monkeypatch.setenv("CONTROL_USAGE_CMD", "printf 'Current week (all models): 97%% used\\nCurrent week (Fable): 21%% used\\n'")
    assert "останови" not in run(tmp_path, "tick-open").stdout                     # all models over, Fable under: no order
    monkeypatch.setenv("CONTROL_USAGE_CMD", "printf 'Current week (all models): 60%% used\\nCurrent week (Fable): 95%% used\\n'")
    assert "останови" in run(tmp_path, "tick-open").stdout
    monkeypatch.setenv("CONTROL_USAGE_CMD", "echo 'Current week (all models): 99% used'")   # no Fable line: said aloud
    assert "счётчик предела не прочитан" in run(tmp_path, "tick-open").stdout


def test_a_tick_is_accepted_only_when_nothing_is_left_unentered(tmp_path: Path) -> None:
    """The hourly notice counts as taken only with zero left; a bypass needs a reason and goes to slips."""
    timing_ready(tmp_path)
    assert "нечего принимать" in refused(tmp_path, "tick-accept")
    assert "не принят" not in run(tmp_path, "tick-open").stdout
    assert "исходящих несверено: 0" in run(tmp_path, "tick-status").stdout
    ok(tmp_path, "tick-accept", *seen(tmp_path))
    assert "не принят" not in run(tmp_path, "tick-open").stdout
    sent(tmp_path, ("решение по стенду", 5))
    assert "исходящих несверено: 1" in run(tmp_path, "tick-status").stdout
    assert "решение по стенду" in refused(tmp_path, "tick-accept", *seen(tmp_path))
    assert "‼ прошлый тик" in run(tmp_path, "tick-open").stdout.splitlines()[0]
    ok(tmp_path, "tick-accept", *seen(tmp_path), "--why", "сверю после стенда")
    slip = state(tmp_path)["slips"][-1]
    assert "сверю после стенда" in slip["what"] and state(tmp_path)["tick"]["accept"]["slip"] == slip["id"]
    assert "не принят" not in run(tmp_path, "tick-open").stdout
    # the same record still unentered at the next tick: a second bypass for it is refused
    assert "те же" in refused(tmp_path, "tick-accept", *seen(tmp_path), "--why", "опять после стенда")
    e = page_event(tmp_path, "tb-" + slip["id"])                  # the owner's page carries the bypass as its own line
    assert (e["k"], e["x"], e["why"]) == ("auto", "Часовой круг принят в обход: не внесено 1", "сверю после стенда")


def test_dispatcher_scratch_is_the_newest_dispatcher_files_scratchpad(tmp_path: Path) -> None:
    seed(tmp_path)
    for name in ("old-id", "new-id"):
        (tmp_path / f"{name}.jsonl").write_text("")
        ok(tmp_path, "dispatcher-log", str(tmp_path / f"{name}.jsonl"))
    out = run(tmp_path, "dispatcher-scratch").stdout.strip()
    assert out.endswith(f"/{tmp_path.name}/new-id/scratchpad/artifact"), out


def test_incoming_lists_a_sessions_own_messages_with_time_and_kind(tmp_path: Path) -> None:
    board_task(tmp_path)
    heard(tmp_path, ("alpha", "КРУГ | T-1 | три ответа", 10), ("alpha", "просто строка", 5), ("other", "чужое?", 4))
    out = run(tmp_path, "incoming", "alpha").stdout
    assert "три ответа" in out and "просто строка" in out and "чужое" not in out
    for kind in ("круг", "round"):
        out = run(tmp_path, "incoming", "alpha", "--kind", kind).stdout
        assert "три ответа" in out and "просто строка" not in out


def test_a_checkin_takes_the_sessions_last_round_answer_after_the_step(tmp_path: Path) -> None:
    hamster_ready(tmp_path)
    ok(tmp_path, "question-set", "Q-1", "--during")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--answer", "Q-2", "x", "--what", "Прогон", "--basis", "x",
       "--step", "a", "--step-minutes", "20", "--step", "b", "--step-minutes", "20", "--step", "c", "--step-minutes", "20",
       "--at", ago(100))
    ok(tmp_path, "task-start", "T-1", "--at", ago(95))
    ok(tmp_path, "task-step", "T-1", "1"); ok(tmp_path, "task-step", "T-1", "2")
    st_ = state(tmp_path)
    for s_ in st_["timing"]["tasks"][0]["steps"][:2]:
        s_["done"] = ago(40)
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    heard(tmp_path, ("alpha", "КРУГ | T-1 | до шага", 50), ("alpha", "просто после шага", 20))
    assert "КРУГ" in refused(tmp_path, "checkin", "T-1", "--step", "2", "--msg", "last-round", "--answer", "Q-1", "x")
    heard(tmp_path, ("alpha", "КРУГ | T-1 | до шага", 50), ("alpha", "КРУГ | T-1 | на настоящих данных", 20),
          ("alpha", "КРУГ | T-1 | свежее", 5), ("other", "КРУГ | T-1 | чужое", 2))
    ok(tmp_path, "checkin", "T-1", "--step", "2", "--msg", "last-round", "--answer", "Q-1", "на настоящих данных")
    assert state(tmp_path)["timing"]["tasks"][0]["checkins"][0]["msg"] == "m-2"   # the latest of hers, not the other session's


def test_tasks_closed_without_acceptance_are_one_slip(tmp_path: Path) -> None:
    board_task(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Второй", "--minutes", "30", "--basis", "x")
    ok(tmp_path, "task-start", "T-1"); ok(tmp_path, "task-done", "T-1")
    refused(tmp_path, "task-unaccepted", "T-1", "T-2", "--why", "зонтичные")        # T-2 not ended: nothing written
    refused(tmp_path, "task-unaccepted", "T-1")                                       # a reason is required
    ok(tmp_path, "task-start", "T-2"); ok(tmp_path, "task-done", "T-2")
    ok(tmp_path, "task-unaccepted", "T-1", "T-2", "--why", "зонтичные, закрыты разом")
    st_ = state(tmp_path)
    assert len(st_["slips"]) == 1 and "T-1, T-2" in st_["slips"][0]["what"]
    assert all(st_["slips"][0]["id"] in t["accepted"]["stale"] for t in st_["timing"]["tasks"])
    assert "уже принята" in refused(tmp_path, "task-unaccepted", "T-1", "--why", "ещё раз")
    assert "сдано и не принято: 0" in run(tmp_path, "tracker", "--unaccepted").stdout


def test_export_names_a_dead_page_service_instead_of_a_traceback(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    for by in ("advisor",):
        ok(tmp_path, "page-accepted", "--by", by, "--verdict", "принято")
    ok(tmp_path, "checked")
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp_path / "log.jsonl"),
           "CONTROL_USAGE_LOG": str(tmp_path / "usage.jsonl"), "CONTROL_OWNER_URL": "http://127.0.0.1:9/api/owner",
           "CONTROL_OWNER_TRIES": "1"}
    r = subprocess.run([sys.executable, str(HERE / "export_artifact.py"), "--out", str(tmp_path / "a")], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "ОТКАЗ: служба страницы не отвечает" in r.stderr and "Traceback" not in r.stderr, r.stderr


def test_every_record_published_is_in_the_summary_the_dispatcher_reads(tmp_path: Path) -> None:
    """owner.json and changes.txt come from the same lines; a second export lists only what changed."""
    import http.server
    import threading
    import records
    served = {"now": 1, "events": [{"id": "a-1", "x": "один"}], "agents": [{"x": 2}], "slips": {"open": 0}, "checked": {"at": 1, "next_by": 2}}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            b = json.dumps(served, ensure_ascii=False).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(b)

        def log_message(self, *a: object) -> None: ...
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    timing_ready(tmp_path)
    for by in ("advisor",):
        ok(tmp_path, "page-accepted", "--by", by, "--verdict", "принято")
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp_path / "log.jsonl"),
           "CONTROL_USAGE_LOG": str(tmp_path / "usage.jsonl"), "CONTROL_PUBLISHED_DIR": str(tmp_path / "pub"),
           "CONTROL_OWNER_URL": f"http://127.0.0.1:{srv.server_port}/"}
    out = tmp_path / "a"
    export = lambda *x: subprocess.run([sys.executable, str(HERE / "export_artifact.py"), "--out", str(out), *x],  # noqa: E731
                                       env=env, capture_output=True, text=True, timeout=60)

    def summary_covers_data() -> list[str]:
        ch = (out / "changes.txt").read_text().splitlines()
        published = records.lines(json.loads((out / "owner.json").read_text()))
        return [x for x in published if x.split("\t", 1)[0] not in records.NOISE
                and not any(c.endswith(x) or c.endswith(x.split("\t", 1)[1]) for c in ch)]

    ok(tmp_path, "checked")
    r = export(); assert r.returncode == 0, r.stderr
    assert "первая сводка" in r.stdout and "шаблон новый" in r.stdout and summary_covers_data() == []
    assert export("--published").returncode == 0
    served["events"].append({"id": "a-2", "x": "два"})
    ok(tmp_path, "checked")
    r = export(); assert r.returncode == 0, r.stderr
    assert "шаблон тот же" in r.stdout and (out / "changes.txt").read_text().splitlines() == ['+ events[a-2]\t{"id":"a-2","x":"два"}']
    got = json.loads((out / "owner.json").read_text())
    assert got["checked"]["at"] > 2 and {**got, "checked": served["checked"]} == served          # only the look's own time is new
    srv.shutdown()


def test_closing_an_ask_with_details_shows_them_and_wants_read(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--from", "proj-96", "--what", "Можно ли?", "--action", "Ответить",
       "--blocks", "работа", "--detail", "без него стенд встанет до утра")
    assert "без него стенд встанет до утра" in refused(tmp_path, "close", "A-1")
    ok(tmp_path, "close", "A-1", "--read")
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "blocking", "--from", "proj-96", "--what", "А это?", "--action", "Ответить",
       "--blocks", "работа")
    ok(tmp_path, "close", "A-2")                                                          # no details: nothing to read


def test_the_tool_sees_the_weekly_limit_reach_a_deferred_threshold(tmp_path: Path) -> None:
    timing_ready(tmp_path)
    assert "цифрами" in refused(tmp_path, "defer", "--what", "Разбор расхода", "--who", "диспетчер", "--when", "limit",
                                "--text", "тридцать")
    ok(tmp_path, "defer", "--what", "Разбор расхода", "--who", "диспетчер", "--when", "limit", "--text", "30", "--at", ago(60))

    def sample(pct: int, mins: int) -> None:
        with (tmp_path / "usage.jsonl").open("a") as f:
            f.write(json.dumps({"kind": "sample", "at": ago(mins), "source": "counter",
                                "counters": [{"window": "week (all models)", "pct": pct, "resets": ""}]}) + "\n")
    sample(35, 90)                                                                       # before the item: does not count
    sample(29, 20)
    ok(tmp_path, "seen")
    assert "наступивших нет" in run(tmp_path, "deferred", "--due").stdout
    sample(31, 10)
    ok(tmp_path, "seen"); ok(tmp_path, "seen")                                          # once per coming
    assert len([h for h in state(tmp_path)["later"]["happened"] if h["kind"] == "limit"]) == 1
    assert "W-1" in run(tmp_path, "deferred", "--due").stdout and "W-1" in refused(tmp_path, "checked")


def page_event(tmp: Path, eid: str) -> dict:
    import owner_data
    from datetime import datetime
    now = datetime.now().astimezone()
    d = owner_data.build(load(tmp), now, now)
    return next(e for e in d["events"] if e["id"] == eid)


def test_a_milestone_or_decision_is_marked_replaced_withdrawn_or_expired(tmp_path: Path) -> None:
    """Option В: what no longer holds is greyed on the page with why; a temporary one expires by itself."""
    seed(tmp_path)
    for t in ("город заполнен на настоящей форме", "все работы на паузе", "дубль"):
        assert run(tmp_path, "milestone", "proj-96", t).stdout.strip().startswith("M-")
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-1", "--area", "host", "--what", "Запрет", "--why", "лимит",
       "--undo", "yes", "--until", ago(5))
    ok(tmp_path, "decide", "--can-stop-work", "no", "D-2", "--area", "host", "--what", "Обратный замер", "--why", "x", "--undo", "yes")
    refused(tmp_path, "supersede", "M-1")                                                # --by or --why
    refused(tmp_path, "supersede", "M-1", "--by", "D-2", "--why", "x")
    ok(tmp_path, "supersede", "M-1", "--by", "D-2")
    ok(tmp_path, "supersede", "M-2", "--why", "пауза снята")
    ok(tmp_path, "forget", "M-3")
    assert page_event(tmp_path, "m-M-1")["gone"] == {"kind": "replaced", "by": "D-2"}
    assert page_event(tmp_path, "m-M-2")["gone"] == {"kind": "withdrawn", "why": "пауза снята"}
    assert page_event(tmp_path, "d-D-1")["gone"]["kind"] == "expired" and "gone" not in page_event(tmp_path, "d-D-2")
    assert [m["id"] for m in state(tmp_path)["milestones"]] == ["M-1", "M-2"]


def test_version_7_milestones_get_numbers_in_time_order(tmp_path: Path) -> None:
    seed(tmp_path)
    st_ = state(tmp_path)
    st_["version"] = 7
    st_["milestones"] = [{"at": "2026-11-29T10:00+00:00", "session": "proj-96", "text": "позже"},
                         {"at": "2026-11-28T10:00+00:00", "session": "proj-96", "text": "раньше"}]
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    ok(tmp_path, "session", "proj-96")                                        # any writing command moves the version
    assert state(tmp_path)["version"] == 8
    assert {m["text"]: m["id"] for m in state(tmp_path)["milestones"]} == {"раньше": "M-1", "позже": "M-2"}


def test_an_unaccepted_look_sends_the_data_under_the_published_page(tmp_path: Path) -> None:
    """Until the new look is accepted, owner.json and changes.txt go out under the last published page."""
    import http.server
    import threading
    served = {"now": 1, "events": [{"id": "a-1", "x": "один"}], "checked": {"at": 1, "next_by": 2}}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            b = json.dumps(served, ensure_ascii=False).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(b)

        def log_message(self, *a: object) -> None: ...
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    timing_ready(tmp_path)
    for by in ("advisor",):
        ok(tmp_path, "page-accepted", "--by", by, "--verdict", "принято")
    pub, out = tmp_path / "pub", tmp_path / "a"
    env = {**os.environ, "CONTROL_STATE": str(tmp_path / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp_path / "log.jsonl"),
           "CONTROL_USAGE_LOG": str(tmp_path / "usage.jsonl"), "CONTROL_PUBLISHED_DIR": str(pub),
           "CONTROL_OWNER_URL": f"http://127.0.0.1:{srv.server_port}/"}
    export = lambda *x: subprocess.run([sys.executable, str(HERE / "export_artifact.py"), "--out", str(out), *x],  # noqa: E731
                                       env=env, capture_output=True, text=True, timeout=60)
    ok(tmp_path, "checked")
    assert "шаблон новый" in export().stdout and export("--published").returncode == 0
    import hashlib
    (pub / "index.html").write_text("<p>старый вид</p>")                                  # what is live differs from the new look
    (pub / "template.sha").write_text(hashlib.sha256("<p>старый вид</p>".encode()).hexdigest()[:16] + "\n")
    (out / "index.html").write_text("ПОДМЕНА")                                         # the folder's copy no longer matches
    st_ = state(tmp_path)
    for x in st_["page_accepted"]:
        x["hash"] = "0" * 16                                                            # the look changed, nobody accepted it
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    served["events"].append({"id": "a-2", "k": "you", "x": "2. Да, так", "about": "отмена двух устаревших задач плана"})
    r = export()
    assert r.returncode == 0 and "шаблон ждёт приёмки вида" in r.stdout, r.stderr
    got = json.loads((out / "owner.json").read_text())["events"][-1]   # the old look has no «О чём»: it rides in the text
    assert (got["x"], got["about"]) == ("«2. Да, так» — отмена двух устаревших задач плана", "отмена двух устаревших задач плана")
    assert (out / "index.html").read_text() == "<p>старый вид</p>"                      # the page as published, not the new one
    assert (out / "changes.txt").read_text().startswith("+ events[a-2]")
    (pub / "index.html").unlink(); (out / "index.html").unlink()
    r = export()
    assert r.returncode == 2 and "опубликованного шаблона рядом нет" in r.stderr
    srv.shutdown()


ABOUT = "о порядке работ после паузы: какая сессия начинает первой"


def test_owner_ruling_needs_what_it_is_about(tmp_path: Path) -> None:
    """His words alone are unreadable later: no «about», a token one, or his words again is refused."""
    seed(tmp_path)
    assert "--about" in refused(tmp_path, "ruling", "2. Да, так", "--area", "product")
    refused(tmp_path, "ruling", "2. Да, так", "--area", "product", "--about", "отмена")
    refused(tmp_path, "ruling", "Сначала работа Ивана, потом оформление заказа", "--area", "product",
            "--about", "сначала работа Ивана, потом оформление заказа!")
    refused(tmp_path, "ruling", "Да", "--area", "product", "--about", "сливать ли в main сразу после ревью или ждать")
    ok(tmp_path, "ruling", "Мёржи в main, PR не жди", "--area", "product", "--about", ABOUT)   # his words kept verbatim
    r = load(tmp_path).rulings[0]
    assert (r.text, r.about) == ("Мёржи в main, PR не жди", ABOUT)
    ok(tmp_path, "ask", "--observed", "none", "A-1", "--urgency", "blocking", "--from", "proj-96", "--what", "Отменять ли две устаревшие задачи плана?",
       "--action", "Ответить", "--blocks", "План", "--reply", "да", "--minutes", "1")
    ok(tmp_path, "ruling", "2. Да, так", "--area", "product", "--ask", "A-1")
    assert load(tmp_path).rulings[1].about == "Отменять ли две устаревшие задачи плана?"
    assert "уже закрыт" in refused(tmp_path, "close", "A-1")                    # 15 Dec: his answer closed it
    refused(tmp_path, "reword", "ruling", "R-2", "--about", "x")
    ok(tmp_path, "reword", "ruling", "R-2", "--about", "отмена двух устаревших задач плана проверки поиска")
    assert load(tmp_path).rulings[1].text == "2. Да, так"
    import owner_data
    ev = {e["id"]: e for e in owner_data.build(load(tmp_path), datetime.now().astimezone(), datetime.now().astimezone())["events"]}
    assert ev["r-R-1"]["about"] == ABOUT
    st = state(tmp_path)
    st["rulings"].append({"id": "R-3", "at": st["rulings"][0]["at"], "text": "1.", "area": "product"})   # an old bare one
    (tmp_path / "state.json").write_text(json.dumps(st, ensure_ascii=False))
    assert "R-3" in run(tmp_path, "rulings", "--no-context").stdout
    assert "R-1" not in run(tmp_path, "rulings", "--no-context").stdout


def test_a_request_like_an_answered_one_is_written_only_after_his_rulings_on_it_were_read(tmp_path: Path) -> None:
    seed(tmp_path)
    ok(tmp_path, "ruling", "Ставим 93", "--area", "host", "--about", "предел недельного лимита на сегодня")
    ok(tmp_path, "ruling", "Синюю", "--area", "product", "--about", "цвет кнопки на странице обзора владельца")
    ask = ("ask", "--observed", "none", "A-1", "--from", "dispatcher", "--urgency", "blocking", "--blocks", "работа", "--action", "ответить числом",
           "--what", "Какой предел недельного лимита на сегодня?")
    err = refused(tmp_path, *ask)
    assert "R-1" in err and "Ставим 93" in err and "R-2" not in err               # his answer is printed, the other is not
    refused(tmp_path, *ask, "--seen", "R-9")                                      # no such ruling
    ok(tmp_path, *ask, "--seen", "R-1")                                           # read, and the question is not the same
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--from", "dispatcher", "--urgency", "blocking", "--blocks", "работа", "--action", "да или нет",
       "--what", "Перезапустить ли сервер сейчас?")                               # nothing like it: no --seen needed


def test_a_decision_is_refused_while_the_hourly_tick_is_overdue_but_the_owners_words_never_are(tmp_path: Path) -> None:
    """Past 90 minutes since the last clean tick, decide refuses; a bypass does not reset it, a pause stops it."""
    timing_ready(tmp_path)
    decide = ("decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "yes")
    ok(tmp_path, "tick-open"); ok(tmp_path, "tick-accept", *seen(tmp_path))
    ok(tmp_path, *decide)

    def shift(minutes: int) -> None:   # the last clean acceptance moves into the past
        st_ = state(tmp_path)
        st_["tick"]["clean_at"] = st_["tick"]["accept"]["at"] = ago(minutes)
        (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    shift(100)
    err = refused(tmp_path, *decide)
    assert "часовой круг просрочен" in err and "tick-accept" in err and len(err.strip().splitlines()) == 1
    ok(tmp_path, "ruling", "Отложить", "--area", "product", "--about", ABOUT, "--session", "proj-96")
    ok(tmp_path, "tick-open")                        # an open tick is the dispatcher clearing debts: decide is allowed
    ok(tmp_path, *decide)
    st_ = state(tmp_path)
    st_["tick"]["at"] = ago(31)
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    assert "просрочен" in refused(tmp_path, *decide)   # but not held open for ever
    ok(tmp_path, "tick-open")
    sent(tmp_path, ("решение по стенду", 5))
    ok(tmp_path, "tick-accept", *seen(tmp_path), "--why", "сверю после стенда")
    assert "просрочен" in refused(tmp_path, *decide)   # a bypass does not reset the deadline
    ok(tmp_path, "pause", "on", "--said", "стоп до вечера")
    ok(tmp_path, *decide)                            # paused by the owner: not overdue
    ok(tmp_path, "pause", "off", "--said", "продолжаем")
    ok(tmp_path, *decide)                            # the deadline counts from the lift
    st_ = state(tmp_path)                            # never taken clean: the deadline counts from the first tick
    st_["tick"] = {"at": ago(100)}; st_["later"]["pause"] = []
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    ok(tmp_path, "tick-open")
    st_ = state(tmp_path)
    st_["tick"]["at"] = ago(31)
    (tmp_path / "state.json").write_text(json.dumps(st_, ensure_ascii=False))
    assert "просрочен" in refused(tmp_path, *decide)


def test_not_a_slip_needs_its_own_reason_so_messages_cannot_be_waved_through_in_a_batch(tmp_path: Path) -> None:
    """«Not a slip» is a decision per message: a reason is required, and one already written for another is refused."""
    owner_ready(tmp_path)
    said(tmp_path, {"origin": HUMAN, "message": {"role": "user", "content": "покажи страницу"}, "ago": 3},
         {"origin": HUMAN, "message": {"role": "user", "content": "а где отчёт?"}, "ago": 2})
    refused(tmp_path, "owner-reconcile", "1", "--none", "--no-slip")                          # no reason
    assert "причин" in refused(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "  ")
    ok(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "просьба показать, не поправка")
    assert state(tmp_path)["owner_reconciled"]["items"][-1]["no_slip"] == "просьба показать, не поправка"
    assert "уже" in refused(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "Просьба показать,  не поправка")
    ok(tmp_path, "owner-reconcile", "1", "--none", "--no-slip", "вопрос о сроке отчёта, а не указание на ошибку")


def test_a_dispatcher_window_reopened_under_a_numbered_title_is_still_found(tmp_path: Path) -> None:
    """A reopened window is titled «<name> (2)»: its file is the dispatcher's; «<name>-x» is another session's."""
    import os as os_
    import time
    timing_ready(tmp_path)
    ok(tmp_path, "dispatcher-log", str(tmp_path / "log.jsonl"))
    old = time.time() - 20 * 60
    os_.utime(tmp_path / "log.jsonl", (old, old))
    (tmp_path / "other.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "dispatcher-x"}) + "\n")
    assert "журнал диспетчера устарел" not in run(tmp_path, "protocol").stdout
    (tmp_path / "reopened.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "dispatcher (2)"}) + "\n")
    out = run(tmp_path, "protocol").stdout
    assert "‼ журнал диспетчера устарел" in out and "reopened.jsonl" in out


# ---------- speed: the record is read once, readers take no lock ----------

def test_a_reading_command_runs_while_another_holds_the_lock_and_a_writing_one_waits(tmp_path: Path) -> None:
    import fcntl
    owner_ready(tmp_path)
    (tmp_path / "log.jsonl").write_text("")
    with open(tmp_path / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for cmd in ("slips", "unanswered", "rulings"):
            r = run_timed(tmp_path, 15, cmd)
            assert r is not None and r.returncode == 0, cmd
        assert run_timed(tmp_path, 3, "session", "proj-96", "--where", "ждёт замка") is None       # a writer waits


def run_timed(tmp: Path, secs: float, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run([sys.executable, str(HERE / "ctl.py"), *args], env=ctl_env(tmp), capture_output=True,
                              text=True, timeout=secs)
    except subprocess.TimeoutExpired:
        return None


def test_the_record_is_read_from_where_the_last_call_stopped_and_again_when_replaced(tmp_path: Path) -> None:
    owner_ready(tmp_path)
    from datetime import timedelta, timezone
    ts = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
    said = lambda u, t: json.dumps({"type": "user", "uuid": u, "timestamp": ts, "origin": {"kind": "human"},  # noqa: E731
                                    "message": {"role": "user", "content": t}}, ensure_ascii=False) + "\n"
    log = tmp_path / "log.jsonl"
    log.write_text(said("u-1", "Первое слово владельца") + '{"type": "user", "origin": {"kind": "hum')   # half-written
    assert "без отметки: 1" in run(tmp_path, "unanswered").stdout
    cache = json.loads((tmp_path / "dispatcher-cache.json").read_text())
    assert cache[str(log)]["offset"] == len(said("u-1", "Первое слово владельца").encode())   # stops before the half line
    with log.open("a") as h:
        h.write('an"}}\n' + said("u-2", "Второе слово владельца"))
    out = run(tmp_path, "unanswered").stdout
    assert "Первое" in out and "Второе" in out and "без отметки: 2" in out
    log.write_text(said("u-3", "Совсем другой журнал, длиннее прежнего, другие слова") * 3)        # same file, new bytes
    out = run(tmp_path, "unanswered").stdout
    assert "Первое" not in out and "Совсем другой" in out and "без отметки: 1" in out


def test_a_task_rests_on_the_owners_ruling_or_a_running_task(tmp_path: Path) -> None:
    """R-407: new work for a session needs the owner's ruling, or is a step of a running task on the same subject."""
    timing_ready(tmp_path)
    base = ("task", "alpha", "--slow-spots-none", "тест", "--minutes", "30", "--basis", "x",
            "--premise", "замер", "--source", "path:/", "--advances", "тест")
    assert "--ruling R-N" in refused(tmp_path, *base, "--what", "Прогон формы на стенде")
    assert "нет" in refused(tmp_path, *base, "--what", "Прогон формы на стенде", "--ruling", "R-9")
    ok(tmp_path, *base, "--what", "Прогон формы на стенде", "--ruling", "R-1")
    assert "предмет не тот же" in refused(tmp_path, *base, "--what", "Починить печать отчёта", "--step-of", "T-1")
    assert "не beta" in refused(tmp_path, "task", "beta", *base[2:], "--what", "Прогон формы", "--step-of", "T-1")
    ok(tmp_path, *base, "--what", "Прогон формы на стенде, вторая форма", "--step-of", "T-1")
    ok(tmp_path, "task-start", "T-1")
    ok(tmp_path, "task-done", "T-1")
    assert "уже закончена" in refused(tmp_path, *base, "--what", "Прогон формы на стенде, вторая половина",
                                      "--step-of", "T-1")
    ok(tmp_path, "task-start", "T-2")
    assert "--time-only" in refused(tmp_path, "task-more", "T-2", "--minutes", "60", "--why", "ещё формы")
    ok(tmp_path, "task-more", "T-2", "--minutes", "60", "--why", "ещё формы", "--ruling", "R-1")
    old = state(tmp_path)                                    # records made before the rule still parse
    for t in old["timing"]["tasks"]:
        t.pop("order")
        for m in t["more"]:
            m.pop("order")
    parse_state(old)


def told_log(tmp: Path, *entries: tuple[str, str, int]) -> None:
    """Fake dispatcher record: ("spoke", text, minutes ago) ends a turn in the owner's chat, ("said", …) is his message,
    ("heard", "who|body", …) a session's message to the dispatcher."""
    from datetime import datetime, timedelta, timezone
    lines = []
    for i, (kind, text, ago_) in enumerate(entries):
        ts = (pin_now().astimezone(timezone.utc) - timedelta(minutes=ago_)).isoformat().replace("+00:00", "Z")
        if kind == "heard":                                  # a session's message to the dispatcher: "who|body"
            who, body = text.split("|", 1)
            lines.append(json.dumps({"type": "user", "uuid": f"p-{i}", "timestamp": ts, "origin": {
                "kind": "peer", "name": who, "msg_id": f"m-{i}", "body": body},
                "message": {"role": "user", "content": "Another Claude session sent a message: <cross-session-message>"}}, ensure_ascii=False))
        elif kind == "compact":                              # the summary that opens a compacted conversation
            lines.append(json.dumps({"type": "user", "uuid": f"c-{i}", "timestamp": ts, "isCompactSummary": True,
                                     "message": {"role": "user", "content": text}}, ensure_ascii=False))
        elif kind == "spoke":
            lines.append(json.dumps({"type": "assistant", "uuid": f"a-{i}", "timestamp": ts, "message": {
                "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}, ensure_ascii=False))
        else:
            lines.append(json.dumps({"type": "user", "uuid": f"u-{i}", "timestamp": ts, "origin": HUMAN,
                                     "message": {"role": "user", "content": text}}, ensure_ascii=False))
    (tmp / "log.jsonl").write_text("\n".join(lines) + "\n")


def test_a_request_is_not_repeated_in_the_owners_chat(tmp_path: Path) -> None:
    """R-407: every message to the owner has one of five kinds; a second message about an open request is refused."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96", "--what", "Можно ли?",
       "--action", "Ответить да или нет", "--at", ago(60))
    told_log(tmp_path, ("spoke", "Можно? Ответь да или нет", 50), ("spoke", "Напоминаю: можно?", 45),
             ("spoke", "x" * 201, 40), ("spoke", "Тихо уже час", 39), ("spoke", "Всё ещё тихо", 38))
    assert "сообщений владельцу без вида: 5" in refused(tmp_path, "checked")
    assert "по порядку" in refused(tmp_path, "owner-told", "2", "--kind", "merged")
    assert "--kind" in refused(tmp_path, "owner-told", "1")
    assert "открыт позже" in refused(tmp_path, "owner-told", "1", "--kind", "new-ask", "--ask", "A-1")
    ok(tmp_path, "owner-told", "1", "--kind", "new-ask", "--ask", "A-2")
    err = refused(tmp_path, "owner-told", "1", "--kind", "new-ask", "--ask", "A-2")
    assert "уже писали" in err and "не принимается" in err
    assert "ничего не писал" in refused(tmp_path, "owner-told", "1", "--kind", "answer")
    (tmp_path / "gh").write_text("#!/bin/sh\necho '{\"state\": \"MERGED\"}'\n")
    (tmp_path / "gh").chmod(0o755)
    ok(tmp_path, "owner-told", "1", "--kind", "merged", "--pr", "6")
    assert "до 200 знаков" in refused(tmp_path, "owner-told", "1", "--kind", "silence")
    ok(tmp_path, "owner-told", "1", "--kind", "merged", "--pr", "7")
    ok(tmp_path, "owner-told", "1", "--kind", "silence")
    assert "подряд" in refused(tmp_path, "owner-told", "1", "--kind", "silence")
    told_log(tmp_path, ("spoke", "Можно? Ответь да или нет", 50), ("spoke", "Напоминаю: можно?", 45),
             ("spoke", "x" * 201, 40), ("spoke", "Тихо уже час", 39), ("said", "а что именно?", 38),
             ("spoke", "Всё ещё тихо", 37))
    ok(tmp_path, "owner-told", "1", "--kind", "answer")      # he wrote between: an answer to him is fine
    told_log(tmp_path, ("spoke", "Можно? Ответь да или нет", 50), ("spoke", "Напоминаю: можно?", 45),
             ("spoke", "x" * 201, 40), ("spoke", "Тихо уже час", 39), ("said", "а что именно?", 38),
             ("spoke", "Всё ещё тихо", 37), ("spoke", "Лишнее: пересказ отчёта", 36))
    assert "--slip S-N" in refused(tmp_path, "owner-told", "1", "--kind", "slip")
    assert "S-1" in refused(tmp_path, "owner-told", "1", "--kind", "slip", "--slip", "S-1")
    ok(tmp_path, "slip", "--who", "диспетчер", "--what", "пересказал отчёт владельцу", "--cost", "его время",
       "--fix", "отметка вида", "--said", "x", "--fix-kind", "guard")
    ok(tmp_path, "owner-told", "1", "--kind", "slip", "--slip", "S-1")
    assert "лишних сообщений владельцу за сутки: 1 (S-1)" in run(tmp_path, "checked").stdout
    r = run(tmp_path, "owner-untold")   # nothing untold; the fresh surplus opens every call
    assert r.returncode == 0 and r.stdout == "лишних сообщений владельцу за сутки: 1 (S-1)\n", r.stderr
    r = run(tmp_path, "dispatcher-scratch")   # the hourly tick takes both streams as a path: ten stray folders by 17 Dec
    assert (r.stdout + r.stderr).startswith("/tmp/") and len((r.stdout + r.stderr).splitlines()) == 1


def fake_gh(tmp: Path, files: list[str], head: str, buckets: list[str], labels: list[str]) -> None:
    view = {"headRefOid": head, "files": [{"path": f} for f in files], "labels": [{"name": x} for x in labels]}
    checks = [{"name": f"c{i}", "bucket": b} for i, b in enumerate(buckets)]
    (tmp / "gh").write_text("#!/bin/sh\nif [ \"$2\" = checks ]; then cat <<'X'\n" + json.dumps(checks)
                            + "\nX\nexit 8\nfi\ncat <<'X'\n" + json.dumps(view) + "\nX\n")
    (tmp / "gh").chmod(0o755)


def test_a_merge_waits_for_the_full_set_on_the_head(tmp_path: Path) -> None:
    """R-407: a merge of work that changes integration tests needs the full set green on its present head."""
    seed(tmp_path)
    merge = ("decide", "--can-stop-work", "no", "--area", "acceptance", "--what", "Слияние работы 7", "--why", "готово",
             "--undo", "no", "--local-run", "тесты затронутого места зелёные на aaa111")
    fake_gh(tmp_path, ["webapp/tests/integration/test_x.py"], "aaa111", ["pass", "fail"], [])
    assert "--pr N" in refused(tmp_path, *merge)
    assert "итога полного набора нет" in refused(tmp_path, *merge, "--pr", "7")
    assert "нет метки" in refused(tmp_path, "full-run", "7")
    fake_gh(tmp_path, ["webapp/tests/integration/test_x.py"], "aaa111", ["pass", "fail"], ["ci:full"])
    assert "не прошло 1" in refused(tmp_path, "full-run", "7")
    fake_gh(tmp_path, ["webapp/tests/integration/test_x.py"], "aaa111", ["pass", "skipping"], ["ci:full"])
    ok(tmp_path, "full-run", "7")
    fake_gh(tmp_path, ["webapp/tests/integration/test_x.py"], "bbb222", ["pass"], ["ci:full"])
    assert "нынешней голове" in refused(tmp_path, *merge, "--pr", "7")
    fake_gh(tmp_path, ["webapp/tests/integration/test_x.py"], "aaa111", ["pass"], ["ci:full"])
    ok(tmp_path, *merge, "--pr", "7")
    fake_gh(tmp_path, ["app/main.py"], "ccc333", [], [])
    ok(tmp_path, *merge[:6], "Влить работу 8", *merge[7:], "--pr", "8")      # no integration tests changed: no full set
    assert state(tmp_path)["decisions"][0]["pr"] == 8


def test_a_stand_window_is_not_put_off_over_red_tests_alone(tmp_path: Path) -> None:
    """R-407, fourth: red checks put a stand pass off only when the session said the server fails on that path."""
    timing_ready(tmp_path)
    heard(tmp_path, ("alpha", "ГОТОВО | красное | падают только тесты, сервер цел", 10),
          ("alpha", "СТОП | красное | падает сервер на шаге формы", 5))
    from datetime import datetime, timedelta
    at = lambda m: (datetime.now().astimezone() - timedelta(minutes=m)).strftime("%H:%M")  # noqa: E731
    defer = ("decide", "--can-stop-work", "no", "--area", "host", "--what", "Окно стенда для alpha отложено",
             "--why", "красные проверки на работе", "--undo", "yes", "--local-run", "тест")
    assert "--pr N" in refused(tmp_path, *defer)
    assert "нет ответа сессии" in refused(tmp_path, *defer, "--pr", "7")
    assert "ровно одно" in refused(tmp_path, "red-cause", "7", "--msg", "00:00", "--tests-only")
    ok(tmp_path, "red-cause", "7", "--msg", at(10), "--tests-only")
    assert "только в тестах" in refused(tmp_path, *defer, "--pr", "7")
    ok(tmp_path, "red-cause", "7", "--msg", at(5), "--server")
    ok(tmp_path, *defer, "--pr", "7")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест", "--what", "Проход формы на стенде",
       "--minutes", "200", "--basis", "x", "--at", ago(90))
    ok(tmp_path, "task-start", "T-1", "--at", ago(80))
    (tmp_path / "log.jsonl").write_text("")
    assert "окна стенда" in run(tmp_path, "untracked").stdout
    assert "T-1 (alpha) ждёт окна стенда" in refused(tmp_path, "checked")
    assert "R-N" in refused(tmp_path, "stand-wait", "T-1", "--why", "owner-word")
    refused(tmp_path, "stand-wait", "T-1", "--why", "pause")
    ok(tmp_path, "stand-wait", "T-1", "--why", "server")
    assert "окна стенда" not in run(tmp_path, "untracked").stdout


def test_a_task_stands_on_a_measurement_and_serves_the_priority(tmp_path: Path) -> None:
    """R-407, fifth: no task on a guess; tool work beside running priority work says what of the priority it unblocks."""
    timing_ready(tmp_path)
    heard(tmp_path, ("alpha", "НАХОДКА | форма | замер: поле телефона пустое на шаге 3", 5))
    from datetime import datetime, timedelta
    at5 = (datetime.now().astimezone() - timedelta(minutes=5)).strftime("%H:%M")
    base = ("task", "alpha", "--slow-spots-none", "тест", "--minutes", "30", "--basis", "x", "--ruling", "R-1")
    assert "--premise" in refused(tmp_path, *base, "--what", "Починить поле телефона")
    good = ("--premise", "поле пустое на шаге 3", "--source", f"msg:{at5}", "--advances", "форма доходит до отправки")
    assert "догадка" in refused(tmp_path, *base, "--what", "Починить поле телефона", "--premise", "вероятно, поле пустое",
                                *good[2:])
    assert "--source:" in refused(tmp_path, *base, "--what", "Починить поле", *good[:2], "--source", "msg:", *good[4:])
    assert "ровно одно" in refused(tmp_path, *base, "--what", "Починить поле", *good[:2], "--source", "msg:00:00", *good[4:])
    assert "такого пути нет" in refused(tmp_path, *base, "--what", "Починить поле", *good[:2], "--source", "path:/нет/такого",
                                        *good[4:])
    r = run(tmp_path, *base, "--what", "Починить поле телефона", *good)
    assert r.returncode == 0 and "приоритет владельца: R-1 «Делай»" in r.stdout, r.stderr
    ok(tmp_path, "task-start", "T-1")
    tool = ("task", "beta", "--slow-spots-none", "тест", "--minutes", "30", "--basis", "x", "--ruling", "R-1",
            "--what", "Охрана учёта сообщений в инструменте", *good, "--tool", "ledger")
    err = refused(tmp_path, *tool)
    assert "--unblocks" in err and "ctl.py defer" in err
    ok(tmp_path, *tool, "--unblocks", "диспетчер быстрее видит находки формы")
    ok(tmp_path, "ruling", "Сделай охрану учёта сообщений", "--area", "agents", "--about", "охрана учёта сообщений: ставить ли её сессии")
    ok(tmp_path, *tool[:9], "R-2", *tool[10:])            # the owner ordered this very tool work: no --unblocks needed


def test_a_kind_of_message_to_the_owner_rests_on_a_fact(tmp_path: Path) -> None:
    """S-56: merged needs merged work, stopped a session's stop, done an ordered task's end; one answer per his message."""
    timing_ready(tmp_path)
    task = ("--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест",
            "--minutes", "60", "--basis", "x", "--at", ago(100))
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--what", "Прогон", *task)
    ok(tmp_path, "task", "alpha", "--step-of", "T-1", "--what", "Шаг прогона", *task)
    ok(tmp_path, "task", "beta", "--ruling", "R-1", "--what", "Другое", *task)
    for t in ("T-1", "T-2", "T-3"):
        ok(tmp_path, "task-start", t, "--at", ago(90))
    ok(tmp_path, "task-done", "T-1", "--at", ago(60))
    ok(tmp_path, "task-done", "T-2", "--at", ago(60))
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    (tmp_path / "gh").write_text("#!/bin/sh\n[ \"$3\" = 7 ] && echo '{\"state\": \"MERGED\"}' || echo '{\"state\": \"OPEN\"}'\n")
    (tmp_path / "gh").chmod(0o755)
    told_log(tmp_path, ("heard", "alpha|STOP | прогон | упал", 52), ("heard", "beta|ГОТОВО | другое | всё", 51),
             ("spoke", "Влито", 50), ("spoke", "Встала", 45), ("said", "что там?", 44), ("spoke", "Вот что", 43),
             ("spoke", "И ещё вот что", 42), ("spoke", "Тихо", 41))
    assert "--pr N" in refused(tmp_path, "owner-told", "1", "--kind", "merged")
    assert "не слита" in refused(tmp_path, "owner-told", "1", "--kind", "merged", "--pr", "8")
    assert "--pr" in refused(tmp_path, "owner-told", "1", "--kind", "silence", "--pr", "7")
    ok(tmp_path, "owner-told", "1", "--kind", "merged", "--pr", "7")
    assert "--msg" in refused(tmp_path, "owner-told", "1", "--kind", "stopped")
    assert "не стоп" in refused(tmp_path, "owner-told", "1", "--kind", "stopped", "--msg", at_hm(51))
    assert "предел" in refused(tmp_path, "owner-told", "1", "--kind", "stopped", "--limit")
    ok(tmp_path, "owner-told", "1", "--kind", "stopped", "--msg", at_hm(52))
    ok(tmp_path, "owner-told", "1", "--kind", "answer")
    assert "ничего не писал" in refused(tmp_path, "owner-told", "1", "--kind", "answer")   # a second answer to one message
    assert "--task" in refused(tmp_path, "owner-told", "1", "--kind", "done")
    assert "решени" in refused(tmp_path, "owner-told", "1", "--kind", "done", "--task", "T-2")
    assert "task-done" in refused(tmp_path, "owner-told", "1", "--kind", "done", "--task", "T-3")
    ok(tmp_path, "owner-told", "1", "--kind", "done", "--task", "T-1")
    assert "уже" in refused(tmp_path, "owner-told", "1", "--kind", "done", "--task", "T-1")
    ok(tmp_path, "owner-told", "1", "--kind", "silence")
    parse_state(state(tmp_path))


def at_hm(minutes_ago: int) -> str:
    from datetime import timedelta
    return f"{clock() - timedelta(minutes=minutes_ago):%H:%M}"


def test_a_long_run_stops_or_is_vouched_for_when_a_finding_comes(tmp_path: Path) -> None:
    """A long run on code already found wrong: a finding during a recorded run blocks until the dispatcher rules on it."""
    timing_ready(tmp_path)
    task = ("--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none",
            "тест", "--minutes", "90", "--basis", "x", "--at", ago(100))
    ok(tmp_path, "task", "alpha", "--what", "Прогон на двадцати вакансиях", *task)
    ok(tmp_path, "task", "beta", "--what", "Прогон формы", *task)
    ok(tmp_path, "task-start", "T-1", "--at", ago(50))
    ok(tmp_path, "task-start", "T-2", "--at", ago(50))
    heard(tmp_path, ("alpha", "НАХОДКА | T-1 | поле не то", 10), ("alpha", "ГОТОВО | T-1 | только на двадцати", 5),
          ("worker", "НАХОДКА | T-2 | форма не та", 3))
    assert "T-1 (alpha) идёт прогоном" in run(tmp_path, "untracked").stdout
    start = ("--what", "доля дошедших", "--commit", "abc1234", "--until", at_hm(-60))
    assert "задача сессии beta" in refused(tmp_path, "run-start", "alpha", "--task", "T-2", *start)
    ok(tmp_path, "run-start", "alpha", "--task", "T-1", *start, "--condition", "сначала на восьми", "--at", ago(40))
    assert "уже идёт" in refused(tmp_path, "run-start", "alpha", "--task", "T-1", *start)
    ok(tmp_path, "run-start", "beta", "--task", "T-2", *start, "--at", ago(30))
    out = run(tmp_path, "untracked").stdout
    assert "идёт прогоном" not in out and "T-1" in out and "T-2" in out and "во время прогона" in out
    assert "во время прогона" in refused(tmp_path, "checked")
    run(tmp_path, "tick-open")
    assert "во время прогона" in refused(tmp_path, "tick-accept", *seen(tmp_path), "--why", "в обход")       # not bypassable
    assert "не находка" in refused(tmp_path, "run-check", "T-1", "--msg", at_hm(5), "--still-valid", "x")
    ok(tmp_path, "run-check", "T-1", "--msg", at_hm(10), "--still-valid", "находка про другое поле")
    assert "уже" in refused(tmp_path, "run-check", "T-1", "--msg", at_hm(10), "--stopped")
    ok(tmp_path, "run-check", "T-2", "--msg", at_hm(3), "--stopped")             # a finding named by task, from another session
    assert "во время прогона" not in run(tmp_path, "untracked").stdout
    assert "не идёт" in refused(tmp_path, "run-end", "T-2")
    assert "условие" in refused(tmp_path, "run-end", "T-1")
    assert "--msg" in refused(tmp_path, "run-end", "T-1", "--met")
    assert "во время прогона нет" in refused(tmp_path, "run-end", "T-1", "--unmet", "--msg", at_hm(3))   # not alpha's
    ok(tmp_path, "run-end", "T-1", "--unmet", "--msg", at_hm(5))
    parse_state(state(tmp_path))


def test_a_short_line_in_a_turn_he_did_not_start_is_no_surplus(tmp_path: Path) -> None:
    """22 Dec: «Перестань отвечать точкой, пиши как есть»; the Stop hook lets such a line pass, so the count skips it."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "owner-say", "--start", ago(60))
    note = ("heard", "alpha|ГОТОВО | x | сделано", 20)
    asked = ("said", "как дела?", 30)
    for talk, n in (((asked, note, ("spoke", "Принял.", 10)), 0), ((asked, note, ("spoke", "x" * 201, 10)), 1),
                    ((asked, note, ("spoke", "две\nстроки", 10)), 1), ((asked, ("spoke", "Идут.", 10)), 1),
                    ((note, asked, ("spoke", "Идут.", 10)), 1)):
        told_log(tmp_path, *talk)
        assert run(tmp_path, "checked").stdout.count(f"лишних сообщений владельцу за сутки: {n}") == 1, talk
    told_log(tmp_path, asked, note, ("spoke", "Принял.", 10))
    (tmp_path / "a.txt").write_text("Дела идут.")
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))   # his question still has its answer
    told_log(tmp_path, asked, note, ("spoke", "Принял.", 10), ("spoke", "Дела идут.", 0))
    (tmp_path / "b.txt").write_text("Дела всё ещё идут.")
    assert "ничего не писал" in refused(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "b.txt"))   # answered


def test_the_open_turn_is_kept_between_two_reads_of_a_growing_record() -> None:
    import reconcile
    user = json.dumps({"type": "user", "timestamp": "2026-12-22T10:00:00Z", "message": {"content": "<task-notification>done"}})
    said = json.dumps({"type": "assistant", "uuid": "a", "timestamp": "2026-12-22T10:01:00Z", "message": {
        "stop_reason": "end_turn", "content": [{"type": "text", "text": "Принял."}]}}, ensure_ascii=False)
    kept = reconcile.found_from_json(json.loads(json.dumps(reconcile.found_to_json(reconcile.scan([user])))))
    both = kept + reconcile.scan([said], kept.turn)
    assert both == reconcile.scan([user, said]) and [reconcile.plain(x) for x in both.spoke] == [True]


def test_a_message_to_the_owner_is_checked_before_it_is_sent(tmp_path: Path) -> None:
    """S-58: a kind is checked before sending; a message sent with no allowed print counts as surplus by itself."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    (tmp_path / "gh").write_text("#!/bin/sh\necho '{\"state\": \"MERGED\"}'\n")
    (tmp_path / "gh").chmod(0o755)
    told_log(tmp_path, ("spoke", "До правила", 70), ("said", "как там?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "m.txt").write_text("Влито: работа 7.\n")
    (tmp_path / "a.txt").write_text("Отвечаю: всё идёт.")
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))
    (tmp_path / "a2.txt").write_text("Отвечаю иначе: всё идёт, кроме стенда.")
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a2.txt"))     # rewritten before sending: checked again
    told_log(tmp_path, ("spoke", "До правила", 70), ("said", "как там?", 50), ("spoke", "Отвечаю иначе: всё идёт, кроме стенда.", 0))
    assert "ничего не писал" in refused(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))
    told_log(tmp_path, ("spoke", "До правила", 70), ("said", "как там?", 50), ("spoke", "Отвечаю иначе: всё идёт, кроме стенда.", 0),
             ("said", "а стенд?", 0))
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))      # his new message opens a new answer
    assert "--pr N" in refused(tmp_path, "owner-say", "--kind", "merged", "--file", str(tmp_path / "m.txt"))
    assert "Влито: работа 7." in run(tmp_path, "owner-say", "--kind", "merged", "--pr", "7", "--file", str(tmp_path / "m.txt")).stdout
    told_log(tmp_path, ("spoke", "До правила", 70), ("said", "как там?", 50), ("spoke", "Отвечаю: всё идёт.", 0),
             ("spoke", "Влито: работа 7.", 0), ("spoke", "Пересказ хода работ\nещё строка", 0))
    r = run(tmp_path, "owner-untold")
    assert r.stdout.splitlines()[0] == "лишних сообщений владельцу за сутки: 1", r.stdout
    assert "До правила" in r.stdout and "Влито" not in r.stdout and "Пересказ" not in r.stdout
    assert run(tmp_path, "rulings").stdout.startswith("лишних сообщений владельцу за сутки: 1")   # any call
    told_log(tmp_path, ("spoke", "До правила", 70), ("said", "как там?", 50), ("spoke", "Отвечаю: всё идёт.", 0),
             ("spoke", "Влито: работа 7.", 0), ("spoke", "Пересказ\nхода", 0),
             ("heard", "alpha|ГОТОВО | x | y", 0), ("spoke", "Принял, жду стенд.", 0), ("spoke", "·", 0))
    assert run(tmp_path, "owner-untold").stdout.startswith("лишних сообщений владельцу за сутки: 1")  # a short line and a dot are not one


def test_messages_are_not_reconciled_in_a_batch(tmp_path: Path) -> None:
    """S-58: --none is refused on a message with words of a decision, and after three in a row within a minute."""
    owner_ready(tmp_path)
    sent(tmp_path, ("Принимаю: делай так", 5))
    assert "decide" in refused(tmp_path, "track", "1", "--none")
    assert "decide" in refused(tmp_path, "reconcile", "1", "--none")
    now = datetime.now().astimezone()
    exchange(tmp_path, *[("from", "alpha", f"НАХОДКА | ждать {i}", now - timedelta(minutes=9 - i)) for i in range(4)])
    for n in ("1", "2", "3"):
        ok(tmp_path, "track", n, "--kind", "off", "--none")
    assert "подряд" in refused(tmp_path, "track", "4", "--kind", "off", "--none")


def test_a_number_names_the_same_message_after_a_decision_takes_another_off_the_list(tmp_path: Path) -> None:
    """22 Dec, found in review: a decision written after the list was printed marks its message, and must shift no number."""
    owner_ready(tmp_path)
    ok(tmp_path, "session", "beta", "--about", "x", "--where", "y", "--no-code", "тест")
    now = datetime.now().astimezone().replace(second=30, microsecond=0) - timedelta(minutes=1)
    exchange(tmp_path, ("to", "beta", "Решение: первое", now), ("to", "alpha", "Решение: второе", now + timedelta(seconds=9)))
    assert "несверенных: 2" in run(tmp_path, "unrecorded").stdout
    ok(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "a", "--why", "b", "--undo", "no", "--session", "beta")
    assert "подходит 2" in refused(tmp_path, "reconcile", f"{now:%H:%M}", "--decision", "D-2")
    ok(tmp_path, "reconcile", "1", "--decision", "D-2")
    out = run(tmp_path, "unrecorded").stdout
    assert "несверенных: 1" in out and out.split()[0] == "2" and "второе" in out.split("несверенных")[0]


def test_a_round_answers_nobodys_request(tmp_path: Path) -> None:
    """The same words to three sessions are no reply to the one that asked for a decision."""
    timing_ready(tmp_path)
    now = datetime.now().astimezone()
    ask = ("from", "alpha", "РЕШЕНИЕ | x | можно?", now - timedelta(minutes=20))
    exchange(tmp_path, ask, *[("to", who, "Стенд занят до утра", now - timedelta(minutes=10)) for who in ("alpha", "beta", "gamma")])
    assert "сообщений без отметки: 1" in run(tmp_path, "untracked").stdout
    exchange(tmp_path, ask, ("to", "alpha", "Стенд занят до утра", now - timedelta(minutes=10)))
    assert "сообщений без отметки: 0" in run(tmp_path, "untracked").stdout


def test_a_message_that_is_no_unwritten_decision_needs_no_mark(tmp_path: Path, monkeypatch) -> None:
    """Owner, 22 Dec, of the screen of identical reconcile commands: «Что это и зачем?»"""
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "40")
    owner_ready(tmp_path)
    ok(tmp_path, "ruling", "Делай", "--area", "agents", "--about", ABOUT)
    ok(tmp_path, "priority", "R-1")
    ok(tmp_path, "session", "beta", "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "beta", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "x")
    decide = ("decide", "--can-stop-work", "no", "--area", "host", "--why", "b", "--undo", "no")
    ok(tmp_path, *decide, "--what", "Порядок по T-1", "--at", ago(60))
    ok(tmp_path, *decide, "--what", "Общий порядок", "--at", ago(60))
    now = datetime.now().astimezone()
    t = lambda m: now - timedelta(minutes=m)  # noqa: E731
    exchange(tmp_path, ("to", "alpha", "Стенд свободен", t(100)),                                  # no words of a decision
             *[("to", who, "Решение для всех: стоим", t(90)) for who in ("alpha", "beta", "gamma")],   # a round
             *[("to", who, "Решение для двоих", t(80)) for who in ("alpha", "beta")],
             ("to", "beta", "Решение: до записи", t(65)), ("to", "beta", "Решение: после записи", t(55)),   # D-2 names T-1
             ("to", "beta", "Решение: поздно", t(45)), ("to", "alpha", "Решение: чужая задача", t(58)),
             ("to", "alpha", "Остановись на 40 %", t(30)), ("to", "alpha", "Береги расход лимита", t(20)))                                       # the guard refuses it
    left = [x.split(": ", 1)[1] for x in run(tmp_path, "unrecorded").stdout.split("несверенных")[0].splitlines()]
    assert left == ["Решение для двоих", "Решение для двоих", "Решение: чужая задача", "Решение: поздно", "Береги расход лимита"]
    assert "--none" in refused(tmp_path, "reconcile", "1", "2", "--none")
    assert "уже названо" in refused(tmp_path, "reconcile", "1", "1", "--decision", "D-3")
    assert "номера 99" in refused(tmp_path, "reconcile", nth(tmp_path, 1, "unrecorded"), "99", "--decision", "D-3")
    ok(tmp_path, "reconcile", *(nth(tmp_path, n, "unrecorded") for n in (1, 2, 3)), "--decision", "D-3", "--why", "одно решение на троих")
    items = state(tmp_path)["reconciled"]["items"]
    assert [(x["summary"], x["decision"]) for x in items[-3:]] == [
        ("Решение для двоих", "D-3"), ("Решение для двоих", "D-3"), ("Решение: чужая задача", "D-3")]
    assert "несверенных: 2" in run(tmp_path, "unrecorded").stdout
    named = {x["summary"]: x.get("decision") for x in items}
    assert named["Стенд свободен"] is None and named["Решение: до записи"] == named["Решение: после записи"] == "D-2"
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "60")                                                  # what is marked stays marked
    assert "несверенных: 2" in run(tmp_path, "unrecorded").stdout


def test_round_results_go_to_the_owner_once_per_recorded_round(tmp_path: Path) -> None:
    """«Какие итоги круга? Пиши их всегда»: once per recorded round of the last lot, with its three questions word for word."""
    questions_ready(tmp_path)
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--answer", "Q-2", "x")
    ok(tmp_path, "task-start", "T-1")
    qs = run(tmp_path, "round-draw").stdout.splitlines()[0].split()
    texts = state(tmp_path)["rounds"]["draws"][-1]["texts"]
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "owner-say", "--start", ago(60))
    full, short = tmp_path / "r.txt", tmp_path / "s.txt"
    full.write_text("Итоги круга.\n" + "\n".join(f"{t} — ответ" for t in texts))
    short.write_text("Итоги круга.\n" + "\n".join(texts[:2]))
    say = ("owner-say", "--kind", "round", "--file")
    assert "не записан" in refused(tmp_path, *say, str(full))
    told_log(tmp_path, ("spoke", "Итоги круга задним числом", 90))
    assert "до отправки" in refused(tmp_path, "owner-told", "1", "--kind", "round")   # its words are checked only before
    tell(tmp_path, "alpha", "\n".join(texts))
    ok(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, "--findings", "0", "--actions", "0", "--empty", "3",
       "--cost", "одно сообщение")
    assert "дословно" in refused(tmp_path, *say, str(short))
    ok(tmp_path, *say, str(full))
    fixed = tmp_path / "f.txt"
    fixed.write_text(full.read_text() + "\nИсправлено после проверки.")
    ok(tmp_path, *say, str(fixed))                                             # not sent yet: a corrected text is checked again
    assert "дословно" in refused(tmp_path, *say, str(short))
    told_log(tmp_path, ("spoke", fixed.read_text(), 0))
    assert "уже" in refused(tmp_path, *say, str(full))                        # sent: the round is told
    (tmp_path / "risk.txt").write_text("Риск: недельный лимит у предела.")
    assert "ход начат не его" in refused(tmp_path, "owner-say", "--kind", "risk", "--file", str(tmp_path / "risk.txt"),
                                         "--observed", "none")
    ok(tmp_path, "round-draw")
    assert "не записан" in refused(tmp_path, *say, str(full))                    # a new lot: its round first


def key_reply(remaining: float) -> str:
    d = {"data": {"label": "секретная метка", "limit": 5, "limit_remaining": remaining, "usage_daily": 5 - remaining,
                  "limit_reset": "daily", "usage": 99, "budgets": [{"resets_at": "2000-01-02T00:00:00.000Z", "budget_id": "b"}]}}
    return "echo '" + json.dumps(d, ensure_ascii=False) + "'"


def test_a_live_model_run_waits_for_a_fresh_key_budget(tmp_path: Path, monkeypatch) -> None:
    """A run with a live model starts only on a key budget read within 15 minutes, with at least a dollar left."""
    timing_ready(tmp_path)
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "60", "--basis", "x")
    ok(tmp_path, "task-start", "T-1")
    start = ("run-start", "alpha", "--task", "T-1", "--what", "доля", "--commit", "abc1234", "--until", at_hm(-60), "--live-model")
    assert "key-budget" in refused(tmp_path, *start)
    monkeypatch.setenv("CONTROL_KEY_BUDGET_CMD", key_reply(0.4))
    ok(tmp_path, "key-budget")
    assert "label" not in (tmp_path / "state.json").read_text() and "секретная" not in run(tmp_path, "key-budget").stdout
    err = refused(tmp_path, *start)
    assert "меньше доллара" in err and "2000-01-02" in err
    assert "остаток ключа: 0.40 из 5" in run(tmp_path, "tick-status").stdout
    monkeypatch.setenv("CONTROL_KEY_BUDGET_CMD", key_reply(3.0))
    ok(tmp_path, "key-budget")
    ok(tmp_path, *start)
    st = state(tmp_path)
    st["key_budget"]["at"] = "2000-01-01T00:00:00+00:00"
    (tmp_path / "state.json").write_text(json.dumps(st))
    ok(tmp_path, "run-end", "T-1")
    assert "моложе 15 минут" in refused(tmp_path, *start)


def test_the_tick_reads_the_key_and_names_work_waiting_for_it(tmp_path: Path, monkeypatch) -> None:
    """The hourly tick asks the key budget itself; once money is back, work and pauses waiting for it hold the tick."""
    timing_ready(tmp_path)
    monkeypatch.setenv("CONTROL_KEY_BUDGET_CMD", key_reply(0.0))
    pause = run(tmp_path, "pause", "on", "--said", "пауза до сброса ключа", "--waits", "key").stdout.split()[0]
    work = run(tmp_path, "defer", "--what", "прогон доли", "--who", "alpha", "--when", "key").stdout.split()[0]
    assert "остаток ключа: 0.00 из 5" in run(tmp_path, "tick-open").stdout
    ok(tmp_path, "tick-accept", *seen(tmp_path))                                   # no money yet: nothing came
    monkeypatch.setenv("CONTROL_KEY_BUDGET_CMD", key_reply(2.0))
    ok(tmp_path, "tick-open")
    status = run(tmp_path, "tick-status").stdout
    assert "остаток ключа: 2.00" in status and pause in status and work in status
    err = refused(tmp_path, "tick-accept", *seen(tmp_path))
    assert pause in err and work in err and "ключа модели снова" in err
    ok(tmp_path, "defer-close", pause, "--done")
    ok(tmp_path, "defer-move", work, "--when", "owner_word", "--why", "ждёт слова владельца о доле")
    ok(tmp_path, "tick-accept", *seen(tmp_path))
    monkeypatch.setenv("CONTROL_KEY_BUDGET_CMD", "false")         # the provider does not answer: the reading is old
    assert "не спрошен" in run(tmp_path, "tick-open").stdout
    st = state(tmp_path)
    st["key_budget"]["at"] = "2000-01-01T00:00:00+00:00"
    (tmp_path / "state.json").write_text(json.dumps(st))
    assert "спрошен до тика" in run(tmp_path, "tick-status").stdout
    assert "key-budget" in refused(tmp_path, "tick-accept", *seen(tmp_path))


def test_a_message_is_reconciled_only_with_a_decision_recorded_just_before_it(tmp_path: Path) -> None:
    """A message is matched to a decision recorded at most 10 minutes before it, never to an old one; a refused decide prints no number."""
    owner_ready(tmp_path)
    ok(tmp_path, "decide", "--can-stop-work", "no", "--at", ago(60), "--area", "host", "--what", "старое", "--why", "b", "--undo", "no")
    sent(tmp_path, ("Принимаю: делай так", 1))
    hm = run(tmp_path, "unrecorded").stdout.split()[1][:5]
    assert "D-2" in (err := refused(tmp_path, "reconcile", "1", "--decision", "D-2")) and "10 мин" in err
    assert "D-9" in refused(tmp_path, "reconcile", "1", "--decision", "D-9")
    ok(tmp_path, "reconcile", "1", "--decision", "D-1")
    assert "D-2" in refused(tmp_path, "reconcile", hm, "--decision", "D-2")          # nor when the mark is corrected
    r = run(tmp_path, "decide", "--area", "host", "--what", "x", "--why", "b", "--undo", "no")
    assert r.returncode != 0 and "D-3" not in r.stdout + r.stderr


def test_a_request_about_a_breakage_says_where_it_was_seen(tmp_path: Path) -> None:
    """S-61: a request names where it was seen; seen only on the stand or in code, its caveat goes to the owner word for word."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "кто чинит?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    ask = ("ask", "--urgency", "blocking", "--blocks", "починка", "--from", "proj-96", "--what", "Кто чинит поломку формы?",
           "--action", "Ответить кто")
    r = run(tmp_path, *ask, "A-2")
    assert r.returncode != 0 and "--observed" in r.stderr
    assert "оговорка" in refused(tmp_path, *ask, "A-2", "--observed", "stand")
    caveat = "стенд эталона читает страницу без браузера; на живой программе не проверено"
    ok(tmp_path, *ask, "A-2", "--observed", "stand", "--caveat", caveat, "--at", ago(120))
    (tmp_path / "bare.txt").write_text("Новый запрос: кто чинит поломку формы?")
    (tmp_path / "full.txt").write_text(f"Новый запрос: кто чинит поломку формы? Видно {caveat}.")
    say = ("owner-say", "--kind", "new-ask", "--ask", "A-2", "--file")
    assert "дословно" in refused(tmp_path, *say, str(tmp_path / "bare.txt"))
    told_log(tmp_path, ("said", "кто чинит?", 100), ("spoke", "Новый запрос задним числом", 90))
    assert "до отправки" in refused(tmp_path, "owner-told", "1", "--kind", "new-ask", "--ask", "A-2")
    ok(tmp_path, *say, str(tmp_path / "full.txt"))


def test_rounds_skip_empty_questions_and_findings_on_unchecked_work_lead_to_an_action(tmp_path: Path) -> None:
    """«Да, сделай так»: questions marked out of rounds are never drawn; a finding on a question that needs an action holds
    the tick until it names a decision, task or deferral, or why there is none."""
    questions_ready(tmp_path)
    ok(tmp_path, "question-add", "--stage", "set", "--text", "Что худшее случится?")
    ok(tmp_path, "question-add", "--stage", "accept", "--text", "Какие ограничения поставил?")
    for q in ("Q-2", "Q-3", "Q-4"):
        ok(tmp_path, "question-set", q, "--not-in-rounds")
    ok(tmp_path, "question-set", "Q-1", "--needs-action")
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--answer", "Q-2", "x", "--answer", "Q-5", "y")
    ok(tmp_path, "task-start", "T-1")
    qs = run(tmp_path, "round-draw").stdout.splitlines()[0].split()
    assert sorted(qs) == ["Q-1", "Q-5", "Q-6"]                                    # out of rounds, still asked at the task
    tell(tmp_path, "alpha", "\n".join(state(tmp_path)["rounds"]["draws"][-1]["texts"]))
    ok(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, "--found-on", "Q-1", "--findings", "1", "--actions", "0",
       "--empty", "2", "--cost", "одно сообщение")
    ok(tmp_path, "tick-open")
    assert "round-act" in refused(tmp_path, "tick-accept", *seen(tmp_path))
    assert "D-9" in refused(tmp_path, "round-act", "Q-1", "--ref", "D-9")
    assert "--ref" in refused(tmp_path, "round-act", "Q-1")
    assert "Q-5" in refused(tmp_path, "round-act", "Q-5", "--why", "x")             # no open finding on it
    ok(tmp_path, "round-act", "Q-1", "--ref", "T-1")
    assert "round-act" not in run(tmp_path, "tick-accept", *seen(tmp_path)).stderr


def test_a_reply_not_started_by_the_owner_is_cleared_only_by_a_checked_message(tmp_path: Path) -> None:
    """«Нового для тебя нет»: even one short line counts unless owner-say cleared that very text in the last minutes."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "a.txt").write_text("Отвечаю: всё идёт.")
    (tmp_path / "n.txt").write_text("Нового для тебя нет.")
    assert "не проверено" in refused(tmp_path, "owner-cleared", "--file", str(tmp_path / "a.txt"))
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))
    ok(tmp_path, "owner-cleared", "--file", str(tmp_path / "a.txt"))
    assert "не проверено" in refused(tmp_path, "owner-cleared", "--file", str(tmp_path / "n.txt"))     # short, still surplus
    (tmp_path / "d.txt").write_text("·\n")
    ok(tmp_path, "owner-cleared", "--file", str(tmp_path / "d.txt"))                           # one dot: no message, no slip
    st = state(tmp_path)
    st["owner_told"]["allowed"][-1]["at"] = "2000-01-01T00:00:00+00:00"
    (tmp_path / "state.json").write_text(json.dumps(st))
    assert "не проверено" in refused(tmp_path, "owner-cleared", "--file", str(tmp_path / "a.txt"))     # cleared long ago


def test_a_report_reaches_the_owner_only_after_the_plain_user_and_interface_checks(tmp_path: Path) -> None:
    """T-115: a report goes to the owner with the plain-user check and the interface advisor's look at its shots,
    or a recorded reason why each is missing."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    ok(tmp_path, "report", "alpha", "--feature", "checkout", "--path", "/tmp/r.md")
    ok(tmp_path, "report-read", "P-1", "--returned", "1. нет цифр")
    ok(tmp_path, "report-evidence", "P-1", "--none", "тест")
    (tmp_path / "m.txt").write_text("Нужно твоё слово: отчёт о формах.")
    say = ("owner-say", "--kind", "new-ask", "--ask", "A-1", "--report", "P-1", "--file", str(tmp_path / "m.txt"))
    err = refused(tmp_path, *say)
    assert "советник" in err and "глазами пользователя" not in err                   # R-382: that check is cancelled
    assert "советник" in refused(tmp_path, "report-shown", "P-1")
    (tmp_path / "shot.png").write_bytes(b"x")
    assert "файла нет" in refused(tmp_path, "report-advisor", "P-1", "--said", "читается", "--shot", str(tmp_path / "no.png"))
    ok(tmp_path, "report-advisor", "P-1", "--said", "читается, кнопка на месте", "--shot", str(tmp_path / "shot.png"))
    ok(tmp_path, *say)
    ok(tmp_path, "report-shown", "P-1")


def test_a_product_decision_on_what_a_page_means_names_who_answers_it(tmp_path: Path) -> None:
    """Repeat of S-44: a product decision says whether it is about what a page means; if so, who answers by the rules,
    why, and for code only structural facts — no position, order or thresholds."""
    owner_ready(tmp_path)
    base = ("decide", "--can-stop-work", "no", "--area", "product", "--what", "правка чтения страницы", "--why", "b",
            "--undo", "yes", "--no-last-good", "тест")
    r = run(tmp_path, *base)
    assert r.returncode != 0 and "--page-meaning" in r.stdout + r.stderr and "D-" not in r.stdout
    assert "--owner-of-question" in refused(tmp_path, *base, "--page-meaning", "yes")
    assert "--owner-why" in refused(tmp_path, *base, "--page-meaning", "yes", "--owner-of-question", "model")
    code = (*base, "--page-meaning", "yes", "--owner-of-question", "code", "--owner-why", "строение страницы — у DOM (AC-9)")
    seen = ("--reproduced", "причина воспроизведена на сохранённом шаге: проход 12.12, шаг 4, поле пусто")
    assert "--structural-only" in refused(tmp_path, *code, *seen)
    ok(tmp_path, *code, *seen, "--structural-only", "тег и тип поля")
    model = (*base, "--page-meaning", "yes", "--owner-of-question", "model", "--owner-why", "назначение поля — у модели (AC-11)")
    assert "--reproduced" in refused(tmp_path, *model)                      # 17 Dec: cause named before it was checked
    assert "--reproduced" in refused(tmp_path, *model, "--reproduced", "думаю, дело в поле")
    assert "--reproduced" in refused(tmp_path, *model, "--reproduced", "причина воспроизведена на сохранённом шаге: ")
    assert "--reproduced" in refused(tmp_path, *model, "--at", "2026-12-16T10:00:00+04:00")   # no backdating past it
    ok(tmp_path, *model, *seen)
    assert "--reproduced" in refused(tmp_path, *base, "--page-meaning", "no", *seen)    # only page-meaning decisions carry it
    assert "--page-meaning" in refused(tmp_path, "decide", "--can-stop-work", "no", "--area", "host", "--what", "x", "--why", "b",
                                       "--undo", "no", "--page-meaning", "no")          # only product decisions carry it


def test_every_counted_hole_is_printed(tmp_path: Path) -> None:
    """«не внесено: 1» with nothing named: a stale card was counted by the tick but printed only by ctl.py checked."""
    timing_ready(tmp_path)
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    told_log(tmp_path, ("heard", "alpha|ГОТОВО | x | всё", 30))
    st = state(tmp_path)
    for c in st["sessions"].values() if isinstance(st["sessions"], dict) else st["sessions"]:
        c["updated"] = "2000-01-01T00:00:00+00:00"
    (tmp_path / "state.json").write_text(json.dumps(st))
    ok(tmp_path, "tick-open")
    out = run(tmp_path, "tick-status").stdout
    assert "карточка alpha" in out, out


def test_a_risk_about_a_breakage_says_where_and_on_which_version_it_was_seen(tmp_path: Path) -> None:
    """Night of 11 Dec: «a person's application will not arrive», seen on the stand with our unmerged fix, corrected half an
    hour later. A risk names where it was seen and on which version, and that line goes to the owner word for word."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    version = "на стенде с нашей невлитой правкой 4f3e"
    (tmp_path / "bare.txt").write_text("Риск: отклик не дойдёт.")
    (tmp_path / "full.txt").write_text(f"Риск: отклик не дойдёт — видно {version}.")
    say = ("owner-say", "--kind", "risk", "--file")
    assert "--observed" in refused(tmp_path, *say, str(tmp_path / "full.txt"))
    assert "--version" in refused(tmp_path, *say, str(tmp_path / "full.txt"), "--observed", "stand")
    assert "дословно" in refused(tmp_path, *say, str(tmp_path / "bare.txt"), "--observed", "stand", "--version", version)
    ok(tmp_path, *say, str(tmp_path / "full.txt"), "--observed", "stand", "--version", version)
    (tmp_path / "limit.txt").write_text("Риск: недельный лимит у предела.")
    ok(tmp_path, *say, str(tmp_path / "limit.txt"), "--observed", "none")


def test_a_batch_count_to_the_owner_rests_on_a_run_at_the_current_tip(tmp_path: Path) -> None:
    """Night of 11 Dec: «3 из 5» held on a rule later removed; the recheck gave 0. A count names its run's tip and time,
    and a run older than the last recorded tip move is refused."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "сколько дошло?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "n.txt").write_text("Отвечаю: 3 из 5 дошли.")
    say = ("owner-say", "--kind", "answer", "--file", str(tmp_path / "n.txt"), "--tip-is", "main")
    assert "--batch-run" in refused(tmp_path, *say)
    ok(tmp_path, "tip-moved", "--tip", "abc1234", "--why", "снято правило чтения", "--at", ago(30))
    assert "старше" in refused(tmp_path, *say, "--batch-run", f"abc1234, {at_hm(40)}")
    assert "вершина" in refused(tmp_path, *say, "--batch-run", f"0ff1ce5, {at_hm(10)}")
    ok(tmp_path, *say, "--batch-run", f"abc1234, {at_hm(10)}")


def test_a_silence_line_follows_another_only_with_news_and_after_a_pause(tmp_path: Path) -> None:
    """The harness wants a visible reply after a tool-only turn: a second silence line in a row is let through only
    15 minutes after the first and only if a session brought a finding, decision or «done» since."""
    def setup(d: Path, silent_ago: int, heard: tuple[str, str, int] | None) -> None:
        d.mkdir()
        owner_ready(d)
        ok(d, "owner-told", "--start", "2000-01-01T00:00+00:00")
        told_log(d, ("said", "как там?", 60), ("spoke", "Тихо, жду сессий.", silent_ago), *([heard] if heard else []))
        ok(d, "owner-told", "1", "--kind", "silence")
        ok(d, "owner-say", "--start", ago(silent_ago - 1))
        (d / "s.txt").write_text("Сессия нашла поломку формы, разбираю.")
    say = ("owner-say", "--kind", "silence", "--file")
    setup(a := tmp_path / "a", 40, None)
    assert "новост" in refused(a, *say, str(a / "s.txt"))                                   # nothing new: still refused
    setup(b := tmp_path / "b", 10, ("heard", "alpha|НАХОДКА | формы | поле не заполнено", 5))
    assert "15 мин" in refused(b, *say, str(b / "s.txt"))
    setup(c := tmp_path / "c", 40, ("heard", "alpha|НАХОДКА | формы | поле не заполнено", 20))
    assert "ход начат не его" in refused(c, *say, str(c / "s.txt"))                       # owner 17 Dec: not in a session's turn


def test_a_stand_window_is_closed_with_its_passes_saved_whole(tmp_path: Path) -> None:
    """Night of 11 Dec: five passes saved as «pages only», the pair returned to snapshots, the answers lost. A window is
    closed only with each pass folder holding profile.json and answers.json; the session's next window waits for it."""
    timing_ready(tmp_path)
    facts = ("--queue-empty-seen", "пусто", "--replies-kept-seen", "включено", "--job-filled-seen", "заполнено")
    win = ("stand-window", "alpha", "--work", "формы", "--until", ago(-60), "--no-replay", "страница живая", *facts)
    ok(tmp_path, *win)
    assert "stand-close" in refused(tmp_path, *win)
    full, pages = tmp_path / "pass1", tmp_path / "pass2"
    for d in (full, pages):
        d.mkdir()
        (d / "page-1.html").write_text("<html/>")
    (full / "profile.json").write_text("{}")
    (full / "answers.json").write_text("{}")
    assert "--pass" in refused(tmp_path, "stand-close", "alpha")
    err = refused(tmp_path, "stand-close", "alpha", "--pass", str(full), "--pass", str(pages))
    assert "pass2" in err and "profile.json" in err and "answers.json" in err
    ok(tmp_path, "stand-close", "alpha", "--pass", str(full))
    assert "открытого окна" in refused(tmp_path, "stand-close", "alpha", "--pass", str(full))
    ok(tmp_path, *win)
    ok(tmp_path, "stand-close", "alpha", "--no-passes", "проход не начался: стенд не поднялся")


def test_night_of_11_dec_rules_hold_by_refusals(tmp_path: Path) -> None:
    """«Исправься немедленно!»: compare with the last good version first; a count only from a clean version; one work
    after the cause is found; local tests before moving work to review or merge."""
    owner_ready(tmp_path)
    ok(tmp_path, "timing", "--start", "2000-01-01T00:00+00:00")
    prod = ("decide", "--can-stop-work", "no", "--area", "product", "--page-meaning", "no", "--what", "правка обхода",
            "--why", "обход не дошёл до конца", "--undo", "yes")
    assert "--last-good" in refused(tmp_path, *prod)                                                   # 1
    ok(tmp_path, *prod, "--last-good", "a1b2c3d дошла до отправки на настоящей вакансии, видно в проходе 0412")
    ok(tmp_path, *prod, "--no-last-good", "функция новая, рабочей версии не было")
    merge = ("decide", "--can-stop-work", "no", "--area", "host", "--what", "к ревью", "--why", "b", "--undo", "yes", "--pr", "7")
    assert "--local-run" in refused(tmp_path, *merge)                                                  # 6
    ok(tmp_path, *merge, "--local-run", "pyright и тесты формы зелёные на 4f3e2a1")
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "сколько дошло?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "n.txt").write_text("Отвечаю: 3 из 5 дошли.")
    say = ("owner-say", "--kind", "answer", "--file", str(tmp_path / "n.txt"), "--batch-run", f"abc1234, {at_hm(10)}")
    assert "--tip-is" in refused(tmp_path, *say)                                                       # 3
    assert "--tip-fix" in refused(tmp_path, *say, "--tip-is", "main-plus-one")
    ok(tmp_path, *say, "--tip-is", "main-plus-one", "--tip-fix", "правка чтения кнопки, работа 4901")
    task = ("--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--slow-spots-none", "тест",
            "--minutes", "30", "--basis", "мерка")
    ok(tmp_path, "ruling", "Чини формы", "--area", "product", "--about", ABOUT)
    ok(tmp_path, "priority", "R-1")
    for s in ("alpha", "beta"):
        ok(tmp_path, "session", s, "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "alpha", "--what", "Чиним найденную причину", "--the-fix", "кнопку читали по положению", *task)
    assert "--not-a-side-work" in refused(tmp_path, "task", "beta", "--what", "Ещё одна правка", *task)  # 5
    ok(tmp_path, "task", "beta", "--what", "Ещё одна правка", *task, "--not-a-side-work", "другая форма, причина не та")
    facts = ("--queue-empty-seen", "пусто", "--replies-kept-seen", "включено", "--job-filled-seen", "заполнено")
    win = ("stand-window", "beta", "--work", "другое", "--until", ago(-60), "--no-replay", "живая", *facts)
    assert "--not-a-side-work" in refused(tmp_path, *win)
    ok(tmp_path, *win, "--not-a-side-work", "проверка той же правки")
    ok(tmp_path, "stand-window", "alpha", "--work", "починка", "--until", ago(-60), "--no-replay", "живая", *facts)


def as_dispatcher(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp / "dispatcher-session-id").write_text("disp\n")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "disp")


def test_after_a_compaction_the_slips_are_read_before_speaking_or_deciding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """«запиши всё в реестр промахов. И сверяйся с ним после каждой компактификации» (11 Dec): held by the tool."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    ok(tmp_path, "slip", "--who", "диспетчер", "--what", "сохранил проход без ответов", "--said", "Исправься",
       "--cost", "ночь", "--fix", "сохранять проход целиком одной командой", "--fix-kind", "word")
    told_log(tmp_path, ("said", "что сделано?", 30), ("compact", "This session is being continued", 5))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "a.txt").write_text("Сделано одно.")
    say = ("owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))
    dec = ("decide", "--can-stop-work", "no", "--area", "host", "--what", "x", "--why", "y", "--undo", "yes")
    assert "slips" in refused(tmp_path, *say)
    assert "slips" in refused(tmp_path, *dec)
    as_dispatcher(tmp_path, monkeypatch)
    out = run(tmp_path, "handover").stdout
    assert out.startswith("ПРОМАХИ") and "сохранять проход целиком одной командой" in out.split("\n\n")[0]
    ok(tmp_path, *say)
    ok(tmp_path, *dec)


def test_the_owner_is_never_asked_to_raise_the_limit_cap(tmp_path: Path) -> None:
    """14 Dec: «Никогда не спрашивай у меня о повышении лимита, я сам распределю как им лучше пользоваться»."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    ask = ("ask", "--observed", "none", "A-2", "--urgency", "blocking", "--blocks", "работа", "--from", "proj-96",
           "--action", "Ответить", "--at", ago(5))
    for bad in ("Назови новый предел.", "Подними предел до 25 %?", "Можно предел выше?", "Нужно ещё 6 пунктов.",
                "Если поднимешь лимит, успеем.", "Ждать сброса или поднять предел?"):
        assert "повышении лимита" in refused(tmp_path, *ask, "--what", bad), bad
        (tmp_path / "m.txt").write_text(bad)
        assert "повышении лимита" in refused(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "m.txt")), bad
    (tmp_path / "m.txt").write_text("Неделя 17 % при пределе 18 %; к остановке успеет проход форм, отправка — нет.")
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "m.txt"))
    order = next(x for x in (Path(__file__).parents[1] / "ctl.py").read_text().splitlines() if x.startswith("LIMIT_ORDER"))
    assert "вопрос" not in order and "уведомлен" in order                         # the stop notice asks nothing


def test_a_batch_marks_many_messages_each_with_its_own_reason(tmp_path: Path) -> None:
    """15 Dec: one call for many marks; a reason per message replaces the one-minute wait; all or nothing."""
    owner_ready(tmp_path)
    now = datetime.now().astimezone()
    exchange(tmp_path, *[("from", "alpha", f"НАХОДКА | ждать {k}", now - timedelta(minutes=40 - k)) for k in range(6)])
    b, none = tmp_path / "b.txt", "--kind off --none"
    times = [line.split()[1] for line in run(tmp_path, "untracked").stdout.splitlines() if line.strip()[:1].isdigit()]
    assert len(times) == 6
    b.write_text("".join(f"track {t} {none} --why \"вопрос {k}, решения нет\"\n" for k, t in enumerate(times[:5]))
                 + f"track {times[5]} {none} --why \"вопрос 0, решения нет\"\n")
    assert "строка 6" in refused(tmp_path, "batch", "--file", str(b))          # the same reason twice
    assert "сообщений без отметки: 6" in run(tmp_path, "untracked").stdout     # nothing written
    b.write_text("".join(f"track {t} {none}\n" for t in times[:4]))
    assert "подряд" in refused(tmp_path, "batch", "--file", str(b))            # no reasons: the old limit stands
    b.write_text("checked\n")
    assert "только" in refused(tmp_path, "batch", "--file", str(b))
    b.write_text("".join(f"track {t} {none} --why \"вопрос {k}, решения нет\"\n" for k, t in enumerate(times)))
    ok(tmp_path, "batch", "--file", str(b))
    assert "сообщений без отметки: 0" in run(tmp_path, "untracked").stdout


def test_one_word_of_the_owner_is_one_command(tmp_path: Path) -> None:
    """15 Dec: ruling --msg also marks his message, so owner-reconcile is not called again for it."""
    owner_ready(tmp_path)
    told_log(tmp_path, ("said", "Да, делай так", 5))
    before = run(tmp_path, "unanswered").stdout
    assert "Да, делай так" in before
    assert "--msg" in refused(tmp_path, "ruling", "Да, делай так", "--area", "product", "--about", ABOUT, "--no-slip", "согласие")
    ok(tmp_path, "ruling", "Да, делай так", "--area", "product", "--about", ABOUT, "--msg", "1", "--no-slip", "согласие")
    assert "Да, делай так" not in run(tmp_path, "unanswered").stdout
    assert state(tmp_path)["owner_reconciled"]["items"][-1]["handled"] == {"kind": "ruling", "ref": "R-1"}


def test_a_refused_owner_message_names_the_kind_it_would_pass_as(tmp_path: Path) -> None:
    """15 Dec: the dispatcher learnt the right kind only by trying; the refusal and --try-kinds now say it."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("spoke", "Ответ дан", 50))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "m.txt").write_text("Нового нет.")
    err = refused(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "m.txt"))
    assert "ничего не писал" in err and "ни один вид" in err
    before = state(tmp_path)
    out = run(tmp_path, "owner-say", "--try-kinds", "--file", str(tmp_path / "m.txt")).stdout
    assert "silence: нет — ход начат не его" in out and "answer: нет — " in out
    assert state(tmp_path).get("owner_told") == before.get("owner_told")             # nothing written


def test_a_minute_names_todays_unreconciled_message_before_yesterdays_mark(tmp_path: Path) -> None:
    """W-99: yesterday's mark and today's message in the same minute; the minute reconciles today's, not the old mark."""
    owner_ready(tmp_path)
    sent(tmp_path, ("решаю вчерашнее", 24 * 60), ("решаю сегодняшнее", 0))
    ok(tmp_path, "reconcile", "1", "--decision", "D-1")
    hm = run(tmp_path, "unrecorded").stdout.split()[1][:5]
    ok(tmp_path, "reconcile", hm, "--decision", "D-1")
    assert "несверенных: 0" in run(tmp_path, "unrecorded").stdout


def test_a_turn_a_session_started_takes_only_merged_stopped_new_ask_and_round(tmp_path: Path) -> None:
    """W-97, owner 17 Dec: a retelling marked risk or silence in a session's turn is refused; his unanswered message opens
    a turn where risk passes, even with a session's message after it."""
    owner_ready(tmp_path)
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 50), ("spoke", "Идёт.", 40), ("heard", "alpha|ГОТОВО | формы | сделано", 5))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "r.txt").write_text("Риск: недельный лимит у предела.")
    say = ("owner-say", "--kind", "risk", "--observed", "none", "--file", str(tmp_path / "r.txt"))
    assert "ход начат не его" in refused(tmp_path, *say)
    told_log(tmp_path, ("said", "как там?", 50), ("spoke", "Идёт.", 40), ("said", "а лимит?", 10),
             ("heard", "alpha|ГОТОВО | формы | сделано", 5))
    ok(tmp_path, *say)


def test_a_message_resuming_sessions_after_a_stop_is_recorded_only_after_his_later_word(tmp_path: Path, monkeypatch) -> None:
    """Owner 17 Dec: after a stop «продолжай» to a session counts only with his word recorded later; no stop threshold
    below his cap and no request to spare the limit (W-98); a negation or a status reading is not one; a refused
    message is recorded as a slip, never left to hold the tick."""
    monkeypatch.setenv("CONTROL_LIMIT_CAP", "40")
    owner_ready(tmp_path)
    ok(tmp_path, "pause", "on", "--said", "стой", "--at", ago(60))
    sent(tmp_path, ("Продолжай работу", 12), ("Остановись на 35 % лимита", 11), ("Береги расход лимита", 10),
         ("Остановись на 40 %", 9), ("Не продолжай, жди", 8), ("Недельный лимит 30 %, работай", 7),
         ("Не экономь расход лимита", 6), ("Продолжительность прогона 20 мин", 5),
         ("Не останавливайся раньше слова «стоп» — Fable 33 % при пределе 40", 4), ("Do not stop at 30 %, go on", 3),
         ("Остановка близко: Fable 33 % сейчас", 2),
         ("Не экономь, останавливайся на 30 %", 1))
    rec = lambda why, *x: ("reconcile", nth(tmp_path, 1, "unrecorded"), "--none", "--why", why, *x)  # noqa: E731
    assert "35 %" in refused(tmp_path, "reconcile", nth(tmp_path, 2, "unrecorded"), "--none", "--why", "порог")
    assert "30 %" in refused(tmp_path, "reconcile", nth(tmp_path, 4, "unrecorded"), "--none", "--why", "порог после запятой")
    assert "беречь" in refused(tmp_path, "reconcile", nth(tmp_path, 3, "unrecorded"), "--none", "--why", "расход")
    ok(tmp_path, "ruling", "Продолжайте", "--area", "agents", "--about", ABOUT, "--at", ago(3))   # after the message
    assert "прямому слову" in refused(tmp_path, *rec("возобновление"))
    ok(tmp_path, "ruling", "Продолжайте", "--area", "agents", "--about", ABOUT, "--at", ago(20))
    assert "несверенных: 3" in run(tmp_path, "unrecorded").stdout                    # his later word: it needs no mark
    ok(tmp_path, "slip", "--who", "диспетчер", "--what", "порог ниже предела", "--said", "—", "--cost", "—", "--fix", "отказ",
       "--fix-kind", "word")
    ok(tmp_path, *rec("порог, промах записан", "--slip", "S-1"))
    ok(tmp_path, *rec("расход, промах тот же", "--slip", "S-1"))
    assert "несверенных: 1" in run(tmp_path, "unrecorded").stdout   # at the cap, negations, a status reading: never held


def test_after_a_stop_naming_resumption_is_not_ordering_it() -> None:
    """22 Dec: the stop orders themselves («Возобновление — только по его слову») could not be recorded and held the page."""
    import ctl
    for t in ("Останови работу. Возобновление — только по прямому слову владельца мне.",
              "Прямого слова владельца мне на возобновление нет", "сброс сам работу не возобновляет: её возобновляет только его прямое слово",
              "Продолжать можно только по его прямому слову", "Продолжать — только по слову владельца",
              "Продолжаем только по его слову", "Стоп может быть снят только по слову владельца"):
        assert not ctl.unnegated(ctl.RESUME, t), t
    for t in ("Возобновляй работу", "Возобновляю работу, бери вторую", "Работа возобновляется", "Работа возобновлена",
              "«Я возобновил работу»", "Остановка снята", "Продолжай чтения, отправка — только по слову владельца",
              "Продолжай чтения и отправляй только по слову владельца", "Продолжай. Только по слову владельца отправляй",
              "Продолжай — только по его слову отправляй заявку",
              "Продолжай только по ключевым словам", "Продолжай только после слова «готово» от beta"):
        assert ctl.unnegated(ctl.RESUME, t), t


def test_a_negated_decision_word_is_no_decision() -> None:
    """22 Dec: «я новых решений не принимаю» was refused as «принимаю» and held the page; a decision beside it still counts."""
    import ctl
    ctl.none_gate({}, "Передаю дела; я новых решений не принимаю.", None, "передача дел")
    for t_ in ("Принимаю твой вариант", "Отчёт не принимаю, делай заново", "Так нельзя, делай по второму варианту"):
        with pytest.raises(ctl.Refused, match="слово решения"):
            ctl.none_gate({}, t_, None, "проверка")


def test_mark_read_accepts_antigravity_conversation_id_for_dispatcher_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Antigravity sets ANTIGRAVITY_CONVERSATION_ID without CLAUDE_CODE_SESSION_ID: dispatcher opens the gate, workers do not."""
    seed(tmp_path)
    (tmp_path / "dispatcher-session-id").write_text("conv-disp-1\n", encoding="utf-8")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-worker-2")
    worker_res = run(tmp_path, "slips")
    assert worker_res.returncode == 0
    assert "отметка о прочтении не поставлена" in worker_res.stderr
    assert not (tmp_path / "slips-read").exists()

    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-disp-1")
    disp_res = run(tmp_path, "slips")
    assert disp_res.returncode == 0
    assert "отметка о прочтении не поставлена" not in disp_res.stderr
    assert (tmp_path / "slips-read").exists()


def test_the_dispatcher_adding_its_own_record_becomes_the_dispatchers_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """22 Dec: a reopened dispatcher's id was edited by hand; left stale, its own readings would not count."""
    seed(tmp_path)
    named = tmp_path / "dispatcher-session-id"
    for name in ("a", "b", "old"):
        (tmp_path / f"{name}.jsonl").write_text("")
    for sid, name, want in (("a", "a", "a"), ("b", "b", "b"), ("b", "old", "b"), ("a", "a", "a")):   # last: a listed one, reopened
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
        ok(tmp_path, "dispatcher-log", str(tmp_path / f"{name}.jsonl"))
        assert named.read_text().strip() == want
    assert "/a/scratchpad" in run(tmp_path, "dispatcher-scratch").stdout
    assert "уже в списке" in refused(tmp_path, "dispatcher-log", str(tmp_path / "a.jsonl"))


def test_a_tick_is_taken_only_with_red_and_behind_read_and_a_round_asked(tmp_path: Path) -> None:
    """Owner 17 Dec: the tick was closed with red's and behind's output thrown away and no round; both are now required."""
    questions_ready(tmp_path)
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    ok(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест",
       "--slow-spots-none", "тест", "--what", "Прогон", "--minutes", "30", "--basis", "мерка", "--answer", "Q-2", "x")
    ok(tmp_path, "task-start", "T-1")
    ok(tmp_path, "tick-open")
    assert "--red-seen" in refused(tmp_path, "tick-accept", "--why", "в обход")              # not bypassable
    codes = seen(tmp_path)
    assert len(codes) == 4
    assert "red" in refused(tmp_path, "tick-accept", "--red-seen", "ф000", *codes[2:])       # a guessed code
    assert "round-draw" in refused(tmp_path, "tick-accept", *codes)
    ok(tmp_path, "pause", "on", "--said", "стой")
    assert "round-draw" not in run(tmp_path, "tick-accept", *codes).stderr                # work stopped: nobody is asked
    ok(tmp_path, "pause", "off", "--said", "продолжай")
    ok(tmp_path, "tick-open")
    codes = seen(tmp_path)
    qs = run(tmp_path, "round-draw").stdout.splitlines()[0].split()
    assert "не закрыт" in refused(tmp_path, "tick-accept", *codes)
    tell(tmp_path, "alpha", "\n".join(state(tmp_path)["rounds"]["draws"][-1]["texts"]))
    ok(tmp_path, "round", "--sessions", "alpha", "--questions", *qs, "--findings", "0", "--actions", "0", "--empty", "3",
       "--cost", "одно сообщение")
    err = run(tmp_path, "tick-accept", *codes).stderr                                     # older holes may still hold it
    assert "вывод не прочитан" not in err and "за круг не было" not in err and "не закрыт" not in err


def test_a_question_of_an_open_request_is_not_asked_again_under_another_kind(tmp_path: Path) -> None:
    """Owner 17 Dec: only new-ask caught a repeat; the open request's question inside an answer is refused too."""
    owner_ready(tmp_path)                                         # A-1 «Можно?» is open
    ok(tmp_path, "ask", "--observed", "none", "A-2", "--urgency", "soon", "--blocks", "стенд", "--from", "proj-96",
       "--what", "Отдать стенд сессии форм на ночь?", "--action", "Ответить да или нет", "--at", ago(120))
    ok(tmp_path, "owner-told", "--start", "2000-01-01T00:00+00:00")
    told_log(tmp_path, ("said", "как там?", 5))
    ok(tmp_path, "owner-say", "--start", ago(60))
    (tmp_path / "a.txt").write_text("Всё идёт. И ещё: отдаём стенд сессии форм на ночь?")
    assert "A-2" in refused(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "a.txt"))
    (tmp_path / "b.txt").write_text("Всё идёт. Стенд сессии форм ждёт твоего ответа на странице.")
    ok(tmp_path, "owner-say", "--kind", "answer", "--file", str(tmp_path / "b.txt"))


def test_a_session_that_wrote_within_the_hour_is_asked_and_a_round_drawn_by_hand_is_recorded(tmp_path: Path) -> None:
    """17 Dec: five sessions worked, the tool saw none (no tasks entered) and the dispatcher drew by hand."""
    questions_ready(tmp_path)
    ok(tmp_path, "session", "alpha", "--about", "x", "--where", "y", "--no-code", "тест")
    told_log(tmp_path, ("heard", "alpha|ГОТОВО | формы | сделано", 90))
    assert "некого спрашивать" in refused(tmp_path, "round-draw")                          # wrote, but long ago
    told_log(tmp_path, ("heard", "alpha|ГОТОВО | формы | сделано", 20), ("heard", "scout|без карточки", 10))
    assert "Q-9" in refused(tmp_path, "round-draw", "--questions", "Q-1", "Q-2", "Q-9")
    out = run(tmp_path, "round-draw", "--questions", "Q-1", "Q-2", "Q-4").stdout
    assert out.splitlines()[:2] == ["Q-1 Q-2 Q-4", "спросить: alpha"]


def test_after_the_hooks_compaction_stamp_handover_and_slips_are_both_read_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner to the dispatcher 17 Dec: «Как заставить тебя перечитывать свои правила и реестр промахов после сжатия?»"""
    owner_ready(tmp_path)
    ok(tmp_path, "tick-open")
    from datetime import datetime
    (tmp_path / "compacted-at").write_text(datetime.now().isoformat(timespec="seconds") + "\n")
    dec = ("decide", "--can-stop-work", "no", "--area", "host", "--what", "x", "--why", "y", "--undo", "yes")
    for cmd in (dec, ("reconcile", "--start", "2000-01-01T00:00+00:00"), ("tick-accept", "--why", "в обход")):
        assert "ctl.py handover, ctl.py slips" in refused(tmp_path, *cmd)
    # 22 Dec: a reading by nobody known, or by another session, leaves the gate shut and says so
    assert "номер сессии диспетчера не записан" in run(tmp_path, "handover").stderr
    as_dispatcher(tmp_path, monkeypatch)
    for sid in ("other", ""):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
        for cmd in ("handover", "slips"):
            r = run(tmp_path, cmd)
            assert r.returncode == 0 and r.stdout and "не сессия диспетчера" in r.stderr
    assert "ctl.py handover, ctl.py slips" in refused(tmp_path, *dec)
    as_dispatcher(tmp_path, monkeypatch)
    assert (r := run(tmp_path, "slips", "--no-mark")).returncode == 0 and r.stderr == ""   # the hook's look is not a reading
    assert "ctl.py handover, ctl.py slips" in refused(tmp_path, *dec)
    assert "отметка" not in run(tmp_path, "slips").stderr
    assert "ctl.py handover" in (err := refused(tmp_path, *dec)) and "ctl.py slips" not in err
    run(tmp_path, "handover")
    ok(tmp_path, *dec)
    ok(tmp_path, "reconcile", "--start", "2000-01-01T00:00+00:00")


def test_a_broken_session_folder_is_named_by_behind_and_does_not_lose_its_read_code(tmp_path: Path) -> None:
    """Code review 17 Dec: one bad folder refused behind after its code was printed, so no tick could be taken."""
    _, work = behind_ready(tmp_path)
    ok(tmp_path, "session", "proj-96", "--worktree", str(work))
    ok(tmp_path, "tick-open")
    import shutil
    shutil.rmtree(work / ".git") if (work / ".git").is_dir() else (work / ".git").unlink()
    out = run(tmp_path, "behind")
    assert out.returncode == 0 and "не рабочая папка git" in out.stdout
    assert state(tmp_path)["tick"]["read"]["behind"] == out.stdout.split()[3]
