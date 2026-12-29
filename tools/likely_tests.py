"""Which tests a change can break: by static dependency graph, diff tokens, repo guards, UI assets, and past CI failures.

python3 tools/likely_tests.py [--base origin/main] [--minutes 10] [--run]   run it inside the branch's worktree.
With --run it also runs them through the shared gate and appends the outcome to ~/.cache/<repo>-likely-tests/trial.jsonl.
"""

from __future__ import annotations

import argparse
import ast
import collections
import heapq
import json
import keyword
import math
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Final, Literal, TypeAlias

JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

ROOTS: Final = ("webapp/", "tooling/", "shared/src/", "deploy/iac/", "")   # what pytest puts on the import path
WORKERS: Final = 2
IAC: Final = "deploy/iac"   # its tests run from their own folder, as on GitHub
SKIP: Final = "not nightly and not slow and not migration and not serial_timing"
UNTIMED: Final = 2.0      # seconds for a test file GitHub has no timing for
OPENING: Final = 0.1      # seconds a test file costs before its first test
PARSED_V: Final = 6
ON_PUSH: Final = re.compile(r"tooling/tests/test_(arch_\w+|no_wall_clock_bars|typing_escape_ceilings)\.py")
SERVER: Final[Mapping[str, str]] = {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "5434"}
PART_STARTUP: Final[Mapping[str, float]] = {
    "webapp": 12.0,
    "app": 4.0,
    "tooling": 1.5,
    "shared": 1.5,
    "deploy/iac": 2.0,
}

Why = Literal[
    "changed",
    "failed before",
    "uses it",
    "guards it",
    "names it",
    "reaches it",
    "ui asset",
    "conftest",
    "reads the code",
]
DIRECT_WHYS: Final[frozenset[Why]] = frozenset({
    "uses it",
    "guards it",
    "names it",
    "ui asset",
    "conftest",
    "failed before",
})

NON_RUNTIME_PREFIXES: Final = ("legacy_poc/", "data_from_user/", "design/", ".agents/", ".claude/", ".cursor/")
BINARY_OR_PROSE_EXTS: Final = (
    ".md", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".pdf", ".lock",
)
SKIP_BARE_NAMES: Final = frozenset({
    "__init__.py", "conftest.py", "models.py", "views.py", "urls.py", "base.py", "utils.py",
    "openapi.yaml", "asyncapi.yaml", "AGENTS.md", "README.md",
})
WALK_ATTRS: Final = frozenset({"rglob", "glob", "iterdir", "walk"})
REPO_ANCHORS: Final = frozenset({"parents", "ls-files", "webapp", "app", "shared", "tooling", "deploy", "docs"})
REPO_TOP_DIRS: Final = ("webapp", "app", "shared", "tooling", "deploy", "docs", ".github")
TOKEN_RE: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{2,}|/[a-z0-9_/-]{3,}|\b3\.\d{1,2}\b")
PATH_LIKE_RE: Final = re.compile(
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+|[A-Za-z0-9_-]+\.(?:py|html|js|css|qml|yaml|yml|sh|json|toml|tf|txt)"
)
RUN_TOKEN_RE: Final = re.compile(r"\b[A-Z0-9_]+_TEST_RUN_TOKEN\b")
GUARD_BUCKET: Final = "__git_ls_guards__"

STOP_TOKENS: Final[frozenset[str]] = frozenset(keyword.kwlist) | frozenset({
    "str", "int", "float", "bool", "bytes", "list", "dict", "set", "tuple", "frozenset",
    "object", "type", "any", "Any", "Final", "Literal", "Mapping", "Sequence", "Iterable",
    "Path", "Optional", "Union", "Callable", "self", "cls", "args", "kwargs", "utf-8",
    "the", "The", "and", "only", "that", "with", "from", "into", "when", "what", "this",
    "have", "has", "does", "not", "are", "was", "were", "will", "can", "may", "must",
    "holds", "like", "name", "names", "read", "reads", "line", "lines", "file", "files",
    "row", "rows", "page", "value", "values", "text", "data", "item", "items", "test", "tests",
    "webapp", "app", "shared", "tooling", "deploy",
})


@dataclass(frozen=True)
class Source:
    """Static facts extracted once per file blob."""

    imports: tuple[tuple[str, str], ...]
    named: frozenset[str]
    tokens: frozenset[str] = frozenset()
    str_tokens: frozenset[str] = frozenset()
    fixtures: frozenset[str] = frozenset()
    scans_repo: bool = False


@dataclass(frozen=True)
class Pick:
    test: str
    why: Why
    score: float
    seconds: float


@dataclass(frozen=True)
class Graph:
    users: Mapping[str, frozenset[str]]
    tok_df: Mapping[str, int]
    guard_str_df: Mapping[str, int]
    nam_df: Mapping[str, int]
    guard_tests: tuple[str, ...]


@dataclass(frozen=True)
class CliArgs:
    base: str
    minutes: float
    run: bool
    inside: Path | None
    full: bool = False


def part(path: str) -> str:
    """webapp, tooling, app...: their conftests clash, so each part is its own pytest run."""
    return IAC if path.startswith(f"{IAC}/") else path.split("/", 1)[0]


def is_test(path: str) -> bool:
    return path.rsplit("/", 1)[-1].startswith("test_") and path.endswith(".py")


def is_runtime_file(path: str) -> bool:
    if path.startswith(NON_RUNTIME_PREFIXES) or path.endswith(BINARY_OR_PROSE_EXTS):
        return False
    if path.startswith("docs/"):
        return "/contracts/" in path
    if not path.endswith(".py") and "/tests/" in f"/{path}":
        return False
    return True


