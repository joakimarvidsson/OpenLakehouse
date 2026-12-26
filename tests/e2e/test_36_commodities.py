"""Commodity prices from Bronze to Gold (ADR-0121), on real prices of the World Bank that were recorded, and next to the
positions in the futures markets of the same goods (ADR-0120)."""

from __future__ import annotations

import pytest

FACT, DIM = "lakehouse.gld_commodities.fct_commodity_month", "lakehouse.gld_commodities.dim_commodity"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def run(api, pipeline: str, params: dict) -> dict:
    return api.assert_succeeded(api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params})["id"])


@pytest.fixture(scope="module")
def commodities(users) -> dict:
    return run(users["engineer"], "commodities_medallion", {})


def test_prices_join_to_a_commodity(users, commodities):
    a = users["analyst"]
    joined = f"{FACT} JOIN {DIM} USING (commodity)"
    q = f"SELECT commodity_group, count(DISTINCT commodity), count(*) FROM {joined} GROUP BY 1 ORDER BY 1"
    assert sql(a, q) == [
        ["Beverages", 1, 227],
        ["Energy", 2, 454],
        ["Grains", 3, 676],
        ["Metals and minerals", 1, 227],
        ["Precious metals", 1, 227],
    ]
    assert sql(a, "SELECT count(*) FROM lakehouse.slv_commodities.rejects") == [[5]]


def test_prices_and_futures_positions_fit_together(users, commodities):
    run(users["engineer"], "positions_medallion", {"weeks": 104, "end_date": "2026-12-21"})
    found = sql(
        users["analyst"],
        f"""SELECT c.commodity_name, m.market_name, count(*) FROM {FACT} f JOIN {DIM} c USING (commodity)
            JOIN lakehouse.gld_positions.dim_market m ON m.market_code = c.futures_market_code
            JOIN lakehouse.gld_positions.fct_market_report p
              ON p.market_code = m.market_code AND date_trunc('month', p.report_date) = f.month
            WHERE f.month = DATE '2026-09-01' GROUP BY 1, 2 ORDER BY 1""",
    )
    assert found == [["Crude oil, WTI", "WTI-PHYSICAL", 5], ["Gold", "GOLD", 5], ["Maize", "CORN", 5]]


def test_the_ready_made_dashboard_shows_it(users, commodities, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/commodities-overview", json={"name": f"Commodities {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Commodities"]]["rows"] == [[8]] and results[ids["Newest month"]]["rows"] == [["2026-11"]]
