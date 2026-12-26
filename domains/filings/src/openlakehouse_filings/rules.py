"""Pandera data contracts of the filings tables (ADR-0011). Figures that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_ID = pa.Check.str_matches(r"^\d{10}$")

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "concept": pa.Column(str, nullable=False),
        "frame": pa.Column(str, pa.Check.str_matches(r"^CY\d{4}(Q[1-4]I?)?$"), nullable=False),
        "last_day": pa.Column(nullable=False),
        "amount": pa.Column(float, pa.Check.in_range(-2e13, 2e13), nullable=False),
    },
    unique=["company_id", "concept", "frame"],
)

COMPANY_CONTRACT = pa.DataFrameSchema(
    {"company_id": pa.Column(str, _ID, nullable=False, unique=True), "name": pa.Column(str, nullable=False)}
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "calendar_year": pa.Column(nullable=False),
        "year_ended_on": pa.Column(nullable=False),
    },
    unique=["company_id", "calendar_year"],
)

QUARTER_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "calendar_year": pa.Column(nullable=False),
        "calendar_quarter": pa.Column(checks=pa.Check.in_range(1, 4), nullable=False),
        "quarter_ended_on": pa.Column(nullable=False),
    },
    unique=["company_id", "calendar_year", "calendar_quarter"],
)

FILING_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "accession": pa.Column(str, pa.Check.str_matches(r"^\d{10}-\d{2}-\d{6}$"), nullable=False),
        "form": pa.Column(str, nullable=False),
        "filed_on": pa.Column(nullable=False),
    },
    unique=["company_id", "accession"],
)

EVENT_CONTRACT = pa.DataFrameSchema(
    {
        "company_id": pa.Column(str, _ID, nullable=False),
        "item_code": pa.Column(str, pa.Check.str_matches(r"^\d\.\d\d$"), nullable=False),
        "filed_on": pa.Column(nullable=False),
    },
    unique=["company_id", "accession", "item_code"],
)
