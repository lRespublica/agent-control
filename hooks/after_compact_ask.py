#!/usr/bin/env python3
"""SessionStart hook: after a compaction, a session of the product is told to ask the dispatcher what it forgot.

Owner's rule of 15 Dec; by 23 Dec sessions had followed it after fewer than a third of their compactions.
Stdout of a SessionStart hook is added to the context. The dispatcher has its own hook, after_compact.py.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ctl

TEXT = ("ПОСЛЕ СЖАТИЯ, правило владельца от 15 декабря: до продолжения работы напиши диспетчеру ({name}) одно сообщение: "
        "что ты сейчас делаешь и чего ждёшь, и спроси, что забыто и какие его указания держать. "
        "Ответа не жди: продолжай то, что уже поручено.")


def reminder(event: object, dispatcher: str, name: str, repo: Path) -> str | None:
    """The text for this event, or None. Pure. Logs of the VM tool beside the repo count too: the dispatcher leads it."""
    logs = re.sub(r"[/.]", "-", str(repo))   # how Claude Code names a project's log folder; worktrees and siblings add to it
    match event:
        case {"source": "compact", "session_id": str(session), "transcript_path": str(log)}:
            return TEXT.format(name=name) if session != dispatcher and Path(log).parent.name.startswith(logs) else None
        case _:
            return None


def main() -> int:
    try:
        event: object = json.load(sys.stdin)
    except ValueError:
        return 0
    named, repo = ctl.dispatcher_id_file(), ctl.SETTINGS.product_repo
    if named is not None and repo is not None and (text := reminder(event, ctl.recorded_id(named), ctl.SETTINGS.dispatcher_name, repo)):
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
