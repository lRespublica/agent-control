"""The hooks for every session: pytest only through the gate, and the question to the dispatcher after a compaction."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
REPO = "/srv/w/product"
WT = f"{REPO}/.worktrees/a"
GATE = "tooling/scripts/pytest_gate.py"


def run(hook: str, event: object, compacted_at: str = "/none") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "CONTROL_REPO": REPO, "CONTROL_COMPACTED_AT": compacted_at}
    return subprocess.run([sys.executable, str(HOOKS / hook)], input=json.dumps(event), capture_output=True, text=True, env=env)


def gate(command: str, cwd: str = WT) -> int:
    return run("pytest_gate_guard.py", {"tool_input": {"command": command}, "cwd": cwd}).returncode


@pytest.mark.parametrize("command", [
    "pytest tooling/tests/test_a.py",
    ".venv/bin/python -m pytest tooling/tests/test_a.py -q 2>&1 | tail -3",
    "timeout -k 5 800 .venv/bin/python -m pytest app/tests/unit/test_a.py",
    "PATH=/v/bin:$PATH python3 -B -m pytest -q shared/tests",
    "export T=x; time python -m pytest $T",
    "cd webapp && ../.venv/bin/python -m pytest tests/test_a.py",
    "cd $W && python -m pytest x",
    "for f in a b; do python -m pytest $f; done",
    "(cd webapp; pytest x)",
    "out=$(python -m pytest x)",
    "bash -c 'python -m pytest x'",
    "uv run --no-project --with pytest --with pyyaml python -m pytest x",
    "uv run --with pytest pytest x",
    "nice -n 10 pytest x",
    f"python3 {GATE} a; pytest b",
    "python -m pytest tooling/tests/test_pytest_gate.py",
    "(cd /tmp/x && ls); pytest tests",
    "env -u DATABASE_URL pytest x",
    "TEST_RUN_TOKEN=wt$(pwd|cksum|cut -d' ' -f1) python -m pytest x",
    "xvfb-run -a .venv/bin/python -m pytest x",
    "timeout -k 10s 600s pytest x",
    "bash -lc 'pytest x'",
    f"cd /tmp && {REPO}/.venv/bin/pytest {REPO}/shared/tests",
])
def test_pytest_past_the_gate_is_refused(command: str) -> None:
    assert gate(command) == 2


@pytest.mark.parametrize("command", [
    f"python3 {GATE} tooling/tests/test_a.py -n 2",
    f"TEST_RUN_TOKEN=a timeout 900 python3 {GATE} -m pytest x",
    f"uv run --no-project --with pytest python {GATE} -q x",
    "uv run --with pyright --with pytest pyright a.py",
    "grep -n pytest .github/workflows/a.yml",
    "git commit -m 'run pytest x'",
    "cat > n.md <<'E'\npytest x\nE",
    "python -m pytest --version",
    "python a.py -m pytest",
    "cd ~/other-tool && ~/.cache/v/bin/python -m pytest tests/test_a.py -q",
    "ssh vm pytest x",
    "(cd /tmp/x && pytest x)",
    f"TEST_RUN_TOKEN=wt$(pwd|cksum) python3 {GATE} x",
    "bash tooling/scripts/quick_checks.sh",
])
def test_other_commands_pass(command: str) -> None:
    assert gate(command) == 0


def test_other_projects_and_unreadable_events_pass() -> None:
    assert gate("pytest x", "/srv/w/product-vm") == 0
    assert run("pytest_gate_guard.py", {"tool_input": {}}).returncode == 0
    assert run("pytest_gate_guard.py", []).returncode == 0


def test_after_a_compaction_a_session_is_told_to_ask_the_dispatcher(tmp_path: Path) -> None:
    ids = tmp_path / "dispatcher-session-id"
    ids.write_text("boss\n", encoding="utf-8")

    def said(source: str = "compact", session: str = "s1", project: str = "-srv-w-product") -> str:
        return run("after_compact_ask.py", {"source": source, "session_id": session,
                                            "transcript_path": f"/h/projects/{project}/{session}.jsonl"},
                   str(tmp_path / "compacted-at")).stdout

    assert "спроси, что забыто" in said()
    assert said(session="boss") == said(source="startup") == said(project="-srv-w-cv") == ""
    ids.unlink()
    assert "спроси, что забыто" in said()
