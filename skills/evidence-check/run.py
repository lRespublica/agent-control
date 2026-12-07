#!/usr/bin/env python3
"""evidence-check helper: write the verifier's brief, then archive each run of the A/B trial.

  run.py brief <PR> <repo path> <scratch dir> [--again "<why check the same evidence once more>"]
  run.py log <scratch dir> <session name> <model> <tokens> <tool uses> <seconds>
  run.py outcome <PR> <session name> <rows accepted> <rows disputed and dropped> "<how it ended>"
  run.py miss <PR> <session name> "<what the verifier missed, who found it>"
  run.py junit <PR or commit SHA> <path/to/test_x.py::[Class::]test_name[param]>
"""
import enum
import io
import difflib
import json
import xml.etree.ElementTree as ET
import zipfile
import re
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).with_name("SKILL.md")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # the control tool's settings: skills/<name>/run.py
from settings import S as SETTINGS  # noqa: E402

ROOT = SETTINGS.evidence_dir
TSV = ROOT / "evidence-ab.tsv"
RUNS = ROOT / "evidence-ab"
VERDICTS = ("confirmed", "not shown", "contradicts", "nothing to check with", "after merge")
URL = re.compile(r"https?://[^] )>\"\s]+")
SECRET = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}"
    r"|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|(?i:bearer\s+[\w.~+/-]{16,})|(?i:(?:password|passwd|token|secret)\s*[=:]\s*\S{6,})"
    r"|[\w.+-]+@[\w-]+\.[\w.-]+"
)


def append_tsv(*fields: object) -> None:
    with TSV.open("a") as f:
        f.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in fields) + "\n")


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def pick_opus(pr: str) -> bool:
    """A/B split: a repeat run of a PR alternates; a new PR takes the model with fewer runs."""
    runs = [f for f in (line.split("\t") for line in TSV.read_text().splitlines())
            if len(f) > 5 and f[1] == "run"] if TSV.exists() else []
    same_pr = [f[5] == "opus" for f in runs if f[3] == pr]
    if same_pr:
        return not same_pr[-1]
    opus = sum(f[5] == "opus" for f in runs)
    if opus * 2 != len(runs):
        return opus * 2 < len(runs)
    return int(pr) % 2 == 0


ROUNDS_FREE = 2  # the first two runs of a PR look for anything; later ones only settle what was open


def body_diff(pr: str, body: str) -> str:
    """How the PR body changed since the last saved round, so withdrawn sentences are dropped by the verifier."""
    runs = sorted(RUNS.glob(f"{pr}-*"), key=lambda p: p.stat().st_mtime) if RUNS.exists() else []
    saved = runs[-1] / "pr-body.md" if runs else None
    if saved is None or not saved.exists():
        return ""
    lines = list(difflib.unified_diff(saved.read_text().splitlines(), SECRET.sub("[REDACTED]", body).splitlines(),
                                      "body at the last round", "body now", lineterm="", n=1))
    if not lines:
        return "\n\nThe PR body is unchanged since the last round."
    return ("\n\nThe PR body changed since the last round. A sentence removed here is withdrawn: give it no row.\n"
            "```diff\n" + "\n".join(lines) + "\n```")


