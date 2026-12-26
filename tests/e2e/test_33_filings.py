"""Company filings from Bronze to Gold (ADR-0117). The suite asks its own copy of real figures, recorded from
the SEC."""

from __future__ import annotations

import pytest

FACT, DIM = "lakehouse.gld_filings.fct_company_year", "lakehouse.gld_filings.dim_company"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def filings(users) -> dict:
    eng = users["engineer"]
    params = {"years": 2, "end_year": 2025}
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/filings_medallion/runs", json={"params": params})["id"])


def test_years_join_to_a_company_with_its_state(users, filings):
    assert filings["steps"][-1]["rows_out"] == 26
    a = users["analyst"]
    joined = f"{FACT} JOIN {DIM} USING (company_id)"
    assert sql(a, f"SELECT count(*) FROM {FACT}") == sql(a, f"SELECT count(*) FROM {joined}") == [[26]]
    assert sql(
        a,
        f"SELECT ticker, state, region, round(revenue / 1e9) FROM {joined} WHERE calendar_year = 2025 "
        "ORDER BY revenue DESC LIMIT 3",
    ) == [
        ["WMT", "Arkansas", "South", 713.0],
        ["UNH", "Minnesota", "Midwest", 448.0],
        ["AAPL", "California", "West", 416.0],
    ]


def test_quarters_join_to_the_same_companies(users, filings):  # ADR-0130
    a, quarter = users["analyst"], "lakehouse.gld_filings.fct_company_quarter"
    assert sql(
        a,
        f"SELECT calendar_quarter, round(revenue / 1e9, 1), is_calculated FROM {quarter} JOIN {DIM} USING (company_id) "
        "WHERE ticker = 'AAPL' AND calendar_year = 2025 AND calendar_quarter <= 3 ORDER BY 1",
    ) == [[1, 95.4, False], [2, 94.0, False], [3, 102.5, True]]


def test_what_a_company_does_with_its_money(users, filings):  # ADR-0149
    assert sql(
        users["analyst"],
        "SELECT round(capital_expenditure / 1e9), round(dividends_paid / 1e9), round(share_buybacks / 1e9) "
        f"FROM {FACT} JOIN {DIM} USING (company_id) WHERE ticker = 'AAPL' AND calendar_year = 2025",
    ) == [[13.0, 15.0, 91.0]]


def test_what_happened_joins_to_the_company_and_the_event(users, filings):  # ADR-0148
    assert sql(
        users["analyst"],
        "SELECT ticker, CAST(filed_on AS VARCHAR) FROM lakehouse.gld_filings.fct_company_event "
        f"JOIN lakehouse.gld_filings.dim_event USING (item_code) JOIN {DIM} USING (company_id) "
        "WHERE event = 'Serious cybersecurity incident' AND NOT is_correction ORDER BY 1",
    ) == [["MSFT", "2024-01-19"], ["UNH", "2024-02-22"]]


def test_the_ready_made_dashboard_shows_it(users, filings, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/companies-overview", json={"name": f"Companies {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Companies"]]["rows"] == [[13]]
    assert len(results[ids["Quarters of one company (billion USD)"]]["rows"]) == 9


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"years": 0}, {"end_year": 2008}, {"details": -1}):
        assert users["engineer"].post("/pipelines/filings_medallion/runs", json={"params": bad}).status_code == 422
