"""Pandera data contracts of the positions tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .transforms import NUMBERS

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "market_code": pa.Column(str, pa.Check.str_length(1, 12), nullable=False),
        "report_date": pa.Column(nullable=False),
        **{c: pa.Column(int, pa.Check.ge(0), nullable=False) for c in NUMBERS},
    },
    unique=["market_code", "report_date"],
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "market_code": pa.Column(str, nullable=False),
        "report_date": pa.Column(nullable=False),
        "noncommercial_net_share": pa.Column(float, pa.Check.in_range(-1.001, 1.001), nullable=True),
        "range_3y": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    },
    unique=["market_code", "report_date"],
)