def rounds_block(pr: str, body: str) -> str:
    """A repeat run: the body's change since the last round; from the third run also the findings left open."""
    runs = sorted(RUNS.glob(f"{pr}-*"), key=lambda p: p.stat().st_mtime) if RUNS.exists() else []
    if len(runs) < ROUNDS_FREE:
        return body_diff(pr, body)
    last = runs[-1] / "report.md"
    rows = table_rows(last.read_text()) if last.exists() else []
    open_rows = [c for c in rows if len(c) == 7 and verdict_of(c[5]) != "confirmed"]
    listed = "\n".join(f"- {c[1]} (was: {c[5]}; would settle it: {c[6]})" for c in open_rows) or "- none"
    return (f"\n\nRound {len(runs) + 1}. This pull request was checked {len(runs)} times before. Earlier checks left "
            f"these findings open:\n{listed}\n"
            "They are only things to recheck, not facts: the author may have changed the PR body or the evidence "
            "since. Read the PR body as it is now (gh pr view, as in phase 2) and skip its `## Evidence check` "
            "section, which holds old tables. For each finding above, quote what the current body says about it "
            "(or say it no longer makes that claim) and give its verdict now.\n"
            "Do not look for new gaps in how the evidence is presented. A claim the pull request no longer makes gets "
            "no row: say in one line under the table which findings were dropped because the author withdrew them.\n"
            "You may add a new row only for a defect in behaviour: the code on the head does the wrong thing, shown "
            "by the diff or an artefact, or a test passes on an input that differs from the real record in a field "
            "the changed code reads. Never add a row about the form of the evidence (a missing log line, a missing "
            "build mark, a claim that could be split further)." + body_diff(pr, body))


def same_evidence(pr: str, sha: str, body: str) -> Path | None:
    """The last saved round of this PR, when its head commit and description are what they are now."""
    runs = sorted(RUNS.glob(f"{pr}-*"), key=lambda p: p.stat().st_mtime) if RUNS.exists() else []
    if not runs or runs[-1].name.split("-")[1] != sha[:9]:
        return None
    saved = runs[-1] / "pr-body.md"
    return runs[-1] if saved.exists() and saved.read_text() == SECRET.sub("[REDACTED]", body) else None


def brief(pr: str, repo: str, scratch: str, again: str | None = None) -> None:
    gh = subprocess.run(["gh", "pr", "view", pr, "--json", "body,headRefOid"], cwd=repo, capture_output=True, text=True)
    body: str | None = None
    if gh.returncode == 0:   # the host not answering is not a reason to refuse a check
        data = json.loads(gh.stdout)
        body = data["body"]
        last = same_evidence(pr, data["headRefOid"], data["body"])
        if last and not again:
            sys.exit(f"нечего перепроверять: доказательства те же — голова PR и его описание не менялись с круга {last.name}.\n"
                     "Измени код или описание; если круг всё же нужен: добавь --again \"причина\"")
        if last:
            append_tsv(now(), "again", "", pr, data["headRefOid"][:9], "", SECRET.sub("[REDACTED]", again or ""))
    text = SKILL.read_text().split("\n```\n")[1]
    text = text.replace("<N>", pr).replace("<repo path>", f"{repo} (run gh from there)")
    text = text.replace("<scratchpad>", scratch)
    text += rounds_block(pr, body) if body is not None else ""
    (Path(scratch) / "ev").mkdir(parents=True, exist_ok=True)
    (Path(scratch) / "brief.txt").write_text(text + "\n")
    (Path(scratch) / "run.json").write_text(json.dumps({"pr": pr, "repo": repo}))
    model = "model: opus" if pick_opus(pr) else "no model parameter (the session's own model)"
    print(f"Agent: general-purpose, {model}")
    print(f"Prompt: Your full task is the text of this file; read it and carry it out exactly as "
          f"written, and return what it asks for:\n{scratch}/brief.txt")


CELL_SPLIT = re.compile(r"(?<!\\)\|")  # an unescaped |; a verifier writes a literal one as \|


def table_rows(report: str) -> list[list[str]]:
    """Every line with an unescaped |, outer pipes optional, minus the header and separator lines."""
    rows = []
    for line in report.splitlines():
        line = line.strip()
        if not CELL_SPLIT.search(line):
            continue
        line = line.removeprefix("|")
        line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
        cells = [c.strip() for c in CELL_SPLIT.split(line)]
        if cells[0].strip("`* ").lower() == "kind" or all(set(c) <= set("-: ") for c in cells):
            continue
        rows.append(cells)
    return rows


def verdict_of(cell: str) -> str:
    """Pure: the verdict a cell gives, a note in brackets after it allowed; the bare text when it is none of them."""
    text = cell.strip("`* ").lower()
    return next((v for v in VERDICTS if text == v or text.startswith(f"{v} (")), text)


