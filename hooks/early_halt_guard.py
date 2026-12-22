#!/usr/bin/env python3
"""PreToolUse hook (SendMessage): the dispatcher cannot tell sessions to stop all work before the owner's cap.

15 and 22 Dec: «нового не начинай» stopped every session while the weekly limit was below his cap.
Exit 2 with the reason on stderr refuses the message; only the dispatcher's own session is checked.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ctl
import usage

FRESH = timedelta(hours=1)   # an older stored reading says nothing about now: the week may have started again


def reading() -> tuple[str, int | None]:
    """The weekly percent in words and as a number: the counter now, else the newest stored one if it is fresh."""
    try:
        now = usage.week_pct(usage.read_counter(), ctl.SETTINGS.limit_counter)
    except (OSError, subprocess.TimeoutExpired):
        now = None
    if now is not None:
        return f"замер сейчас {now} %", now
    since = datetime.now().astimezone() - FRESH
    stored = [(at, p) for r in usage.records("sample") if isinstance(c := r.get("counters"), list)
              and (at := datetime.fromisoformat(str(r["at"]))) >= since
              and (p := usage.week_pct(c, ctl.SETTINGS.limit_counter)) is not None]
    if not stored:
        return "счётчик не прочитан", None
    at, pct = max(stored)
    return f"счётчик не прочитан, последний замер {at.astimezone():%H:%M} — {pct} %", pct


def refusal() -> str | None:
    cap = ctl.SETTINGS.limit_cap
    if cap is None:
        return None
    try:
        if ctl.on_hold(ctl.parse_state(ctl.load())):
            return None
        why = ctl.early_halt(cap, *reading())
    except (OSError, ValueError, ctl.Refused) as e:   # unread records are no leave to stop everyone
        return f"общая остановка не проверена, записи не читаются: {e}"
    return why


def main() -> int:
    try:
        event = json.load(sys.stdin)
        session, text = event["session_id"], event["tool_input"]["message"]
    except (ValueError, KeyError, TypeError):
        return 0
    if not isinstance(text, str) or not ctl.orders_halt(text):
        return 0   # nearly every message: neither the records nor the counter are read
    named = ctl.dispatcher_id_file()
    if named is None or ctl.recorded_id(named) != session:
        return 0
    why = refusal()
    if why is None:
        return 0
    print(why, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
