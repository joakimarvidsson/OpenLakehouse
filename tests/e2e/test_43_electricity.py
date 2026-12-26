"""Electricity of the world from Bronze to Gold (ADR-0135), on Ember's own rows that were recorded."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def electricity(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/electricity_medallion/runs", json={"params": {}})["id"])


def test_the_facts_join_to_their_country_and_source(users, electricity):
    assert sql(
        users["analyst"],
        "SELECT c.country_name, s.source_group, round(sum(f.generation_twh), 1) "
        "FROM lakehouse.gld_electricity.fct_source_year f JOIN lakehouse.gld_electricity.dim_country c "
        "USING (country_code) JOIN lakehouse.gld_electricity.dim_source s USING (source_key) "
        "WHERE f.year = 2025 AND c.country_code = 'SWE' GROUP BY 1, 2 ORDER BY 3 DESC",
    ) == [["Sweden", "Renewable", 121.5], ["Sweden", "Nuclear", 46.7], ["Sweden", "Fossil", 2.1]]


def test_the_ready_made_dashboard_shows_them(users, electricity, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/electricity", json={"name": f"Electricity {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Clean electricity (% renewable or nuclear)"]]["rows"] == [[42.48]]
    shares = results[ids["Clean electricity by country (%, the newest of three years)"]]["rows"]
    assert len(shares) == 8 and "WLD" not in {r[0] for r in shares}
