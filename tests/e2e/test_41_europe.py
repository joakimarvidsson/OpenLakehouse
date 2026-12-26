"""European economies from Bronze to Gold (ADR-0132), on Eurostat's own answers that were recorded."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def europe(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/europe_medallion/runs", json={"params": {}})["id"])


def test_the_figures_join_to_their_country(users, europe):
    assert sql(
        users["analyst"],
        "SELECT c.country_name, c.euro_since, f.inflation_pct, f.unemployment_pct, f.bond_yield_pct "
        "FROM lakehouse.gld_europe.fct_country_month f JOIN lakehouse.gld_europe.dim_country c USING (country_code) "
        "WHERE f.month = DATE '2026-10-01' AND c.iso2 IN ('GR', 'SE') ORDER BY 1",
    ) == [["Greece", 2001, 5.7, 7.7, 4.41], ["Sweden", None, 0.6, 8.2, 3.17]]


def test_the_same_edition_is_not_stored_again(users, europe):
    count = "SELECT count(*) FROM lakehouse.brz_europe.values_raw"
    before = sql(users["engineer"], count)
    eng = users["engineer"]
    eng.assert_succeeded(eng.ok("POST", "/pipelines/europe_medallion/runs", json={"params": {}})["id"])
    assert sql(eng, count) == before


def test_the_ready_made_dashboard_shows_them(users, europe, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/european-economies", json={"name": f"European economies {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Unemployment in the euro area (%)"]]["rows"] == [[6.6]]
    assert len(results[ids["Inflation by EU country now (% in a year)"]]["rows"]) == 27
