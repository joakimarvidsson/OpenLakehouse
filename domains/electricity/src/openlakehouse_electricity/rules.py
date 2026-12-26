"""Pandera data contracts of the electricity tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .sources import DEMAND, IMPORTS, SOURCES, TOTAL

KEYS = [s.source_key for s in SOURCES]

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "frequency": pa.Column(str, pa.Check.isin(["year", "month"]), nullable=False),
        "country_code": pa.Column(str, nullable=False),
        "period_start": pa.Column(nullable=False),
        "item": pa.Column(str, pa.Check.isin([*KEYS, TOTAL, DEMAND, IMPORTS]), nullable=False),
        "generation_twh": pa.Column(float, nullable=False),
    },
    unique=["frequency", "country_code", "period_start", "item"],
)


def source_contract(period: str) -> pa.DataFrameSchema:
    return pa.DataFrameSchema(
        {
            "source_key": pa.Column(str, pa.Check.isin(KEYS), nullable=False),
            "generation_twh": pa.Column(float, nullable=False),
            "share_pct": pa.Column(float, pa.Check.in_range(-5, 105), nullable=True),
        },
        unique=["country_code", "source_key", period],
    )
