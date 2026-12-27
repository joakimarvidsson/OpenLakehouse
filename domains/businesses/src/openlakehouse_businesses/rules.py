"""Pandera data contracts of the business tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_KNOWN = pa.Column(None, pa.Check.ge(0), nullable=True)  # empty where the Bureau keeps a number secret
_PCT = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_TEXT = pa.Column(str, pa.Check.str_length(min_value=3), nullable=False)
_YEAR = {"year": pa.Column(None, pa.Check.in_range(2012, 2100), nullable=False)}
_STATE = {"state_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)}
_COUNTY = {
    "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False),
    "county": _TEXT,
    **_STATE,
}
_FIGURES = {
    "establishments": pa.Column(None, pa.Check.gt(0), nullable=False),
    "employees": _KNOWN,
    "payroll_usd": _KNOWN,
    "pay_per_employee_usd": _KNOWN,
}
_SECTOR = {"sector_code": pa.Column(str, pa.Check.str_matches(r"^\d\d(-\d\d)?$"), nullable=False), "sector": _TEXT}
_INDUSTRY = {
    "industry_code": pa.Column(str, pa.Check.str_matches(r"^\d{4}(\d\d)?$"), nullable=False),
    "industry": _TEXT,
    **_SECTOR,
}
_JOBS = {"jobs_pct": _PCT}
_TIMES = {**_JOBS, "times_usa_share": _KNOWN}

INDUSTRY = pa.DataFrameSchema(
    {"industry_code": pa.Column(str, nullable=False, unique=True), "industry": _TEXT, **_SECTOR}
)
COUNTY_YEAR = pa.DataFrameSchema({**_COUNTY, **_YEAR, **_FIGURES}, unique=["county_code", "year"])
COUNTY_SECTOR = pa.DataFrameSchema(
    {**_COUNTY, **_YEAR, **_SECTOR, **_FIGURES, **_TIMES}, unique=["county_code", "year", "sector_code"]
)
COUNTY_INDUSTRY = pa.DataFrameSchema(
    {**_COUNTY, **_YEAR, **_INDUSTRY, **_FIGURES, **_TIMES}, unique=["county_code", "year", "industry_code"]
)
STATE_YEAR = pa.DataFrameSchema({**_STATE, **_YEAR, **_FIGURES}, unique=["state_code", "year"])
STATE_SECTOR = pa.DataFrameSchema(
    {**_STATE, **_YEAR, **_SECTOR, **_FIGURES, **_TIMES}, unique=["state_code", "year", "sector_code"]
)
STATE_INDUSTRY = pa.DataFrameSchema(
    {**_STATE, **_YEAR, **_INDUSTRY, **_FIGURES, **_TIMES}, unique=["state_code", "year", "industry_code"]
)
USA_SECTOR = pa.DataFrameSchema({**_YEAR, **_SECTOR, **_FIGURES, **_JOBS}, unique=["year", "sector_code"])
USA_INDUSTRY = pa.DataFrameSchema({**_YEAR, **_INDUSTRY, **_FIGURES, **_JOBS}, unique=["year", "industry_code"])
USA_YEAR = pa.DataFrameSchema({**_YEAR, **_FIGURES}, unique=["year"])
