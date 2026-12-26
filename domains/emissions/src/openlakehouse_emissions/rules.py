"""Pandera data contracts of the emission tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "area_code": pa.Column(str, nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["country", "group", "transport", "world"]), nullable=False),
        "co2_tonnes": pa.Column(float, pa.Check.ge(0), nullable=True),
    },
    unique=["area_code", "year"],
)
AREA_CONTRACT = pa.DataFrameSchema(
    {
        "area_code": pa.Column(str, nullable=False, unique=True),
        "area_name": pa.Column(str, nullable=False, unique=True),
        "country_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=True),
    }
)
YEAR_CONTRACT = pa.DataFrameSchema(
    {
        "co2_tonnes": pa.Column(float, pa.Check.ge(0), nullable=True),
        "co2_per_person_tonnes": pa.Column(float, pa.Check.in_range(0, 2000), nullable=True),
        "share_of_world_pct": pa.Column(float, pa.Check.in_range(0, 100.1), nullable=True),
    },
    unique=["area_code", "year"],
)
