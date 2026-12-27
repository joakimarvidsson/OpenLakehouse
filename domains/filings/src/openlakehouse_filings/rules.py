"""Pandera data contracts of the filings tables (ADR-0011). Figures that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_ID = pa.Check.str_matches(r"^\d{10}$")

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "concept": pa.Column(str, nullable=False),
        "frame": pa.Column(str, pa.Check.str_matches(r"^CY\d{4}(Q[1-4]I?)?$"), nullable=False),
        "last_day": pa.Column(nullable=False),
        "amount": pa.Column(float, pa.Check.in_range(-2e13, 2e13), nullable=False),
    },
    unique=["company_id", "concept", "frame"],
)

COMPANY_CONTRACT = pa.DataFrameSchema(
    {"company_id": pa.Column(str, _ID, nullable=False, unique=True), "name": pa.Column(str, nullable=False)}
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "calendar_year": pa.Column(nullable=False),
        "year_ended_on": pa.Column(nullable=False),
    },
    unique=["company_id", "calendar_year"],
)

QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "calendar_year": pa.Column(nullable=False),
        "calendar_quarter": pa.Column(checks=pa.Check.in_range(1, 4), nullable=False),
        "quarter_ended_on": pa.Column(nullable=False),
    },
    unique=["company_id", "calendar_year", "calendar_quarter"],
)

FILING_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "accession": pa.Column(str, pa.Check.str_matches(r"^\d{10}-\d{2}-\d{6}$"), nullable=False),
        "form": pa.Column(str, nullable=False),
        "filed_on": pa.Column(nullable=False),
    },
    unique=["company_id", "accession"],
)

EVENT_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "item_code": pa.Column(str, pa.Check.str_matches(r"^\d\.\d\d$"), nullable=False),
        "filed_on": pa.Column(nullable=False),
    },
    unique=["company_id", "accession", "item_code"],
)

_SHARE = pa.Check.in_range(0, 100.5)

SECURITY_CONTRACT = pa.DataFrameSchema(
    {
        "ticker": pa.Column(str, nullable=False, unique=True),
        "kind": pa.Column(str, pa.Check.isin(["Stock", "Fund"]), nullable=False),
        "last_day": pa.Column(nullable=False),
    }
)

SECURITY_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "ticker": pa.Column(str, nullable=False),
        "month_end": pa.Column(nullable=False),
        "days": pa.Column(None, pa.Check.in_range(1, 23), nullable=False),
        "shares_traded": pa.Column(float, pa.Check.ge(0), nullable=False),
        "hidden_trades_pct": pa.Column(float, _SHARE, nullable=True),
        "hidden_shares_pct": pa.Column(float, _SHARE, nullable=True),
        "odd_lot_trades_pct": pa.Column(float, _SHARE, nullable=True),
    },
    unique=["ticker", "month_end"],
)

MARKET_DAY_CONTRACT = pa.DataFrameSchema(
    {
        "trade_date": pa.Column(nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["Stock", "Fund"]), nullable=False),
        "securities": pa.Column(None, pa.Check.gt(0), nullable=False),
        "shares_traded": pa.Column(float, pa.Check.gt(0), nullable=False),
    },
    unique=["trade_date", "kind"],
)

MANAGER_CONTRACT = pa.DataFrameSchema(
    {"manager_id": pa.Column(str, _ID, nullable=False, unique=True), "name": pa.Column(str, nullable=False)}
)

HOLDING_CONTRACT = pa.DataFrameSchema(
    {
        "manager_id": pa.Column(str, nullable=False),
        "security_id": pa.Column(str, nullable=False),
        "position": pa.Column(str, pa.Check.isin(["Shares", "Bond", "Put", "Call"]), nullable=False),
        "shares": pa.Column(float, pa.Check.ge(0), nullable=False),
        "value_usd": pa.Column(float, pa.Check.ge(0), nullable=False),
        "share_of_portfolio_pct": pa.Column(float, pa.Check.in_range(0, 100.001), nullable=True),
        "change": pa.Column(str, pa.Check.isin(["New", "More", "Same", "Less", "Sold", "Unknown"]), nullable=False),
    }
)

MANAGER_QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "manager_id": pa.Column(str, _ID, nullable=False),
        "period_end": pa.Column(nullable=False),
        # More than the value of all US shares is a mistake that no other check found.
        "value_usd": pa.Column(float, pa.Check.in_range(0, 2e13), nullable=False),
    },
    unique=["manager_id", "period_end"],
)

SECURITY_QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "security_id": pa.Column(str, nullable=False),
        "period_end": pa.Column(nullable=False),
        "holders": pa.Column(None, pa.Check.ge(0), nullable=False),
    },
    unique=["security_id", "period_end"],
)

_MONEY = pa.Check.in_range(0, 1e12)
_WHO = pa.Column(str, pa.Check.isin(["Directors and officers", "Large owners"]), nullable=False)

TRADE_KIND_CONTRACT = pa.DataFrameSchema(
    {"code": pa.Column(str, nullable=False, unique=True), "kind": pa.Column(str, nullable=False, unique=True)}
)

INSIDER_COMPANY_CONTRACT = pa.DataFrameSchema(
    {"company_id": pa.Column(str, _ID, nullable=False, unique=True), "name": pa.Column(str, nullable=False)}
)

INSIDER_CONTRACT = pa.DataFrameSchema(
    {
        "insider_id": pa.Column(str, _ID, nullable=False, unique=True),
        "name": pa.Column(str, nullable=False),
        "role": pa.Column(str, pa.Check.isin(["Officer", "Director", "Large owner", "Other"]), nullable=False),
    }
)

INSIDER_TRADE_CONTRACT = pa.DataFrameSchema(
    {
        "trade_id": pa.Column(str, nullable=False, unique=True),
        "company_id": pa.Column(str, _ID, nullable=False),
        "insider_id": pa.Column(str, _ID, nullable=False),
        "kind": pa.Column(str, nullable=False),
        "direction": pa.Column(str, pa.Check.isin(["In", "Out"]), nullable=False),
        "shares": pa.Column(float, pa.Check.gt(0), nullable=False),
        "value_usd": pa.Column(float, _MONEY, nullable=True),
        "days_to_report": pa.Column(None, pa.Check.ge(0), nullable=False),
    }
)

INSIDER_COMPANY_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "month_end": pa.Column(nullable=False),
        "who": _WHO,
        "bought_usd": pa.Column(float, _MONEY, nullable=False),
        "sold_usd": pa.Column(float, _MONEY, nullable=False),
    },
    unique=["company_id", "month_end", "who"],
)

INSIDER_MARKET_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "month_end": pa.Column(nullable=False),
        "who": _WHO,
        "buyers_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
    },
    unique=["month_end", "who"],
)

_COMPANIES_OR_FUNDS = pa.Column(str, pa.Check.isin(["Companies", "Funds"]), nullable=False)
# More than all private offerings of a year is a mistake that no other check found.
_RAISED = pa.Check.in_range(0, 5e12)

INDUSTRY_CONTRACT = pa.DataFrameSchema(
    {
        "industry": pa.Column(str, nullable=False, unique=True),
        "sector": pa.Column(str, nullable=False),
        "who": _COMPANIES_OR_FUNDS,
    }
)

ISSUER_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False, unique=True),
        "name": pa.Column(str, nullable=False),
        "who": _COMPANIES_OR_FUNDS,
        "raised_usd": pa.Column(float, _RAISED, nullable=True),
    }
)

NOTICE_CONTRACT = pa.DataFrameSchema(
    {
        "accession": pa.Column(str, nullable=False, unique=True),
        "offering_id": pa.Column(str, nullable=False),
        "company_id": pa.Column(str, _ID, nullable=False),
        "filed_on": pa.Column(nullable=False),
        "who": _COMPANIES_OR_FUNDS,
        "sold_usd": pa.Column(float, pa.Check.ge(0), nullable=False),
        "raised_usd": pa.Column(float, pa.Check.in_range(0, 1e12), nullable=True),
    }
)

OFFERING_CONTRACT = pa.DataFrameSchema(
    {
        "offering_id": pa.Column(str, nullable=False, unique=True),
        "company_id": pa.Column(str, _ID, nullable=False),
        "notices": pa.Column(None, pa.Check.ge(1), nullable=False),
        "raised_usd": pa.Column(float, _RAISED, nullable=True),
    }
)

OFFERING_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "month_end": pa.Column(nullable=False),
        "industry": pa.Column(str, nullable=False),
        "who": _COMPANIES_OR_FUNDS,
        "raised_usd": pa.Column(float, _RAISED, nullable=False),
    },
    unique=["month_end", "industry"],
)

OFFERING_STATE_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "month_end": pa.Column(nullable=False),
        "state_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False),
        "who": _COMPANIES_OR_FUNDS,
        "raised_usd": pa.Column(float, _RAISED, nullable=False),
    },
    unique=["month_end", "state_code", "who"],
)

_SHARE = pa.Check.in_range(0, 100)
PROFILE_FIGURE_CONTRACT = pa.DataFrameSchema(
    {
        "figure": pa.Column(str, nullable=False, unique=True),
        "companies": pa.Column(None, pa.Check.gt(0), nullable=False),
    }
)
PROFILE_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False, unique=True),
        "company": pa.Column(str, nullable=False),
        "assets_usd": pa.Column(None, pa.Check.ge(0), nullable=True),
    }
)
RANK_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "value": pa.Column(None, nullable=False),
        "percentile": pa.Column(None, _SHARE, nullable=False),
    },
    checks=pa.Check(lambda t: t["rank_of_all"] <= t["companies"], error="a rank is not above the number of companies"),
    unique=["company_id", "figure"],
)
SIMILAR_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "similar_company": pa.Column(str, _ID, nullable=False),
        "difference": pa.Column(None, _SHARE, nullable=False),
    },
    checks=pa.Check(lambda t: t["company_id"] != t["similar_company"], error="a company is not its own neighbour"),
    unique=["company_id", "similar_company"],
)