def verdicts(report: str) -> tuple[list[list[str]], dict[str, int], int, str]:
    """Pure: the table's rows, the count per verdict, rows with no valid verdict, and the gate."""
    rows = table_rows(report)
    count: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    bad = symptom_nothing = 0
    for cells in rows:
        verdict = verdict_of(cells[5]) if len(cells) == 7 else ""
        if verdict in count:
            count[verdict] += 1
            symptom_nothing += verdict == VERDICTS[3] and cells[0].strip("`* ").lower() == "symptom"
        else:
            bad += 1
    if not any(count.values()):  # nothing read is never a pass
        return rows, count, bad, "closed: verdicts not parsed"
    closed = count["not shown"] or count["contradicts"] or symptom_nothing or bad
    return rows, count, bad, "closed" if closed else "open"


def usage_counts(tokens: str, tools: str, seconds: str) -> tuple[int, int, int]:
    """Pure: the completion notice's numbers, all positive; a log written before they arrived is refused."""
    try:
        n = (int(tokens), int(tools), int(seconds))
    except ValueError:
        sys.exit(f"числа расхода не целые: {tokens!r} {tools!r} {seconds!r}; возьми их из уведомления о завершении")
    if min(n) <= 0:
        sys.exit("ноль в числах расхода: запись делается после уведомления о завершении проверяющего, с его числами")
    return n


def log(scratch: str, session: str, model: str, tokens: str, tools: str, seconds: str) -> None:
    usage_counts(tokens, tools, seconds)
    sp = Path(scratch)
    run = json.loads((sp / "run.json").read_text())
    pr = run["pr"]
    gh = subprocess.run(["gh", "pr", "view", pr, "--json", "body,comments,headRefOid"],
                        cwd=run["repo"], capture_output=True, text=True, check=True)
    data = json.loads(gh.stdout)
    sha = data["headRefOid"][:9]
    report = (sp / "ev/report.md").read_text()
    rows, count, bad, gate = verdicts(report)

    dest = RUNS / f"{pr}-{sha}-{model}-{time.strftime('%Y%m%dT%H%M%S')}"
    dest.mkdir(parents=True)
    seen = sp / "ev/seen.md"
    text_all = "\n".join([data["body"], *(c["body"] for c in data["comments"])])
    meta = {"time": now(), "session": session, "pr": pr, "head_sha": sha, "model": model,
            "tokens": tokens, "tool_uses": tools, "seconds": seconds, "rows": len(rows),
            **count, "gate": gate, "bad_verdict_cells": bad}
    files = {
        "report.md": report,
        "seen.md": seen.read_text() if seen.exists() else "(the verifier left no seen.md)\n",
        "pr-body.md": data["body"],
        "claims-and-links.txt": "\n".join(sorted(set(URL.findall(text_all)))) + "\n",
        "meta.txt": "".join(f"{k}: {v}\n" for k, v in meta.items())
        + "\n--- brief ---\n" + (sp / "brief.txt").read_text(),
    }
    redacted = 0
    for name, content in files.items():
        clean, n = SECRET.subn("[REDACTED]", content)
        redacted += n
        (dest / name).write_text(clean)
    append_tsv(meta["time"], "run", session, pr, sha, model, tokens, tools, seconds, len(rows),
               *count.values(), gate, bad)
    print(f"saved {dest}\ngate {gate}; verdicts {count}; bad verdict cells {bad}; redacted {redacted}")


