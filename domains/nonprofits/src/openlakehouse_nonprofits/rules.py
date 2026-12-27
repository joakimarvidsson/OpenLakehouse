"""Pandera data contracts of the tables of nonprofits (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_FIELD = pa.Column(str, pa.Check.str_matches(r"^[A-Z]$"), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1900, 2100), nullable=True)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=True)

ORGANIZATION = pa.DataFrameSchema(
    {
        "ein": pa.Column(str, pa.Check.str_matches(r"^[0-9]{9}$"), nullable=False, unique=True),
        "name": _TEXT,
        "state_code": _STATE,
        "field_code": _FIELD,
        "field": _TEXT,
        "activity": _TEXT,
        "recognized_year": _YEAR,
        "assets_usd": pa.Column(None, pa.Check.ge(0), nullable=True),
    }
)
STATE_FIELD = pa.DataFrameSchema(
    {"state_code": _STATE, "field_code": _FIELD, "field": _TEXT, "organizations": _COUNT, "charities": _COUNT},
    unique=["state_code", "field_code"],
)
FIELD_YEAR = pa.DataFrameSchema(
    {"year": _YEAR, "field_code": _FIELD, "field": _TEXT, "organizations": _COUNT}, unique=["year", "field_code"]
)
ACTIVITY = pa.DataFrameSchema(
    {"activity_code": pa.Column(str, nullable=False, unique=True), "activity": _TEXT, "field": _TEXT}
)
