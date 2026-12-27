"""Pandera data contracts of the colleges tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_ID = pa.Column(str, pa.Check.str_matches(r"^[0-9]{6,8}$"), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1995, 2100), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_CODE = pa.Column(str, pa.Check.str_matches(r"^[0-9]{2}\.[0-9]{2}$"), nullable=False)
_DEGREE = pa.Column(str, pa.Check.isin(list(sql.LEVELS.values())), nullable=False)
_OWNER = pa.Column(str, pa.Check.isin(list(sql.OWNERS.values())), nullable=False)
_KNOWN = pa.Column(None, pa.Check.ge(0), nullable=True)
_SHARE = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_MANY = pa.Column(None, pa.Check.gt(0), nullable=False)

_FIGURES = {
    "students": _KNOWN,
    "admission_pct": _SHARE,
    "tuition_in_state_usd": _KNOWN,
    "cost_usd": _KNOWN,
    "pell_pct": _SHARE,
    "loan_pct": _SHARE,
    "completion_pct": _SHARE,
    "retention_pct": _SHARE,
    "median_debt_usd": _KNOWN,
}
COLLEGE = pa.DataFrameSchema(
    {
        "college_id": pa.Column(str, pa.Check.str_matches(r"^[0-9]{6,8}$"), nullable=False, unique=True),
        "college": pa.Column(str, nullable=False),
        "state_code": _STATE,
        "latitude": pa.Column(None, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(None, pa.Check.in_range(-180, 180), nullable=True),
        "first_year": _YEAR,
    }
)
PROGRAM = pa.DataFrameSchema(
    {
        "program_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{2}\.[0-9]{2}$"), nullable=False, unique=True),
        "program": pa.Column(str, nullable=False),
        "field": pa.Column(str, nullable=False),
    }
)
NOW = pa.DataFrameSchema({"college_id": _ID, "state_code": _STATE, "earnings_10y_usd": _KNOWN} | _FIGURES)
COLLEGE_YEAR = pa.DataFrameSchema(
    {"college_id": _ID, "year": _YEAR, "state_code": _STATE} | _FIGURES, unique=["college_id", "year"]
)
COLLEGE_PROGRAM = pa.DataFrameSchema(
    {"college_id": _ID, "program_code": _CODE, "degree": _DEGREE, "awards": _KNOWN, "earnings_4y_usd": _KNOWN},
    unique=["college_id", "program_code", "degree"],
)
USA_PROGRAM = pa.DataFrameSchema(
    {"program_code": _CODE, "degree": _DEGREE, "colleges": _MANY, "earnings_4y_usd": _KNOWN},
    checks=pa.Check(
        lambda t: ~(t["earnings_4y_low_usd"] > t["earnings_4y_high_usd"]).fillna(False),
        error="a quarter earns less than the low figure, a quarter more than the high one",
    ),
    unique=["program_code", "degree"],
)
_TOGETHER = {"owner": _OWNER, "year": _YEAR, "colleges": _MANY, "students": _MANY, "completion_pct": _SHARE}
STATE_YEAR = pa.DataFrameSchema({"state_code": _STATE} | _TOGETHER, unique=["state_code", "owner", "year"])
USA_YEAR = pa.DataFrameSchema(
    {"main_degree": pa.Column(str, pa.Check.isin(list(sql.MAIN_DEGREES.values())), nullable=False)} | _TOGETHER,
    unique=["owner", "main_degree", "year"],
)
