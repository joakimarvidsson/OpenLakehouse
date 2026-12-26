"""Interest rates from Bronze to Gold (ADR-0123, ADR-0126), on recorded answers of the US Treasury and the ECB."""

from __future__ import annotations

import pytest

CURVE = "lakehouse.gld_yields.fct_curve_day"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def yields(users) -> dict:
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/yields_medallion/runs", json={"params": {"from_year": 2024}})
    return eng.assert_succeeded(run["id"])


def test_rates_join_to_their_maturity_and_give_the_curve(users, yields):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT maturity, rate_pct FROM lakehouse.gld_yields.fct_rate_day "
        "JOIN lakehouse.gld_yields.dim_maturity USING (maturity_key) "
        "WHERE rate_date = DATE '2024-07-01' AND maturity_key IN ('nominal_2y', 'nominal_10y') ORDER BY months",
    ) == [["2 years", 4.77], ["10 years", 4.48]]
    assert sql(a, f"SELECT is_inverted, spread_10y_2y_bp FROM {CURVE} WHERE rate_date = DATE '2024-07-01'") == [
        [True, -29.0]
    ]


def test_the_euro_area_is_next_to_the_us(users, yields):
    assert sql(
        users["analyst"],
        "SELECT d.area, d.kind, c.spread_us_euro_10y_bp, f.rate_pct FROM lakehouse.gld_yields.fct_rate_day f "
        f"JOIN lakehouse.gld_yields.dim_maturity d USING (maturity_key) JOIN {CURVE} c USING (rate_date) "
        "WHERE f.rate_date = DATE '2026-12-23' AND f.maturity_key = 'euro_aaa_10y'",
    ) == [["Euro area", "Governments rated AAA", 176.1, 3.269]]


def test_the_ready_made_dashboard_shows_them(users, yields, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/interest-rates", json={"name": f"Interest rates {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert len(results[ids["The US curve now and a year ago (% a year)"]]["rows"]) == 14
    assert len(results[ids["Bonds of 10 years in the US and the euro area (% a year)"]]["rows"]) > 700


def test_wrong_parameters_are_refused_before_a_run(users):
    wrong = {"params": {"from_year": 1900}}
    assert users["engineer"].post("/pipelines/yields_medallion/runs", json=wrong).status_code == 422
