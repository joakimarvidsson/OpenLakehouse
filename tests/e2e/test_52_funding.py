"""Hedge funds and funding markets from Bronze to Gold (ADR-0158), on series recorded from the US Office of Financial
Research."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def funding(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/funding_medallion/runs", json={"params": {}})["id"])


def test_strategies_add_up_to_all_hedge_funds(users, funding):
    rows = sql(
        users["analyst"],
        "SELECT s.strategy_key = 'all' AS together, sum(f.net_assets_usd) / 1e9 "
        "FROM lakehouse.gld_funding.fct_strategy_quarter f "
        "JOIN lakehouse.gld_funding.dim_strategy s USING (strategy_key) "
        "WHERE f.quarter_end = DATE '2026-09-30' GROUP BY 1 ORDER BY 1",
    )
    assert rows == [[False, 5573.0], [True, 5573.0]]


def test_the_ready_made_dashboard_shows_them(users, funding, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/hedge-funds", json={"name": f"Hedge funds {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values()), results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Hedge funds: newest quarter"]]["rows"] == [["30 Sep 2026"]]
    assert results[ids["Repo rate, overnight (%)"]]["rows"] == [[4.21]]


def test_stress_in_the_markets(users, suffix):  # ADR-0259
    eng = users["engineer"]
    eng.assert_succeeded(eng.ok("POST", "/pipelines/market_stress_medallion/runs", json={"params": {}})["id"])
    worst = "SELECT day::VARCHAR, stress FROM lakehouse.gld_funding.fct_market_stress_day WHERE stress_rank = 1"
    assert sql(users["analyst"], worst) == [["2008-10-10", 29.32]]
    board = eng.ok("POST", "/dashboard-templates/market-stress", json={"name": f"Stress {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values()), results
