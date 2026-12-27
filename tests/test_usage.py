"""The long collection of real spend: samples of the counter, a row per finished task, both from session logs."""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from forked import ctl_call  # noqa: E402

SID = "11111111-aaaa-bbbb-cccc-000000000001"


def env(tmp: Path, **extra: str) -> dict[str, str]:
    e = {**os.environ, "CONTROL_STATE": str(tmp / "state.json"), "CONTROL_DISPATCHER_LOG": str(tmp / "log.jsonl"),
         "CONTROL_DIGEST": str(tmp / "D.md"), "CONTROL_TRACKER": str(tmp / "t.md"), "CONTROL_CHRONICLE": str(tmp / "C.md"),
         "CONTROL_QUESTIONS": str(tmp / "Q.md"), "CONTROL_PROJECTS": str(tmp / "projects"),
         "CONTROL_USAGE_LOG": str(tmp / "usage-log.jsonl"),
         "CONTROL_USAGE_CMD": f"cat {tmp / 'counter.txt'}", **extra}
    return e


def ctl(tmp: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return ctl_call(args, env(tmp, **extra))


def good(tmp: Path, *args: str, **extra: str) -> str:
    r = ctl(tmp, *args, **extra)
    assert r.returncode == 0, r.stderr
    return r.stdout


def answer(mid: str, minutes_ago: float, read: int, out: int, write1h: int = 0) -> str:
    ts = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": mid, "model": "claude-opus-5-5", "usage": {
        "input_tokens": 2, "cache_read_input_tokens": read, "output_tokens": out,
        "cache_creation": {"ephemeral_1h_input_tokens": write1h, "ephemeral_5m_input_tokens": 0}}}})


def logs(tmp: Path) -> None:
    p = tmp / "projects" / "proj"
    (p / SID / "subagents").mkdir(parents=True)
    # one answer written twice (once per block), one after a 10-minute wait, one helper answer
    (p / f"{SID}.jsonl").write_text("\n".join([answer("m1", 30, 1000, 10), answer("m1", 30, 1000, 50), answer("m2", 28, 2000, 20),
                                               answer("m3", 18, 3000, 30, write1h=500), "{broken"]) + "\n")
    (p / SID / "subagents" / "a.jsonl").write_text(answer("s1", 17, 400, 5) + "\n")
    (tmp / "counter.txt").write_text(json.dumps({"result": "Current week (all models): 65% used · resets Nov 28, 9:59pm\n"
                                                           "Current week (Fable): 7% used · resets Nov 28, 9:59pm\n"}))


def log_rows(tmp: Path, kind: str) -> list[dict]:
    return [r for r in map(json.loads, (tmp / "usage-log.jsonl").read_text().splitlines()) if r["kind"] == kind]


def test_a_sample_keeps_every_counter_and_the_raw_spend_since_the_last_one(tmp_path: Path) -> None:
    logs(tmp_path)
    out = good(tmp_path, "usage-sample")
    assert "week (all models): 65 %" in out and "week (Fable): 7 %" in out
    s = log_rows(tmp_path, "sample")[0]
    assert [c["pct"] for c in s["counters"]] == [65, 7] and s["counters"][0]["resets"].startswith("Nov 28")
    assert s["spent"]["answers"] == 4 and s["spent"]["sub_answers"] == 1            # the doubled answer counts once
    assert s["spent"]["tokens"] == {"input": 8, "read": 6400, "write5m": 0, "write1h": 500, "output": 105}
    assert s["weights"]["read"] == 0.1                                              # the assumption travels with the numbers
    good(tmp_path, "usage-event", "Владелец сбросил лимит")
    good(tmp_path, "usage-sample", "--counter", "week (all models)=80", "--at", "2026-11-25T17:01+00:00", "--note", "из запроса")
    assert log_rows(tmp_path, "event")[0]["text"] == "Владелец сбросил лимит"
    assert log_rows(tmp_path, "sample")[1]["source"] == "entered by hand"
    assert list((tmp_path / "backups").glob("usage-log-*.jsonl"))                   # copied beside the state's backups