def starts_here(path: str, *, has_paramiko: bool = True) -> bool:
    """Deploy tests need paramiko, e2e ones run separately on GitHub, and pre-push already runs ON_PUSH."""
    return not (
        is_test(path)
        and (ON_PUSH.fullmatch(path) is not None or "/e2e/" in path or (part(path) == IAC and not has_paramiko))
    )


def path_keys(raw: str) -> set[str]:
    clean = raw.strip().strip("'\"`")
    parts = [p for p in clean.split("/") if p and p != "."]
    if not parts:
        return set()
    out: set[str] = {parts[-1]}
    if len(parts) >= 2:
        out.add(f"{parts[-2]}/{parts[-1]}")
    if len(parts) >= 3:
        out.add(f"{parts[-3]}/{parts[-2]}/{parts[-1]}")
    return out


def is_specific_code_token(tok: str) -> bool:
    if tok in STOP_TOKENS or len(tok) < 4:
        return False
    if any(ch in tok for ch in ("_", "-", "/", ".")):
        return True
    if not tok.islower() and len(tok) >= 5:
        return True
    return len(tok) >= 8


def is_true_guard_test(path: str, src: Source) -> bool:
    """Recursive repository-invariant scanner (AST or regex/text walk over tracked files)."""
    if not src.scans_repo:
        return False
    if "ls-files" in src.str_tokens or "rglob" in src.tokens or "walk" in src.tokens:
        return True
    return path.startswith(("tooling/tests/", "shared/tests/")) or "/architecture/" in path


