"""Pandera data contracts of the foreign holdings tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_HOLDING = pa.Column(float, pa.Check.ge(0), nullable=True)

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "tic_code": pa.Column(str, pa.Check.str_matches(r"^\d{5}$"), nullable=False),
        "month_end": pa.Column(nullable=False),
        "value_usd": pa.Column(float, nullable=False),
    },
    unique=["dataset", "tic_code", "month_end", "measure"],
)
COUNTRY_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=False, unique=True),
        "country_name": pa.Column(str, nullable=False),
    }
)
MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "treasuries_usd": _HOLDING,
        "stocks_usd": _HOLDING,
        "stocks_held_by_us_usd": _HOLDING,
        "treasuries_share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
    },
    unique=["country_code", "month_end"],
)
SECTOR_CONTRACT = pa.DataFrameSchema(
    {
        "sector": pa.Column(str, pa.Check.isin(["official", "private"]), nullable=False),
        "treasuries_share_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True),
    },
    unique=["sector", "month_end"],
)
