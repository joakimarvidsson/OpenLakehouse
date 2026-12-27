"""Pandera data contracts of the central bank tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .countries import CREDIT_GROUPS, ISO3
from .credit_sql import MEASURES

ITEMS = [
    "policy_rate_day",
    "policy_rate_month",
    "price_index",
    "inflation",
    "house_index",
    "house_index_real",
    "house_change",
    "house_change_real",
]
_COUNTRY = pa.Column(str, pa.Check.isin(sorted(ISO3.values())), nullable=False)

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "item": pa.Column(str, pa.Check.isin(ITEMS), nullable=False),
        "country_code": _COUNTRY,
        "period_start": pa.Column(nullable=False),
        "value": pa.Column(float, nullable=False),
    },
    unique=["item", "country_code", "period_start"],
)
CHANGE_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": _COUNTRY,
        "rate_pct": pa.Column(float, nullable=False),
        "previous_rate_pct": pa.Column(float, nullable=False),
        "direction": pa.Column(str, pa.Check.isin(["raise", "cut"]), nullable=False),
    },
    unique=["country_code", "changed_on"],
)
MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": _COUNTRY,
        "price_index_2010": pa.Column(float, pa.Check.gt(0), nullable=True),
    },
    unique=["country_code", "month"],
)
QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": _COUNTRY,
        "price_index_2010": pa.Column(float, pa.Check.gt(0), nullable=True),
        "real_price_index_2010": pa.Column(float, pa.Check.gt(0), nullable=True),
        "real_below_peak_pct": pa.Column(float, pa.Check.in_range(-100, 0), nullable=True),
    },
    unique=["country_code", "quarter_end"],
)
MONEY_CONTRACT = pa.DataFrameSchema(
    {
        "item": pa.Column(
            str,
            pa.Check.isin(
                ["per_usd", "per_usd_end", "per_usd_year", "per_usd_year_end", "effective_index", "real_index"]
            ),
            nullable=False,
        ),
        "country_code": _COUNTRY,
        "value": pa.Column(float, pa.Check.gt(0), nullable=False),
    },
    unique=["item", "country_code", "period_start"],
)
CURRENCY_CONTRACT = pa.DataFrameSchema(
    {
        "currency_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=False, unique=True),
        "country_code": _COUNTRY,
    }
)
CURRENCY_MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "currency_code": pa.Column(str, nullable=False),
        "per_usd": pa.Column(float, pa.Check.gt(0), nullable=True),
        "change_1y_pct": pa.Column(float, pa.Check.ge(-100), nullable=True),
    },
    unique=["currency_code", "month"],
)
COUNTRY_MONEY_CONTRACT = pa.DataFrameSchema(
    {"country_code": _COUNTRY, "real_index": pa.Column(float, pa.Check.gt(0), nullable=True)},
    unique=["country_code", "month"],
)
_BORROWER = pa.Column(str, pa.Check.isin(sorted([*ISO3.values(), *(g[0] for g in CREDIT_GROUPS.values())])))
CREDIT_CONTRACT = pa.DataFrameSchema(
    {
        "item": pa.Column(str, pa.Check.isin([m[0] for m in MEASURES]), nullable=False),
        "country_code": _BORROWER,
        "value": pa.Column(float, nullable=False),
    },
    unique=["item", "country_code", "quarter_start"],
)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)
CREDIT_QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": _BORROWER,
        **{
            c: pa.Column(float, pa.Check.in_range(0, 1500), nullable=True) for c in ("private_pct_gdp", "total_pct_gdp")
        },
        "private_service_pct": _SHARE,
        "banks_share_pct": _SHARE,
    },
    unique=["country_code", "quarter_end"],
)
