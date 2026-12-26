"""Pandera data contracts of the commodity tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "commodity": pa.Column(str, pa.Check.str_matches(r"^[a-z0-9_]+$"), nullable=False),
        "month": pa.Column(nullable=False),
        "price": pa.Column(float, pa.Check.gt(0), nullable=False),
    },
    unique=["commodity", "month"],
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "commodity": pa.Column(str, nullable=False),
        "month": pa.Column(nullable=False),
        "price": pa.Column(float, pa.Check.gt(0), nullable=False),
        "change_1m": pa.Column(float, pa.Check.gt(-1), nullable=True),
        "change_12m": pa.Column(float, pa.Check.gt(-1), nullable=True),
        "index_2010": pa.Column(float, pa.Check.gt(0), nullable=True),
    },
    unique=["commodity", "month"],
)
