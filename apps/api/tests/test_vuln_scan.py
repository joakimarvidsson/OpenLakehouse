"""Vulnerability scanning policy (ADR-0037): scripts/vuln_scan.py and scripts/vuln-exceptions.json."""

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load():
    spec = importlib.util.spec_from_file_location("vuln_scan", ROOT / "scripts/vuln_scan.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["vuln_scan"] = mod
    spec.loader.exec_module(mod)
    return mod


vs = _load()

ORJSON = {"id": "PYSEC-1", "scope": "python", "package": "orjson", "reason": "r", "review_by": "2099-01-01"}


def _pip(name, version, vid, fixes, aliases=()):
    return {"dependencies": [{"name": name, "version": version, "vulns": [
        {"id": vid, "fix_versions": list(fixes), "aliases": list(aliases), "description": ""}]}]}  # fmt: skip


def test_committed_exceptions_are_valid_and_current():
    entries = vs.load_exceptions()
    assert vs.expired(entries, dt.date.today()) == []


def test_python_vulnerability_with_a_fix_fails():
    failures, _ = vs.evaluate_pip_audit(_pip("filelock", "4.1.0", "CVE-2026-1", ["4.2.1"]), [])
    assert failures == ["filelock 4.1.0 CVE-2026-1: fixed in 4.2.1"]


def test_python_vulnerability_without_a_fix_is_only_reported():
    failures, notes = vs.evaluate_pip_audit(_pip("orjson", "3.13.0", "PYSEC-1", []), [])
    assert failures == [] and "no fixed version" in notes[0]


def test_exception_matches_by_id_or_alias_and_package():
    rep = _pip("orjson", "3.13.0", "GHSA-x", ["3.14.0"], aliases=["PYSEC-1"])
    assert vs.evaluate_pip_audit(rep, [ORJSON])[0] == []
    other = _pip("filelock", "4.1.0", "PYSEC-1", ["4.2.1"])
    assert vs.evaluate_pip_audit(other, [ORJSON])[0] != []


def test_expired_exception_fails():
    old = dict(ORJSON, review_by="2026-01-01")
    assert vs.expired([old], dt.date(2026, 6, 1)) and not vs.expired([ORJSON], dt.date(2026, 6, 1))


def test_malformed_exceptions_are_refused(tmp_path):
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"exceptions": [{"id": "X", "scope": "python", "package": "a"}]}))
    with pytest.raises(ValueError, match="lacks"):
        vs.load_exceptions(p)
    p.write_text(json.dumps({"exceptions": [dict(ORJSON, scope="docker")]}))
    with pytest.raises(ValueError, match="scope"):
        vs.load_exceptions(p)


def test_npm_high_with_fix_fails_low_or_unfixable_reported():
    rep = {"vulnerabilities": {
        "react-router": {"severity": "high", "range": "8.0.0 - 8.5.0", "fixAvailable": True,
                         "via": [{"source": 1, "url": "https://github.com/advisories/GHSA-2rq8-3rm6-2w8f"}]},
        "foo": {"severity": "moderate", "range": "*", "fixAvailable": True, "via": []},
        "bar": {"severity": "critical", "range": "*", "fixAvailable": False, "via": ["baz"]},
    }}  # fmt: skip
    failures, notes = vs.evaluate_npm_audit(rep, [])
    assert len(failures) == 1 and failures[0].startswith("react-router")
    assert len(notes) == 2
    exc = {"id": "GHSA-2rq8-3rm6-2w8f", "scope": "npm", "package": "react-router", "reason": "r",
           "review_by": "2099-01-01"}  # fmt: skip
    assert vs.evaluate_npm_audit(rep, [exc])[0] == []


def _grype(sev, state, name="openssl", vid="CVE-2026-9"):
    return {"matches": [{
        "vulnerability": {"id": vid, "severity": sev,
                          "fix": {"state": state, "versions": ["3.0.9"] if state == "fixed" else []}},
        "relatedVulnerabilities": [],
        "artifact": {"name": name, "version": "3.0.1", "type": "deb"},
    }]}  # fmt: skip


def test_image_policy():
    assert vs.evaluate_grype("api", _grype("High", "fixed"), [])[0] == [
        "api: openssl 3.0.1 (deb) CVE-2026-9 [high]: fixed in 3.0.9"
    ]
    assert vs.evaluate_grype("api", _grype("Critical", "not-fixed"), [])[0] == []
    assert vs.evaluate_grype("api", _grype("Medium", "fixed"), []) == ([], [])
    exc = {"id": "CVE-2026-9", "scope": "image", "package": "openssl", "image": "web", "reason": "r",
           "review_by": "2099-01-01"}  # fmt: skip
    assert vs.evaluate_grype("web", _grype("High", "fixed"), [exc])[0] == []
    assert vs.evaluate_grype("api", _grype("High", "fixed"), [exc])[0] != []  # bound to the web image


def test_grype_is_pinned_with_a_checksum():
    assert vs.GRYPE_VERSION.count(".") == 2 and len(vs.GRYPE_SHA256["amd64"]) == 64
    assert vs.PIP_AUDIT.startswith("pip-audit==")


def test_ci_and_release_run_the_scans():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = [s.get("run", "") for job in ci["jobs"].values() for s in job["steps"]]
    assert any("vuln_scan.py deps" in s for s in steps)
    assert any("vuln_scan.py images" in s for s in steps)
    rel = (ROOT / ".github/workflows/release.yml").read_text()
    assert rel.index("vuln_scan.py images") < rel.index("--push")
