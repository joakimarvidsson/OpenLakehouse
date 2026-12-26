"""Pandera data contracts of the Europe tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .indicators import INDICATORS
from .places import PLACES

KEY = ["indicator", "country_code", "month"]
CODES = [p.country_code for p in PLACES]

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "indicator": pa.Column(str, pa.Check.isin([i.name for i in INDICATORS]), nullable=False),
        "country_code": pa.Column(str, pa.Check.isin(CODES), nullable=False),
        "month": pa.Column(nullable=False),
        "value": pa.Column(float, nullable=False),
    },
    unique=KEY,
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "value": pa.Column(float, nullable=False),
        "rank_in_eu": pa.Column(float, pa.Check.in_range(1, 40), nullable=True, coerce=True),
        "is_provisional": pa.Column(bool, nullable=False),
    },
    unique=KEY,
)
