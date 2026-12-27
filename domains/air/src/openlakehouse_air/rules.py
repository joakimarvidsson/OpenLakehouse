"""Pandera data contracts of the air tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_STATION = r"^[0-9]{2}-[0-9]{3}-[0-9]{4}$"
_YEAR = pa.Column(None, pa.Check.in_range(1980, 2100), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_COUNTY = pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False)
_POLLUTANT = pa.Column(str, pa.Check.isin(list(sql.POLLUTANTS)), nullable=False)
_AQI = pa.Column(None, pa.Check.ge(0), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_DAYS = pa.Column(None, pa.Check.in_range(1, 366), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=False)

COUNTY_DAY = pa.DataFrameSchema(
    {
        "county_code": _COUNTY,
        "year": _YEAR,
        "state_code": _STATE,
        "aqi": _AQI,
        "category": pa.Column(str, pa.Check.isin(list(sql.CATEGORIES)), nullable=False),
        "main_pollutant": _POLLUTANT,
        "station_id": pa.Column(str, pa.Check.str_matches(_STATION), nullable=False),
        "stations": pa.Column(None, pa.Check.gt(0), nullable=False),
    },
    unique=["county_code", "day"],
)
_YEARLY = {"year": _YEAR, "state_code": _STATE, "good_days": _COUNT, "unhealthy_days": _COUNT, "unhealthy_pct": _SHARE}
COUNTY_YEAR = pa.DataFrameSchema(
    {"county_code": _COUNTY, "days": _DAYS, **_YEARLY},
    unique=["county_code", "year"],
)
STATE_YEAR = pa.DataFrameSchema(_YEARLY, unique=["state_code", "year"])
POLLUTANT = pa.DataFrameSchema({"pollutant": pa.Column(str, nullable=False, unique=True)})
STATION = pa.DataFrameSchema(
    {
        "station_id": pa.Column(str, pa.Check.str_matches(_STATION), nullable=False, unique=True),
        "name": pa.Column(str, nullable=False),
        "county_code": _COUNTY,
        "state_code": _STATE,
        "latitude": pa.Column(float, pa.Check.in_range(-15, 72), nullable=True),
        "longitude": pa.Column(float, pa.Check.in_range(-180, 180), nullable=True),
        "setting": pa.Column(str, pa.Check.isin(list(sql.SETTINGS.values())), nullable=True),
    }
)
STATION_YEAR = pa.DataFrameSchema(
    {
        "station_id": pa.Column(str, pa.Check.str_matches(_STATION), nullable=False),
        "pollutant": _POLLUTANT,
        "year": _YEAR,
        # Instruments drift around zero, so a clean place can be a little below it.
        "level": pa.Column(float, pa.Check.gt(-10), nullable=True),
        "days": pa.Column(None, pa.Check.in_range(0, 366), nullable=False),
    },
    unique=["station_id", "pollutant", "year"],
)
TREND = pa.DataFrameSchema(
    {"pollutant": _POLLUTANT, "since": _YEAR, "year": _YEAR, "stations": pa.Column(None, pa.Check.gt(0))},
    unique=["pollutant", "since", "year"],
)
