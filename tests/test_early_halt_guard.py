"""The hook that keeps the dispatcher from stopping all sessions before the owner's cap (dispatcher, 22 Dec)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ctl
from test_ctl import ABOUT, ago, ok, seed

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "early_halt_guard.py"

HALTS = [
    "До тех пор (строки мои): нового не начинай.",
    "Ничего нового не начинай, подагентов не поднимай",
    "Лимит 77 при пределе 80 — нового не начинай, жди",
    "Остановись на целом месте: идущее сохрани коммитом локально.",
    "Привет. Остановись сейчас, ничего не запускай.",
    "СТОП",
    "СТОП | 30 % | недельный лимит дошёл до 30 %.",
    "СТОП от диспетчера: недельный лимит 37 % при пределе 40 % — останавливаю всё, кроме одной работы.",
    "Стоп по пределу лимита: Fable 60 % при пределе владельца 60.",
    "Fable 89 % при пределе 90: доведи до безопасной точки, нового не начинать",
    "Остановка по пределу: останавливайся сейчас — новых шагов не начинать.",
    "СТОП всем",
    "СТОП. Ничего не запускай до моего слова",
    "**СТОП**",
    "Остановись.",
    "не начинай нового",
    "Новых задач не начинай",
    "затем стоп, нового не начинаешь.",
    "Останови работу сейчас: исполнителей и рецензентов снять",
    "Останови всё сейчас: начатое записать местно",
    "Останови работу и помощников.",
]
PASSES = [
    "РЕШЕНИЕ | до 20 работаем: моё «нового не начинай» остановило вас раньше предела владельца, снимаю",
    "По моей строке «СТОП» прекращаешь сразу.",
    "СТОП | память | до «свободен» от меня не запускай тяжёлого: доступно 2,0 ГБ",
    "СТОП | #4318 | ключ из настроек чужой рабочей копии не бери",
    "СТОП | память | доступно 5 % памяти, предел 2 ГБ",
    "СТОП | ключ | лимит ключа исчерпан",
    "СТОП #4318: лимит попыток исчерпан",
    "Остановись сейчас на #4318",
    "останови работу над F11.",
    "Останови этот прогон сейчас и запускай тесты по одному файлу",
    "Нового не начинаю, начатое закоммичено",
    "СТОП снят | память | предел прежний",
    "СТОП-ПРОВЕРКА от диспетчера, до следующего действия в трее",
    "Больше пяти верных тестов упало — остановись и напиши мне.",
    "остальные 20 повторов не начинай, пока не найдена причина",
    "Нового по ней сейчас не начинайте.",
    "Весь замер не дороже 0,50 $, иначе стоп и строка мне.",
]


def send(tmp: Path, text: str, *, pct: int | None = 18, session: str = "boss") -> subprocess.CompletedProcess[str]:
    """The hook as Claude Code runs it; `boss` is the dispatcher's session here."""
    (tmp / "dispatcher-session-id").write_text("boss\n")
    env = os.environ | {"CONTROL_STATE": str(tmp / "state.json"), "CONTROL_COMPACTED_AT": str(tmp / "compacted-at"),
                        "CONTROL_USAGE_LOG": str(tmp / "usage.jsonl"), "CONTROL_LIMIT_CAP": "20",
                        "CONTROL_USAGE_CMD": "true" if pct is None else f"echo 'Current week (all models): {pct}% used'"}
    event = {"session_id": session, "tool_name": "SendMessage", "tool_input": {"to": "worker", "message": text}}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True, text=True, env=env, check=False)


@pytest.mark.parametrize("text", HALTS)
def test_an_order_to_stop_all_work_is_seen(text: str) -> None:
    assert ctl.orders_halt(text)


@pytest.mark.parametrize("text", PASSES)
def test_a_quote_a_condition_or_a_stop_of_one_thing_is_no_such_order(text: str) -> None:
    assert not ctl.orders_halt(text)


def test_the_dispatcher_cannot_stop_everyone_below_the_cap(tmp_path: Path) -> None:
    seed(tmp_path)
    r = send(tmp_path, HALTS[0])
    assert r.returncode == 2 and "замер сейчас 18 %, предел 20 %" in r.stderr
    assert send(tmp_path, HALTS[0], pct=20).returncode == 0          # at the cap everyone stops
    assert send(tmp_path, HALTS[0], session="other").returncode == 0  # a session's own words are not the dispatcher's
    assert send(tmp_path, PASSES[2]).returncode == 0


def test_an_unread_counter_falls_back_to_a_fresh_stored_reading_only(tmp_path: Path) -> None:
    """Last week's 95 % is no leave to stop now: the week may have started again."""
    seed(tmp_path)

    def stored(pct: int, minutes: int) -> int:
        with (tmp_path / "usage.jsonl").open("a") as f:
            f.write(json.dumps({"kind": "sample", "at": ago(minutes), "counters": [{"window": "week (all models)", "pct": pct}]}) + "\n")
        return send(tmp_path, HALTS[0], pct=None).returncode
    assert stored(95, 600) == 2 and "счётчик не прочитан, предел" in send(tmp_path, HALTS[0], pct=None).stderr
    assert stored(20, 5) == 0
    assert stored(18, 50) == 0   # entered later, read earlier: the newest reading counts
    assert stored(18, 2) == 2


def test_only_his_recorded_hold_lets_the_order_through_until_he_lifts_it(tmp_path: Path) -> None:
    """His cap named again is no such word: «пусть все остановятся на двадцать» was what the order went past on 22 Dec."""
    seed(tmp_path)
    ok(tmp_path, "ruling", "Не поднимаем, пусть все остановятся на двадцать", "--area", "agents", "--about", ABOUT, "--at", ago(5))
    assert "pause on" in send(tmp_path, HALTS[0]).stderr
    ok(tmp_path, "pause", "on", "--said", "останови всех сейчас", "--at", ago(4))
    assert send(tmp_path, HALTS[0]).returncode == 0
    ok(tmp_path, "pause", "off", "--said", "работайте", "--at", ago(4))
    assert send(tmp_path, HALTS[0]).returncode == 2


@pytest.mark.parametrize("broken", ["{", '{"version": 7}'])
def test_unreadable_records_are_no_leave_to_stop_everyone(tmp_path: Path, broken: str) -> None:
    (tmp_path / "state.json").write_text(broken)
    r = send(tmp_path, HALTS[0])
    assert r.returncode == 2 and "записи не читаются" in r.stderr
    assert send(tmp_path, "Продолжай #4318").returncode == 0
