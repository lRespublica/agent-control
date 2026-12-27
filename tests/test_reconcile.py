"""Reconciliation parser for both Claude Code JSONL and Antigravity transcript_full.jsonl."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import ctl  # noqa: E402
import reconcile  # noqa: E402


def test_reconcile_parses_antigravity_post_message_board_user_and_checkpoint() -> None:
    lines = [
        json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-12-27T17:46:47Z",
            "content": "<USER_REQUEST>\nПеренять работу над репозиторием.\n</USER_REQUEST>\n"
                       "<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-27\n</ADDITIONAL_METADATA>",
        }),
        json.dumps({
            "step_index": 10, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-12-27T17:47:00Z",
            "content": "<USER_REQUEST>\n/swarm worker\n</USER_REQUEST>\n<SKILL>...</SKILL>",
        }),
        json.dumps({
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-27T18:35:18Z", "response_id": "resp-1",
            "tool_calls": [
                {"name": "post_message", "args": {"text": "@worker @spec-399 Круг вопросов\n1. Цифры?"}},
                {"name": "send_message", "args": {"Recipient": "verifier", "Message": "Проверь дифф"}},
            ],
        }),
        json.dumps({
            "step_index": 2, "source": "MODEL", "type": "GENERIC",
            "created_at": "2026-12-27T18:40:00Z",
            "content": 'Created At: 2026-12-27T22:40:00+04:00\n{"messages":['
                       '{"seq":5,"agent":"coordinator","text":"@worker own post","time":"2026-12-27 22:35:18"},'
                       '{"seq":6,"agent":"worker","text":"@coordinator КРУГ | оценка 20 мин","time":"2026-12-27 22:39:00"}'
                       '],"head":6}',
        }),
        json.dumps({
            "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-27T18:45:00Z", "response_id": "resp-2",
            "content": "Итог готов.",
        }),
        json.dumps({
            "step_index": 4, "source": "SYSTEM", "type": "CHECKPOINT",
            "created_at": "2026-12-27T19:16:45Z", "content": "# Resuming from a compaction",
        }),
    ]
    found = reconcile.scan(lines)
    assert [(s.id, s.to, s.summary) for s in found.sent] == [
        ("resp-1:0:worker", "worker", "Круг вопросов"),
        ("resp-1:0:spec-399", "spec-399", "Круг вопросов"),
        ("resp-1:1", "verifier", "Проверь дифф"),
    ]
    assert len(found.said) == 1 and found.said[0].head == "Перенять работу над репозиторием."
    assert len(found.heard) == 1 and found.heard[0].who == "worker" and found.heard[0].id == "board-6"
    assert found.heard[0].term == "оценка 20 мин"
    assert len(found.spoke) == 1 and found.spoke[0].head == "Итог готов." and found.spoke[0].turn == "his"
    assert found.compacts == (datetime(2026, 12, 27, 19, 16, 45, tzinfo=timezone.utc),)

    # Dedup on repeated read_board outputs
    heard = reconcile.heard_since(found.heard + found.heard, datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc))
    assert len(heard) == 1


def test_log_session_id_supports_claude_and_antigravity_paths() -> None:
    assert ctl.log_session_id(Path("/tmp/proj/11111111-aaaa.jsonl")) == "11111111-aaaa"
    agy = Path("/tmp/brain/ba2e3cad-0e4a-4a02-a37d-a9486141c243/.system_generated/logs/transcript_full.jsonl")
    assert ctl.log_session_id(agy) == "ba2e3cad-0e4a-4a02-a37d-a9486141c243"
