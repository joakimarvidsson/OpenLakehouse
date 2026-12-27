"""What countries owe from Bronze to Gold (ADR-0168), on rows of the Bank for International Settlements."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def credit(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/credit_medallion/runs", json={"params": {}})["id"])


def test_a_ranking_of_countries(users, credit):
    q = (
        "SELECT d.country_name, f.households_pct_gdp FROM lakehouse.gld_credit.fct_country_quarter f "
        "JOIN lakehouse.gld_credit.dim_country d USING (country_code) "
        "WHERE NOT d.is_group AND f.quarter_end = '2026-06-30' ORDER BY 2 DESC LIMIT 2"
    )
    assert users["analyst"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"] == [
        ["Switzerland", 125.8],
        ["Australia", 115.2],
    ]


def test_the_ready_made_dashboard_shows_them(users, credit, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/credit", json={"name": f"Credit {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest quarter"]]["rows"] == [["Q2 2026"]]
    assert len(results[ids["Debt of households and companies (% of GDP)"]]["rows"]) == 43
    assert results[ids["Governments that owe the most (% of GDP)"]]["rows"][0] == ["Japan", 191.7]
