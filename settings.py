"""Where this install keeps its records and what it calls things: one file, parsed once, unknown keys refused.

$CONTROL_HOME/settings.toml (CONTROL_HOME defaults to ~/.config/control); every key is optional. A CONTROL_<KEY>
environment variable overrides the file (tests use them). Paths not given live in state_dir, which defaults to CONTROL_HOME.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from typing import Final, Literal, get_args
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType


class SettingsError(Exception):
    pass


HOME = Path(os.environ.get("CONTROL_HOME") or Path.home() / ".config/control").expanduser()
FILE = HOME / "settings.toml"

# key → (environment override, default file name in state_dir or None for no default)
_PATHS: dict[str, tuple[str, str | None]] = {
    "state_dir": ("CONTROL_STATE_DIR", None),
    "state": ("CONTROL_STATE", "state.json"),
    "usage_log": ("CONTROL_USAGE_LOG", "usage-log.jsonl"),
    "hamster_dir": ("CONTROL_HAMSTER_DIR", "hamster"),
    "published_dir": ("CONTROL_PUBLISHED_DIR", ".published"),
    "tracker": ("CONTROL_TRACKER", "estimates-tracker.md"),
    "questions": ("CONTROL_QUESTIONS", "QUESTIONS.md"),
    "digest": ("CONTROL_DIGEST", "DECISIONS.md"),
    "chronicle": ("CONTROL_CHRONICLE", "CHRONICLE.md"),
    "evidence_dir": ("CONTROL_EVIDENCE_DIR", "evidence"),
    "dispatcher_log": ("CONTROL_DISPATCHER_LOG", None),
    "product_repo": ("CONTROL_REPO", None),
    "memory_index": ("CONTROL_MEMORY_INDEX", None),
    "vm_tool": ("CONTROL_VM_TOOL", None),
    "compacted_at": ("CONTROL_COMPACTED_AT", None),
}
DEFAULT_USAGE_CMD: Final = 'claude -p "/usage" --output-format json'

_TEXTS: dict[str, tuple[str, str]] = {
    "dispatcher_name": ("CONTROL_DISPATCHER_NAME", "dispatcher"),
    "session_prefix": ("CONTROL_SESSION_PREFIX", ""),
    "gh": ("CONTROL_GH", "gh"),
    "pr_watch": ("CONTROL_PR_WATCH", "tooling/scripts/pr_watch.py"),
    "junit_prefix": ("CONTROL_JUNIT_PREFIX", "test-results-"),
    "usage_cmd": ("CONTROL_USAGE_CMD", DEFAULT_USAGE_CMD),
}
_OPTIONAL_TEXTS: dict[str, str] = {"publish_url": "CONTROL_PUBLISH_URL", "key_budget_cmd": "CONTROL_KEY_BUDGET_CMD"}
_LISTS = {"stand_vms", "gated"}
_INTS: dict[str, str] = {"limit_cap": "CONTROL_LIMIT_CAP"}   # optional whole percents, 1..100
_TABLES = {"features", "model_factors"}
LimitCounter = Literal["Fable", "all models", "Gemini Models", "Claude and GPT models"]
LIMIT_COUNTERS: Final[tuple[LimitCounter, ...]] = get_args(LimitCounter)   # the weekly counter the cap is compared with
_CHOICES: dict[str, tuple[str, LimitCounter]] = {"limit_counter": ("CONTROL_LIMIT_COUNTER", "all models")}   # key → (env, default)


@dataclass(frozen=True)
class Settings:
    state_dir: Path
    state: Path
    usage_log: Path
    hamster_dir: Path
    published_dir: Path
    tracker: Path
    questions: Path
    digest: Path
    chronicle: Path
    evidence_dir: Path            # the evidence check's saved runs and journal
    dispatcher_log: Path | None   # the dispatcher session's transcript; ctl.py dispatcher-log adds more
    product_repo: Path | None     # the product repository whose pull requests `seen` and `red` read; None: current folder
    memory_index: Path | None     # the dispatcher's memory index, named in the handover
    dispatcher_name: str          # the dispatcher session's title: how a newer transcript of it is recognised
    session_prefix: str           # stripped from session names on the page
    vm_tool: Path | None          # prints the VM list as JSON (`<tool> list --json`); None: the stand is never seen free
    compacted_at: Path | None     # the dispatcher's after-compaction hook writes the time here; None or missing: no gate
    gh: str
    pr_watch: str
    junit_prefix: str             # CI artifacts holding JUnit results start with this
    usage_cmd: str                # shell command printing the usage counter (Claude Code /usage or agy usage --json)
    publish_url: str | None       # where the hourly round publishes the page copy; None: it only exports
    key_budget_cmd: str | None    # shell command printing the model provider's key reply (JSON); the key stays out of this tool
    stand_vms: frozenset[str]     # the shared test machines: what «stand_free» waits for
    features: Mapping[str, str]   # product features reports are written on: key → name the owner reads; «other» always
    gated: frozenset[str]         # features whose work is marked merged only after the owner approved a report on it
    limit_cap: int | None         # the owner's cap on the weekly limit, %: the limit watcher and the tick's stop order read it
    limit_counter: LimitCounter   # which weekly counter the cap is compared with
    model_factors: Mapping[str, float]   # model name part → how much faster than the baseline it spends the common limit


def parse(raw: dict[str, object], env: dict[str, str]) -> Settings:
    """The file's table plus the environment, into Settings; anything unknown or mistyped is refused."""
    if unknown := set(raw) - set(_PATHS) - set(_TEXTS) - set(_OPTIONAL_TEXTS) - _LISTS - _TABLES - set(_INTS) - set(_CHOICES):
        raise SettingsError(f"{FILE}: незнакомые ключи {sorted(unknown)}; допустимы {sorted({*_PATHS, *_TEXTS, *_OPTIONAL_TEXTS, *_LISTS, *_TABLES, *_INTS, *_CHOICES})}")

    def text(k: str, var: str) -> str | None:
        v = env.get(var, raw.get(k))
        if v is not None and (not isinstance(v, str) or not v):
            raise SettingsError(f"{FILE}: {k} — непустая строка, получено {v!r}")
        return v

    base = Path(text("state_dir", "CONTROL_STATE_DIR") or HOME).expanduser()
    paths: dict[str, Path | None] = {}
    for k, (var, name) in _PATHS.items():
        v = text(k, var)
        paths[k] = Path(v).expanduser() if v else (base / name if name else None)
    def names(k: str) -> list[str]:
        v = raw.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise SettingsError(f"{FILE}: {k} — список непустых строк, получено {v!r}")
        return [str(x) for x in v]

    feats = raw.get("features", {})
    if not isinstance(feats, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in feats.items()):
        raise SettingsError(f"{FILE}: features — таблица ключ = «название», получено {feats!r}")
    features = {**{str(k): str(v) for k, v in feats.items()}, "other": "Другое"}
    if bad := set(names("gated")) - set(features):
        raise SettingsError(f"{FILE}: gated называет функции, которых нет в features: {sorted(bad)}")
    mf = raw.get("model_factors", {})
    if not isinstance(mf, dict) or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in mf.values()):
        raise SettingsError(f"{FILE}: model_factors — таблица модель = число больше нуля, получено {mf!r}")

    def percent(k: str) -> int | None:
        v = env.get(_INTS[k], raw.get(k))
        if isinstance(v, str) and v.isdigit():
            v = int(v)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 100):
            raise SettingsError(f"{FILE}: {k} — целое от 1 до 100, получено {v!r}")
        return v

    def counter() -> LimitCounter:
        var, default = _CHOICES["limit_counter"]
        v = env.get(var, raw.get("limit_counter", default))
        for c in LIMIT_COUNTERS:
            if v == c:
                return c
        raise SettingsError(f"{FILE}: limit_counter — одно из {list(LIMIT_COUNTERS)}, получено {v!r}")

    def path(k: str) -> Path:
        p = paths[k]
        assert p is not None, k   # every key with a default file name has a path
        return p

    def word(k: str) -> str:
        var, default = _TEXTS[k]
        return text(k, var) or default

    return Settings(state_dir=base, state=path("state"), usage_log=path("usage_log"), hamster_dir=path("hamster_dir"),
                    published_dir=path("published_dir"), tracker=path("tracker"), questions=path("questions"),
                    digest=path("digest"), chronicle=path("chronicle"), evidence_dir=path("evidence_dir"), dispatcher_log=paths["dispatcher_log"],
                    product_repo=paths["product_repo"], memory_index=paths["memory_index"], vm_tool=paths["vm_tool"], compacted_at=paths["compacted_at"],
                    dispatcher_name=word("dispatcher_name"), session_prefix=word("session_prefix"), gh=word("gh"),
                    pr_watch=word("pr_watch"), junit_prefix=word("junit_prefix"), usage_cmd=word("usage_cmd"),
                    publish_url=text("publish_url", _OPTIONAL_TEXTS["publish_url"]),
                    key_budget_cmd=text("key_budget_cmd", _OPTIONAL_TEXTS["key_budget_cmd"]), stand_vms=frozenset(names("stand_vms")), features=MappingProxyType(features),
                    gated=frozenset(names("gated")), model_factors=MappingProxyType({str(k): float(v) for k, v in mf.items()}),
                    limit_cap=percent("limit_cap"), limit_counter=counter())


def load() -> Settings:
    try:
        raw = tomllib.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{FILE}: {e}") from e
    return parse(raw, dict(os.environ))


S = load()
