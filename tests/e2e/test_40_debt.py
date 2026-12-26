"""The US national debt from Bronze to Gold (ADR-0127), on the Treasury's own rows that were recorded."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def debt(users) -> dict:
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/debt_medallion/runs", json={"params": {"from_year": 2024}})
    return eng.assert_succeeded(run["id"])


def test_the_debt_joins_to_its_securities(users, debt):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT d.security, f.share_pct, f.avg_rate_pct FROM lakehouse.gld_debt.fct_security_month f "
        "JOIN lakehouse.gld_debt.dim_security d USING (security_key) "
        "WHERE f.month_end = DATE '2026-11-30' ORDER BY f.total_usd DESC LIMIT 2",
    ) == [["Notes", 40.141, 3.451], ["Government Account Series", 19.975, 3.633]]
    assert sql(
        a, "SELECT total_usd, change_1y_pct FROM lakehouse.gld_debt.fct_debt_day WHERE record_date = DATE '2026-12-23'"
    ) == [[40833934536082.87, 6.41]]


def test_the_interest_is_what_the_treasury_paid(users, debt):  # ADR-0131
    assert sql(
        users["analyst"],
        "SELECT fiscal_year, round(interest_12m_usd / 1e9, 1), interest_12m_usd = fiscal_year_to_date_usd "
        "FROM lakehouse.gld_debt.fct_interest_month WHERE month_end = DATE '2026-09-30'",
    ) == [[2026, 1360.4, True]]


def test_an_auction_has_its_yield_and_buyers(users, debt):  # ADR-0147
    assert sql(
        users["analyst"],
        "SELECT d.security, a.term, a.yield_pct, a.bid_to_cover, a.indirect_share_pct "
        "FROM lakehouse.gld_debt.fct_auction a JOIN lakehouse.gld_debt.dim_security d USING (security_key) "
        "WHERE a.cusip = '912797WR4' AND a.auction_date = DATE '2026-12-24'",
    ) == [["Bills", "4-Week", 4.237, 2.89, 67.38]]


def test_the_ready_made_dashboard_shows_it(users, debt, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/national-debt", json={"name": f"National debt {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Debt (trillion dollars)"]]["rows"] == [[40.83]]
    assert results[ids["What the interest of twelve months cost (billion dollars)"]]["rows"][-3][1] == 1360.4


def test_wrong_parameters_are_refused_before_a_run(users):
    wrong = {"params": {"from_year": 1900}}
    assert users["engineer"].post("/pipelines/debt_medallion/runs", json=wrong).status_code == 422


def test_the_list_of_real_data_knows_that_it_is_loaded(users, debt):  # ADR-0128
    sources = {s["pipeline"]: s for s in users["viewer"].ok("GET", "/pipelines/sources")}
    got = sources["debt_medallion"]
    assert (got["state"], got["dashboard_template"], got["blocked"]) == ("loaded", "national-debt", None)
    assert got["loaded_at"] and sources["numerai_medallion"]["terms"] == "https://numer.ai/terms"


def test_a_schedule_keeps_the_source_up_to_date(users, debt, suffix):  # ADR-0129
    def source() -> dict:
        return {s["pipeline"]: s for s in users["viewer"].ok("GET", "/pipelines/sources")}["debt_medallion"]

    plan = source()["refresh"]
    assert plan["cron"] == "0 22 * * 1-5"
    made = users["engineer"].ok(
        "POST", "/schedules", json={"pipeline": "debt_medallion", **plan, "name": f"Debt {suffix}"}
    )
    try:
        got = source()["schedule"]
        assert got["id"] == made["id"] and got["enabled"] and got["next_run_at"]
    finally:
        assert users["engineer"].delete(f"/schedules/{made['id']}").status_code == 204
    assert source()["schedule"] is None
