"""Pandera data contracts of the yields tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

KEY = r"^(nominal|real|euro_aaa|euro_all)_\d+(\.\d+)?[my]$"

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "maturity_key": pa.Column(str, pa.Check.str_matches(KEY), nullable=False),
        "rate_date": pa.Column(nullable=False),
        "curve": pa.Column(str, pa.Check.isin(["nominal", "real", "euro_aaa", "euro_all"]), nullable=False),
        "months": pa.Column(float, pa.Check.gt(0), nullable=False),
        "rate_pct": pa.Column(float, pa.Check.in_range(-10, 30), nullable=False),
    },
    unique=["maturity_key", "rate_date"],
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "maturity_key": pa.Column(str, nullable=False),
        "rate_date": pa.Column(nullable=False),
        "rate_pct": pa.Column(float, nullable=False),
        "change_1d_bp": pa.Column(float, pa.Check.in_range(-1000, 1000), nullable=True),
    },
    unique=["maturity_key", "rate_date"],
)
