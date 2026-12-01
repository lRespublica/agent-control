"""The live state.json changes only through ctl.py under its lock (a git stash wiped eight records)."""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

LIVE = HERE / "state.json"


def test_the_suite_writes_only_into_the_sandbox() -> None:
    import ctl
    import export_artifact  # noqa: F401
    for p in (ctl.STATE, ctl.DISPATCHER_LOG, ctl.DIGEST, ctl.TRACKER, ctl.CHRONICLE, ctl.QUESTIONS, ctl.HAMSTER_DIR, ctl.usage.LOG, ctl.usage.PROJECTS):
        assert "control-tests-" in str(p), f"{p} is outside the test sandbox"


def test_git_does_not_track_the_live_state() -> None:
    """Untracked, so no stash, checkout or restore can put an old copy over the dispatcher's records."""
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "state.json"], cwd=HERE, capture_output=True)
    assert tracked.returncode != 0, "state.json is tracked by git"
    ignored = subprocess.run(["git", "check-ignore", "-q", "state.json"], cwd=HERE)
    assert ignored.returncode == 0, "state.json is not in .gitignore"
