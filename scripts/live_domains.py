"""Which data sources a change should be tried on (ADR-0197): the domains whose own files changed. Reads the output of
``git diff --unified=0`` and prints ``domains=["weather", ...]`` for the workflow live-data.yml. A new version number in
a domain's pyproject.toml does not count, because every release has it, and each run downloads from more than 30 public
services."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ".github/workflows/live-data.yml"
_FILE = re.compile(r"^diff --git a/.+ b/(.+)$")
_DOMAIN = re.compile(r"^domains/([a-z0-9_]+)/")
_VERSION = re.compile(r'^[+-]version = "[^"]+"$')


def every_domain(root: Path = ROOT) -> list[str]:
    return sorted(p.parent.parent.name for p in root.glob("domains/*/tests/live.py"))


def changed_domains(diff: Iterable[str], known: list[str]) -> list[str]:
    changed, path = set(), ""
    for line in diff:
        line = line.rstrip("\n")
        if m := _FILE.match(line):
            path = m[1]
            if path == WORKFLOW:
                return known
            if (d := _DOMAIN.match(path)) and not path.endswith("/pyproject.toml"):
                changed.add(d[1])
        elif line[:1] in "+-" and not line.startswith(("+++", "---")) and not _VERSION.match(line):
            if line and (d := _DOMAIN.match(path)):
                changed.add(d[1])
    return [d for d in known if d in changed]


if __name__ == "__main__":
    known = every_domain()
    print("domains=" + json.dumps(known if "--all" in sys.argv[1:] else changed_domains(sys.stdin, known)))
