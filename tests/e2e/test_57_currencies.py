"""Currencies of the world from Bronze to Gold (ADR-0164), on rows of the Bank for International Settlements."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def currencies(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/currencies_medallion/runs", json={"params": {}})["id"])


def test_a_ranking_has_each_currency_once(users, currencies):
    rows = sql(
        users["analyst"],
        "SELECT d.currency_name, r.change_1y_pct FROM lakehouse.gld_currencies.fct_currency_month r "
        "JOIN lakehouse.gld_currencies.dim_currency d USING (currency_code) WHERE r.month = '2026-11-01' "
        "ORDER BY 2 NULLS LAST LIMIT 2",
    )
    assert rows == [["Turkish lira", -16.04], ["Romanian leu", -8.93]]


def test_the_ready_made_dashboard_shows_them(users, currencies, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/currencies", json={"name": f"Currencies {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest month"]]["rows"] == [["Nov 2026"]]
    assert len(results[ids["Gained or lost against the US dollar in a year (%)"]]["rows"]) > 130
