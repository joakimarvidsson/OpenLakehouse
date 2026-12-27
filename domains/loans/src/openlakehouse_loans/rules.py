"""Pandera data contracts of the loan tables (ADR-0011). Rows that break a rule are set aside before, so a failure here
is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .transforms import OUTCOMES

_PROGRAM = pa.Column(str, pa.Check.isin(["7a", "504"]), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1991, 2100), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)

LOAN_CONTRACT = pa.DataFrameSchema(
    {
        "program": _PROGRAM,
        "fiscal_year": _YEAR,
        "amount_usd": pa.Column(float, pa.Check.in_range(1, 100_000_000), nullable=False),
        "state_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=True),
        "industry_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{6}$"), nullable=True),
        "interest_rate_pct": pa.Column(float, pa.Check.in_range(0, 25), nullable=True),
        "outcome": pa.Column(str, pa.Check.isin(sorted(set(OUTCOMES.values()))), nullable=False),
    }
)
LENDER_CONTRACT = pa.DataFrameSchema(
    {"lender_id": pa.Column(str, nullable=False, unique=True), "lender_name": pa.Column(str, nullable=False)}
)
INDUSTRY_CONTRACT = pa.DataFrameSchema(
    {
        "industry_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{6}$"), nullable=False, unique=True),
        "industry": pa.Column(str, nullable=False),
        "sector": pa.Column(str, nullable=False),
    }
)
FACT_CONTRACT = pa.DataFrameSchema(
    {"loans": pa.Column(None, pa.Check.gt(0), nullable=False), "paid_out": _COUNT, "charged_off_pct": _SHARE}
)
AGE_CONTRACT = pa.DataFrameSchema(
    {"program": _PROGRAM, "fiscal_year": _YEAR, "years_after_approval": _COUNT, "charged_off_pct": _SHARE},
    unique=["program", "fiscal_year", "years_after_approval"],
)
