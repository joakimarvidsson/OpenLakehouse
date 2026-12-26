"""Pandera data contracts of the tables of economies (ADR-0011). A failure stops the run before Gold is written."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import GROUPS, REGIONS

_ECONOMY = pa.Column(str, pa.Check.isin([*REGIONS, *GROUPS]), nullable=False)


def _between(low: float, high: float) -> pa.Column:
    return pa.Column(float, pa.Check.in_range(low, high), nullable=True)


MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "economy_code": _ECONOMY,
        "month_end": pa.Column(nullable=False),
        "unemployment_pct": _between(0, 60),
        "inflation_pct": _between(-30, 1000),
        "core_inflation_pct": _between(-30, 1000),
        "long_rate_pct": _between(-5, 150),
        "short_rate_pct": _between(-10, 500),
        "exports_usd": _between(0, 1e13),
        "imports_usd": _between(0, 1e13),
        "units_per_usd": _between(0, 1e6),
    },
    unique=["economy_code", "month_end"],
)
QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "economy_code": _ECONOMY,
        "quarter_end": pa.Column(nullable=False),
        "gdp_growth_pct": _between(-60, 60),
        "gdp_change_1y_pct": _between(-60, 100),
        "current_account_pct_gdp": _between(-100, 100),
    },
    unique=["economy_code", "quarter_end"],
)
OUTLOOK_CONTRACT = pa.DataFrameSchema(
    {
        "economy_code": _ECONOMY,
        "year": pa.Column(None, pa.Check.in_range(1960, 2100), nullable=False),
        "gdp_growth_pct": _between(-60, 60),
        "inflation_pct": _between(-30, 1000),
        "unemployment_pct": _between(0, 60),
        "public_debt_pct_gdp": _between(-50, 500),
    },
    unique=["economy_code", "year"],
)
NEWEST_CONTRACT = pa.DataFrameSchema(
    {
        "economy_code": _ECONOMY,
        "indicator": pa.Column(str, nullable=False),
        "value": pa.Column(float, nullable=False),
        "period_end": pa.Column(nullable=False),
    },
    unique=["economy_code", "indicator"],
)
