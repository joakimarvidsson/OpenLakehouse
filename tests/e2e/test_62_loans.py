"""US small business loans from Bronze to Gold (ADR-0172), on real loans of the US islands, Vermont and Delaware."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def loans(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/loans_medallion/runs", json={"params": {}})["id"])


def test_loans_that_failed_by_industry(users, loans):
    q = (
        "SELECT sum(f.loans), sum(f.charged_off) FROM lakehouse.gld_loans.fct_industry_year f "
        "JOIN lakehouse.gld_loans.dim_industry i USING (industry_code) WHERE i.sector = 'Hotels and restaurants'"
    )
    ((n, failed),) = users["analyst"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]
    assert int(n) > 200 and 0 < int(failed) < int(n) / 2


def test_the_borrower_is_in_no_table(users, loans):
    q = "SELECT * FROM lakehouse.brz_loans.loans_raw LIMIT 1"
    columns = users["engineer"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["columns"]
    names = " ".join(c if isinstance(c, str) else c["name"] for c in columns)
    assert "lender_name" in names and "borr" not in names.lower()


def test_a_second_run_downloads_nothing(users, loans):
    eng = users["engineer"]
    done = eng.assert_succeeded(eng.ok("POST", "/pipelines/loans_medallion/runs", json={"params": {}})["id"])
    assert "the newest edition is loaded already" in str(done)


def test_the_ready_made_dashboard_shows_them(users, loans, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/small-business-loans", json={"name": f"Loans {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest fiscal year"]]["rows"] == [["FY 2026"]]
    assert len(results[ids["Loans that failed by sector, since 1991 (%)"]]["rows"]) >= 3
