"""Large economies and their forecasts from Bronze to Gold (ADR-0159), on answers recorded from the OECD."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def economies(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/economies_medallion/runs", json={"params": {}})["id"])


def test_countries_have_a_region_and_a_forecast(users, economies):
    rows = sql(
        users["analyst"],
        "SELECT e.economy, e.region, o.is_forecast, round(o.gdp_growth_pct, 1) "
        "FROM lakehouse.gld_economies.fct_outlook_year o "
        "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
        "WHERE o.year = 2028 AND o.economy_code IN ('USA', 'JPN') ORDER BY 1",
    )
    assert [r[:3] for r in rows] == [["Japan", "Asia", True], ["United States", "North America", True]]
    assert all(0 < r[3] < 5 for r in rows)


def test_the_ready_made_dashboard_shows_them(users, economies, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/economic-outlook", json={"name": f"Economic outlook {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Inflation, USA (%)"]]["rows"] == [[3.7]]
    assert len(results[ids["Inflation now (% in a year)"]]["rows"]) >= 40
