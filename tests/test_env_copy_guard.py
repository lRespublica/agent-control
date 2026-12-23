"""The hook that refuses copying a webapp/.env from another worktree (dispatcher, 17 Dec)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "env_copy_guard.py"

REFUSED = [
    "(cd webapp && cp ../../a/webapp/.env .env)",
    "for d in a b; do cp ../a/webapp/.env webapp/.env; done",
    "bash -lc 'cp ../a/webapp/.env webapp/.env'",
    "timeout 5 cp ../a/webapp/.env webapp/.env",
    "cp ../other/webapp/.env webapp/.env",
    "cp webapp/.env.example ../a/webapp/.env webapp/.env",
    "cp -p /srv/w/.worktrees/a/webapp/.env /srv/w/.worktrees/b/webapp/",
    "install -m600 ../a/webapp/.env webapp/.env",
    "rsync -a ../a/webapp/.env ./webapp/.env",
    "cat ../a/webapp/.env > webapp/.env",
    "cd /w && cat /v/webapp/.env >webapp/.env",
    "cat ../a/webapp/.env | tee webapp/.env",
    "sed 's/a/b/' ../a/webapp/.env > webapp/.env",
    "ln -s ../a/webapp/.env webapp/.env",
    "cp webapp/.env.example webapp/.env",
    "cd webapp && cp .env.example .env",
    "sed 's/a/b/' webapp/.env.example > webapp/.env",
    "sed 's/^POSTGRES_DB=.*/POSTGRES_DB=x/' webapp/.env > ./webapp/.env",
    "sed 's/POSTGRES_DB/POSTGRES_DB/' webapp/.env.example > webapp/.env",
    "sed 's/^POSTGRES_DB=.*/POSTGRES_DB=/' webapp/.env.example > webapp/.env",
    "sed 's/a/b/' webapp/.env.example > webapp/.env  # POSTGRES_DB",
    "sed '/^POSTGRES_DB/d' webapp/.env.example > webapp/.env",
    "sed 's/^POSTGRES_DB=.*/&/' webapp/.env.example > webapp/.env",
    'cat ../a/webapp/.env > "webapp/.env"',
    "cd webapp && cp ../../a/webapp/.env .env",
    "sudo cp ../a/webapp/.env webapp/.env",
    "FOO=1 cp ../a/webapp/.env webapp/.env",
    "bash -c 'cp ../a/webapp/.env webapp/.env'",
    "cat ../a/webapp/.env &> webapp/.env",
    "cat ../a/webapp/.env >| webapp/.env",
    "cp ../a/webapp/.env webapp/.env 2>/dev/null",
    "cat > /tmp/note <<'EOF'\ntext\nEOF\ncp ../a/webapp/.env webapp/.env",
    "cat <<EOF > webapp/.env\nPOSTGRES_DB=x\nEOF",
    "cat <<-EOF > /tmp/a\n\ttext\n\tEOF\ncp ../a/webapp/.env webapp/.env",
    "cat <<A <<B\none\nA\ntwo\nB\ncp ../a/webapp/.env webapp/.env",
    "cat <<< EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "echo '<<EOF'\ncp ../a/webapp/.env webapp/.env\nEOF",
    "echo $((1<<X))\ncp ../a/webapp/.env webapp/.env\nX",
    "ls # <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "bash <<'EOF'\ncp ../a/webapp/.env webapp/.env\nEOF",
    "cat <<EOF\ncp ../a/webapp/.env webapp/.env",
    "git status\ncp ../a/webapp/.env webapp/.env",
    "cd webapp\ncp ../../a/webapp/.env .env",
    "cp ../a/webapp/.env \\\n  webapp/.env",
    "cat <<EOF | /bin/bash\ncp ../a/webapp/.env webapp/.env\nEOF",
    "bash<<'EOF'\ncp ../a/webapp/.env webapp/.env\nEOF",
    "'bash' <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "timeout 5 bash <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "cat <<EOF |\ncp ../a/webapp/.env webapp/.env\nEOF\nbash",
    "source /dev/stdin <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
]
ALLOWED = [
    "sed 's/^POSTGRES_DB=.*/POSTGRES_DB=wt1/' webapp/.env.example > webapp/.env",
    "sed 's/^POSTGRES_DB=.*/POSTGRES_DB=wt3/' ../a/webapp/.env > webapp/.env",
    "cd webapp && sed 's/^POSTGRES_DB=.*/POSTGRES_DB=wt4/' ../../a/webapp/.env > .env",
    "sed -i 's/a/b/' webapp/.env",
    "sed 's|^POSTGRES_DB=.*|POSTGRES_DB=wt1|; s|x|y|' webapp/.env.example > webapp/.env",
    "cd webapp && sed 's/^POSTGRES_DB=.*/POSTGRES_DB=wt2/' .env.example > .env",
    "ls webapp 2>&1 > /tmp/list",
    "cat webapp/.env",
    "grep DB_NAME ../a/webapp/.env",
    "cp webapp/.env.example /tmp/x",
    "cp webapp/.env.example webapp/.env.example.bak",
    "git status",
    "cat > /tmp/note.md <<'EOF'\ncd webapp && cat ../a/.env > .env\ncp ../a/webapp/.env webapp/.env\nEOF",
    "cat <<EOF > /tmp/n\ncp ../a/webapp/.env webapp/.env\nEOF\ngit status",
    "cat > /tmp/x.sh <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "cat > n <<'EOF'\ncat ../a/webapp/.env > webapp/.env\nEOF",
    "ln -s ~/.cache/x .venv\nsed 's/^POSTGRES_DB=.*/POSTGRES_DB=wt5/' ../a/webapp/.env > webapp/.env",
    "which bash; cat > n <<EOF\ncp ../a/webapp/.env webapp/.env\nEOF",
    "cat <<EOF > n # bash\ncp ../a/webapp/.env webapp/.env\nEOF",
    "git status  # cp ../a/webapp/.env webapp/.env",
    "git commit -m 'one\ncp ../a/webapp/.env webapp/.env'",
    "python3 - <<\"E F\"\nx = 'cat a > webapp/.env'\nE F",
]


def run(command: str, cwd: str = "/w") -> subprocess.CompletedProcess[str]:
    event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True, text=True, check=False)


@pytest.mark.parametrize("command", REFUSED)
def test_a_webapp_env_copied_from_elsewhere_is_refused(command: str) -> None:
    r = run(command)
    assert r.returncode == 2 and "своя база" in r.stderr


@pytest.mark.parametrize("command", ALLOWED)
def test_sed_from_the_example_reading_and_other_commands_pass(command: str) -> None:
    assert run(command).returncode == 0


def test_the_example_in_the_refusal_passes() -> None:
    sys.path.insert(0, str(HOOK.parent))
    import env_copy_guard
    assert run(env_copy_guard.EXAMPLE).returncode == 0


def test_an_unreadable_event_passes() -> None:
    r = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, check=False)
    assert r.returncode == 0


def test_the_folder_the_command_runs_in_counts() -> None:
    assert run("cp ../../a/webapp/.env .env", cwd="/w/.worktrees/b/webapp").returncode == 2
    assert run("cp ../../a/webapp/.env .env", cwd="/w/.worktrees/b").returncode == 0
