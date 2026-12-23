"""One ctl.py call of a test, in a fork of the test process: the interpreter and the state model are already loaded.

A new interpreter per call cost 0.3 s, and test_ctl.py makes thousands of calls. The fork reads the environment again,
as a new process does, and nothing it changes reaches the next test.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import NoReturn

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import state_model  # noqa: E402, F401  # pyright: ignore[reportUnusedImport]  loaded once, before any fork

KEPT = {"state_model"}   # the slow one; of the environment it reads only the settings file, which one test run shares


def _child(args: tuple[str, ...], env: Mapping[str, str], out: int, err: int) -> NoReturn:
    code = 1
    try:
        os.dup2(out, 1)
        os.dup2(err, 2)
        sys.stdout, sys.stderr = open(1, "w", closefd=False), open(2, "w", closefd=False)
        os.environ.clear()
        os.environ.update(env)
        for name, module in list(sys.modules.items()):
            if name not in KEPT and Path(getattr(module, "__file__", None) or "/").parent == HERE:
                del sys.modules[name]
        sys.argv = [str(HERE / "ctl.py"), *args]
        import ctl
        code = ctl.main(list(args))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    except BaseException:
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)


def ctl_call(args: tuple[str, ...], env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    if threading.active_count() > 1:   # a fork beside another thread, such as a test's server, may hang: a real process then
        return subprocess.run([sys.executable, str(HERE / "ctl.py"), *args], env=env, capture_output=True, text=True)
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        pid = os.fork()
        if pid == 0:
            _child(args, env, out.fileno(), err.fileno())
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(args, code, out.read(), err.read())
