"""Security flaws (ADR-0204): Bronze to Gold on recorded records of the NVD, CISA, EPSS and CWE."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def flaws(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/vulnerabilities_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_known_flaw_has_its_maker_and_attacks(users, flaws):
    ((maker, severity, ransomware),) = _ask(
        users["analyst"],
        "SELECT m.name, f.severity, f.is_ransomware FROM lakehouse.gld_vulnerabilities.dim_flaw f "
        "JOIN lakehouse.gld_vulnerabilities.dim_maker m USING (maker) WHERE f.cve_id = 'CVE-2021-44228'",
    )
    assert (maker, severity, ransomware) == ("Apache", "CRITICAL", True)


def test_the_sources_are_credited(users, flaws):
    table = str(users["analyst"].ok("GET", "/catalog/tables/gld_vulnerabilities/dim_flaw"))
    assert "MITRE" in table and "EPSS" in table and "Not endorsed" in table


def test_the_ready_made_dashboard_shows_them(users, flaws, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/security-flaws", json={"name": f"Flaws {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
