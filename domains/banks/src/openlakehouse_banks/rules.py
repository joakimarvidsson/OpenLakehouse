"""Pandera data contracts of the bank tables (ADR-0011). Rows that break a rule are set aside before, so a failure here
is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_AMOUNT = pa.Check.ge(0)
BANK_CONTRACT = pa.DataFrameSchema(
    {
        "bank_id": pa.Column(int, pa.Check.gt(0), nullable=False, unique=True),
        "bank_name": pa.Column(str, nullable=False),
        "state_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False),
        "latitude": pa.Column(float, pa.Check.in_range(-15, 72), nullable=True),
    }
)
QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "bank_id": pa.Column(int, nullable=False),
        "quarter_end": pa.Column(nullable=False),
        "assets_usd": pa.Column(float, pa.Check.gt(0), nullable=False),
        "deposits_usd": pa.Column(float, _AMOUNT, nullable=False),
        "uninsured_deposits_usd": pa.Column(float, _AMOUNT, nullable=True),
    },
    unique=["bank_id", "quarter_end"],
)
FAILURE_CONTRACT = pa.DataFrameSchema(
    {
        "failure_id": pa.Column(int, nullable=False, unique=True),
        "failed_on": pa.Column(nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["failure", "assistance"]), nullable=False),
        "how_resolved": pa.Column(str, nullable=False),
    }
)
