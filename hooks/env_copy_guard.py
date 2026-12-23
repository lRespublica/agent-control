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
LEADS = frozenset({"sudo", "doas", "env", "command", "nice", "nohup", "time", "timeout", "exec", "rtk", "proxy", "xvfb-run",
                   "do", "then", "else", "if", "while", "until", "!", "{"})   # stand before the program a command runs
LEAD_VALUED = frozenset({"-u", "--unset"})   # env -u NAME, sudo -u USER
OPENING = re.compile(r"^(?:[A-Za-z_]\w*=)?\$?\(+")   # «(», «$(» and «out=$(» before a command
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=.*", re.DOTALL)
DURATION = re.compile(r"[\d.]+[smhd]?")
SHELL_COMMAND = re.compile(r"-[a-z]*c")   # -c, -lc
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
RUNS_INPUT = SHELLS | {"source", ".", "eval", "ssh"}
SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "|&", ";;"})
WRITES = frozenset({">", ">>", "&>", "&>>", ">|"})
DUPS = frozenset({">&", "<&", "<", "<<", "<<<"})
DB_KEY = "POSTGRES_DB"   # the template's shared database: a worktree's copy renames it
RENAMES_DB = re.compile(rf"s(?P<d>[^\w\s])\^?{DB_KEY}=(?:(?!(?P=d)).)*(?P=d){DB_KEY}=(?:(?!(?P=d)).)+(?P=d)")
# What the shell reads as one piece: quotes, an escape, arithmetic, a comment, a here-string, a heredoc's start, a line end.
PIECE = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|\(\([^\n]*?\)\)|(?P<comment>(?<![^\s;&|])\#[^\n]*)|<<<"""
                   r"""|<<(?P<tabs>-?)[ \t]*(?P<end>(?:'[^'\n]*'|"[^"\n]*"|\\.|[^\s;&|<>()'"\\])+)|(?P<line>\n)""", re.DOTALL)
TEMPLATE = ".env.example"
EXAMPLE = f"sed 's/^{DB_KEY}=.*/{DB_KEY}=wt_my_branch/' ../other-worktree/webapp/.env > webapp/.env"
REASON = ("webapp/.env не копируют как есть — у копии должна быть своя база. Адрес и пароль можно взять из другой "
          f"рабочей копии, но имя базы замени: {EXAMPLE} (или из webapp/{TEMPLATE})")


def _runs_heredoc(line: str) -> bool:
    """Whether a heredoc of this line is run as commands: such a program anywhere in its pipeline, or a pipeline cut by the line end."""
    return any("<<" in p and (p.rstrip().endswith("|") or any(
        w.rsplit("/", 1)[-1] in RUNS_INPUT for w in re.split(r"""[\s|()<>'"]+""", p)))
        for p in re.split(r"&&|\|\||;|(?<![<>])&(?!>)", line))


def _one_line(command: str) -> str:
    """The command with line ends as «;», without comments and heredoc text; a heredoc that is run stays."""
    # ponytail: a heredoc inside "$(…)" whose text holds a double quote is still read as commands
    out: list[str] = []
    closings: list[re.Pattern[str]] = []   # of the heredocs started on this line, in order
    pos = line_start = 0   # line_start: where this line begins in out
    while m := PIECE.search(command, pos):
        out.append(command[pos:m.start()])
        pos = m.end()
        if m["line"]:
            if not _runs_heredoc("".join(out[line_start:])):
                for closing in closings:
                    end = closing.search(command, pos)
                    pos = end.end() if end else pos   # never closed: read on as commands
            out.append(" ; ")
            closings, line_start = [], len(out)
        elif m["end"]:
            word = re.escape(re.sub(r"""['"\\]""", "", m["end"]))
            closings.append(re.compile(rf"^{r'\t*' if m['tabs'] else ''}{word}(?:\n|\Z)", re.MULTILINE))
            out.append(m[0])
        elif not m["comment"] and m[0] != "\\\n":   # an escaped line end joins the lines
            out.append(m[0])
    return "".join([*out, command[pos:]])


def shell_tokens(command: str) -> list[str]:
    command = _one_line(command)
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    lex.whitespace_split = True
    lex.commenters = ""   # comments are already out
    try:
        return list(lex)
    except ValueError:   # unbalanced quotes: Bash refuses it anyway; read it word by word
        return command.split()


def commands_of(tokens: Sequence[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for t in tokens:
        if t in SEPARATORS:
            out.append([])
        else:
            out[-1].append(t)
    return [c for c in out if c]


def program_of(words: Sequence[str]) -> list[str]:
    """The command from its program on: without assignments, wrappers with their options, shell words and brackets."""
    out = list(words)
    while out:
        out[0] = OPENING.sub("", out[0])
        first = out[0]
        if first.startswith("-"):
            out = out[2 if first in LEAD_VALUED else 1:]
        elif not first or first.rsplit("/", 1)[-1] in LEADS or ASSIGNMENT.fullmatch(first) or DURATION.fullmatch(first):
            out = out[1:]
        else:
            break
    return [*out[:-1], out[-1].rstrip(")")] if out else out


def shell_script(words: Sequence[str]) -> str | None:
    """The text a «bash -c» runs, or None."""
    if not words or words[0].rsplit("/", 1)[-1] not in SHELLS:
        return None
    return next((text for option, text in zip(words, words[1:]) if SHELL_COMMAND.fullmatch(option)), None)


def _is_env(path: str, in_webapp: bool) -> bool:
    return bool(ENV.search(path)) or (in_webapp and path in {".env", "./.env"})


def _is_template(path: str) -> bool:
    return path.endswith(TEMPLATE)


def _is_webapp_dir(path: str, in_webapp: bool) -> bool:
    return bool(WEBAPP_DIR.search(path)) or (in_webapp and path in {".", "./"})


def refusal(command: str, cwd: str = "") -> str | None:
    """The reason to refuse, or None. Pure: reads only the command text and the folder it runs in."""
    in_webapp = bool(WEBAPP_DIR.search(cwd))
    for cmd in commands_of(shell_tokens(command)):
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
        words = program_of(words)
        targets = [t.rstrip(")") for t in targets]
        verb = words[0].rsplit("/", 1)[-1] if words else ""
        args = [w for w in words[1:] if not w.startswith("-")]
        if verb == "cd":
            in_webapp = bool(args) and bool(WEBAPP_DIR.search(args[0]))
            continue
        if script := shell_script(words):
            inner = refusal(script, "webapp" if in_webapp else "")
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
