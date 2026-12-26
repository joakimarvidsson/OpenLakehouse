"""The budget of the US government from Bronze to Gold (ADR-0150), on rows recorded from the US Treasury."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def budget(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/budget_medallion/runs", json={"params": {}})["id"])


def test_an_amount_joins_to_its_line(users, budget):
    assert sql(
        users["analyst"],
        "SELECT d.line, d.line_group, round(f.last_12m_usd / 1e9) FROM lakehouse.gld_budget.fct_budget_month f "
        "JOIN lakehouse.gld_budget.dim_budget_line d USING (line_key) "
        "WHERE f.month_end = DATE '2026-11-30' AND d.side = 'Spending' ORDER BY 3 DESC LIMIT 1",
    ) == [["Social Security", "Pensions and support", 1684.0]]


def test_the_ready_made_dashboard_shows_the_deficit(users, budget, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/government-budget", json={"name": f"Budget {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    widgets = {w["title"]: w for w in board["widgets"]}
    assert results[widgets["Spending in 12 months (trillion dollars)"]["id"]]["rows"] == [[7.51]]
    assert results[widgets["Cash in the account (billion dollars)"]["id"]]["rows"] == [[873.0]]
