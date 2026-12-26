"""Pandera data contracts of the contracts tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_AMOUNT = pa.Column(float, nullable=False)

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "dataset": pa.Column(str, nullable=False),
        "fiscal_year": pa.Column(None, pa.Check.in_range(2008, 2100), nullable=False),
        "code": pa.Column(str, nullable=False),
        "amount_usd": _AMOUNT,
    }
)
PLACE_CONTRACT = pa.DataFrameSchema(
    {
        "place_code": pa.Column(str, nullable=False, unique=True),
        "place_name": pa.Column(str, nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["state", "territory", "country"]), nullable=False),
    }
)


def fact(key: str) -> pa.DataFrameSchema:
    return pa.DataFrameSchema({key: pa.Column(nullable=False), "amount_usd": _AMOUNT}, unique=[key, "fiscal_year"])
