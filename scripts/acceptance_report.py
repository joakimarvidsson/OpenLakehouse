#!/usr/bin/env python3
"""Turn the results of ``scripts/acceptance.sh`` into one page that is attached to a release (ADR-0093).

    python3 scripts/acceptance_report.py reports --version 1.9.0 --commit <sha> --profile full > acceptance-report.md

Fails when a stage is missing, has no tests or has a failed one, so that a release never carries a report of a run that
did not pass. Standard library only.
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - reads the test results of this repository's own run
from pathlib import Path

STAGES = {
    "acc-e2e": "End to end and security, on a fresh deployment",
    "acc-browser": "Web app in a browser",
    "acc-fingerprint": "Data recorded before the restart",
    "acc-restart": "Data is the same after a restart",
    "acc-restore": "Data is the same in a restored backup",
}


def read(path: Path) -> list[tuple[str, str, str, float]]:
    """(module, test, outcome, seconds) of each test; the detail of a skipped one is in its outcome."""
    out = []
    for case in ET.parse(path).getroot().iter("testcase"):  # noqa: S314
        outcome = "passed"
        for child in case:
            if child.tag in ("failure", "error"):
                outcome = "failed"
            elif child.tag == "skipped":
                outcome = f"skipped: {child.get('message') or 'no reason given'}"
        module = (case.get("classname") or "").rsplit(".", 1)[-1]
        out.append((module, case.get("name") or "", outcome, float(case.get("time") or 0)))
    return out


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def report(folder: Path, version: str, commit: str, profile: str, run_url: str = "") -> str:
    stages = {}
    for key, title in STAGES.items():
        path = folder / f"{key}-junit.xml"
        if not path.is_file():
            raise ValueError(f"{path.name} is missing: the acceptance run did not finish")
        stages[key] = (title, read(path))
        if not stages[key][1]:
            raise ValueError(f"{path.name} has no tests")
    failed = [f"{m}::{n}" for _, cases in stages.values() for m, n, o, _ in cases if o == "failed"]
    if failed:
        raise ValueError(f"failed tests: {', '.join(failed)}")
    lines = [
        f"# Acceptance report for OpenLakehouse {version}",
        "",
        f"Commit `{commit}`, {profile} profile, tested before anything of this release was published."
        + (f" [Log of the run]({run_url})." if run_url else ""),
        "",
        "| Stage | Passed | Skipped | Time |",
        "|---|---:|---:|---:|",
    ]
    for title, cases in stages.values():
        passed = sum(o == "passed" for *_, o, _ in cases)
        seconds = round(sum(c[3] for c in cases))
        lines.append(f"| {title} | {passed} | {len(cases) - passed} | {seconds // 60} min {seconds % 60} s |")
    skipped = [c for _, cases in stages.values() for c in cases if c[2] != "passed"]
    if skipped:
        lines += ["", "## Skipped", "", "| Test | Reason |", "|---|---|"]
        lines += [f"| `{m}::{_cell(n)}` | {_cell(o.removeprefix('skipped: '))} |" for m, n, o, _ in skipped]
    for key in ("acc-e2e", "acc-browser"):
        title, cases = stages[key]
        lines += ["", f"## {title}", "", "| Test | Result |", "|---|---|"]
        lines += [f"| `{m}::{_cell(n)}` | {o.split(':')[0]} |" for m, n, o, _ in cases]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--version", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--profile", default="lite")
    ap.add_argument("--run-url", default="")
    a = ap.parse_args()
    try:
        sys.stdout.write(report(a.folder, a.version, a.commit, a.profile, a.run_url))
    except (ValueError, ET.ParseError) as e:
        print(f"acceptance report: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