def test_a_finished_task_gets_a_row_measured_from_its_sessions_log(tmp_path: Path) -> None:
    logs(tmp_path)
    good(tmp_path, "session", "alpha", "--about", "a", "--where", "b")
    good(tmp_path, "timing", "--start", "2000-01-01T00:00+00:00")
    good(tmp_path, "ruling", "Делай", "--area", "agents", "--about", "о прогоне: какая сессия гоняет")
    good(tmp_path, "priority", "R-1")
    good(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--what", "Прогон", "--minutes", "40", "--basis", "x", "--slow-spots-none", "тест")
    good(tmp_path, "task-start", "T-1", "--by", "alpha", CLAUDE_CODE_SESSION_ID=SID)
    st = json.loads((tmp_path / "state.json").read_text())
    assert st["timing"]["tasks"][0]["sids"] == [SID]
    st["timing"]["tasks"][0]["started"] = (datetime.now().astimezone() - timedelta(minutes=35)).isoformat(timespec="minutes")
    (tmp_path / "state.json").write_text(json.dumps(st, ensure_ascii=False))
    good(tmp_path, "task-done", "T-1", "--by", "alpha", "--cause", "тест", CLAUDE_CODE_SESSION_ID=SID)
    row = log_rows(tmp_path, "task")[0]
    assert row["binding"] == "session id" and row["estimate_min"] == 40 and row["declared"]["minutes"] == 35
    m = row["measured"]
    assert m["answers"] == 4 and m["sub_answers"] == 1
    assert m["work_min"] == pytest.approx(3.0, abs=0.2) and m["wait_min"] == pytest.approx(10.0, abs=0.2) and m["idle_min"] == 0
    assert m["tokens"]["read"] == 6400
    assert "T-1 alpha: 40 / 35 /" in good(tmp_path, "usage", "--hours", "2")


def test_a_task_marked_by_the_dispatcher_is_bound_by_name_and_says_so(tmp_path: Path) -> None:
    logs(tmp_path)
    good(tmp_path, "session", "alpha", "--about", "a", "--where", "b")
    good(tmp_path, "timing", "--start", "2000-01-01T00:00+00:00")
    good(tmp_path, "ruling", "Делай", "--area", "agents", "--about", "о прогоне: какая сессия гоняет")
    good(tmp_path, "priority", "R-1")
    good(tmp_path, "task", "alpha", "--ruling", "R-1", "--premise", "замер", "--source", "path:/", "--advances", "тест", "--what", "Прогон", "--minutes", "40", "--basis", "x", "--slow-spots-none", "тест")
    good(tmp_path, "task-start", "T-1")
    good(tmp_path, "task-done", "T-1")
    row = log_rows(tmp_path, "task")[0]
    assert row["binding"] == "session name (unreliable)" and row["sids"] == [] and row["measured"]["answers"] == 0


def test_the_page_line_has_both_counters_and_the_counters_own_speed() -> None:
    import usage
    samples = [{"kind": "sample", "at": "2026-11-27T16:00:00+00:00", "counters": [{"window": "week (all models)", "pct": 57}]},
               {"kind": "sample", "at": "2026-11-27T18:00:00+00:00", "counters": [{"window": "week (all models)", "pct": 65}]},
               {"kind": "sample", "at": "2026-11-27T19:00:00+00:00", "counters": [{"window": "week (all models)", "pct": 65}]}]
    assert usage.pct_per_hour(samples, "week (all models)") == 4.0                  # the last stretch where it grew
    assert usage.pct_per_hour(samples[:1], "week (all models)") is None
    assert usage.bands([]) == (0, 0, 0)


def test_the_page_line_is_the_measurement_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import usage
    monkeypatch.setattr(usage, "LOG", tmp_path / "u.jsonl")
    assert usage.page_line() is None
    (tmp_path / "u.jsonl").write_text(json.dumps({"kind": "sample", "at": "2026-11-27T18:00:00+00:00",
                                                  "counters": [{"window": "week (all models)", "pct": 65}]}) + "\n")
    line = usage.page_line()
    assert line is not None and set(line) == {"at", "counters"}   # a speed or a threshold invites a forecast


def test_a_token_is_priced_by_its_model_and_the_factor_is_recounted_from_samples() -> None:
    """A Fable token spends the common limit faster; the factor lives in one place and is recounted from samples."""
    import usage
    tok = (0, 0, 0, 0, 1_000_000)                                                    # 5 M weighted
    fable = usage.Answer(datetime(2026, 11, 30), "claude-fable-5-2", "s", False, tok)
    opus = usage.Answer(datetime(2026, 11, 30), "claude-opus-5-5", "s", False, tok)
    assert usage.model_factor("claude-opus-5-5") == 1.0
    assert usage.cost([fable]) == usage.weight(tok) * usage.MODEL_FACTOR["fable"]
    assert usage.cost([opus, fable]) == usage.cost([opus]) + usage.cost([fable])

    def s(at: str, all_: int, fab: int) -> dict[str, object]:
        return {"kind": "sample", "at": at, "counters": [{"window": "week (all models)", "pct": all_},
                                                          {"window": "week (Fable)", "pct": fab}]}

    def a(at: str, model: str, out: int) -> usage.Answer:
        return usage.Answer(datetime.fromisoformat(at), model, "s", False, (0, 0, 0, 0, out))
    # Fable +4 own = +2 common on 2 M output (10 M weighted); Opus 6 common on 30 M weighted: factor (2/10)/(6/30) = 1.
    # The 11:00 sample is entered last, out of time order; the 12:00 one is after a reset, so its interval is skipped.
    samples = [s("2026-11-30T10:00+00:00", 0, 0), s("2026-11-30T12:00+00:00", 1, 1), s("2026-11-30T11:00+00:00", 8, 4)]
    answers = [a("2026-11-30T10:30+00:00", "claude-fable-5-2", 2_000_000), a("2026-11-30T10:40+00:00", "claude-opus-5-5", 6_000_000),
               a("2026-11-30T11:30+00:00", "claude-opus-5-5", 99)]
    ivs = usage.intervals(samples, answers)
    assert [iv.end.hour for iv in ivs] == [11, 12]
    assert usage.measure_factor(ivs) == (1.0, 1)
    assert usage.measure_factor(ivs[1:]) is None


def agy_payload(gemini_weekly_rem: object = 0.879123, gemini_5h_rem: object = 0.495515,
                third_party_weekly_rem: object = 1, third_party_5h_rem: object = 0,
                status: str = "SUCCESS") -> str:
    return json.dumps({
        "conversation_id": "",
        "status": status,
        "response": "Gemini Models\tWeekly Limit Remaining\t88%\t2027-01-03T17:46:48Z\n",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                             "remaining_fraction": gemini_weekly_rem, "reset_time": "2027-01-03T17:46:48Z"},
                            {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                             "remaining_fraction": gemini_5h_rem, "reset_time": "2026-12-27T22:46:48Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                             "remaining_fraction": third_party_weekly_rem},
                            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                             "remaining_fraction": third_party_5h_rem},
                        ],
                    },
                ],
            },
        },
    })


