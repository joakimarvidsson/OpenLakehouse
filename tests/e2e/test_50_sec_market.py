"""What large investors hold and how US stocks are traded, from Bronze to Gold (ADR-0154, ADR-0155), on rows recorded
from the SEC. They have other numbers of securities, because those in the reports are not free to copy."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def market(users) -> None:
    eng = users["engineer"]
    params = {
        "holders_medallion": {"quarters": 2, "end_year": 2026},
        "trading_medallion": {"quarters": 2, "end_year": 2026},
        "insiders_medallion": {"quarters": 2, "end_year": 2026},
        "offerings_medallion": {"quarters": 2, "end_year": 2026},
    }
    runs = [eng.ok("POST", f"/pipelines/{p}/runs", json={"params": v})["id"] for p, v in params.items()]
    for run in runs:
        eng.assert_succeeded(run)


def test_an_investor_has_a_place_and_its_purchases(users, market):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT city, state, region, country_code FROM lakehouse.gld_holders.dim_manager "
        "WHERE name ILIKE 'berkshire hathaway%'",
    ) == [["Omaha", "Nebraska", "Midwest", "USA"]]
    ((largest, share, change),) = sql(
        a,
        "SELECT s.issuer, f.share_of_portfolio_pct, f.change FROM lakehouse.gld_holders.fct_holding f "
        "JOIN lakehouse.gld_holders.dim_manager m USING (manager_id) "
        "JOIN lakehouse.gld_holders.dim_security s USING (security_id) "
        "WHERE m.name ILIKE 'berkshire hathaway%' ORDER BY f.period_end DESC, f.value_usd DESC LIMIT 1",
    )
    assert largest and share > 5 and change in ("More", "Same", "Less")


def test_a_stock_has_its_company_and_its_months(users, market):
    rows = sql(
        users["analyst"],
        "SELECT s.name, s.kind, f.shares_traded_per_day FROM lakehouse.gld_trading.fct_security_month f "
        "JOIN lakehouse.gld_trading.dim_security s USING (ticker) WHERE f.ticker = 'NVDA' ORDER BY f.month_end",
    )
    assert len(rows) == 6
    assert {(name, kind) for name, kind, _ in rows} == {("NVIDIA CORP", "Stock")}
    assert all(1e7 < shares < 1e9 for *_, shares in rows)


def test_a_trade_of_an_insider_has_the_person_and_the_value(users, market):
    """ADR-0195."""
    rows = sql(
        users["analyst"],
        "SELECT f.company, f.role, f.kind, f.shares * f.price_usd - f.value_usd, c.name "
        "FROM lakehouse.gld_insiders.fct_trade f JOIN lakehouse.gld_insiders.dim_company c USING (company_id) "
        "JOIN lakehouse.gld_insiders.dim_insider i USING (insider_id) "
        "WHERE f.ticker = 'NVDA' AND f.kind = 'Sold' AND f.value_usd > 0",
    )
    assert rows and {(company, kind) for company, _, kind, *_ in rows} == {(rows[0][4], "Sold")}
    assert {role for _, role, *_ in rows} <= {"Officer", "Director"} and all(abs(r[3]) < 0.01 for r in rows)


def test_a_private_offering_counts_only_its_new_money(users, market):
    """ADR-0196."""
    rows = sql(
        users["analyst"],
        "SELECT o.notices, o.raised_usd, max(n.sold_usd), sum(n.raised_usd), any_value(i.sector) "
        "FROM lakehouse.gld_offerings.fct_offering o JOIN lakehouse.gld_offerings.fct_notice n USING (offering_id) "
        "JOIN lakehouse.gld_offerings.dim_industry i ON i.industry = o.industry "
        "WHERE NOT o.is_doubtful AND o.notices > 1 AND o.raised_usd IS NOT NULL GROUP BY o.offering_id, 1, 2",
    )
    assert rows
    for _, raised, most, added, sector in rows:
        assert raised == pytest.approx(added) and raised <= most * 1.000001 and sector


@pytest.mark.parametrize("template", ["fund-holdings", "insider-trades", "private-offerings", "stock-trading"])
def test_the_ready_made_dashboards_show_them(users, market, suffix, template):
    eng = users["engineer"]
    board = eng.ok("POST", f"/dashboard-templates/{template}", json={"name": f"{template} {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    # The recorded rows have fewer investors than the tables of what most of them bought need.
    empty = {w["title"] for w in board["widgets"] if not results[w["id"]]["rows"]}
    assert empty <= {
        "Most investors bought",
        "Most investors sold",
        "Where most insiders bought, last 3 months",
        "Stocks with much more trading than a month before",
    }


def test_wrong_parameters_are_refused_before_a_run(users):
    for name, bad in (
        ("holders", {"quarters": 0}),
        ("holders", {"end_year": 2012}),
        ("trading", {"end_year": 2011}),
        ("insiders", {"end_year": 2005}),
        ("offerings", {"end_year": 2007}),
    ):
        assert users["engineer"].post(f"/pipelines/{name}_medallion/runs", json={"params": bad}).status_code == 422
