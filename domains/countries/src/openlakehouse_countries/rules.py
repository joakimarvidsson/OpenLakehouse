"""Pandera data contracts of the countries tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .indicators import BY_CODE

KEY = ["indicator_code", "country_code", "year"]

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "indicator_code": pa.Column(str, pa.Check.isin(list(BY_CODE)), nullable=False),
        "country_code": pa.Column(str, pa.Check.str_length(3, 3), nullable=False),
        "year": pa.Column(int, pa.Check.in_range(1900, 2100), nullable=False),
        "value": pa.Column(float, nullable=False),
    },
    unique=KEY,
)

COUNTRY_CONTRACT = pa.DataFrameSchema(
    {
        "country_code": pa.Column(str, pa.Check.str_length(3, 3), nullable=False),
        "country_name": pa.Column(str, nullable=False),
        "is_group": pa.Column(bool, nullable=False),
        "latitude": pa.Column(float, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(float, pa.Check.in_range(-180, 180), nullable=True),
    },
    unique=["country_code"],
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "value": pa.Column(float, nullable=False),
        "rank_in_world": pa.Column(float, pa.Check.ge(1), nullable=True, coerce=True),
    },
    unique=KEY,
)
