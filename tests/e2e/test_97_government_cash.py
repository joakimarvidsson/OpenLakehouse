"""The daily money of the US government (ADR-0251): Bronze to Gold on 324 recorded days of the US Treasury."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def cash(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/government_cash_medallion/runs", json={"params": {}})["id"])


def test_a_day_as_in_the_statement(users, cash):
    # Line 14 of the statement of December 22, 2026: customs duties of 18,642 million dollars
    assert sql(
        users["analyst"],
        "SELECT i.item, round(f.usd / 1e6) FROM lakehouse.gld_government_cash.fct_item_day f "
        "JOIN lakehouse.gld_government_cash.dim_item i USING (item_id) "
        "WHERE f.day = DATE '2026-12-22' AND f.theme = 'Customs duties'",
    ) == [["DHS - Customs Duties, Taxes, and Fees", 18642.0]]


def test_later_only_the_newest_year_is_loaded(users, cash):
    eng = users["engineer"]
    days = "SELECT count(*), sum(income_usd) FROM lakehouse.gld_government_cash.fct_day"
    before = sql(eng, days)
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/government_cash_medallion/runs", json={"params": {}})["id"])
    rows = {s["name"]: s["rows_out"] for s in again["steps"]}
    ((everything,),) = sql(eng, "SELECT count(*) FROM lakehouse.brz_government_cash.statement_raw")
    assert 0 < rows["ingest"] < everything and sql(eng, days) == before


def test_the_ready_made_dashboard_shows_it(users, cash, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/government-cash", json={"name": f"Cash {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