def test_agy_json_converts_remaining_fraction_into_used_percent_and_fails_closed() -> None:
    import usage
    assert usage.used_pct_from_remaining(1) == 0
    assert usage.used_pct_from_remaining(1.0) == 0
    assert usage.used_pct_from_remaining(0) == 100
    assert usage.used_pct_from_remaining(0.0) == 100
    assert usage.used_pct_from_remaining(0.8) == 20
    assert usage.used_pct_from_remaining(0.879123) == 12   # 87.9% remaining is 12% used, never 88%
    for invalid in (True, False, -0.01, 1.01, float("nan"), float("inf"), float("-inf")):
        assert usage.used_pct_from_remaining(invalid) is None

    parsed = usage.parse_counter(agy_payload())
    assert parsed == [
        {"window": "week (Gemini Models)", "pct": 12, "resets": "2027-01-03T17:46:48Z"},
        {"window": "5h (Gemini Models)", "pct": 50, "resets": "2026-12-27T22:46:48Z"},
        {"window": "week (Claude and GPT models)", "pct": 0, "resets": ""},
        {"window": "5h (Claude and GPT models)", "pct": 100, "resets": ""},
    ]
    assert usage.week_pct(parsed, "Gemini Models") == 12
    assert usage.week_pct(parsed, "Claude and GPT models") == 0
    assert usage.primary_window([{"counters": parsed}], "Gemini Models") == "week (Gemini Models)"
    assert usage.primary_window([{"counters": [{"window": "week (all models)", "pct": 40}]}], "Fable") == "week (all models)"
    local_bin = Path("/opt/user-bin")
    assert usage._env_with_local_bin({"PATH": "/usr/bin:/bin"}, local_bin)["PATH"] == "/opt/user-bin:/usr/bin:/bin"
    assert usage._env_with_local_bin({"PATH": "/opt/user-bin:/usr/bin"}, local_bin)["PATH"] == "/opt/user-bin:/usr/bin"

    for broken in (
        agy_payload(status="ERROR"),
        agy_payload(gemini_weekly_rem=1.2),
        agy_payload(gemini_weekly_rem=-0.1),
        agy_payload(gemini_weekly_rem=True),
        agy_payload(gemini_weekly_rem="0.88"),
        '{"status": "SUCCESS", "command": {"name": "other", "data": {"groups": []}}}',
    ):
        assert usage.parse_counter(broken) == []


