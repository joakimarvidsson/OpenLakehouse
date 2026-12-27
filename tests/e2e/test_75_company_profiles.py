"""US company profiles (ADR-0198): Gold of the SEC pipelines in one row for each company, on recorded rows."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def profiles(users) -> dict:
    eng = users["engineer"]
    recorded = {"quarters": 2, "end_year": 2026}
    params = {
        "filings_medallion": {"years": 2, "end_year": 2025},
        "trading_medallion": recorded,
        "insiders_medallion": recorded,
    }
    runs = [eng.ok("POST", f"/pipelines/{p}/runs", json={"params": v})["id"] for p, v in params.items()]
    for run in runs:
        eng.assert_succeeded(run)
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/company_profiles/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_company_has_figures_of_several_pipelines_in_one_row(users, profiles):
    rows = _ask(
        users["analyst"],
        "SELECT p.company, d.state, round(p.net_margin_pct), p.insiders_net_usd < 0 "
        "FROM lakehouse.gld_companies.fct_company_profile p "
        "JOIN lakehouse.gld_filings.dim_company d USING (company_id) "
        "WHERE p.insiders_net_usd IS NOT NULL ORDER BY 3 DESC LIMIT 1",
    )
    assert rows == [["NVIDIA CORP", "California", 56.0, True]]


def test_a_company_has_a_rank_and_others_that_are_like_it(users, profiles):
    a = users["analyst"]
    assert _ask(
        a,
        "SELECT company, rank_of_all, companies FROM lakehouse.gld_companies.fct_company_figure "
        "WHERE figure = 'revenue_usd' ORDER BY rank_of_all LIMIT 1",
    ) == [["Walmart Inc.", 1, 13]]
    rows = _ask(
        a,
        "SELECT count(DISTINCT s.company_id), max(s.place_in_list), min(s.figures) "
        "FROM lakehouse.gld_companies.fct_similar_company s "
        "JOIN lakehouse.gld_filings.dim_company d ON d.company_id = s.similar_company",
    )
    assert rows[0][:2] == [13, 10] and rows[0][2] >= 6


def test_the_ready_made_dashboard_shows_them(users, profiles, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/company-profiles", json={"name": f"Companies {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    for title in ("Large companies with good figures (0 to 100)", "What the figures are"):
        assert results[ids[title]]["rows"], title
