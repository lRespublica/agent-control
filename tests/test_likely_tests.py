"""Tests for tools/likely_tests.py: multi-hop graph, static repo guards, UI assets, conftest fixtures, and submodular knapsack."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "tools"))

import likely_tests as lt  # noqa: E402


def _build_sources(files: dict[str, str]) -> dict[str, lt.Source]:
    return {path: lt.parse(path, body) for path, body in files.items()}


def test_python_imports_look_through_package_reexports_and_mock_patch_strings() -> None:
    sources = _build_sources({
        "webapp/services/billing/calc.py": "def compute_total_amount(x: int) -> int:\n    return x + 1\n",
        "webapp/services/billing/__init__.py": "from services.billing.calc import compute_total_amount\n",
        "webapp/services/checkout.py": "from services.billing import compute_total_amount\n",
        "webapp/tests/unit/test_calc_direct.py": "from services.billing import compute_total_amount\n\ndef test_ok():\n    assert compute_total_amount(1) == 2\n",
        "webapp/tests/unit/test_checkout_flow.py": "from services import checkout\n\ndef test_flow():\n    assert checkout is not None\n",
        "webapp/tests/unit/test_patched.py": 'from unittest.mock import patch\n\ndef test_p():\n    with patch("services.billing.calc.compute_total_amount"):\n        pass\n',
    })
    diffs = {"webapp/services/billing/calc.py": (frozenset({"compute_total_amount"}), frozenset())}
    picks = lt.choose_tests(["webapp/services/billing/calc.py"], sources, {}, diffs, {}, 180.0)
    by_test = {p.test: p.why for p in picks}

    assert by_test["webapp/tests/unit/test_calc_direct.py"] == "uses it"
    assert by_test["webapp/tests/unit/test_patched.py"] == "uses it"
    assert by_test["webapp/tests/unit/test_checkout_flow.py"] == "reaches it"


def test_static_repo_guard_and_git_ls_files_tests_match_diff_tokens_without_tmp_path_glob_noise() -> None:
    sources = _build_sources({
        "webapp/services/orders/writer.py": "def save_order() -> None:\n    forbidden_status_mutation = True\n",
        "tooling/tests/test_single_status_writer.py": (
            'import pathlib, re\n'
            'ROOT = pathlib.Path(__file__).resolve().parents[2]\n'
            'PATTERN = re.compile(r"forbidden_status_mutation")\n'
            'def test_guard():\n'
            '    for p in (ROOT / "webapp").rglob("*.py"):\n'
            '        assert not PATTERN.search(p.read_text())\n'
        ),
        "tooling/tests/test_git_hygiene.py": (
            'import subprocess\n'
            'def test_tracked():\n'
            '    subprocess.run(["git", "ls-files"], check=True)\n'
        ),
        "webapp/tests/unit/test_local_tmp_glob.py": (
            'from pathlib import Path\n'
            'def test_tmp(tmp_path: Path):\n'
            '    assert list(tmp_path.glob("*.txt")) == []\n'
        ),
    })
    assert lt.is_true_guard_test("tooling/tests/test_single_status_writer.py", sources["tooling/tests/test_single_status_writer.py"])
    assert lt.is_true_guard_test("tooling/tests/test_git_hygiene.py", sources["tooling/tests/test_git_hygiene.py"])
    assert not lt.is_true_guard_test("webapp/tests/unit/test_local_tmp_glob.py", sources["webapp/tests/unit/test_local_tmp_glob.py"])

    diffs = {"webapp/services/orders/writer.py": (frozenset({"forbidden_status_mutation"}), frozenset())}
    picks = lt.choose_tests(["webapp/services/orders/writer.py"], sources, {}, diffs, {}, 180.0)
    by_test = {p.test: p.why for p in picks}

    assert by_test["tooling/tests/test_single_status_writer.py"] == "guards it"
    assert by_test["tooling/tests/test_git_hygiene.py"] == "reads the code"
    assert "webapp/tests/unit/test_local_tmp_glob.py" not in by_test


def test_html_template_and_js_edits_route_to_matching_ui_tests_and_skip_non_runtime_mockups() -> None:
    sources = _build_sources({
        "webapp/ui/templates/ui/_field_row.html": '<div class="custom-dropdown-row" data-could-not-fill="true"></div>',
        "webapp/tests/ui/test_dropdown_row_ui.py": (
            'def test_row(page):\n'
            '    page.locator(".custom-dropdown-row[data-could-not-fill]").wait_for()\n'
        ),
        "webapp/tests/ui/test_unrelated_billing_ui.py": (
            'def test_billing(page):\n'
            '    page.locator("#invoice-download-btn").click()\n'
        ),
    })
    assert lt.is_runtime_file("webapp/ui/templates/ui/_field_row.html")
    assert lt.is_runtime_file("docs/specs/101-orders/contracts/openapi.yaml")
    assert not lt.is_runtime_file("design/hub/mockup.html")
    assert not lt.is_runtime_file("docs/specs/101-orders/spec.md")
    assert not lt.is_runtime_file("app/tests/fixtures/sample.json")

    diffs = {"webapp/ui/templates/ui/_field_row.html": (frozenset({"data-could-not-fill", "custom-dropdown-row"}), frozenset())}
    picks = lt.choose_tests(
        ["design/hub/mockup.html", "webapp/ui/templates/ui/_field_row.html"],
        sources,
        {"design/hub/mockup.html": {"webapp/tests/ui/test_unrelated_billing_ui.py": 5.0}},
        diffs,
        {"webapp/tests/ui/test_dropdown_row_ui.py": 15.0, "webapp/tests/ui/test_unrelated_billing_ui.py": 15.0},
        180.0,
    )
    by_test = {p.test: p.why for p in picks}
    assert by_test["webapp/tests/ui/test_dropdown_row_ui.py"] == "ui asset"
    assert "webapp/tests/ui/test_unrelated_billing_ui.py" not in by_test


def test_conftest_fixture_edit_selects_tests_requesting_that_fixture() -> None:
    sources = _build_sources({
        "webapp/tests/orders/conftest.py": (
            'import pytest\n'
            '@pytest.fixture\n'
            'def seeded_invoice_ledger():\n'
            '    return {}\n'
        ),
        "webapp/tests/orders/test_uses_fixture.py": "def test_a(seeded_invoice_ledger):\n    assert seeded_invoice_ledger == {}\n",
        "webapp/tests/other/test_outside_scope.py": "def test_b(seeded_invoice_ledger):\n    pass\n",
    })
    diffs = {"webapp/tests/orders/conftest.py": (frozenset({"seeded_invoice_ledger"}), frozenset())}
    picks = lt.choose_tests(["webapp/tests/orders/conftest.py"], sources, {}, diffs, {}, 180.0)
    picked = {p.test: p.why for p in picks}
    assert picked == {"webapp/tests/orders/test_uses_fixture.py": "conftest"}


def test_submodular_selection_covers_each_changed_module_before_piling_redundant_tests_on_one() -> None:
    files: dict[str, str] = {
        "app/mod_alpha.py": "def alpha_work():\n    return 1\n",
        "app/mod_beta.py": "def beta_work():\n    return 2\n",
    }
    seconds: dict[str, float] = {}
    for idx in range(6):
        tname = f"app/tests/test_alpha_{idx}.py"
        files[tname] = "from app.mod_alpha import alpha_work\ndef test_a():\n    assert alpha_work() == 1\n"
        seconds[tname] = 4.0
    files["app/tests/test_beta_only.py"] = "from app.mod_beta import beta_work\ndef test_b():\n    assert beta_work() == 2\n"
    seconds["app/tests/test_beta_only.py"] = 12.0

    sources = _build_sources(files)
    # Budget: 18s wall-clock * 2 workers = 36s worker-seconds (startup 4s*2=8s -> 28s left: fits 1 alpha test + 12s beta test, NOT 6 alpha tests + beta)
    picks = lt.choose_tests(["app/mod_alpha.py", "app/mod_beta.py"], sources, {}, {}, seconds, 18.0)
    chosen = [p.test for p in picks]

    assert "app/tests/test_beta_only.py" in chosen
    assert any(t.startswith("app/tests/test_alpha_") for t in chosen)
    # Beta's first coverage is prioritized ahead of running every redundant alpha test
    assert chosen.index("app/tests/test_beta_only.py") <= 2


def test_changed_tests_do_not_starve_regression_budget_and_source_cache_roundtrips(tmp_path: Path) -> None:
    src = lt.parse(
        "tooling/tests/test_sample.py",
        'import subprocess\nfrom tooling import helper\ndef test_x(my_fix):\n    subprocess.run(["git", "ls-files"])\n',
    )
    decoded = lt._decode_source(json.loads(json.dumps(lt._encode_source(src))))
    assert decoded == src

    sources = _build_sources({
        "app/core.py": "def run_core():\n    return True\n",
        "app/tests/test_heavy_changed.py": "def test_new():\n    assert True\n",
        "app/tests/test_core_reg.py": "from app.core import run_core\ndef test_reg():\n    assert run_core()\n",
    })
    secs = {"app/tests/test_heavy_changed.py": 200.0, "app/tests/test_core_reg.py": 3.0}
    picks = lt.choose_tests(["app/core.py", "app/tests/test_heavy_changed.py"], sources, {}, {}, secs, 30.0)
    by_test = {p.test: p.why for p in picks}
    assert by_test["app/tests/test_heavy_changed.py"] == "changed"
    assert by_test["app/tests/test_core_reg.py"] == "uses it"
    assert tmp_path.exists()


def test_pure_has_paramiko_parameter_and_corrupt_junit_xml_failure_value(tmp_path: Path) -> None:
    sources = _build_sources({
        "deploy/iac/provision.py": "def build_cloud_init():\n    return {}\n",
        "deploy/iac/tests/test_provision.py": "from provision import build_cloud_init\ndef test_p():\n    assert build_cloud_init() == {}\n",
    })
    without_paramiko = lt.choose_tests(["deploy/iac/provision.py"], sources, {}, {}, {}, 60.0, has_paramiko=False)
    with_paramiko = lt.choose_tests(["deploy/iac/provision.py"], sources, {}, {}, {}, 60.0, has_paramiko=True)
    assert without_paramiko == []
    assert [p.test for p in with_paramiko] == ["deploy/iac/tests/test_provision.py"]

    broken_xml = tmp_path / "truncated.xml"
    broken_xml.write_text("<testsuite tests='4'><testcase classname='a' name='b'><failure>", encoding="utf-8")
    assert lt.outcome(broken_xml) == (0, [])
    assert lt.outcome(tmp_path / "missing.xml") == (0, [])


def test_run_and_record_passes_positional_anchor_to_pytest_gate_and_inside_accepts_it(tmp_path: Path) -> None:
    parsed = lt._parse_cli(["--inside", str(tmp_path / "run.plan"), "webapp/tests/unit/test_a.py"])
    assert parsed.inside == tmp_path / "run.plan"

    # Build a minimal fake repo with a fake pytest_gate.py that refuses when no positional arg is given
    gate_dir = tmp_path / "tooling/scripts"
    gate_dir.mkdir(parents=True)
    seen_args = tmp_path / "gate_args.json"
    (gate_dir / "pytest_gate.py").write_text(
        "import json, os, shlex, subprocess, sys\n"
        f"open({str(seen_args)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "if not sys.argv[1:]:\n"
        "    sys.exit(2)\n"
        "cmd = shlex.split(os.environ['TEST_GATE_PYTEST']) + sys.argv[1:]\n"
        "sys.exit(subprocess.run(cmd).returncode)\n",
        encoding="utf-8",
    )
    (tmp_path / "webapp/tests/unit").mkdir(parents=True)
    (tmp_path / "webapp/tests/unit/test_a.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (tmp_path / "tooling/tests").mkdir(parents=True)
    (tmp_path / "tooling/tests/test_b.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    # Fake pytest binary that writes a valid 1-test passing JUnit XML
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pytest = bin_dir / "pytest"
    fake_pytest.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "xml = next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--junitxml='))\n"
        "open(xml, 'w').write('<testsuite tests=\"1\"><testcase classname=\"t\" name=\"ok\"/></testsuite>')\n",
        encoding="utf-8",
    )
    fake_pytest.chmod(0o755)

    import os
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    store = tmp_path / "cache"
    kept = [
        lt.Pick("tooling/tests/test_b.py", "uses it", 1.0, 1.0),
        lt.Pick("webapp/tests/unit/test_a.py", "uses it", 1.0, 1.0),
    ]
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{bin_dir}:{old_path}"
    try:
        rc = lt.run_and_record(tmp_path, store, kept, ["webapp/a.py"])
    finally:
        os.environ["PATH"] = old_path

    assert rc == 0
    assert json.loads(seen_args.read_text(encoding="utf-8")) == ["webapp/tests/unit/test_a.py"]
    assert (store / "trial.jsonl").exists()


def test_run_and_record_defaults_min_free_gb_to_2_and_preserves_caller_override(tmp_path: Path, monkeypatch) -> None:
    gate_dir = tmp_path / "tooling/scripts"
    gate_dir.mkdir(parents=True)
    seen_env = tmp_path / "gate_env.json"
    (gate_dir / "pytest_gate.py").write_text(
        "import json, os, shlex, subprocess, sys\n"
        f"open({str(seen_env)!r}, 'w').write(json.dumps({{'min_free': os.environ.get('TEST_GATE_MIN_FREE_GB')}}))\n"
        "cmd = shlex.split(os.environ['TEST_GATE_PYTEST']) + sys.argv[1:]\n"
        "sys.exit(subprocess.run(cmd).returncode)\n",
        encoding="utf-8",
    )
    (tmp_path / "tooling/tests").mkdir(parents=True)
    (tmp_path / "tooling/tests/test_b.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pytest = bin_dir / "pytest"
    fake_pytest.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "xml = next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--junitxml='))\n"
        "open(xml, 'w').write('<testsuite tests=\"1\"><testcase classname=\"t\" name=\"ok\"/></testsuite>')\n",
        encoding="utf-8",
    )
    fake_pytest.chmod(0o755)

    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    store = tmp_path / "cache"
    kept = [lt.Pick("tooling/tests/test_b.py", "uses it", 1.0, 1.0)]
    monkeypatch.setenv("PATH", f"{bin_dir}:{lt.os.environ.get('PATH', '')}")

    monkeypatch.delenv("TEST_GATE_MIN_FREE_GB", raising=False)
    assert lt.run_and_record(tmp_path, store, kept, ["tooling/b.py"]) == 0
    assert json.loads(seen_env.read_text(encoding="utf-8"))["min_free"] == "2"

    monkeypatch.setenv("TEST_GATE_MIN_FREE_GB", "6")
    assert lt.run_and_record(tmp_path, store, kept, ["tooling/b.py"]) == 0
    assert json.loads(seen_env.read_text(encoding="utf-8"))["min_free"] == "6"


def _init_branch_with_remote(tmp_path: Path) -> tuple[Path, Path]:
    import subprocess
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", "main"], cwd=work, check=True)
    (work / "shared.py").write_text("x = 1\n", encoding="utf-8")
    (work / "upstream.py").write_text("u = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=work, check=True)

    # Feature branch with one pushed commit
    subprocess.run(["git", "checkout", "-q", "-b", "feat"], cwd=work, check=True)
    (work / "feature.py").write_text("f = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat work"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "feat"], cwd=work, check=True)
    return bare, work


def test_incremental_changed_clean_merge_returns_empty_and_full_flag_restores_fork_diff(tmp_path: Path) -> None:
    import subprocess
    _, work = _init_branch_with_remote(tmp_path)

    # Upstream main advances on an unrelated file
    subprocess.run(["git", "checkout", "-q", "main"], cwd=work, check=True)
    (work / "upstream.py").write_text("u = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "upstream.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "upstream"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=work, check=True)

    # Clean merge of origin/main into feat
    subprocess.run(["git", "checkout", "-q", "feat"], cwd=work, check=True)
    subprocess.run(["git", "merge", "-q", "--no-edit", "origin/main"], cwd=work, check=True)

    fork = lt.git("-C", str(work), "merge-base", "origin/main", "HEAD").strip()
    ref, changed = lt._incremental_changed(work, "origin/main", fork)
    assert ref == "origin/feat"
    assert changed == []

    assert lt._parse_cli(["--full"]).full is True
    assert lt._changed_since_fork(work, fork) == ["feature.py"]


def test_incremental_changed_conflict_resolution_and_post_merge_commit(tmp_path: Path) -> None:
    import subprocess
    _, work = _init_branch_with_remote(tmp_path)

    # Edit shared.py on feat and push to origin/feat
    (work / "shared.py").write_text("x = 'feat'\n", encoding="utf-8")
    subprocess.run(["git", "add", "shared.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat edit shared"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "feat"], cwd=work, check=True)

    # Conflicting edit to shared.py + clean edit to upstream.py on origin/main
    subprocess.run(["git", "checkout", "-q", "main"], cwd=work, check=True)
    (work / "shared.py").write_text("x = 'main'\n", encoding="utf-8")
    (work / "upstream.py").write_text("u = 3\n", encoding="utf-8")
    subprocess.run(["git", "add", "shared.py", "upstream.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "main conflict"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=work, check=True)

    # Merge origin/main into feat and resolve conflict in shared.py
    subprocess.run(["git", "checkout", "-q", "feat"], cwd=work, check=True)
    res = subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=work, capture_output=True)
    assert res.returncode != 0
    (work / "shared.py").write_text("x = 'both'\n", encoding="utf-8")
    subprocess.run(["git", "add", "shared.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "--no-edit"], cwd=work, check=True)

    fork = lt.git("-C", str(work), "merge-base", "origin/main", "HEAD").strip()
    ref, changed = lt._incremental_changed(work, "origin/main", fork)
    assert ref == "origin/feat"
    assert changed == ["shared.py"]

    # Add a new non-merge commit after the merge
    (work / "extra.py").write_text("e = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "extra.py"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "post-merge work"], cwd=work, check=True)

    ref2, changed2 = lt._incremental_changed(work, "origin/main", fork)
    assert ref2 == "origin/feat"
    assert changed2 == ["extra.py", "shared.py"]