def parse(path: str, text: str) -> Source:
    if not path.endswith(".py"):
        named = set[str]()
        snippet = text[:80000]
        for match in PATH_LIKE_RE.finditer(snippet):
            named |= path_keys(match.group(0))
        toks = {m.group(0) for m in TOKEN_RE.finditer(snippet) if 3 <= len(m.group(0)) <= 64}
        return Source((), frozenset(named), frozenset(toks), frozenset(), frozenset(), False)

    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return Source((), frozenset())

    package = path.rsplit("/", 1)[0].split("/") if "/" in path else []
    imports: list[tuple[str, str]] = []
    named = set[str]()
    toks = set[str]()
    str_toks = set[str]()
    fixtures = set[str]()
    has_walk = False
    has_anchor = False
    is_conftest = path.endswith("conftest.py")
    is_tst = is_test(path)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((alias.name, ""))
                toks.add(alias.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.ImportFrom):
            up = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*up, *([node.module] if node.module else [])])
            for alias in node.names:
                imports.append((module, alias.name))
                toks.add(alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            toks.add(node.name)
            if is_conftest and any("fixture" in ast.dump(dec) for dec in node.decorator_list):
                fixtures.add(node.name)
                if any("autouse" in ast.dump(dec) for dec in node.decorator_list):
                    fixtures.add("*autouse*")
            if is_tst and node.name.startswith("test_"):
                for arg in (*node.args.args, *node.args.kwonlyargs):
                    if arg.arg != "self":
                        fixtures.add(arg.arg)
        elif isinstance(node, ast.ClassDef):
            toks.add(node.name)
        elif isinstance(node, ast.Name):
            if len(node.id) >= 3:
                toks.add(node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr in WALK_ATTRS:
                has_walk = True
            if node.attr in REPO_ANCHORS:
                has_anchor = True
            if len(node.attr) >= 3:
                toks.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 300:
            val = node.value
            if val == "ls-files":
                has_walk = True
                has_anchor = True
            if val in REPO_ANCHORS or any(val == r or val.startswith(f"{r}/") for r in REPO_TOP_DIRS):
                has_anchor = True
            if val.replace("_", "a").replace(".", "a").isalnum() and "." in val:
                left_mod, right_name = val.rsplit(".", 1)
                imports.append((left_mod, right_name))
            for pm in PATH_LIKE_RE.finditer(val):
                named |= path_keys(pm.group(0))
            if not (val.startswith("\n") and len(val) > 120):
                for tm in TOKEN_RE.finditer(val):
                    tok = tm.group(0)
                    if 3 <= len(tok) <= 64:
                        toks.add(tok)
                        str_toks.add(tok)

    return Source(
        tuple(dict.fromkeys(imports)),
        frozenset(named),
        frozenset(toks),
        frozenset(str_toks),
        frozenset(fixtures),
        has_walk and has_anchor,
    )


def module_files(paths: Iterable[str]) -> dict[str, str]:
    """Every dotted name a Python file answers to, seen from each import root."""
    found: dict[str, str] = {}
    for path in paths:
        if not path.endswith(".py"):
            continue
        for root in ROOTS:
            if path.startswith(root):
                dotted = path[len(root) : -3].replace("/", ".").removesuffix(".__init__")
                _ = found.setdefault(dotted, path)
    return found


def resolve(
    module: str,
    name: str,
    files: Mapping[str, str],
    sources: Mapping[str, Source],
    depth: int = 0,
) -> str | None:
    """The file that defines `name`, looking through package `__init__.py` re-exports."""
    if name and (hit := files.get(f"{module}.{name}")):
        return hit
    path = files.get(module)
    if path is None and not name and "." in module:
        parent, _, last = module.rpartition(".")
        return resolve(parent, last, files, sources, depth)
    if path is not None and name and path.endswith("__init__.py") and depth < 4:
        for from_module, what in sources[path].imports:
            if what == name:
                return resolve(from_module, name, files, sources, depth + 1) or path
    return path


def build_graph(sources: Mapping[str, Source]) -> Graph:
    """Build reverse dependency edges (Python imports + cross-language file references) and token document frequencies."""
    files = module_files(sources)
    by_key: dict[str, list[str]] = collections.defaultdict(list)
    for path in sources:
        for key in path_keys(path):
            if "/" in key or key not in SKIP_BARE_NAMES:
                by_key[key].append(path)

    users: dict[str, set[str]] = collections.defaultdict(set)
    tok_df: collections.Counter[str] = collections.Counter()
    guard_str_df: collections.Counter[str] = collections.Counter()
    nam_df: collections.Counter[str] = collections.Counter()
    guard_tests: list[str] = []

    for path, src in sources.items():
        if is_test(path):
            tok_df.update(src.tokens)
            nam_df.update(src.named | {t for t in src.str_tokens if "/" in t or "-" in t or "." in t})
            if is_true_guard_test(path, src):
                guard_tests.append(path)
                guard_str_df.update(src.str_tokens)
        for mod, name in src.imports:
            hit = resolve(mod, name, files, sources)
            if hit is not None and hit != path:
                users[hit].add(path)
        for nk in src.named:
            targets = by_key.get(nk)
            if targets and (len(targets) == 1 or ("/" in nk and len(targets) <= 6)):
                for tgt in targets:
                    if tgt != path:
                        users[tgt].add(path)

    return Graph(
        users={k: frozenset(v) for k, v in users.items()},
        tok_df=tok_df,
        guard_str_df=guard_str_df,
        nam_df=nam_df,
        guard_tests=tuple(guard_tests),
    )


Affinities: TypeAlias = dict[str, dict[str, tuple[float, Why]]]


def file_affinities(
    changed: Sequence[str],
    sources: Mapping[str, Source],
    failures: Mapping[str, Mapping[str, float]],
    diff_by_file: Mapping[str, tuple[frozenset[str], frozenset[str]]],
    seconds: Mapping[str, float],
    graph: Graph | None = None,
    *,
    has_paramiko: bool = True,
) -> tuple[list[str], Affinities]:
    """Per-changed-file break affinities `(changed_tests, item -> test -> (affinity_in_0_1, why))`."""
    g = graph if graph is not None else build_graph(sources)
    changed_tests = [p for p in changed if is_test(p) and p in sources and starts_here(p, has_paramiko=has_paramiko)]
    changed_test_set = set(changed_tests)
    rt_changed = [p for p in changed if is_runtime_file(p) and not is_test(p)]
    touched_parts = {part(p) for p in changed if "/" in p}
    aff: Affinities = collections.defaultdict(dict)

    def add_aff(item: str, test: str, prob: float, why: Why) -> None:
        if test in changed_test_set or not starts_here(test, has_paramiko=has_paramiko) or prob <= 0.008:
            return
        capped = min(0.98, prob)
        old = aff[item].get(test)
        if old is None:
            aff[item][test] = (capped, why)
        else:
            combined = 1.0 - (1.0 - old[0]) * (1.0 - capped)
            aff[item][test] = (combined, why if capped > old[0] else old[1])

    guard_srcs = [
        (gt, sources[gt])
        for gt in g.guard_tests
        if gt in sources and starts_here(gt, has_paramiko=has_paramiko) and gt not in changed_test_set
    ]
    ui_tests = [
        (tp, ts)
        for tp, ts in sources.items()
        if is_test(tp) and tp not in changed_test_set and starts_here(tp, has_paramiko=has_paramiko) and ("/ui/" in tp or "qml" in tp)
    ]

    for c in rt_changed:
        raw_dtoks, _ = diff_by_file.get(c, (frozenset[str](), frozenset[str]()))
        dtoks: set[str] = set(raw_dtoks) if raw_dtoks else (set(sources[c].tokens) if c in sources else set[str]())
        rare_dtoks: dict[str, float] = {
            t: 1.0 / math.pow(df, 0.65)
            for t in dtoks
            if is_specific_code_token(t) and 1 <= (df := g.tok_df.get(t, 0)) <= 45
        }

        if fmap := failures.get(c):
            spread = max(1.0, math.pow(len(fmap) / 3.0, 0.45))
            for test, times in fmap.items():
                if test in sources:
                    p_fail = min(0.90, (0.52 * (1.0 + math.log(times))) / spread) if times >= 2 else (0.24 / spread)
                    add_aff(c, test, p_fail, "failed before")

        if c in sources:
            frontier: dict[str, float] = {c: 1.0}
            visited: set[str] = {c}
            for hop in range(1, 4):
                nxt: dict[str, float] = {}
                for node, s_val in frontier.items():
                    nbrs = g.users.get(node, frozenset())
                    if not nbrs:
                        continue
                    test_nbrs = [u for u in nbrs if is_test(u)]
                    code_nbrs = [u for u in nbrs if not is_test(u) and not u.endswith("__init__.py")]
                    init_nbrs = [u for u in nbrs if not is_test(u) and u.endswith("__init__.py")]
                    deg = max(1, len(test_nbrs) + len(code_nbrs))
                    for t in test_nbrs:
                        if t in changed_test_set:
                            continue
                        tsrc = sources[t]
                        sym_overlap = sum(rare_dtoks[tok] for tok in (tsrc.tokens & rare_dtoks.keys()))
                        sym_boost = 1.0 + min(2.4, sym_overlap * 2.0)
                        if hop == 1:
                            p_imp = min(0.96, (0.65 / math.pow(max(1.0, len(test_nbrs) / 4.0), 0.28)) * sym_boost)
                            add_aff(c, t, p_imp, "uses it")
                        elif hop == 2:
                            p_imp = min(0.55, (s_val * 0.36 / math.pow(deg, 0.32)) * sym_boost)
                            if p_imp >= 0.010:
                                add_aff(c, t, p_imp, "reaches it")
                        else:
                            p_imp = min(0.35, (s_val * 0.22 / math.pow(deg, 0.35)) * sym_boost)
                            if p_imp >= 0.018:
                                add_aff(c, t, p_imp, "reaches it")
                    step = s_val * 0.72 / math.pow(deg, 0.35)
                    if step >= 0.015:
                        for u in code_nbrs:
                            if u not in visited or step > nxt.get(u, 0.0):
                                visited.add(u)
                                nxt[u] = max(nxt.get(u, 0.0), step)
                    init_step = s_val * 0.32 / math.pow(max(1, len(nbrs)), 0.45)
                    if init_step >= 0.01:
                        for u in init_nbrs:
                            if u not in visited or init_step > nxt.get(u, 0.0):
                                visited.add(u)
                                nxt[u] = max(nxt.get(u, 0.0), init_step)
                frontier = nxt
                if not frontier:
                    break

        ckeys = {k for k in path_keys(c) if "/" in k or k not in SKIP_BARE_NAMES}
        segs = c.split("/")
        if len(segs) >= 2:
            ckeys.add(f"{segs[0]}/{segs[1]}")
        if len(segs) >= 3:
            ckeys.add(f"{segs[1]}/{segs[2]}")
        if "/contracts/" in c or "/generated/" in c:
            ckeys.update({"codegen.sh", "contracts/openapi.yaml", "contracts/asyncapi.yaml"})
        guard_toks: dict[str, float] = {
            t: 1.0 / math.pow(df, 0.65)
            for t in dtoks
            if is_specific_code_token(t) and 1 <= (df := g.guard_str_df.get(t, 0)) <= 16
        }

        for gt, gsrc in guard_srcs:
            k_hits = gsrc.named & ckeys
            s_path_hits = {k for k in ckeys if ("/" in k or len(k) >= 6) and k in gsrc.str_tokens and g.nam_df.get(k, 1) <= 12}
            all_kh = k_hits | s_path_hits
            if all_kh:
                k_score = sum((0.74 if "/" in k else 0.45) / math.pow(max(1, g.nam_df.get(k, 1)), 0.38) for k in all_kh)
                add_aff(c, gt, min(0.95, k_score), "names it")
            if g_hits := (gsrc.str_tokens & guard_toks.keys()):
                g_score = sum(guard_toks[t] for t in g_hits) * 0.42
                if g_score >= 0.11:
                    add_aff(c, gt, min(0.92, g_score), "guards it")

        if c.endswith((".html", ".js", ".css", ".qml")):
            diff_ui: dict[str, float] = {
                t: 1.0 / math.pow(df, 0.62)
                for t in raw_dtoks
                if is_specific_code_token(t) and 1 <= (df := g.tok_df.get(t, 0)) <= 35
            }
            file_ui: dict[str, float] = (
                {
                    t: 0.60 / math.pow(df, 0.62)
                    for t in sources[c].tokens
                    if is_specific_code_token(t) and 1 <= (df := g.tok_df.get(t, 0)) <= 30
                }
                if c in sources
                else {}
            )
            want_qml = c.endswith(".qml")
            for ut, usrc in ui_tests:
                if want_qml != ("qml" in ut):
                    continue
                ov = sum(diff_ui[t] for t in (usrc.tokens & diff_ui.keys())) + sum(
                    file_ui[t] for t in (usrc.tokens & file_ui.keys()) if t not in diff_ui
                )
                if ov >= 0.18:
                    add_aff(c, ut, 0.94 * (ov / (ov + 1.05)), "ui asset")

        if c.endswith("conftest.py") and c in sources:
            prefix = c[: -len("conftest.py")]
            csrc = sources[c]
            touched_fix = {f for f in csrc.fixtures if f in dtoks} or (set(csrc.fixtures) - {"*autouse*"})
            for tp, tsrc in sources.items():
                if is_test(tp) and tp not in changed_test_set and tp.startswith(prefix):
                    if tsrc.fixtures & touched_fix:
                        add_aff(c, tp, 0.65, "conftest")

    if rt_changed or any(c.endswith(".md") for c in changed):
        for gt, gsrc in guard_srcs:
            gp = part(gt)
            is_git_ls = "ls-files" in gsrc.str_tokens
            if is_git_ls or ((gp in touched_parts or gp in ("tooling", "shared")) and seconds.get(gt, UNTIMED) <= 1.2):
                add_aff(GUARD_BUCKET, gt, 0.60 if is_git_ls else 0.40, "reads the code")

    all_ckeys = {
        k
        for c in rt_changed
        for k in path_keys(c)
        if 1 <= g.nam_df.get(k, 0) <= 10 and k not in SKIP_BARE_NAMES
    }
    if all_ckeys:
        for tp, tsrc in sources.items():
            if is_test(tp) and tp not in changed_test_set and starts_here(tp, has_paramiko=has_paramiko):
                kh = (tsrc.named & all_ckeys) | {k for k in all_ckeys if len(k) >= 6 and k in tsrc.str_tokens}
                if kh:
                    for c in rt_changed:
                        if path_keys(c) & kh:
                            add_aff(c, tp, 0.68, "names it")

    return changed_tests, aff


def select_tests(
    changed_tests: Sequence[str],
    aff: Mapping[str, Mapping[str, tuple[float, Why]]],
    seconds: Mapping[str, float],
    limit_sec: float,
    *,
    reserve_frac: float = 0.75,
) -> list[Pick]:
    """Lazy-greedy (CELF) two-regime submodular knapsack."""
    budget = limit_sec * WORKERS
    min_reg = budget * reserve_frac
    kept: list[Pick] = []
    chosen: set[str] = set()
    seen_parts: set[str] = set()
    spent_changed = 0.0

    covered_mass: dict[str, float] = {item: 0.0 for item in aff}
    test_covers: dict[str, list[tuple[str, float, Why]]] = collections.defaultdict(list)
    for item, tmap in aff.items():
        for test, (prob, why) in tmap.items():
            test_covers[test].append((item, prob, why))

    for ct in sorted(set(changed_tests), key=lambda t: seconds.get(t, UNTIMED)):
        took = seconds.get(ct, UNTIMED) + OPENING
        pt = part(ct)
        st = 0.0 if pt in seen_parts else PART_STARTUP.get(pt, 4.0) * WORKERS
        kept.append(Pick(ct, "changed", 1e6, took))
        chosen.add(ct)
        seen_parts.add(pt)
        spent_changed += took + st

    left = max(min_reg, budget - spent_changed)

    def eval_test(test: str) -> tuple[float, Why, float]:
        raw_s = seconds.get(test, UNTIMED)
        pt = part(test)
        run_cost = (raw_s + OPENING) + (0.0 if pt in seen_parts else PART_STARTUP.get(pt, 4.0) * WORKERS)
        if run_cost > left:
            return (-1.0, "uses it", run_cost)

        anchor_denom = math.pow(raw_s + 2.5, 0.35)
        knapsack_denom = math.pow(raw_s + 0.25, 0.88)

        direct_rates: list[float] = []
        indirect_rates: list[float] = []
        top_r = 0.0
        top_w: Why = "uses it"
        uses_it_count = 0

        for item, prob, why in test_covers[test]:
            mass = covered_mass[item]
            if item == GUARD_BUCKET:
                rate = (0.018 * math.pow(prob, 1.4)) / knapsack_denom
                indirect_rates.append(rate)
            elif why in DIRECT_WHYS:
                anchor_term = math.exp(-3.6 * mass) * math.pow(prob, 1.85) / anchor_denom
                tail_term = (0.024 / (1.0 + 0.35 * mass)) * math.pow(prob, 1.45) / knapsack_denom
                rate = anchor_term + tail_term
                if prob >= 0.16:
                    direct_rates.append(rate)
                    if why in ("uses it", "ui asset"):
                        uses_it_count += 1
                else:
                    indirect_rates.append(rate)
            else:
                rate = (0.024 / (1.0 + 0.50 * mass)) * math.pow(prob, 1.35) / knapsack_denom
                indirect_rates.append(rate)
            if rate > top_r:
                top_r = rate
                top_w = why

        if top_r <= 1e-8:
            return (0.0, top_w, run_cost)

        direct_rates.sort(reverse=True)
        indirect_rates.sort(reverse=True)
        seam_mult = 1.0 + (0.60 * min(3, uses_it_count - 1) if uses_it_count >= 2 else 0.0)
        total_rate = seam_mult * (sum(direct_rates[:5]) + 0.18 * sum(direct_rates[5:])) + (
            sum(indirect_rates[:2]) + 0.08 * sum(indirect_rates[2:])
        )
        return (total_rate, top_w, run_cost)

    heap: list[tuple[float, str, Why]] = []
    for test in test_covers:
        if test not in chosen:
            rate, why, _ = eval_test(test)
            if rate > 1e-8:
                heap.append((-rate, test, why))
    heapq.heapify(heap)

    while left > 0.2 and heap:
        _, test, _ = heapq.heappop(heap)
        rate, why, cost = eval_test(test)
        if rate <= 1e-8:
            continue
        next_ub = -heap[0][0] if heap else 0.0
        if rate + 1e-12 >= next_ub:
            raw_s = seconds.get(test, UNTIMED)
            kept.append(Pick(test, why, rate, raw_s + OPENING))
            chosen.add(test)
            seen_parts.add(part(test))
            left -= cost
            for item, prob, why_i in test_covers[test]:
                if item != GUARD_BUCKET:
                    covered_mass[item] += prob if why_i in DIRECT_WHYS else 0.25 * prob
        else:
            heapq.heappush(heap, (-rate, test, why))

    return kept


def choose_tests(
    changed: Sequence[str],
    sources: Mapping[str, Source],
    failures: Mapping[str, Mapping[str, float]],
    diff_by_file: Mapping[str, tuple[frozenset[str], frozenset[str]]],
    seconds: Mapping[str, float],
    limit_sec: float,
    *,
    has_paramiko: bool = True,
) -> list[Pick]:
    """Pure end-to-end selection entrypoint from parsed sources and diff tokens to ordered test picks."""
    changed_tests, aff = file_affinities(changed, sources, failures, diff_by_file, seconds, has_paramiko=has_paramiko)
    return select_tests(changed_tests, aff, seconds, limit_sec)


def estimated_wall_seconds(picks: Sequence[Pick]) -> float:
    seen_parts = {part(p.test) for p in picks}
    return sum(p.seconds for p in picks) / WORKERS + sum(PART_STARTUP.get(pt, 4.0) for pt in seen_parts)


def git(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    ).stdout


def cache_dir(top: Path) -> Path:
    """Per-repository cache folder (`~/.cache/<repo>-likely-tests`), invariant across linked worktrees."""
    if override := os.environ.get("CONTROL_LIKELY_TESTS_CACHE"):
        return Path(override)
    common = subprocess.run(
        ["git", "-C", str(top), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if common.returncode == 0 and common.stdout.strip():
        git_dir = Path(common.stdout.strip())
        repo_name = git_dir.parent.name if git_dir.name == ".git" else git_dir.name
    else:
        repo_name = top.name
    return Path.home() / ".cache" / f"{repo_name}-likely-tests"


def _parse_float_map(raw: JsonValue) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = float(v)
    return out


def _parse_failure_map(raw: JsonValue) -> dict[str, dict[str, float]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for k, v in raw.items():
        if isinstance(v, dict):
            inner = _parse_float_map(v)
            if inner:
                out[k] = inner
    return out


def _parse_known_failed(raw: JsonValue) -> set[str]:
    if not isinstance(raw, dict):
        return set()
    items = raw.get("failed")
    if not isinstance(items, list):
        return set()
    return {x for x in items if isinstance(x, str)}


def _encode_source(src: Source) -> list[JsonValue]:
    pairs: list[JsonValue] = [[m, n] for m, n in src.imports]
    named: list[JsonValue] = list(sorted(src.named))
    toks: list[JsonValue] = list(sorted(src.tokens))
    stoks: list[JsonValue] = list(sorted(src.str_tokens))
    fixes: list[JsonValue] = list(sorted(src.fixtures))
    return [pairs, named, toks, stoks, fixes, src.scans_repo]


def _decode_str_set(raw: JsonValue) -> frozenset[str]:
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(x for x in raw if isinstance(x, str))


def _decode_source(raw: JsonValue) -> Source | None:
    if not isinstance(raw, list) or len(raw) != 6:
        return None
    raw_imp = raw[0]
    raw_scans = raw[5]
    if not isinstance(raw_imp, list) or not isinstance(raw_scans, bool):
        return None
    imps: list[tuple[str, str]] = []
    for pair in raw_imp:
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str) and isinstance(pair[1], str):
            imps.append((pair[0], pair[1]))
    return Source(
        imports=tuple(imps),
        named=_decode_str_set(raw[1]),
        tokens=_decode_str_set(raw[2]),
        str_tokens=_decode_str_set(raw[3]),
        fixtures=_decode_str_set(raw[4]),
        scans_repo=raw_scans,
    )


def _narrow_json(raw: object) -> JsonValue:
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return raw
    if isinstance(raw, list):
        items: list[object] = list(raw)  # pyright: ignore[reportUnknownArgumentType]
        return [_narrow_json(x) for x in items]
    if isinstance(raw, dict):
        entries: dict[object, object] = dict(raw)  # pyright: ignore[reportUnknownArgumentType]
        return {str(k): _narrow_json(v) for k, v in entries.items()}
    return None


def _load_json(path: Path) -> JsonValue:
    if not path.exists():
        return None
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))  # pyright: ignore[reportAny]
    except (OSError, json.JSONDecodeError):
        return None
    return _narrow_json(parsed)


def read_sources(top: Path, store_dir: Path, blobs: Mapping[str, str], edited: Mapping[str, str]) -> dict[str, Source]:
    """Parse each runtime file once per git blob SHA, overlaying uncommitted working-tree edits."""
    store = store_dir / f"parsed-{PARSED_V}.json"
    raw_cache = _load_json(store)
    known: dict[str, Source] = {}
    if isinstance(raw_cache, dict):
        for k, v in raw_cache.items():
            if (dec := _decode_source(v)) is not None:
                known[k] = dec

    want = {f"{path}@{blob}": (path, blob) for path, blob in blobs.items() if path not in edited}
    missing = [key for key in want if key not in known]
    if missing:
        for start in range(0, len(missing), 2000):
            chunk = missing[start : start + 2000]
            raw = subprocess.run(
                ["git", "-C", str(top), "cat-file", "--batch"],
                input="".join(f"{want[k][1]}\n" for k in chunk).encode(),
                capture_output=True,
                check=True,
            ).stdout
            at = 0
            for key in chunk:
                end = raw.index(b"\n", at)
                length = int(raw[at:end].split()[2])
                body = raw[end + 1 : end + 1 + length].decode("utf-8", errors="replace")
                known[key] = parse(want[key][0], body)
                at = end + length + 2
        store_dir.mkdir(parents=True, exist_ok=True)
        partial = store.with_suffix(f".{os.getpid()}.tmp")
        serialized = {k: _encode_source(v) for k, v in known.items()}
        _ = partial.write_text(json.dumps(serialized), encoding="utf-8")
        _ = partial.replace(store)

    out = {path: known[key] for key, (path, _) in want.items()}
    return out | {path: parse(path, text) for path, text in edited.items()}


def tree_runtime(top: Path, commit: str) -> dict[str, str]:
    rows = (line.split("\t", 1) for line in git("-C", str(top), "ls-tree", "-r", commit).splitlines())
    return {path: meta.split()[2] for meta, path in rows if is_runtime_file(path)}


def diff_tokens_by_file(
    top: Path,
    base: str,
    changed: Sequence[str],
) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """Extract changed identifiers and path fragments per runtime non-test file from `git diff -U0`."""
    rt_files = [p for p in changed if is_runtime_file(p) and not is_test(p)]
    if not rt_files:
        return {}
    raw = subprocess.run(
        ["git", "-C", str(top), "diff", "-U0", "--no-renames", base, "--", *rt_files[:120]],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    ).stdout
    toks_map: dict[str, set[str]] = {}
    paths_map: dict[str, set[str]] = {}
    cur_file = ""
    for line in raw.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:]
            _ = toks_map.setdefault(cur_file, set())
            _ = paths_map.setdefault(cur_file, set())
        elif line.startswith("--- "):
            continue
        elif line.startswith("@@") and cur_file:
            for tm in TOKEN_RE.finditer(line.split("@@")[-1]):
                tok = tm.group(0)
                if 3 <= len(tok) <= 64:
                    toks_map[cur_file].add(tok)
        elif (line.startswith("+") or line.startswith("-")) and cur_file:
            body = line[1:]
            if len(body) <= 500:
                for tm in TOKEN_RE.finditer(body):
                    tok = tm.group(0)
                    if 3 <= len(tok) <= 64:
                        toks_map[cur_file].add(tok)
                for pm in PATH_LIKE_RE.finditer(body):
                    paths_map[cur_file] |= path_keys(pm.group(0))
    return {f: (frozenset(toks_map[f]), frozenset(paths_map.get(f, set()))) for f in toks_map}


def outcome(report: Path) -> tuple[int, list[str]]:
    """How many tests ran, and the ones that failed. Truncated or unreadable XML returns (0, [])."""
    if not report.exists():
        return 0, []
    try:
        root = ET.parse(report).getroot()
    except (ET.ParseError, OSError):
        return 0, []
    suites = list(root.iter("testsuite"))
    red = [
        f"{c.get('classname')}::{c.get('name')}"
        for s in suites
        for c in s.iter("testcase")
        if c.find("failure") is not None or c.find("error") is not None
    ]
    return sum(int(s.get("tests", 0)) for s in suites), red


def _parse_plan(raw: JsonValue) -> dict[str, tuple[str, list[str]]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, tuple[str, list[str]]] = {}
    for name, entry in raw.items():
        if isinstance(entry, dict):
            cwd = entry.get("cwd")
            argv = entry.get("argv")
            if isinstance(cwd, str) and isinstance(argv, list):
                strs = [a for a in argv if isinstance(a, str)]
                if len(strs) == len(argv):
                    out[name] = (cwd, strs)
    return out


def run_parts(plan: Path) -> int:
    """Inside the gate: every part, one after another, in the single gate slot this command took."""
    began = time.time()
    parts = _parse_plan(_load_json(plan))
    codes = {name: subprocess.run(argv, cwd=cwd).returncode for name, (cwd, argv) in parts.items()}
    _ = plan.with_suffix(".done").write_text(json.dumps({"began": began, "exit": codes}), encoding="utf-8")
    return max(codes.values(), default=2)


def _discover_run_token_env(top: Path) -> dict[str, str]:
    """Pin any `<PROJECT>_TEST_RUN_TOKEN` declared by `webapp/tests/conftest.py` so `--reuse-db` keeps one DB name."""
    conftest = top / "webapp/tests/conftest.py"
    if not conftest.exists():
        return {}
    text = conftest.read_text(encoding="utf-8", errors="replace")
    tokens = [m.group(0) for m in RUN_TOKEN_RE.finditer(text)]
    return {tok: "keep" for tok in dict.fromkeys(tokens)}


def run_and_record(top: Path, store_dir: Path, kept: Sequence[Pick], changed: Sequence[str]) -> int:
    hold = store_dir / "hold-until"
    if hold.exists():
        until = hold.read_text(encoding="utf-8").strip()
        if time.strftime("%Y-%m-%dT%H:%M") < until:
            print(f"Проба на паузе до {until}: отправляй без неё.", file=sys.stderr)
            return 0
    pytest_bin = shutil.which("pytest")
    if pytest_bin is None:
        print("Нет pytest: добавь .venv/bin ветки в PATH.", file=sys.stderr)
        return 2
    store_dir.mkdir(parents=True, exist_ok=True)
    began = time.time()
    own_db = {
        **SERVER,
        "POSTGRES_DB": f"lt{zlib.crc32(str(top).encode())}",
        **_discover_run_token_env(top),
    }
    known = _parse_known_failed(_load_json(store_dir / "known.json"))
    stem = store_dir / f"trial-{int(began)}-{top.name}"
    plan = stem.with_name(f"{stem.name}.plan")
    parts: dict[str, dict[str, JsonValue]] = {}
    reports: list[Path] = []
    for name in sorted({part(p.test) for p in kept}):
        home = top / IAC if name == IAC else top
        report_path = stem.with_name(f"{stem.name}-{name.replace('/', '-')}.xml")
        reports.append(report_path)
        argv_items: list[JsonValue] = [
            pytest_bin, "-n", str(WORKERS), "--reuse-db", "--no-cov", "-q", "-m", SKIP,
            f"--junitxml={report_path}",
            *(str((top / p.test).relative_to(home)) for p in kept if part(p.test) == name),
        ]
        parts[name] = {"cwd": str(home), "argv": argv_items}
    _ = plan.write_text(json.dumps(parts), encoding="utf-8")
    frozen = Path(shutil.copy(__file__, plan.with_suffix(".py")))
    inside = shlex.join([sys.executable, str(frozen), "--inside", str(plan)])
    gate_anchor = next((p.test for p in kept if part(p.test) == "webapp"), kept[0].test)
    run_env = {**os.environ, **own_db, "TEST_GATE_PYTEST": inside}
    run_env.setdefault("TEST_GATE_MIN_FREE_GB", "2")
    code = subprocess.run(
        [sys.executable, str(top / "tooling/scripts/pytest_gate.py"), gate_anchor],
        cwd=top,
        env=run_env,
    ).returncode
    ended = time.time()
    done = plan.with_suffix(".done")
    raw_done = _load_json(done)
    if not isinstance(raw_done, dict):
        print(f"Прогон не дошёл до конца (код {code}), записи нет.", file=sys.stderr)
        return code or 2
    inner_began = raw_done.get("began")
    raw_exit = raw_done.get("exit")
    began_ts = float(inner_began) if isinstance(inner_began, (int, float)) and not isinstance(inner_began, bool) else began
    codes: dict[str, int] = (
        {k: int(v) for k, v in raw_exit.items() if isinstance(v, int) and not isinstance(v, bool)}
        if isinstance(raw_exit, dict)
        else {}
    )
    ran = 0
    red: list[str] = []
    for report in reports:
        count, failed = outcome(report)
        ran += count
        red.extend(failed)
    if not ran:
        print(f"Ни один тест не запустился (коды {codes}), записи нет: причина выше.", file=sys.stderr)
        return 2
    failed_own = [t for t in red if t not in known]
    failed_main = [t for t in red if t in known]
    wait_min = round((began_ts - began) / 60.0, 1)
    test_min = round((ended - began_ts) / 60.0, 1)
    row = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(began)),
        "worktree": top.name,
        "branch": git("-C", str(top), "branch", "--show-current").strip(),
        "sha": git("-C", str(top), "rev-parse", "HEAD").strip(),
        "changed": list(changed),
        "files": [p.test for p in kept],
        "exit": codes,
        "ran": ran,
        "failed": failed_own,
        "failed_on_main_too": failed_main,
        "wait_minutes": wait_min,
        "test_minutes": test_min,
    }
    with (store_dir / "trial.jsonl").open("a", encoding="utf-8") as out:
        _ = out.write(json.dumps(row, ensure_ascii=False) + "\n")
    msg = (
        f"\nЗаписано: {len(kept)} файлов, {ran} тестов, {test_min} мин и ожидание места {wait_min}, "
        + f"упало {len(failed_own)}, ещё {len(failed_main)} падают на этой машине и без правки."
    )
    print(msg, file=sys.stderr)
    return 1 if failed_own or (set(codes.values()) - {0, 1}) else 0


