"""Pandera data contracts of the moves tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_YEAR = pa.Column(None, pa.Check.in_range(2011, 2100), nullable=False)
_STATE = pa.Column(str, pa.Check.isin(list(sql.STATES.values())), nullable=False)
_COUNTY = pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False)
_MANY = pa.Column(None, pa.Check.gt(0), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_KNOWN = pa.Column(None, pa.Check.ge(0), nullable=True)
_SHARE = pa.Column(float, pa.Check.in_range(-100, 1000), nullable=True)

COUNTY = pa.DataFrameSchema(
    {
        "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False, unique=True),
        "county": pa.Column(str, nullable=False),
        "state_code": _STATE,
        "state": pa.Column(str, nullable=False),
    }
)
COUNTY_MOVE = pa.DataFrameSchema(
    {"from_county": _COUNTY, "to_county": _COUNTY, "from_state": _STATE, "to_state": _STATE, "year": _YEAR}
    | {"returns": _MANY, "people": _COUNT},
    checks=pa.Check(lambda t: t["from_county"] != t["to_county"], error="a move has two places"),
    unique=["year", "from_county", "to_county"],
)
STATE_MOVE = pa.DataFrameSchema(
    {"from_state": _STATE, "to_state": _STATE, "year": _YEAR, "returns": _MANY, "people": _COUNT},
    checks=pa.Check(lambda t: t["from_state"] != t["to_state"], error="a move has two places"),
    unique=["year", "from_state", "to_state"],
)
_BALANCE = {"year": _YEAR, "state_code": _STATE, "came_people": _KNOWN, "left_people": _KNOWN, "net_pct": _SHARE}
COUNTY_YEAR = pa.DataFrameSchema(
    {"county_code": _COUNTY, "stayed_people": _KNOWN, **_BALANCE}, unique=["county_code", "year"]
)
STATE_YEAR = pa.DataFrameSchema({"stayed_people": _MANY, **_BALANCE}, unique=["state_code", "year"])
GROUP_YEAR = pa.DataFrameSchema(
    {
        "state_code": _STATE,
        "year": _YEAR,
        "age_group": pa.Column(str, pa.Check.isin(sql.AGES), nullable=False),
        "income_group": pa.Column(str, pa.Check.isin(sql.INCOMES), nullable=False),
        "came_people": _COUNT,
        "left_people": _COUNT,
    },
    unique=["state_code", "year", "age_group", "income_group"],
)
INCOME_CLASS = pa.DataFrameSchema(
    {
        "county_code": _COUNTY,
        "year": _YEAR,
        "state_code": _STATE,
        "income_group": pa.Column(str, pa.Check.isin([sql.LOSS, *sql.INCOMES]), nullable=False),
        "returns": _MANY,
    },
    unique=["county_code", "year", "income_group"],
)
INCOME_YEAR = pa.DataFrameSchema(
    {
        "county_code": _COUNTY,
        "year": _YEAR,
        "state_code": _STATE,
        "returns": _MANY,
        "from_200k_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=False),
    },
    unique=["county_code", "year"],
)
