"""The program code type-checks clean (basedpyright, scope in pyrightconfig.json); tests and tools are not yet in it."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent


def test_the_program_code_has_no_type_errors() -> None:
    if not shutil.which("uvx"):
        pytest.skip("uvx не найден: проверка типов — uvx basedpyright")
    r = subprocess.run(["uvx", "basedpyright"], cwd=HERE, capture_output=True, text=True, timeout=600)
    errors = [line for line in r.stdout.splitlines() if " - error:" in line]   # warnings are not counted yet
    assert not errors and re.search(r"^0 errors", r.stdout, re.M), "\n".join(errors)[:4000] or r.stdout[-500:]
