"""Pandera data contracts of the road tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_YEAR = pa.Column(None, pa.Check.in_range(1975, 2100), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_SOME = pa.Column(None, pa.Check.gt(0), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)
_KIND = pa.Column(str, pa.Check.isin([*sql.RECALL_KINDS.values(), "other"]), nullable=False)
_RECALL_YEAR = pa.Column(None, pa.Check.in_range(1966, 2100), nullable=False)
_SUMS = {"crashes": _SOME, "deaths": _SOME, "pedestrian_deaths": _COUNT, "drunk_driver_pct": _SHARE, "dark_pct": _SHARE}

_RATE = {"deaths_per_100k": pa.Column(float, pa.Check.in_range(0, 100), nullable=True)}

CRASH = pa.DataFrameSchema(
    {
        "crash_id": pa.Column(None, nullable=False, unique=True),
        "year": _YEAR,
        "hour": pa.Column(None, pa.Check.in_range(0, 23), nullable=True),
        "state_code": _STATE,
        "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=True),
        "latitude": pa.Column(float, pa.Check.in_range(17, 72), nullable=True),
        "longitude": pa.Column(float, pa.Check.in_range(-180, -64), nullable=True),
        "area": pa.Column(str, pa.Check.isin(["city", "country"]), nullable=True),
        "light": pa.Column(str, pa.Check.isin(sql.LIGHTS), nullable=True),
        "weather": pa.Column(str, pa.Check.isin(sql.WEATHERS), nullable=True),
        "deaths": pa.Column(None, pa.Check.in_range(0, 200), nullable=False),
        "drunk_driver_pct": _SHARE,
    }
)
YEAR = pa.DataFrameSchema({"year": pa.Column(None, unique=True, nullable=False), **_SUMS, **_RATE})
MONTH = pa.DataFrameSchema({"month": pa.Column(None, unique=True, nullable=False), "crashes": _SOME, "deaths": _SOME})
STATE_YEAR = pa.DataFrameSchema(
    {"state_code": _STATE, "year": _YEAR, "state_name": pa.Column(str, nullable=False), **_SUMS, **_RATE},
    unique=["state_code", "year"],
)
COUNTY_YEAR = pa.DataFrameSchema({"county_code": pa.Column(str, nullable=False), "year": _YEAR, "deaths": _COUNT})
DEATHS_YEAR = pa.DataFrameSchema(
    {
        "year": _YEAR,
        "road_user": pa.Column(str, pa.Check.isin(sql.ROAD_USERS), nullable=False),
        "age_group": pa.Column(str, pa.Check.isin([*sql.AGES, "unknown"]), nullable=False),
        "sex": pa.Column(str, pa.Check.isin([*sql.SEXES, "unknown"]), nullable=False),
        "deaths": _SOME,
    },
    unique=["year", "road_user", "age_group", "sex"],
)
RECALL = pa.DataFrameSchema(
    {
        "recall_id": pa.Column(str, nullable=False, unique=True),
        "year": _RECALL_YEAR,
        "kind": _KIND,
        "units": _COUNT,
        "component": pa.Column(str, nullable=False),
    }
)
RECALLED_MODEL = pa.DataFrameSchema({"recall_id": pa.Column(str, nullable=False), "kind": _KIND})
RECALL_YEAR = pa.DataFrameSchema(
    {"year": _RECALL_YEAR, "kind": _KIND, "recalls": _SOME, "units": _COUNT}, unique=["year", "kind"]
)
MAKER_YEAR = pa.DataFrameSchema(
    {"manufacturer": pa.Column(str, nullable=False), "year": _RECALL_YEAR, "recalls": _SOME},
    unique=["manufacturer", "year"],
)
