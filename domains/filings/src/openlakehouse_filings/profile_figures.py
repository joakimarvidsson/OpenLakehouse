"""The figures of a company profile: where each comes from, and the SQL that works it out (ADR-0198).

Each query gives ``company_id``, ``year`` and ``value``. Tables stand in it by the names of ``TABLES``."""

from __future__ import annotations

from typing import NamedTuple

LEAST = 1_000_000  # USD. A share of less says nothing: many a young company sells nearly nothing, and some own nothing.
MOST = 1_000_000_000_000  # USD. No company earned, lost or spent as much in a year: the report has the wrong unit.
NEEDED = "gld_filings.fct_company_year"
COMPANIES = "gld_filings.dim_company"
TABLES = {
    "years": NEEDED,
    "companies": COMPANIES,
    "events": "gld_filings.fct_company_event",
    "event_kinds": "gld_filings.dim_event",
    "securities": "gld_trading.dim_security",
    "security_months": "gld_trading.fct_security_month",
    "insider_months": "gld_insiders.fct_company_month",
}
_WHO = "who = 'Directors and officers'"


class Figure(NamedTuple):
    figure: str  # also the name of its column in the profile
    title: str
    topic: str
    unit: str
    better: str  # "high", "low" or "" where neither is
    tables: tuple[str, ...]  # The first has the values.
    query: str
    pipeline: str


def _year(figure: str, title: str, topic: str, unit: str, better: str, value: str, where: str = "TRUE") -> Figure:
    query = f"SELECT company_id, calendar_year AS year, {value} AS value FROM years WHERE {where}"  # noqa: S608
    return Figure(figure, title, topic, unit, better, ("years",), query, "filings_medallion")


def _of_revenue(figure: str, title: str, topic: str, better: str, amount: str) -> Figure:
    share = f"100.0 * {amount} / revenue"
    return _year(figure, title, topic, "% of revenue", better, share, f"revenue >= {LEAST} AND abs({amount}) < {MOST}")


FIGURES = (
    _year("revenue_usd", "Sales of the year", "size", "USD", "", "revenue"),
    _year("assets_usd", "What the company owns", "size", "USD", "", "assets"),
    # A loan or a takeover can double the sales of a very small company, so both years have to have some.
    _year(
        "revenue_growth_pct",
        "Sales compared with the year before",
        "growth",
        "%",
        "high",
        "100.0 * revenue_growth",
        f"revenue >= 0 AND revenue / nullif(1 + revenue_growth, 0) >= {LEAST}",
    ),
    _of_revenue("net_margin_pct", "Profit after everything", "profit", "high", "net_income"),
    _of_revenue("operating_margin_pct", "Profit before interest and taxes", "profit", "high", "operating_income"),
    _year(
        "return_on_equity_pct",
        "Profit compared with what belongs to the shareholders",
        "profit",
        "% of equity",
        "high",
        "100.0 * net_income / equity",
        f"equity >= {LEAST} AND abs(net_income) < {MOST}",
    ),
    _of_revenue("free_cash_flow_pct", "Cash left after equipment and buildings", "money", "high", "free_cash_flow"),
    _of_revenue("research_pct", "Spent on research and development", "spending", "", "research_and_development"),
    _of_revenue(
        "paid_to_owners_pct",
        "Dividends and shares bought back",
        "money",
        "",
        # Empty where neither is reported
        "coalesce(dividends_paid + share_buybacks, dividends_paid, share_buybacks)",
    ),
    _year(
        "equity_pct",
        "Share of all that the company owns that belongs to the shareholders. Low: many debts",
        "money",
        "% of assets",
        "",
        "100.0 * equity / assets",
        # Nobody can own more of it than there is.
        f"assets >= {LEAST} AND equity <= assets",
    ),
    Figure(
        "trading_change_1y_pct",
        "Shares traded for each day in the newest month compared with a year before",
        "trading",
        "%",
        "",
        ("security_months", "securities"),
        # A company can have several shares: the one that is traded most
        "SELECT company_id, year(month_end) AS year, max_by(change_1y_pct, shares_traded) AS value "
        "FROM security_months JOIN securities USING (ticker) WHERE kind = 'Stock' AND company_id IS NOT NULL "
        "AND month_end = (SELECT max(month_end) FROM security_months) GROUP BY ALL",
        "trading_medallion",
    ),
    Figure(
        "insiders_net_usd",
        "Shares that directors and officers bought less those that they sold at the market in the last 12 months",
        "insiders",
        "USD",
        "",
        ("insider_months",),
        "SELECT company_id, (SELECT year(max(month_end)) FROM insider_months) AS year, sum(net_usd) AS value "  # noqa: S608
        f"FROM insider_months WHERE {_WHO} "
        "AND month_end > (SELECT max(month_end) FROM insider_months) - INTERVAL 12 MONTH GROUP BY 1",
        "insiders_medallion",
    ),
    Figure(
        "bad_news_1y",
        "Reports of bad news to the SEC in the last 12 months, such as a write-off or figures that were wrong. "
        "Only for companies whose filings were loaded",
        "events",
        "reports",
        "low",
        ("events", "event_kinds", "companies"),
        # A company whose filings are loaded and that reported none has zero.
        "WITH last AS (SELECT max(filed_on) AS day FROM events), "
        "bad AS (SELECT company_id, count(DISTINCT accession) AS reports "
        "FROM events JOIN event_kinds USING (item_code), last "
        "WHERE is_warning AND NOT is_correction AND filed_on > day - INTERVAL 12 MONTH GROUP BY 1) "
        "SELECT company_id, year(day) AS year, coalesce(reports, 0) AS value "
        "FROM companies LEFT JOIN bad USING (company_id), last WHERE filings_since <= day - INTERVAL 12 MONTH",
        "filings_medallion",
    ),
)

# The newest year in which about as many companies have a figure as in the best of the last years, with the figure of a
# year before, and the rank among all companies and those of the same industry.
RANKED_SQL = """
WITH known AS (
    SELECT q.company_id, q.year, q.value::DOUBLE AS value FROM ({query}) q JOIN companies USING (company_id)
    WHERE value IS NOT NULL AND isfinite(value::DOUBLE)
),
sizes AS (SELECT year, count(*) AS companies FROM known GROUP BY 1),
newest AS (
    SELECT max(year) AS year FROM sizes
    WHERE companies >= 0.8 * (SELECT max(companies) FROM sizes WHERE year > (SELECT max(year) - 3 FROM sizes))
)
SELECT k.company_id, '{figure}' AS figure, k.year, k.value, b.value AS value_1y_before,
       rank() OVER (ORDER BY k.value DESC)::INT AS rank_of_all, count(*) OVER ()::INT AS companies,
       round(100 * percent_rank() OVER (ORDER BY k.value), 1) AS percentile,
       CASE WHEN c.industry IS NOT NULL THEN rank() OVER (PARTITION BY c.industry ORDER BY k.value DESC) END::INT
           AS rank_in_industry,
       CASE WHEN c.industry IS NOT NULL THEN count(*) OVER (PARTITION BY c.industry) END::INT AS companies_in_industry
FROM known k JOIN newest USING (year) JOIN companies c USING (company_id)
LEFT JOIN known b ON b.company_id = k.company_id AND b.year = k.year - 1"""
