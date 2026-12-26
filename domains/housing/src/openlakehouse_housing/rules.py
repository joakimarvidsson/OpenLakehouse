"""Pandera data contracts of the house price tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .states import DIVISION_OF

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "measure": pa.Column(str, pa.Check.isin(["all", "purchases"]), nullable=False),
        "frequency": pa.Column(str, pa.Check.isin(["monthly", "quarterly"]), nullable=False),
        "index_value": pa.Column(float, pa.Check.gt(0), nullable=False),
    },
    unique=["measure", "frequency", "place_code", "period_end"],
)
PLACE_CONTRACT = pa.DataFrameSchema(
    {
        "place_code": pa.Column(str, nullable=False, unique=True),
        "place_name": pa.Column(str, nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["country", "division", "state", "metro"]), nullable=False),
        "state_code": pa.Column(str, pa.Check.isin(sorted(DIVISION_OF)), nullable=True),
    }
)
QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "price_index": pa.Column(float, pa.Check.gt(0), nullable=False),
        "below_peak_pct": pa.Column(float, pa.Check.in_range(-100, 0), nullable=False),
    },
    unique=["place_code", "quarter_end"],
)
MONTH_CONTRACT = pa.DataFrameSchema(
    {"price_index_1991": pa.Column(float, pa.Check.gt(0), nullable=False)},
    unique=["place_code", "month_end"],
)
