"""Rules and executive orders of the US government (ADR-0193): Bronze to Gold on recorded documents."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def regulations(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/regulations_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_executive_orders_by_president(users, regulations):
    assert _ask(
        users["analyst"],
        "SELECT president, executive_orders FROM lakehouse.gld_regulations.fct_president_year WHERE year = 2025 "
        "ORDER BY 1",
    ) == [["Donald Trump", 225], ["Joseph R. Biden Jr.", 14]]


def test_a_rule_has_its_summary_and_its_department(users, regulations):
    ((title, department, short_name, effective),) = _ask(
        users["analyst"],
        "SELECT f.title, f.department, a.short_name, CAST(f.effective_on AS VARCHAR) "
        "FROM lakehouse.gld_regulations.fct_document f JOIN lakehouse.gld_regulations.dim_agency a "
        "ON a.agency_id = f.department_id WHERE f.document_id = '2026-22296' "
        "AND f.abstract LIKE '%administrative site%'",
    )
    assert (title, department, short_name) == ("Administrative Site Leases", "Agriculture Department", "USDA")
    assert effective == "2026-12-02"


def test_a_second_run_has_the_same_documents(users, regulations):
    eng = users["engineer"]
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/regulations_medallion/runs", json={"params": {}})["id"])
    assert run["steps"][-1]["message"] == regulations["steps"][-1]["message"]


def test_the_ready_made_dashboard_shows_them(users, regulations, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-regulations", json={"name": f"Rules {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
