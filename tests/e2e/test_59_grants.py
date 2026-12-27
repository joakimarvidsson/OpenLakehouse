"""Grants of the US government from Bronze to Gold (ADR-0166), on answers recorded from USAspending.gov."""

from __future__ import annotations

import pytest

PARAMS = {"years": 2, "end_year": 2025}


@pytest.fixture(scope="module")
def grants(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/grants_medallion/runs", json={"params": PARAMS})["id"])


def test_a_state_joins_its_grants(users, grants):
    q = (
        "SELECT d.place_name, round(f.amount_usd / 1e9, 1), round(f.medicaid_usd / 1e9, 1) "
        "FROM lakehouse.gld_grants.fct_place_year f JOIN lakehouse.gld_grants.dim_place d USING (place_code) "
        "WHERE f.fiscal_year = 2025 ORDER BY 2 DESC LIMIT 1"
    )
    assert users["analyst"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"] == [
        ["California", 171.8, 107.8]
    ]


def test_the_ready_made_dashboard_shows_them(users, grants, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/government-grants", json={"name": f"Grants {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Fiscal year"]]["rows"] == [["FY 2025"]]
    assert results[ids["Medicaid (% of all)"]]["rows"] == [[53.5]]
    assert results[ids["Grants without Medicaid, $ for each person"]]["rows"][0][0] == "AK"
