#!/usr/bin/env python3
"""PreToolUse hook (Bash): pytest in the product checkout runs only through tooling/scripts/pytest_gate.py.

15-23 Dec: sessions started it directly at least 22 times, so the gate counted neither the run nor its memory.
Exit 2 with the reason on stderr refuses the command; an unreadable event passes (the hook never breaks Bash).
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hooks.env_copy_guard import OPENING, commands_of, program_of, shell_script, shell_tokens
from settings import S

GATE = "tooling/scripts/pytest_gate.py"
UV_VALUED = frozenset({"--with", "--with-editable", "--with-requirements", "--python", "-p", "--project", "--directory",
                       "--extra", "--group", "--package", "--env-file"})
# «TOKEN=wt$(pwd | cksum) python …»: the value's own command, with its pipes, is not the command that runs
VALUE_COMMAND = re.compile(r"(?<![^\s;&|(])([A-Za-z_]\w*=[^\s;&|()'\"]*)\$\([^()]*\)(?=\S*[ \t]+[^\s;&|#)])")
RUNS_NOTHING = frozenset({"--version", "-V", "--help", "-h", "--collect-only", "--co"})
REASON = ("тесты продукта (pytest) запускают только через общий шлюз, иначе он не видит ни прогона, ни его памяти: "
          f"python3 {GATE} <те же аргументы>. "
          "Если это не папка продукта, перейди в неё командой cd с полным путём, без переменной")


def _starts_pytest(words: Sequence[str]) -> bool:
    if not words or RUNS_NOTHING & set(words):
        return False
    name = words[0].rsplit("/", 1)[-1]
    if name in {"pytest", "py.test"}:
        return True
    if re.fullmatch(r"python[\d.]*", name):
        for before, word in zip(words, words[1:]):
            if before == "-m":
                return word == "pytest"
            if word.endswith(".py") or word == "-c":
                return False
        return False
    if name == "uv" and "run" in words:
        rest = words[words.index("run") + 1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in UV_VALUED else 1:]
        return _starts_pytest(rest)
    return False


def refusal(command: str, cwd: str, repo: Path) -> str | None:
    """The reason to refuse, or None. Pure: reads only the command text, the folder it runs in and the gated checkout."""
    # ponytail: a run inside a script file, a quoted "$(…)" or xargs, or a program named by a variable is not seen
    here = Path(cwd)
    outside: list[Path] = []   # the folder to come back to at each «)»
    for cmd in commands_of(shell_tokens(VALUE_COMMAND.sub(r"\1value", command))):
        if OPENING.match(cmd[0]):
            outside.append(here)
        words = program_of(cmd)
        if words and words[0] == "cd" and len(words) > 1 and "$" not in words[1]:   # a variable's folder is unknown: stay
            here = Path(os.path.normpath(here / os.path.expanduser(words[1])))
        elif script := shell_script(words):
            if inner := refusal(script, str(here), repo):
                return inner
        elif (_starts_pytest(words) and not any(Path(w).name == Path(GATE).name for w in words)
              and any(p.is_relative_to(repo) for p in (here, *map(Path, words)))):
            return REASON
        if outside and cmd[-1].endswith(")"):
            here = outside.pop()
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        command, cwd = event["tool_input"]["command"], event["cwd"]
    except (ValueError, KeyError, TypeError):
        return 0
    if not isinstance(command, str) or not isinstance(cwd, str) or S.product_repo is None:
        return 0
    if (reason := refusal(command, cwd, S.product_repo)) is None:
        return 0
    print(reason, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
