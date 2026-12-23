"""Tests never reach the live state: every path the tools read from the environment points into a temp folder."""

import os
import shutil
import tempfile
from pathlib import Path

_SANDBOX = Path(tempfile.mkdtemp(prefix="control-tests-"))
for var, name in (("CONTROL_STATE", "state.json"), ("CONTROL_DISPATCHER_LOG", "log.jsonl"),
                  ("CONTROL_DIGEST", "DECISIONS.md"), ("CONTROL_TRACKER", "tracker.md"),
                  ("CONTROL_CHRONICLE", "CHRONICLE.md"), ("CONTROL_QUESTIONS", "QUESTIONS.md"), ("CONTROL_HAMSTER_DIR", "hamster"), ("CONTROL_USAGE_LOG", "usage-log.jsonl"),
                  ("CONTROL_PROJECTS", "projects")):
    os.environ[var] = str(_SANDBOX / name)   # set before any test imports ctl, so module paths are the sandbox's
os.environ["CONTROL_HOME"] = str(_SANDBOX)       # no real settings.toml is read by a test: this one instead
(_SANDBOX / "settings.toml").write_text('''session_prefix = "proj-"
stand_vms = ["vm-a", "vm-b"]
gated = ["checkout", "search", "upload"]
[features]
checkout = "Оформление заказа"
search = "Поиск"
upload = "Загрузка файлов"
[model_factors]
fable = 2.5
''', encoding="utf-8")
os.environ["CONTROL_USAGE_CMD"] = "true"        # tests never call the real counter
os.environ.pop("CLAUDE_CODE_SESSION_ID", None)  # a test names its own session id when it needs one


def pytest_unconfigure() -> None:
    """Every test process, a parallel worker too, takes its own temp folder away: /tmp is memory on this machine."""
    shutil.rmtree(_SANDBOX, ignore_errors=True)
