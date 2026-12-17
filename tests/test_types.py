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


def test_a_stored_page_meaning_decision_after_the_rule_needs_its_reproduced_cause() -> None:
    from datetime import timedelta

    import state_model
    raw = {"owner": "model", "why": "назначение поля — у модели"}
    after, before = state_model.REPRODUCED_SINCE, state_model.REPRODUCED_SINCE - timedelta(minutes=1)
    with pytest.raises(state_model.ParseError, match="--reproduced"):
        state_model.page_meaning(raw, "решение", after)
    assert isinstance(state_model.page_meaning(raw, "решение", before), state_model.PageOwner)
    seen = state_model.page_meaning({**raw, "reproduced": "проход 12.12, шаг 4"}, "решение", after)
    assert isinstance(seen, state_model.PageOwner) and seen.reproduced == "проход 12.12, шаг 4"
