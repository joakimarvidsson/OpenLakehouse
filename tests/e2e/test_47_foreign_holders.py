"""Foreign holders of American securities from Bronze to Gold (ADR-0146), on files recorded from the US Treasury."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def holders(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/foreign_holdings_medallion/runs", json={"params": {}})["id"])


def test_a_holding_joins_to_its_country(users, holders):
    assert sql(
        users["analyst"],
        "SELECT d.country_name, d.region, round(f.treasuries_usd / 1e9, 1) "
        "FROM lakehouse.gld_foreign_holdings.fct_country_month f "
        "JOIN lakehouse.gld_foreign_holdings.dim_country d USING (country_code) "
        "WHERE f.month_end = DATE '2026-10-31' AND NOT d.is_group ORDER BY 3 DESC LIMIT 1",
    ) == [["Japan", "Asia", 1094.0]]


def test_the_ready_made_dashboard_shows_them(users, holders, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/foreign-holders", json={"name": f"Foreign holders {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    widgets = {w["title"]: w for w in board["widgets"]}
    assert results[widgets["US debt held abroad (bn $)"]["id"]]["rows"] == [[9326.0]]
    on_map = {r[0] for r in results[widgets["US government debt held (bn $)"]["id"]]["rows"]}
    assert {"JPN", "GBR", "CHN"} <= on_map and "WLD" not in on_map
