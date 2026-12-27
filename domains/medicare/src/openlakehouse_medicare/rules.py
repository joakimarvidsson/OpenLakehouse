"""Pandera data contracts of the Medicare tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .source import MEDICAID, PART_B, PART_D, SERVICES

_PROGRAM = pa.Column(str, pa.Check.isin([PART_D, PART_B, MEDICAID]), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(2006, 2100), nullable=False)
_MONEY = pa.Column(float, pa.Check.ge(0), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_AGE = pa.Column(str, pa.Check.isin(["All", "<65", ">=65"]), nullable=False)
_SERVICE = pa.Column(str, pa.Check.isin(list(SERVICES)), nullable=False)
_PLACE = {"year": _YEAR, "private_plan_pct": _SHARE, "with_medicaid_pct": _SHARE, "readmitted_pct": _SHARE}

DRUG = pa.DataFrameSchema(
    {"drug_id": pa.Column(str, nullable=False, unique=True), "drug": pa.Column(str, nullable=False)}
)
DRUG_YEAR = pa.DataFrameSchema(
    {"program": _PROGRAM, "year": _YEAR, "spending_usd": _MONEY}, unique=["program", "drug_id", "year"]
)
MAKER_YEAR = pa.DataFrameSchema(
    {"program": _PROGRAM, "maker": pa.Column(str, nullable=False), "year": _YEAR, "spending_usd": _MONEY},
    unique=["program", "drug_id", "maker", "year"],
)
RECENT = pa.DataFrameSchema({"year": _YEAR, "spending_usd": _MONEY}, unique=["drug_id", "year"])
PROGRAM_YEAR = pa.DataFrameSchema(
    {"program": _PROGRAM, "year": _YEAR, "generic_spending_pct": _SHARE, "generic_claims_pct": _SHARE},
    unique=["program", "year"],
)
YEAR = pa.DataFrameSchema(_PLACE | {"age_group": _AGE}, unique=["year", "age_group"])
STATE_YEAR = pa.DataFrameSchema(
    _PLACE | {"state_code": _STATE, "age_group": _AGE}, unique=["state_code", "year", "age_group"]
)
COUNTY_YEAR = pa.DataFrameSchema(
    _PLACE | {"state_code": _STATE, "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False)},
    unique=["county_code", "year"],
)
SERVICE_YEAR = pa.DataFrameSchema(
    {"year": _YEAR, "service": _SERVICE, "people_with_it_pct": _SHARE}, unique=["year", "service"]
)
STATE_SERVICE_YEAR = pa.DataFrameSchema(
    {"state_code": _STATE, "year": _YEAR, "service": _SERVICE, "people_with_it_pct": _SHARE},
    unique=["state_code", "year", "service"],
)
