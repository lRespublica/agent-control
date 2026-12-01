"""The first screen names only urgent requests: the page's own counting, run in node on data.

The page's pure counting sits between `// <pure-need>` and `// </pure-need>` in the built index.html.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent


def pure() -> str:
    page = (HERE / "index.html").read_text()
    assert "// <pure-need>" in page and "// </pure-need>" in page, "the page has no pure counting block"
    return page.split("// <pure-need>", 1)[1].split("// </pure-need>", 1)[0]


def run(events: list[dict]) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    js = pure() + f"""
const ev = {json.dumps(events, ensure_ascii=False)};
const u = urgentOpen(ev), w = wheneverOpen(ev);
console.log(JSON.stringify({{urgent: u.map(e => e.id), whenever: w.map(e => e.id), answer: needAnswer(u.length, w.length)}}));
"""
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def ask(i: int, urgency: str | None, *, closed: bool = False) -> dict:
    e: dict = {"id": f"a-A-{i}", "k": "ask", "t": 1, "a": "x", "x": f"вопрос {i}", "action": "a", "blocks": "",
               "reply": "", "min": 0, "end": 5 if closed else None}
    if urgency:
        e["urgency"] = urgency
    return e


def test_five_whenever_and_two_urgent_name_two() -> None:
    events = [ask(1, "blocking"), ask(2, "soon"), *(ask(i, "whenever") for i in range(3, 8)),
              ask(8, "blocking", closed=True), {"id": "d-D-1", "k": "auto", "t": 1, "x": "решение"}]
    out = run(events)
    assert out["urgent"] == ["a-A-1", "a-A-2"] and len(out["whenever"]) == 5


def test_a_request_from_before_urgency_counts_as_urgent() -> None:
    assert run([ask(1, None)])["urgent"] == ["a-A-1"]


def test_only_whenever_left_does_not_say_nothing_is_needed() -> None:
    nothing = run([])["answer"]
    only_later = run([ask(1, "whenever"), ask(2, "whenever")])["answer"]
    assert only_later != nothing and "2" in only_later
    assert run([ask(1, "blocking")])["answer"] not in (nothing, only_later)
