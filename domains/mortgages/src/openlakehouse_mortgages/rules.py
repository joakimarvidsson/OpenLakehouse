"""Pandera data contracts of the mortgages tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import FIRST_YEAR, SPLITS, STATES

_YEAR = pa.Column(None, pa.Check.ge(FIRST_YEAR), nullable=False)
_STATE = pa.Column(str, pa.Check.isin(list(STATES)), nullable=False)
_NAME = pa.Column(str, nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_PCT = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_SPLIT = pa.Column(str, pa.Check.isin([s.name for s in SPLITS.values()]), nullable=False)
_COUNTS = {"decided": _COUNT, "loans": _COUNT, "denied": _COUNT, "denied_pct": _PCT}
_ADDS_UP = pa.Check(lambda d: d["loans"] + d["denied"] <= d["decided"], error="loans and denials are decided")

YEAR = pa.DataFrameSchema({"year": _YEAR, **_COUNTS}, checks=_ADDS_UP, unique=["year"])
STATE = pa.DataFrameSchema(
    {"state_code": _STATE, "year": _YEAR, "state_name": _NAME, **_COUNTS},
    checks=_ADDS_UP,
    unique=["state_code", "year"],
)
GROUP = pa.DataFrameSchema(
    {"year": _YEAR, "divided_by": _SPLIT, "group_name": _NAME, **_COUNTS, "share_pct": _PCT},
    checks=_ADDS_UP,
    unique=["year", "divided_by", "group_name"],
)
STATE_GROUP = pa.DataFrameSchema(
    {"state_code": _STATE, "year": _YEAR, "divided_by": _SPLIT, "group_name": _NAME, **_COUNTS, "share_pct": _PCT},
    checks=_ADDS_UP,
    unique=["state_code", "year", "divided_by", "group_name"],
)
LENDER = pa.DataFrameSchema({"lei": _NAME, "lender": _NAME}, unique=["lei"])
LENDER_YEAR = pa.DataFrameSchema(
    {"lei": _NAME, "year": _YEAR, "lender": _NAME, **_COUNTS, "share_pct": _PCT},
    checks=_ADDS_UP,
    unique=["lei", "year"],
)
