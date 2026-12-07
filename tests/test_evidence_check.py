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


def test_a_verdict_with_a_note_in_brackets_counts_by_its_verdict() -> None:
    report = (HEAD + "---|---|---|---|---|---|---\n"
              "symptom | a | b | c | stated only | confirmed (shown by the build) | n/a\n"
              "other | d | e | f | stated only | not shown (heavy suite runs on main) | g\n"
              "other | h | i | j | stated only | confirmedish | k\n")
    _, count, bad, gate = run.verdicts(report)
    assert (count["confirmed"], count["not shown"], bad, gate) == (1, 1, 1, "closed")


def test_a_claim_the_pr_leaves_to_after_the_merge_does_not_close_the_gate() -> None:
    report = (HEAD + "---|---|---|---|---|---|---\n"
              "symptom | a | b | the PR says it is observed on main after the merge | stated only | after merge | main run\n"
              "other | c | d | e | confirmed by artefact | confirmed | n/a\n")
    _, count, bad, gate = run.verdicts(report)
    assert (count["after merge"], bad, gate) == (1, 0, "open")


def test_a_later_round_gets_the_open_findings_to_recheck_not_the_last_table(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    import time
    monkeypatch.setattr(run, "RUNS", tmp_path)
    for n, report in enumerate(("x", HEAD + "---|---|---|---|---|---|---\n"
                                "symptom | fixed on the job page | shot.png | the old page | stated only | not shown | a new shot\n"
                                "other | red before | log | red run | confirmed by artefact | confirmed | n/a\n")):
        d = tmp_path / f"77-abc{n}-x"
        d.mkdir()
        (d / "report.md").write_text(report)
        time.sleep(0.01)
    block = run.rounds_block("77", "body")
    assert "fixed on the job page" in block and "not shown" in block and "red before" not in block
    assert "report.md" not in block and "last table" not in block
    assert "gh pr view" in block and "## Evidence check" in block


def test_a_log_without_the_usage_numbers_is_refused() -> None:
    import pytest
    for tokens, tools in (("0", "7"), ("106937", "0"), ("", "7"), ("many", "7")):
        with pytest.raises(SystemExit):
            run.usage_counts(tokens, tools, "93")
    assert run.usage_counts("106937", "7", "93") == (106937, 7, 93)


def test_a_repeat_round_gets_how_the_body_changed_since_the_last_one(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(run, "RUNS", tmp_path)
    assert run.rounds_block("78", "now") == ""
    d = tmp_path / "78-abc0-x"
    d.mkdir()
    (d / "report.md").write_text("x")
    (d / "pr-body.md").write_text("keep this\nfixed on every page\n")
    block = run.rounds_block("78", "keep this\nfixed on the job page\n")
    assert "-fixed on every page" in block and "+fixed on the job page" in block and "Earlier checks left" not in block
    assert run.rounds_block("78", "keep this\nfixed on every page\n").count("unchanged") == 1
