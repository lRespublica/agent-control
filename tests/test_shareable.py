"""The tool can be handed to another team: settings are strict, and no tracked file carries this host or its people."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import settings  # noqa: E402


def test_settings_default_into_the_state_dir_and_refuse_what_they_do_not_know(tmp_path: Path) -> None:
    s = settings.parse({"state_dir": str(tmp_path), "stand_vms": ["a"]}, {})
    assert (s.state, s.digest, s.dispatcher_log, s.dispatcher_name) == (tmp_path / "state.json", tmp_path / "DECISIONS.md",
                                                                       None, "dispatcher")
    assert s.stand_vms == frozenset({"a"})
    assert settings.parse({}, {"CONTROL_STATE": "/x/s.json"}).state == Path("/x/s.json")   # the environment wins
    for bad in ({"stat_dir": "/x"}, {"stand_vms": "a"}, {"gh": 3}, {"dispatcher_name": ""}):
        with pytest.raises(settings.SettingsError):
            settings.parse(bad, {})


# Shapes that tie a file to one machine; words naming this install's people and projects come from a private list
# outside the repository (~/.config/control/private-words.txt, one per line), so the list itself is never shared.
HOST_SHAPES = re.compile(r"/home/[a-z_][\w-]*|-home-[a-z_]+-|/Users/\w+")   # a home folder, also as a project dir name


PRIVATE = Path(os.environ.get("CONTROL_PRIVATE_WORDS", Path.home() / ".config/control/private-words.txt"))


def lines_matching(rx: re.Pattern[str]) -> list[str]:
    files = subprocess.run(["git", "ls-files"], cwd=HERE, capture_output=True, text=True, check=True).stdout.split()
    return [f"{f}:{n}: {line.strip()[:100]}" for f in files if not f.startswith("fonts/")
            for n, line in enumerate((HERE / f).read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            if rx.search(line)]


def test_no_tracked_file_names_a_home_folder() -> None:
    hits = lines_matching(HOST_SHAPES)
    assert not hits, f"{len(hits)} строк с путями домашней папки:\n" + "\n".join(hits[:40])


def test_no_tracked_file_names_this_installs_people_or_projects() -> None:
    if not PRIVATE.exists():   # visible as a skip with its reason, never a silent pass
        pytest.skip(f"списка нет: {PRIVATE} — слова, которых не должно быть в хранилище, по одному в строке")
    words = [w for w in PRIVATE.read_text(encoding="utf-8").splitlines() if w.strip()]
    hits = lines_matching(re.compile("|".join(map(re.escape, words)), re.I)) if words else []
    assert words, f"список {PRIVATE} пуст"
    assert not hits, f"{len(hits)} строк называют нас:\n" + "\n".join(hits[:40])