def test_settings_usage_cmd_and_agy_limit_counters() -> None:
    import settings
    default = settings.parse({}, {})
    assert default.usage_cmd == settings.DEFAULT_USAGE_CMD and default.limit_counter == "all models"
    configured = settings.parse(
        {"usage_cmd": "agy usage --json", "limit_cap": 20, "limit_counter": "Gemini Models"},
        {},
    )
    assert (configured.usage_cmd, configured.limit_cap, configured.limit_counter) == ("agy usage --json", 20, "Gemini Models")
    overridden = settings.parse(
        {"usage_cmd": "agy usage --json", "limit_counter": "Claude and GPT models"},
        {"CONTROL_USAGE_CMD": "cat /tmp/u.json"},
    )
    assert overridden.usage_cmd == "cat /tmp/u.json" and overridden.limit_counter == "Claude and GPT models"
    for bad in ({"usage_cmd": ""}, {"usage_cmd": 7}, {"limit_counter": "gemini"}):
        with pytest.raises(settings.SettingsError):
            settings.parse(bad, {})


def test_usage_now_usage_sample_and_limit_watch_with_agy_settings(tmp_path: Path) -> None:
    agy_file = tmp_path / "agy.json"
    agy_file.write_text(agy_payload(gemini_weekly_rem=0.879123, third_party_weekly_rem=0.75), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.toml").write_text(
        f'usage_cmd = "cat {agy_file}"\nlimit_cap = 20\nlimit_counter = "Gemini Models"\n',
        encoding="utf-8",
    )
    base_env = {k: v for k, v in env(tmp_path, CONTROL_HOME=str(home)).items() if k != "CONTROL_USAGE_CMD"}

    r_now = ctl_call(("usage-now",), base_env)
    assert r_now.returncode == 0, r_now.stderr
    lines = r_now.stdout.splitlines()
    assert lines[0] == "12"   # 12% used, never 88% remaining
    assert lines[1] == (
        "предел считается по week (Gemini Models): 12 %; "
        "5h (Gemini Models): 50 %; week (Claude and GPT models): 25 %; 5h (Claude and GPT models): 100 %"
    )

    r_sample = ctl_call(("usage-sample",), base_env)
    assert r_sample.returncode == 0, r_sample.stderr
    assert "week (Gemini Models): 12 %" in r_sample.stdout
    assert [c["pct"] for c in log_rows(tmp_path, "sample")[0]["counters"]] == [12, 50, 25, 100]

    watcher = HERE / "watchers" / "limit-watch.sh"
    below = subprocess.run(["sh", str(watcher), "--status"], capture_output=True, text=True, env=base_env, check=False)
    assert below.returncode == 0 and below.stdout.splitlines()[0] == "OK: 12% used < 20% threshold"

    above = subprocess.run(
        ["sh", str(watcher), "--once"],
        capture_output=True,
        text=True,
        env={**base_env, "CONTROL_LIMIT_COUNTER": "Claude and GPT models"},
        check=False,
    )
    assert above.returncode == 0 and above.stdout.splitlines()[0] == "WEEKLY LIMIT 25% (threshold 20%)"
