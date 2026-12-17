#!/usr/bin/env python3
"""PreToolUse hook (Bash): a */webapp/.env is made only by sed that gives it its own POSTGRES_DB.

17 Dec: a session copied webapp/.env out of another session's worktree, so it ran on that worktree's database.
Exit 2 with the reason on stderr refuses the command; an unreadable event passes (the hook never breaks Bash).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Sequence

ENV = re.compile(r"(^|/)webapp/\.env$")
WEBAPP_DIR = re.compile(r"(^|/)webapp/?$")
COPIERS = frozenset({"cp", "install", "rsync", "mv", "ln", "scp"})
WRAPPERS = frozenset({"sudo", "doas", "env", "command", "nice", "nohup", "time", "exec"})
SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "|&", ";;"})
WRITES = frozenset({">", ">>", "&>", "&>>", ">|"})
DUPS = frozenset({">&", "<&", "<", "<<", "<<<"})
DB_KEY = "POSTGRES_DB"   # the template's shared database: a worktree's copy renames it
RENAMES_DB = re.compile(rf"s(?P<d>[^\w\s])\^?{DB_KEY}=(?:(?!(?P=d)).)*(?P=d){DB_KEY}=(?:(?!(?P=d)).)+(?P=d)")
TEMPLATE = ".env.example"
EXAMPLE = f"sed 's/^{DB_KEY}=.*/{DB_KEY}=wt_my_branch/' ../other-worktree/webapp/.env > webapp/.env"
REASON = ("webapp/.env не копируют как есть — у копии должна быть своя база. Адрес и пароль можно взять из другой "
          f"рабочей копии, но имя базы замени: {EXAMPLE} (или из webapp/{TEMPLATE})")


def _tokens(command: str) -> list[str]:
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:   # unbalanced quotes: Bash refuses it anyway; read it word by word
        return command.split()


def _commands(tokens: Sequence[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for t in tokens:
        if t in SEPARATORS:
            out.append([])
        else:
            out[-1].append(t)
    return [c for c in out if c]


def _is_env(path: str, in_webapp: bool) -> bool:
    return bool(ENV.search(path)) or (in_webapp and path in {".env", "./.env"})


def _is_template(path: str) -> bool:
    return path.endswith(TEMPLATE)


def _is_webapp_dir(path: str, in_webapp: bool) -> bool:
    return bool(WEBAPP_DIR.search(path)) or (in_webapp and path in {".", "./"})


def refusal(command: str, cwd: str = "") -> str | None:
    """The reason to refuse, or None. Pure: reads only the command text and the folder it runs in."""
    in_webapp = bool(WEBAPP_DIR.search(cwd))
    for cmd in _commands(_tokens(command)):
        words: list[str] = []
        targets: list[str] = []
        i = 0
        while i < len(cmd):
            t = cmd[i]
            if t in WRITES or t in DUPS:
                if t in WRITES and i + 1 < len(cmd):
                    targets.append(cmd[i + 1])
                if words and words[-1].isdigit():   # 2> file: the fd number is not an argument
                    words.pop()
                i += 2
                continue
            words.append(t)
            i += 1
        while words and (words[0] in WRAPPERS or re.fullmatch(r"[A-Za-z_]\w*=.*", words[0])
                         or (words[0].startswith("-") and len(words) > 1)):
            words.pop(0)
        verb = words[0].rsplit("/", 1)[-1] if words else ""
        args = [w for w in words[1:] if not w.startswith("-")]
        if verb == "cd":
            in_webapp = bool(args) and bool(WEBAPP_DIR.search(args[0]))
            continue
        if verb in SHELLS and "-c" in words and args:
            inner = refusal(args[0], "webapp" if in_webapp else "")
            if inner:
                return inner
        if any(_is_env(t, in_webapp) for t in targets) and not (
                verb == "sed" and any(RENAMES_DB.search(w) for w in args)
                and any(_is_template(w) or _is_env(w, in_webapp) for w in args)
                and not {os.path.normpath(w) for w in args} & {os.path.normpath(t) for t in targets}):   # > empties it first
            return REASON
        if verb in COPIERS and args:
            dest, sources = args[-1], args[:-1]
            if _is_env(dest, in_webapp) or (_is_webapp_dir(dest, in_webapp)
                                            and any(s.rsplit("/", 1)[-1] == ".env" for s in sources)):
                return REASON
        if verb == "tee" and any(_is_env(a, in_webapp) for a in args):
            return REASON
        if verb == "dd" and any(a.startswith("of=") and _is_env(a[3:], in_webapp) for a in args):
            return REASON
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        command = event["tool_input"]["command"]
        cwd = event.get("cwd", "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0
    if not isinstance(command, str) or not isinstance(cwd, str):
        return 0
    reason = refusal(command, cwd)
    if reason is None:
        return 0
    print(reason, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
