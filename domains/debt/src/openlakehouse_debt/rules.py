"""Pandera data contracts of the debt tables (ADR-0011). Rows that break a rule are set aside before, so a failure here
is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

DAY_CONTRACT = pa.DataFrameSchema(
    {
        "record_date": pa.Column(nullable=False, unique=True),
        "total_usd": pa.Column(float, pa.Check.gt(0), nullable=False),
        "public_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
        "government_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
    }
)

MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "security_key": pa.Column(str, pa.Check.str_matches(r"^[a-z0-9_]+$"), nullable=False),
        "month_end": pa.Column(nullable=False),
        "total_usd": pa.Column(float, pa.Check.ge(0), nullable=False),
        "share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=False),
        "avg_rate_pct": pa.Column(float, pa.Check.in_range(0, 30), nullable=True),
    },
    unique=["security_key", "month_end"],
)

AUCTION_CONTRACT = pa.DataFrameSchema(
    {
        "cusip": pa.Column(str, nullable=False),
        "auction_date": pa.Column(nullable=False),
        "security_key": pa.Column(str, pa.Check.str_matches(r"^[a-z0-9_]+$"), nullable=False),
        "sold_usd": pa.Column(float, pa.Check.gt(0), nullable=False),
        "bid_to_cover": pa.Column(float, pa.Check.gt(0), nullable=True),
        "indirect_share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
        "direct_share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
        "dealers_share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
    },
    unique=["cusip", "auction_date"],
)

INTEREST_CONTRACT = pa.DataFrameSchema(
    {
        "month_end": pa.Column(nullable=False, unique=True),
        "interest_usd": pa.Column(float, pa.Check.in_range(-1e12, 1e12), nullable=False),
        "interest_12m_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
    }
)

BUDGET_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "line_key": pa.Column(str, pa.Check.str_matches(r"^[a-z0-9_]+$"), nullable=False),
        "month_end": pa.Column(nullable=False),
        "amount_usd": pa.Column(float, pa.Check.in_range(-2e12, 2e12), nullable=False),
        "share_12m_pct": pa.Column(float, pa.Check.in_range(-100, 100), nullable=True),
    },
    unique=["line_key", "month_end"],
)

BUDGET_TOTAL_CONTRACT = pa.DataFrameSchema(
    {
        "month_end": pa.Column(nullable=False, unique=True),
        "receipts_usd": pa.Column(float, pa.Check.gt(0), nullable=False),
        "spending_usd": pa.Column(float, pa.Check.gt(0), nullable=False),
        "receipts_12m_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
        "spending_12m_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
    }
)

CASH_CONTRACT = pa.DataFrameSchema(
    {
        "record_date": pa.Column(nullable=False, unique=True),
        "cash_usd": pa.Column(float, pa.Check.ge(0), nullable=False),
    }
)

# The daily money of the US government (ADR-0251)
_DIRECTION = pa.Column(str, pa.Check.isin(["Deposits", "Withdrawals"]), nullable=False)
_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_MONEY = pa.Column(float, nullable=False)
FLOW_ITEM = pa.DataFrameSchema(
    {"item_id": pa.Column(nullable=False), "item": _TEXT, "direction": _DIRECTION, "theme": _TEXT},
    unique=["item_id"],
)
FLOW_DAY = pa.DataFrameSchema(
    {
        "day": pa.Column(nullable=False),
        "income_usd": _MONEY,  # below zero on days when the Treasury corrects a line
        "spending_usd": _MONEY,
    },
    unique=["day"],
)
FLOW_ITEM_DAY = pa.DataFrameSchema(
    {"day": pa.Column(nullable=False), "item_id": pa.Column(nullable=False), "theme": _TEXT, "usd": _MONEY},
    unique=["day", "item_id"],
)
FLOW_MONTH = pa.DataFrameSchema(
    {"month": pa.Column(nullable=False), "direction": _DIRECTION, "theme": _TEXT, "usd": _MONEY},
    unique=["month", "direction", "theme"],
)
FLOW_YEAR = pa.DataFrameSchema(
    {
        "fiscal_year": pa.Column(None, pa.Check.ge(2005), nullable=False),
        "direction": _DIRECTION,
        "theme": _TEXT,
        "usd": _MONEY,
        "share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
    },
    unique=["fiscal_year", "direction", "theme"],
)
