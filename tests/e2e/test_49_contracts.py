"""Contracts of the US government from Bronze to Gold (ADR-0153), on answers recorded from USAspending.gov."""

from __future__ import annotations

import pytest

PARAMS = {"years": 2, "end_year": 2025}


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def contracts(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/contracts_medallion/runs", json={"params": PARAMS})["id"])


def test_contracts_join_to_their_place_and_company(users, contracts):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT d.place_name, d.kind, round(f.amount_usd / 1e9, 1) FROM lakehouse.gld_contracts.fct_place_year f "
        "JOIN lakehouse.gld_contracts.dim_place d USING (place_code) "
        "WHERE f.fiscal_year = 2025 ORDER BY 3 DESC LIMIT 1",
    ) == [["Virginia", "state", 120.6]]
    assert sql(
        a,
        "SELECT d.company, round(sum(f.amount_usd) / 1e9, 1) FROM lakehouse.gld_contracts.fct_company_year f "
        "JOIN lakehouse.gld_contracts.dim_company d USING (uei) WHERE f.fiscal_year = 2025 GROUP BY 1 "
        "ORDER BY 2 DESC LIMIT 1",
    ) == [["LOCKHEED MARTIN", 68.7]]


def test_the_ready_made_dashboard_shows_them(users, contracts, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/government-contracts", json={"name": f"Contracts {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Fiscal year"]]["rows"] == [["FY 2025"]] and results[ids["Contracts (bn $)"]]["rows"] == [
        [779.0]
    ]
    assert results[ids["Contracts by state (bn $)"]]["rows"][0] == ["VA", 120.6]
    assert results[ids["Work done abroad (million $)"]]["rows"][0][0] == "JPN"


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"years": 0}, {"end_year": 2007}):
        assert users["engineer"].post("/pipelines/contracts_medallion/runs", json={"params": bad}).status_code == 422
