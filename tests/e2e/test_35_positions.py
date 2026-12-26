"""Positions in US futures markets from Bronze to Gold (ADR-0120), on real reports of the CFTC that were recorded."""

from __future__ import annotations

import pytest

PARAMS = {"weeks": 104, "end_date": "2026-12-21"}
FACT, DIM = "lakehouse.gld_positions.fct_market_report", "lakehouse.gld_positions.dim_market"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def positions(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/positions_medallion/runs", json={"params": PARAMS})["id"])


def test_reports_join_to_a_market(users, positions):
    found = sql(
        users["analyst"],
        f"SELECT market_name, commodity_group, count(*), sum(noncommercial_net + commercial_net + small_net) "
        f"FROM {FACT} JOIN {DIM} USING (market_code) WHERE NOT is_consolidated GROUP BY 1, 2 ORDER BY 1",
    )
    assert found == [
        ["CORN", "AGRICULTURE", 104, 0],
        ["GOLD", "NATURAL RESOURCES", 104, 0],
        ["WTI-PHYSICAL", "NATURAL RESOURCES", 104, 0],
    ]


def test_the_ready_made_dashboard_shows_it(users, positions, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/futures-positions", json={"name": f"Positions {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Markets in the newest report"]]["rows"] == [[4]]
    assert results[ids["Newest report"]]["rows"] == [["2026-12-21"]]


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"weeks": 0}, {"end_date": "soon"}):
        assert users["engineer"].post("/pipelines/positions_medallion/runs", json={"params": bad}).status_code == 422
