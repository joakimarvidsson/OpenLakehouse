"""US mortgages (ADR-0257): Bronze to Gold on recorded answers of the HMDA service for 2024 and 2025."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def mortgages(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/mortgages_medallion/runs", json={"params": {}})["id"])


def test_the_largest_lender_and_the_states(users, mortgages):
    def ask(sql: str) -> list:
        return users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]

    rows = ask(
        "SELECT d.lender, f.share_pct FROM lakehouse.gld_mortgages.fct_lender_year f "
        "JOIN lakehouse.gld_mortgages.dim_lender d USING (lei) WHERE f.year = 2025 AND f.lender_rank = 1"
    )
    assert "rocket" in rows[0][0].lower() and rows[0][1] > 5
    assert ask("SELECT year, count(*) FROM lakehouse.gld_mortgages.fct_state_year GROUP BY 1 ORDER BY 1") == [
        [2024, 52],
        [2025, 52],
    ]


def test_years_that_did_not_change_are_not_read_again(users, mortgages):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/mortgages_medallion/runs", json={"params": {}})["id"])
    assert next(s for s in again["steps"] if s["name"] == "ingest")["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, mortgages, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/mortgages", json={"name": f"Mortgages {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
