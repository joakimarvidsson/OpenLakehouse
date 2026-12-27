"""Pandera data contracts of the health tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_COUNTY = pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False)
_STATE = pa.Column(str, pa.Check.isin(list(sql.STATES)), nullable=False)
_OR_PR = pa.Column(str, pa.Check.isin([*sql.STATES, "PR"]), nullable=False)
_MEASURE = pa.Column(str, pa.Check.str_matches(r"^[a-z0-9_]+$"), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(2015, 2100), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=False)
_DRUG = pa.Column(str, pa.Check.isin(list(sql.DRUGS)), nullable=False)
_DEATHS = pa.Column(None, pa.Check.ge(0), nullable=False)
_RATE = pa.Column(float, pa.Check.ge(0), nullable=True)

COUNTY = pa.DataFrameSchema(
    {
        "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False, unique=True),
        "county": pa.Column(str, nullable=False),
        "state_code": _STATE,
        "latitude": pa.Column(float, pa.Check.in_range(15, 72), nullable=True),
        "longitude": pa.Column(float, pa.Check.in_range(-180, -60), nullable=True),
    }
)
MEASURE = pa.DataFrameSchema(
    {
        "measure": pa.Column(str, nullable=False, unique=True),
        "title": pa.Column(str, nullable=False),
        "better": pa.Column(str, pa.Check.isin(["high", "low"]), nullable=True),
        "usa_pct": _SHARE,
        "mean_pct": _SHARE,
        "median_pct": _SHARE,
    }
)
COUNTY_MEASURE = pa.DataFrameSchema(
    {"county_code": _COUNTY, "measure": _MEASURE, "year": _YEAR, "state_code": _STATE, "pct": _SHARE},
    unique=["county_code", "measure"],
)
STATE_MEASURE = pa.DataFrameSchema(
    {"state_code": _STATE, "measure": _MEASURE, "year": _YEAR, "pct": _SHARE}, unique=["state_code", "measure"]
)
DRUG = pa.DataFrameSchema({"drug": pa.Column(str, nullable=False, unique=True)})
OVERDOSE = pa.DataFrameSchema(
    {"state_code": _OR_PR, "drug": _DRUG, "deaths": _DEATHS, "reported_deaths": _DEATHS},
    unique=["state_code", "month_end", "drug"],
)
USA_OVERDOSE = pa.DataFrameSchema(
    {"drug": _DRUG, "deaths": _DEATHS, "reported_deaths": _DEATHS}, unique=["month_end", "drug"]
)
COUNTY_OVERDOSE = pa.DataFrameSchema(
    # The source keeps back counts of 1 to 9.
    {
        "county_code": _COUNTY,
        "state_code": _STATE,
        "deaths": pa.Column(None, pa.Check(lambda s: (s == 0) | (s >= 10)), nullable=True),
    },
    unique=["county_code", "month_end"],
)
CAUSE = pa.DataFrameSchema({"cause": pa.Column(str, nullable=False, unique=True)})
RATE = pa.DataFrameSchema(
    {
        "cause": pa.Column(str, nullable=False),
        "breakdown": pa.Column(str, pa.Check.isin(["everybody", "sex", "age"]), nullable=False),
        "adjusted_rate": _RATE,
        "crude_rate": _RATE,
    },
    unique=["cause", "quarter_end", "people"],
)
STATE_RATE = pa.DataFrameSchema(
    {"state_code": _STATE, "cause": pa.Column(str, nullable=False), "adjusted_rate": pa.Column(float, pa.Check.ge(0))},
    unique=["state_code", "cause", "quarter_end"],
)
