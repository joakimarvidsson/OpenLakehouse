"""US house prices from Bronze to Gold (ADR-0143), on rows that were recorded from the FHFA."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def prices(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/house_prices_medallion/runs", json={"params": {}})["id"])


def test_a_price_joins_to_its_place(users, prices):
    assert sql(
        users["analyst"],
        "SELECT d.place_name, d.kind, f.change_1y_pct FROM lakehouse.gld_house_prices.fct_place_quarter f "
        "JOIN lakehouse.gld_house_prices.dim_place d USING (place_code) "
        "WHERE f.quarter_end = DATE '2026-09-30' AND f.place_code = 'USA'",
    ) == [["United States", "country", 2.93]]


def test_the_ready_made_dashboard_shows_them(users, prices, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/house-prices", json={"name": f"House prices {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    widgets = {w["title"]: w for w in board["widgets"]}
    assert results[widgets["United States, since a year ago (%)"]["id"]]["rows"] == [[2.93]]
    states = widgets["House prices since a year ago (%)"]
    assert states["chart"]["places"] == "us_states"
    assert {"CA", "TX", "DC"} <= {r[0] for r in results[states["id"]]["rows"]}