def _git_ok(top: Path, *args: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(top), *args],
        capture_output=True,
        text=True,
        check=False,
    ).returncode == 0


def _changed_since_fork(top: Path, fork: str) -> list[str]:
    return [
        posixpath.normpath(p)
        for p in git("-C", str(top), "diff", "--name-only", "--no-renames", fork).splitlines()
        if p.strip()
    ]


def _incremental_changed(top: Path, base: str, fork: str) -> tuple[str, list[str]]:
    """Narrow diff to post-push work + merge conflict resolutions when HEAD merges upstream after origin/<branch>."""
    branch = git("-C", str(top), "branch", "--show-current").strip()
    remote_ref = f"origin/{branch}"
    if (
        branch
        and _git_ok(top, "rev-parse", "--verify", "-q", f"{remote_ref}^{{commit}}")
        and _git_ok(top, "merge-base", "--is-ancestor", remote_ref, "HEAD")
    ):
        merges = git("-C", str(top), "rev-list", "--merges", f"{remote_ref}..HEAD").strip()
        if merges:
            own_commits = git(
                "-C", str(top), "log", "--no-merges", "--name-only", "--pretty=format:",
                f"{remote_ref}..HEAD", "--not", base,
            ).splitlines()
            conflict_files = git(
                "-C", str(top), "log", "--merges", "--cc", "--name-only", "--pretty=format:",
                f"{remote_ref}..HEAD",
            ).splitlines()
            working_tree = git("-C", str(top), "diff", "--name-only", "--no-renames", "HEAD").splitlines()
            combined = sorted({
                posixpath.normpath(p)
                for p in (*own_commits, *conflict_files, *working_tree)
                if p.strip() and (top / posixpath.normpath(p)).exists()
            })
            return remote_ref, combined
    return fork, _changed_since_fork(top, fork)


