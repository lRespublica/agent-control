#!/usr/bin/env python3
"""Secret shapes, defined once: the pre-commit hook and the collector both use them.

As a hook (core.hooksPath=hooks): refuses staged files whose path or added text looks like a secret.
"""

from __future__ import annotations

import re
import subprocess
import sys

BAD_PATH = re.compile(
    r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx|keystore)|id_(rsa|ed25519|ecdsa)(\.pub)?|"
    r".*cookies?(\.[a-z]+)?|credentials(\.[a-z]+)?|.*(secret|token)s?\.(json|ya?ml|toml|txt|env)|"
    r"\.netrc|\.npmrc|\.pypirc)$",
    re.I,
)
BAD_VALUE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,}|"
    r"AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?i:bearer\s+[A-Za-z0-9._~+/=-]{20,})|"
    r"(?m:^\s*(export\s+)?[A-Z0-9_]*(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|COOKIE)[A-Z0-9_]*=[^\s]{8,})|"
    r"(?i:(password|passwd|secret|token|api[_-]?key|cookie)\w*[\"']?\s*[:=]\s*[\"'][^\s\"']{8,}[\"']))"
)


def hits(text: str) -> list[str]:
    return [m.group(0)[:12] + "…" for m in BAD_VALUE.finditer(text)]


def main() -> int:
    names = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
                           capture_output=True, text=True, check=True).stdout.split()
    bad: list[str] = [f"{n}: имя похоже на файл с секретом" for n in names if BAD_PATH.search(n)]
    for n in names:
        added = subprocess.run(["git", "diff", "--cached", "-U0", "--", n],
                               capture_output=True, text=True, check=True).stdout
        lines = "\n".join(l[1:] for l in added.splitlines() if l.startswith("+") and not l.startswith("+++"))
        bad += [f"{n}: похоже на секрет: {h}" for h in hits(lines)]
    if bad:
        print("ОТКАЗ коммита:\n  " + "\n  ".join(bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
