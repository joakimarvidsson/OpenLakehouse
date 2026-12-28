"""Who owns the wealth of the USA (ADR-0244): Bronze to Gold on recorded files of the Federal Reserve."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def wealth(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/wealth_medallion/runs", json={"params": {}})["id"])


def test_the_groups_of_a_grouping_own_everything_together(users, wealth):
    sql = (
        "SELECT f.grouping, round(sum(share_of_net_worth_pct), 1) FROM lakehouse.gld_wealth.fct_group f "
        "JOIN lakehouse.gld_wealth.dim_group g USING (group_code) WHERE NOT is_combined GROUP BY 1 ORDER BY 1"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [[g, 100.0] for g in ("age", "education", "generation", "income", "race", "wealth")]


def test_an_archive_that_did_not_change_is_not_read_again(users, wealth):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/wealth_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, wealth, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/wealth", json={"name": f"Wealth {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