def _parse_cli(argv: Sequence[str] | None) -> CliArgs:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = ap.add_argument("--base", default="origin/main")
    _ = ap.add_argument("--minutes", type=float, default=10.0)
    _ = ap.add_argument("--run", action="store_true", help="run selected tests through pytest_gate and record the result")
    _ = ap.add_argument("--full", action="store_true", help="force full fork..HEAD diff instead of incremental merge diff")
    _ = ap.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    _ = ap.add_argument("_gate_passthrough", nargs="*", help=argparse.SUPPRESS)
    ns = ap.parse_args(argv)
    base_val: object = getattr(ns, "base", "origin/main")
    min_val: object = getattr(ns, "minutes", 10.0)
    run_val: object = getattr(ns, "run", False)
    full_val: object = getattr(ns, "full", False)
    inside_val: object = getattr(ns, "inside", None)
    return CliArgs(
        base=base_val if isinstance(base_val, str) else "origin/main",
        minutes=float(min_val) if isinstance(min_val, (int, float)) else 10.0,
        run=bool(run_val),
        inside=inside_val if isinstance(inside_val, Path) else None,
        full=bool(full_val),
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_cli(argv)
    if args.inside is not None:
        return run_parts(args.inside)
    top = Path(git("rev-parse", "--show-toplevel").strip())
    store_dir = cache_dir(top)
    fork = git("-C", str(top), "merge-base", args.base, "HEAD").strip()
    if args.full:
        diff_base, changed = fork, _changed_since_fork(top, fork)
    else:
        diff_base, changed = _incremental_changed(top, args.base, fork)
    if not changed:
        label = diff_base if diff_base != fork else args.base
        print(f"Нет правок относительно {label}.")
        return 0
    has_paramiko = find_spec("paramiko") is not None
    edited = {
        p: (top / p).read_text(encoding="utf-8", errors="replace")
        for p in changed
        if is_runtime_file(p) and (top / p).is_file() and starts_here(p, has_paramiko=has_paramiko)
    }
    blobs = {
        p: b
        for p, b in tree_runtime(top, "HEAD").items()
        if (top / p).exists() and starts_here(p, has_paramiko=has_paramiko)
    }
    sources = read_sources(top, store_dir, blobs, edited)
    failures = _parse_failure_map(_load_json(store_dir / "failures.json"))
    seconds = _parse_float_map(_load_json(store_dir / "seconds.json"))
    diffs = diff_tokens_by_file(top, diff_base, changed)
    changed_tests, aff = file_affinities(changed, sources, failures, diffs, seconds, has_paramiko=has_paramiko)
    kept = select_tests(changed_tests, aff, seconds, args.minutes * 60.0)
    candidate_total = len({t for tmap in aff.values() for t in tmap} | set(changed_tests))
    for pick in kept:
        print(f"{pick.test}\t{pick.why}")
    total = estimated_wall_seconds(kept)
    summary = (
        f"\n{len(kept)} файлов тестов, около {total / 60.0:.1f} мин; "
        + f"вне бюджета осталось: {max(0, candidate_total - len(kept))}."
    )
    print(summary, file=sys.stderr)
    if kept and args.run:
        return run_and_record(top, store_dir, kept, changed)
    if kept:
        print("Прогнать и записать: та же команда с --run", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
