"""The acceptance report of a release (ADR-0093): scripts/acceptance_report.py."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/acceptance_report.py"
STAGES = ("acc-e2e", "acc-browser", "acc-fingerprint", "acc-restart", "acc-restore")
CASE = '<testcase classname="tests.e2e.test_01_slice" name="test_health" time="61.2"{}'


def _write(folder, stage, *cases):
    (folder / f"{stage}-junit.xml").write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")


@pytest.fixture
def reports(tmp_path):
    for s in STAGES:
        _write(tmp_path, s, CASE.format(" />"))
    return tmp_path


def _run(folder):
    args = [
        sys.executable,
        "-I",
        str(SCRIPT),
        str(folder),
        "--version",
        "1.9.0",
        "--commit",
        "abc",
        "--profile",
        "full",
    ]
    return subprocess.run(args, capture_output=True, text=True)  # noqa: S603


def test_a_passed_run_gives_a_report_that_names_what_was_skipped(reports):
    skipped = CASE.format('><skipped message="needs a | GPU" /></testcase>').replace("test_health", "test_gpu")
    _write(reports, "acc-e2e", CASE.format(" />"), skipped)
    r = _run(reports)
    assert r.returncode == 0, r.stderr
    assert "OpenLakehouse 1.9.0" in r.stdout and "Commit `abc`, full profile" in r.stdout
    assert "| End to end and security, on a fresh deployment | 1 | 1 | 2 min 2 s |" in r.stdout
    assert "| `test_01_slice::test_gpu` | needs a \\| GPU |" in r.stdout
    assert "| `test_01_slice::test_health` | passed |" in r.stdout


@pytest.mark.parametrize("problem", ["failure", "error", "missing", "empty"])
def test_no_report_for_a_run_that_did_not_pass(reports, problem):
    if problem == "missing":
        (reports / "acc-restore-junit.xml").unlink()
    elif problem == "empty":
        _write(reports, "acc-restore")
    else:
        _write(reports, "acc-restore", CASE.format(f"><{problem} /></testcase>"))
    r = _run(reports)
    assert r.returncode == 1 and r.stdout == "" and "acceptance report: " in r.stderr