def note(kind: str, pr: str, session: str, *rest: str) -> None:
    runs = sorted(RUNS.glob(f"{pr}-*"), key=lambda p: p.stat().st_mtime)
    if not runs:
        sys.exit(f"no saved run for PR {pr} under {RUNS}; run `log` first")
    dest = runs[-1]
    _, sha, tail = dest.name.split("-", 2)
    model = tail.rsplit("-", 1)[0]
    words = SECRET.sub("[REDACTED]", rest[-1])
    numbers = rest[:-1]
    with (dest / "outcome.md").open("a") as f:
        head = f"accepted {numbers[0]}, disputed and dropped {numbers[1]}" if numbers else ""
        f.write(f"## {kind} — {now()} — {session}\n{head}\n{words}\n\n")
    append_tsv(now(), kind, session, pr, sha, model, *numbers, words)
    print(f"added to {dest / 'outcome.md'}")


class TestOutcome(enum.Enum):
    """What the head's CI results say about one named test."""

    PASSED = "passed"
    NOT_PASSED = "ran, did not pass"  # failed, error, skipped or xfailed: quarantine shows up here
    NOT_FOUND = "not in the results"
    NO_RESULTS = "no results file on this head"


def _gh_json(*args: str) -> object:
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout)


def _result_files(pr: str) -> tuple[str, list[tuple[str, bytes]]]:
    """The head SHA and every JUnit results file on it, newest run first, one copy per workflow and artifact."""
    if re.fullmatch(r"[0-9a-f]{7,40}", pr):  # a commit, e.g. main's merge commit, where heavy suites run
        commit = _gh_json("api", f"repos/{{owner}}/{{repo}}/commits/{pr}")
        assert isinstance(commit, dict)
        sha = str(commit["sha"])
    else:
        view = _gh_json("pr", "view", pr, "--json", "headRefOid")
        assert isinstance(view, dict)
        sha = str(view["headRefOid"])
    runs = _gh_json("api", f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={sha}&per_page=100")
    assert isinstance(runs, dict)
    files: list[tuple[str, bytes]] = []
    kept: set[str] = set()  # a rerun or a still-running newer run must not hide an earlier run's results
    for run in sorted(runs["workflow_runs"], key=lambda r: str(r["created_at"]), reverse=True):
        arts = _gh_json("api", f"repos/{{owner}}/{{repo}}/actions/runs/{run['id']}/artifacts?per_page=100")
        assert isinstance(arts, dict)
        for art in arts["artifacts"]:
            label = f"{run['name']}/{art['name']}"
            if not str(art["name"]).startswith(SETTINGS.junit_prefix) or art["expired"] or label in kept:
                continue
            kept.add(label)
            raw = subprocess.run(
                ["gh", "api", f"repos/{{owner}}/{{repo}}/actions/artifacts/{art['id']}/zip"],
                check=True, capture_output=True,
            ).stdout
            with zipfile.ZipFile(io.BytesIO(raw)) as zipped:
                files += [(label, zipped.read(n)) for n in zipped.namelist()]
    return sha, files


def _dotted(test: str) -> tuple[str, str]:
    """``a/b/test_x.py::TestK::test_y[p]`` -> (``a.b.test_x.TestK``, ``test_y[p]``)."""
    head, _, name = test.rpartition("::")
    path, _, classes = head.partition("::")
    dotted = path.removesuffix(".py").replace("/", ".")
    return (f"{dotted}.{classes.replace('::', '.')}" if classes else dotted), name


def _matches(case: ET.Element, test: str) -> bool:
    """pytest writes the classname relative to its rootdir (``tooling/``, ``app/``), so it may be a dotted suffix."""
    full, name = _dotted(test)
    classname = case.get("classname", "")
    return name == case.get("name") and (classname == full or full.endswith("." + classname))


def junit_outcome(xml_files: list[tuple[str, bytes]], test: str) -> tuple[TestOutcome, list[str]]:
    """Pure: the outcome of ``test`` across the results files, with where each sighting came from."""
    if not xml_files:
        return TestOutcome.NO_RESULTS, []
    seen: list[tuple[TestOutcome, str]] = []
    for where, raw in xml_files:
        for case in ET.fromstring(raw).iter("testcase"):
            if not _matches(case, test):
                continue
            kids = {child.tag for child in case}
            passed = not kids & {"failure", "error", "skipped"}
            outcome = TestOutcome.PASSED if passed else TestOutcome.NOT_PASSED
            seen.append((outcome, f"{where}: {case.get('classname')}::{case.get('name')} {sorted(kids) or 'passed'}"))
    if not seen:
        return TestOutcome.NOT_FOUND, []
    worst = TestOutcome.NOT_PASSED if any(o is TestOutcome.NOT_PASSED for o, _ in seen) else TestOutcome.PASSED
    return worst, [line for _, line in seen]


# Self-check cases, shaped as pytest writes them: classnames relative to the rootdir (tooling/, app/ or the repo root).
XML = b"""<testsuites><testsuite>
<testcase classname="tests.test_guard" name="test_ok"/>
<testcase classname="tests.test_guard" name="test_quarantined"><skipped type="pytest.xfail" message="q"/></testcase>
<testcase classname="tests.test_guard" name="test_red"><failure message="boom"/></testcase>
<testcase classname="tests.test_guard" name="test_setup"><error message="fixture"/></testcase>
<testcase classname="tests.unit.test_flow.TestHappy" name="test_tick[2]"/>
<testcase classname="webapp.tests.unit.test_view" name="test_ok"/>
</testsuite></testsuites>"""

# (test id, expected TestOutcome member name)
CASES = (
    ("tooling/tests/test_guard.py::test_ok", "PASSED"),
    ("tooling/tests/test_guard.py::test_quarantined", "NOT_PASSED"),
    ("tooling/tests/test_guard.py::test_red", "NOT_PASSED"),
    ("tooling/tests/test_guard.py::test_setup", "NOT_PASSED"),
    ("tooling/tests/test_guard.py::test_missing", "NOT_FOUND"),
    ("app/tests/unit/test_flow.py::TestHappy::test_tick[2]", "PASSED"),
    ("app/tests/unit/test_flow.py::test_tick[2]", "NOT_FOUND"),
    ("app/tests/unit/test_flow.py::TestHappy::test_tick", "NOT_FOUND"),
    ("webapp/tests/unit/test_view.py::test_ok", "PASSED"),
    ("tooling/tests/test_other.py::test_ok", "NOT_FOUND"),
)


def _selfcheck() -> None:
    """The matching rules hold on pytest-shaped results, or the helper refuses to answer."""
    files = [("selfcheck", XML)]
    wrong = [
        f"{test}: {got.name}, expected {want}"
        for test, want in CASES
        if (got := junit_outcome(files, test)[0]).name != want
    ]
    if junit_outcome([], CASES[0][0])[0] is not TestOutcome.NO_RESULTS:
        wrong.append("no files: expected NO_RESULTS")
    if wrong:
        sys.exit("junit self-check failed, the helper's answers cannot be trusted:\n  " + "\n  ".join(wrong))


def junit(pr: str, test: str) -> None:
    _selfcheck()
    if "::" not in test or not test.split("::")[0].endswith(".py"):
        sys.exit("name the test as path/to/test_x.py::[Class::]test_name: a bare name can match another module")
    try:
        sha, files = _result_files(pr)
    except subprocess.CalledProcessError as failed:  # gh: sign-in, network, rate limit; not a test outcome
        sys.exit(f"gh failed, run again: {' '.join(failed.cmd)}: {failed.stderr!s:.200}")
    outcome, lines = junit_outcome(files, test)
    print(f"{outcome.value} | head {sha[:9]} | {test}")
    for line in lines:
        print(f"  {line}")


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    arity = {"brief": 3, "log": 6, "outcome": 5, "miss": 3, "junit": 2}
    again = None
    if cmd == "brief" and len(args) == 5 and args[3] == "--again" and args[4].strip():
        again, args = args[4], args[:3]
    if arity.get(cmd) != len(args):
        sys.exit(__doc__)
    if cmd == "brief":
        brief(args[0], args[1], args[2], again)
    elif cmd == "log":
        log(*args)
    elif cmd == "junit":
        junit(*args)
    else:
        note(cmd, *args)
