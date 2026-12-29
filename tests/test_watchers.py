"""The watcher scripts read names and paths only through `ctl.py setting` and the limit through `ctl.py usage-now`."""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent


def ctl(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(HERE / "ctl.py"), *args], capture_output=True, text=True,
                          env={**os.environ, **env})


def test_setting_prints_the_value_scripts_need_and_refuses_an_unknown_key() -> None:
    assert ctl("setting", "session_prefix").stdout == "proj-\n"
    assert ctl("setting", "stand_vms").stdout == "vm-a vm-b\n"
    unset = ctl("setting", "product_repo")
    assert (unset.returncode, unset.stdout) == (0, "")   # unset: empty, so a script can skip what needs it
    bad = ctl("setting", "no_such_key")
    assert bad.returncode != 0 and "no_such_key" in bad.stderr


def test_usage_now_prints_the_weekly_all_models_percent_or_fails_empty(tmp_path: Path) -> None:
    out = tmp_path / "usage.txt"
    out.write_text("Current session: 3% used\nCurrent week (all models): 42% used · resets Fri\nCurrent week (Fable): 9% used\n")
    got = ctl("usage-now", CONTROL_USAGE_CMD=f"cat {out}")
    assert (got.returncode, got.stdout.splitlines()[0]) == (0, "42")
    fable = ctl("usage-now", CONTROL_USAGE_CMD=f"cat {out}", CONTROL_LIMIT_COUNTER="Fable")   # 15 Dec: the cap is Fable's
    assert fable.stdout.splitlines() == ["9", "предел считается по week (Fable): 9 %; все модели: 42 %"]
    assert ctl("usage-now", CONTROL_USAGE_CMD=f"cat {out}", CONTROL_LIMIT_COUNTER="fable").returncode != 0   # closed set
    none = ctl("usage-now", CONTROL_USAGE_CMD="true")
    assert none.returncode != 0 and none.stdout == ""


def test_every_watcher_script_parses() -> None:
    scripts = sorted((HERE / "watchers").glob("*.sh"))
    assert scripts
    for s in scripts:
        assert subprocess.run(["sh", "-n", str(s)]).returncode == 0, s


def test_netwatch_wrappers_work_through_symlink_from_another_directory(tmp_path: Path) -> None:
    for name in ("netwatch.sh", "netwatch-once.sh"):
        link = tmp_path / name
        link.symlink_to(HERE / "watchers" / name)
        res = subprocess.run(["sh", str(link), "--help"], cwd=tmp_path, capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
        assert "--settle-s" in res.stdout
