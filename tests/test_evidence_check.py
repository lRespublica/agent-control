"""The evidence check's gate: a table it cannot read never opens it; junit matching holds on pytest-shaped results."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/evidence-check"))

import run  # noqa: E402

HEAD = "kind | claim | evidence | what it shows | origin | verdict | what would settle it\n"


def test_a_table_without_outer_pipes_is_read_and_its_not_shown_closes_the_gate() -> None:
    report = (HEAD + "---|---|---|---|---|---|---\n"
              "symptom | a | b | junit: not in the results \\| head abc | stated only | not shown | x\n"
              "other | c | d | e | stated only | nothing to check with | y\n")
    rows, count, bad, gate = run.verdicts(report)
    assert (len(rows), count["not shown"], count["nothing to check with"], bad) == (2, 1, 1, 0)
    assert gate == "closed"


def test_outer_pipes_and_an_escaped_pipe_in_a_cell_read_the_same() -> None:
    report = ("| " + HEAD.strip() + " |\n|---|---|---|---|---|---|---|\n"
              "| symptom | a | b | passed \\| head abc | confirmed by artefact | confirmed | n/a |\n")
    _, count, bad, gate = run.verdicts(report)
    assert (count["confirmed"], bad, gate) == (1, 0, "open")


def test_no_verdict_parsed_from_a_report_never_opens_the_gate() -> None:
    for report in ("The evidence is fine.\n", "", "kind: symptom; verdict: not shown\n"):
        _, count, _, gate = run.verdicts(report)
        assert sum(count.values()) == 0
        assert gate == "closed: verdicts not parsed"


def test_junit_matching_passes_its_own_self_check() -> None:
    run._selfcheck()   # exits with the wrong answers listed if a matching rule broke
