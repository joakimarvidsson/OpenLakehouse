"""Pandera data contracts of the central bank tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .countries import ISO3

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
