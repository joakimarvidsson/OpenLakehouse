"""Refugees and asylum (ADR-0217): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def refugees(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/refugees_medallion/runs", json={"params": {}})["id"])


def test_both_tables_have_the_same_people(users, refugees):
    sql = (
        "SELECT (SELECT sum(people_fled) FROM lakehouse.gld_refugees.fct_origin_asylum WHERE origin_code = 'SYR') = "
        "(SELECT sum(fled_from) FROM lakehouse.gld_refugees.fct_country_year WHERE country = 'Syria')"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [[True]]


def test_the_tables_name_the_source_and_its_terms(users, refugees):
    for table in ("fct_origin_asylum", "fct_country_year"):
        text = str(users["analyst"].ok("GET", f"/catalog/tables/gld_refugees/{table}"))
        assert "UNHCR" in text and "CC BY 4.0" in text and "unhcr.org/terms-use-datasets" in text


def test_the_ready_made_dashboard_shows_it(users, refugees, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/refugees", json={"name": f"Refugees {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
