"""US businesses and jobs (ADR-0210): Bronze to Gold on real rows of the source for 2015, 2022 and 2023."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def businesses(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/businesses_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_what_a_county_is_known_for(users, businesses):
    a = users["analyst"]
    assert _ask(
        a,
        "SELECT f.county, d.sector, f.industry FROM lakehouse.gld_business.fct_county_industry_year f "
        "JOIN lakehouse.gld_business.dim_industry d USING (industry_code) "
        "WHERE f.year = 2023 AND f.employees > 5000 ORDER BY f.times_usa_share DESC LIMIT 1",
    ) == [["Whitfield, Georgia", "Manufacturing", "Textile Furnishings Mills"]]
    assert _ask(a, "SELECT sum(employees) FROM lakehouse.gld_business.fct_usa_sector_year WHERE year = 2023") == [
        [139831742]
    ]


def test_the_tables_say_what_they_hold(users, businesses):
    table = str(users["analyst"].ok("GET", "/catalog/tables/gld_business/fct_county_industry_year"))
    assert "Census Bureau" in table and "known for" in table and "self-employed" in table


def test_the_ready_made_dashboard_shows_it(users, businesses, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-jobs", json={"name": f"Jobs {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
